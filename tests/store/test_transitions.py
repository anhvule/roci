"""Every job, goal and question transition of CONTRACTS § 5, accepted and rejected."""

import unittest

from roci.store import Store

from ._util import ev, make_goal, make_job, new_store, run_job

UNTIL = "2026-01-01T00:01:30Z"


class JobTransitions(unittest.TestCase):
    def setUp(self):
        self.s = new_store(self)
        self.g = make_goal(self.s)
        self.j = make_job(self.s, self.g)

    def state(self):
        return self.s.get_job(self.j)["state"]

    def put(self, type_, body=None):
        return self.s.record(ev(type_, body, job=self.j))

    def assertRejected(self, e, text=""):
        self.assertIsNotNone(e.rejected, f"{e.type} was accepted")
        self.assertIn(text, e.rejected)

    def test_created_is_ready(self):
        j = self.s.get_job(self.j)
        self.assertEqual((j["state"], j["attempt"], j["goal"]), ("ready", 1, self.g))

    def test_ready_leased_running(self):
        self.put("job.leased", {"runner": "r1", "until": UNTIL})
        self.assertEqual(self.state(), "leased")
        self.assertEqual(self.s.get_job(self.j)["lease_owner"], "r1")
        self.put("job.started", {"session": "S-1"})
        self.assertEqual(self.state(), "running")
        self.assertEqual(self.s.get_job(self.j)["session"], "S-1")

    def test_lease_renewal_keeps_state(self):
        run_job(self.s, self.j)
        self.put("job.leased", {"runner": "r1", "until": "2026-01-01T00:03:00Z"})
        j = self.s.get_job(self.j)
        self.assertEqual((j["state"], j["lease_until"]), ("running", "2026-01-01T00:03:00Z"))

    def test_lease_by_other_runner_rejected(self):
        run_job(self.s, self.j)
        self.assertRejected(self.put("job.leased", {"runner": "r2", "until": UNTIL}), "leased by r1")

    def test_running_waiting_running(self):
        run_job(self.s, self.j)
        self.put("job.waiting", {"on": "outside", "ref": "pr"})
        j = self.s.get_job(self.j)
        self.assertEqual((j["state"], j["waiting_on"]), ("waiting", {"on": "outside", "ref": "pr"}))
        self.put("job.resumed")
        self.assertEqual(self.state(), "running")
        self.assertIsNone(self.s.get_job(self.j)["waiting_on"])

    def test_result_ok_partial_done_failed_failed(self):
        for verdict, want in (("ok", "done"), ("partial", "done"), ("failed", "failed")):
            s = new_store(self)
            g = make_goal(s)
            j = make_job(s, g)
            run_job(s, j)
            s.append(ev("job.result", {"verdict": verdict, "summary": "x"}, job=j))
            self.assertEqual(s.get_job(j)["state"], want)
            self.assertEqual(s.get_job(j)["result"]["verdict"], verdict)

    def test_result_from_waiting(self):
        run_job(self.s, self.j)
        self.put("job.waiting", {"on": "you"})
        self.put("job.result", {"verdict": "ok", "summary": "x"})
        self.assertEqual(self.state(), "done")

    def test_result_output_urls_become_links(self):
        run_job(self.s, self.j)
        self.put("job.result", {"verdict": "ok", "summary": "x",
                                "outputs": [{"name": "PR", "url": "https://example.test/pr/1"}]})
        self.assertEqual(self.s.get_goal(self.g)["links"], {"pr": "https://example.test/pr/1"})

    def test_lost_from_leased_running_waiting(self):
        for prep in ([("job.leased", {"runner": "r", "until": UNTIL})],
                     [("job.leased", {"runner": "r", "until": UNTIL}), ("job.started", {"session": "S"})],
                     [("job.leased", {"runner": "r", "until": UNTIL}), ("job.started", {"session": "S"}),
                      ("job.waiting", {"on": "question"})]):
            s = new_store(self)
            j = make_job(s, make_goal(s))
            for t, b in prep:
                s.append(ev(t, b, job=j))
            s.append(ev("job.lost", {"reason": "lease"}, job=j))
            self.assertEqual(s.get_job(j)["state"], "lost")

    def test_retry_from_failed_and_lost(self):
        run_job(self.s, self.j)
        self.put("job.lost", {"reason": "lease"})
        self.put("job.retry", {"attempt": 2})
        j = self.s.get_job(self.j)
        self.assertEqual((j["state"], j["attempt"], j["lease_owner"], j["session"]), ("ready", 2, None, None))
        run_job(self.s, self.j)
        self.put("job.result", {"verdict": "failed", "summary": "x"})
        self.put("job.retry", {"attempt": 3})
        self.assertEqual((self.state(), self.s.get_job(self.j)["attempt"]), ("ready", 3))

    def test_retry_from_waiting(self):
        run_job(self.s, self.j)
        self.put("job.waiting", {"on": "question", "ref": "Q-1"})
        self.assertIsNone(self.put("job.retry", {"attempt": 2}).rejected)
        j = self.s.get_job(self.j)
        self.assertEqual((j["state"], j["attempt"], j["session"], j["waiting_on"]), ("ready", 2, None, None))

    def test_done_cleaned(self):
        run_job(self.s, self.j)
        self.put("job.result", {"verdict": "ok", "summary": "x"})
        self.put("job.cleaned")
        self.assertEqual(self.state(), "cleaned")

    def test_failed_lost_cancelled_cleaned_and_no_cleaning_state(self):
        from roci.model import JOB_STATES
        self.assertNotIn("cleaning", JOB_STATES)
        ends = [[("job.result", {"verdict": "failed", "summary": "x"})], [("job.lost", {"reason": "lease"})],
                [("job.cancelled", {"reason": "stop"})]]
        for end in ends:
            s = new_store(self)
            j = make_job(s, make_goal(s))
            run_job(s, j)
            for t, b in end:
                s.append(ev(t, b, job=j))
            self.assertIsNone(s.record(ev("job.cleaned", job=j)).rejected, end)
            self.assertEqual(s.get_job(j)["state"], "cleaned", end)
        run_job(self.s, self.j)
        self.assertIn("not done or failed or lost or cancelled", self.put("job.cleaned").rejected)

    def test_cancel_from_every_active_state(self):
        steps = [[], [("job.leased", {"runner": "r", "until": UNTIL})],
                 [("job.leased", {"runner": "r", "until": UNTIL}), ("job.started", {"session": "S"})],
                 [("job.leased", {"runner": "r", "until": UNTIL}), ("job.started", {"session": "S"}),
                  ("job.waiting", {"on": "you"})]]
        for prep in steps:
            s = new_store(self)
            j = make_job(s, make_goal(s))
            for t, b in prep:
                s.append(ev(t, b, job=j))
            s.append(ev("job.cancelled", {"reason": "stop"}, job=j))
            self.assertEqual(s.get_job(j)["state"], "cancelled")

    def test_progress_kept(self):
        self.put("job.progress", {"text": "worker not live"})
        self.assertEqual(self.s.get_job(self.j)["progress"], "worker not live")

    def test_rejected_transitions_change_nothing(self):
        bad = [("job.started", {"session": "S"}, "not leased"),
               ("job.result", {"verdict": "ok"}, "not running"),
               ("job.waiting", {"on": "you"}, "not running"),
               ("job.resumed", None, "not waiting"),
               ("job.retry", None, "not failed"),
               ("job.cleaned", None, "not done"),
               ("job.lost", {"reason": "x"}, "not leased")]
        for t, b, text in bad:
            e = self.put(t, b)
            self.assertRejected(e, text)
            self.assertEqual(self.state(), "ready")
        run_job(self.s, self.j)
        self.assertRejected(self.put("job.result", {"verdict": "great"}), "bad verdict")
        self.put("job.result", {"verdict": "ok", "summary": "x"})
        self.assertRejected(self.put("job.cancelled", {"reason": "late"}))
        self.assertRejected(self.put("job.progress", {"text": "late"}))
        self.assertRejected(self.put("job.retry"))
        self.assertEqual(self.state(), "done")
        self.assertRejected(self.s.record(ev("job.progress", {"text": "x"}, job="J-404")), "unknown job")


class GoalTransitions(unittest.TestCase):
    def setUp(self):
        self.s = new_store(self)
        self.g = make_goal(self.s)

    def state(self):
        return self.s.get_goal(self.g)["state"]

    def put(self, state):
        return self.s.record(ev("goal.state", {"state": state, "reason": "test"}, goal=self.g))

    def ask(self, to="you"):
        q = self.s.record(ev("question.asked", {"text": "?", "options": [{"id": "A", "label": "a"}]},
                             goal=self.g)).question
        self.s.append(ev("question.routed", {"to": to}, question=q))
        return q

    def test_created_open_with_step(self):
        g = self.s.get_goal(self.g)
        self.assertEqual((g["state"], g["step"]), ("open", "build"))

    def test_step_changes(self):
        self.s.append(ev("goal.step", {"from": "build", "to": "review", "reason": "ok"}, goal=self.g))
        self.assertEqual(self.s.get_goal(self.g)["step"], "review")

    def test_open_waiting_you_open_by_question(self):
        q = self.ask("you")
        self.assertEqual(self.state(), "waiting_you")
        self.s.append(ev("you.tapped", {"ref": q, "option": "A", "via": "telegram"}))
        self.assertEqual(self.state(), "open")

    def test_question_routed_elsewhere_keeps_open(self):
        self.ask("manager")
        self.assertEqual(self.state(), "open")

    def test_waiting_you_by_tap_effect(self):
        e = self.s.record(ev("effect.requested", {"kind": "k", "policy": "tap"}, goal=self.g)).body["effect"]
        self.assertEqual(self.state(), "waiting_you")
        self.s.append(ev("you.tapped", {"ref": e, "option": "skip", "via": "board"}))
        self.assertEqual(self.state(), "open")

    def test_open_parked_open(self):
        self.put("parked")
        self.assertEqual(self.state(), "parked")
        self.put("open")
        self.assertEqual(self.state(), "open")

    def test_any_to_done_or_dropped(self):
        self.ask("you")
        self.put("done")
        self.assertEqual(self.state(), "done")
        g2 = make_goal(self.s)
        self.s.append(ev("goal.state", {"state": "parked"}, goal=g2))
        self.s.append(ev("goal.state", {"state": "dropped"}, goal=g2))
        self.assertEqual(self.s.get_goal(g2)["state"], "dropped")

    def test_stop_tap_drops(self):
        self.s.append(ev("you.tapped", {"ref": self.g, "option": "stop", "via": "telegram"}))
        self.assertEqual(self.state(), "dropped")

    def test_waiting_you_parked_open_rederives(self):
        self.ask("you")
        self.assertEqual(self.state(), "waiting_you")
        self.assertIsNone(self.put("parked").rejected)
        self.assertEqual(self.state(), "parked")
        self.ask("you")                     # parked goals do not re-derive waiting_you
        self.assertEqual(self.state(), "parked")
        self.put("open")
        self.assertEqual(self.state(), "waiting_you")

    def test_rejected(self):
        self.ask("you")
        self.assertIn("unknown goal state", self.put("sleeping").rejected)
        self.put("dropped")
        self.assertIn("is dropped", self.put("open").rejected)
        self.assertIn("is dropped", self.s.record(ev("goal.step", {"to": "x"}, goal=self.g)).rejected)
        self.assertEqual(self.state(), "dropped")

    def test_parked_cannot_become_waiting_you_directly(self):
        self.put("parked")
        self.assertIn("parked -> waiting_you", self.put("waiting_you").rejected)

    def test_parked_goal_stays_parked_when_asked(self):
        self.put("parked")
        self.ask("you")
        self.assertEqual(self.state(), "parked")


class QuestionTransitions(unittest.TestCase):
    def setUp(self):
        self.s = new_store(self)
        self.g = make_goal(self.s)
        self.j = make_job(self.s, self.g)
        run_job(self.s, self.j)
        self.q = self.s.record(ev("question.asked", {
            "text": "Which?", "tried": "the docs", "tags": ["product"],
            "options": [{"id": "A", "label": "Alpha"}, {"id": "B", "label": "Beta"}]},
            goal=self.g, job=self.j)).question

    def test_asked_is_open_and_job_waits(self):
        q = self.s.get_question(self.q)
        self.assertEqual((q["state"], q["job"], q["tags"], q["blocking"]), ("open", self.j, ["product"], True))
        j = self.s.get_job(self.j)
        self.assertEqual((j["state"], j["waiting_on"]), ("waiting", {"on": "question", "ref": self.q}))

    def plain(self):
        """A question with no `product` tag (the fold lets others answer it)."""
        return self.s.record(ev("question.asked", {"text": "Which port?", "tags": ["risk"]},
                                goal=self.g)).question

    def test_routed_then_answered(self):
        qid = self.plain()
        self.s.append(ev("question.routed", {"to": "manager", "note": "n"}, question=qid))
        self.assertEqual(self.s.get_question(qid)["asked_of"], "manager")
        self.s.append(ev("question.answered", {"answer": "use A", "option": "A", "by": "agent:manager",
                                               "source": "docs/x.md"}, question=qid))
        q = self.s.get_question(qid)
        self.assertEqual((q["state"], q["answer"], q["option"], q["answered_by"], q["source"]),
                         ("answered", "use A", "A", "agent:manager", "docs/x.md"))

    def test_tap_answers_with_label(self):
        self.s.append(ev("you.tapped", {"ref": self.q, "option": "B", "via": "telegram"}))
        q = self.s.get_question(self.q)
        self.assertEqual((q["answer"], q["option"], q["answered_by"]), ("Beta", "B", "you"))

    def test_only_one_answer_counts(self):
        self.s.append(ev("question.answered", {"answer": "first", "by": "you", "source": "cli"},
                         question=self.q, actor="owner"))
        e = self.s.record(ev("question.answered", {"answer": "second", "by": "x", "source": "y"}, question=self.q))
        self.assertIn("already answered", e.rejected)
        t = self.s.record(ev("you.tapped", {"ref": self.q, "option": "A", "via": "telegram"}))
        self.assertIn("already answered", t.rejected)
        r = self.s.record(ev("question.routed", {"to": "you"}, question=self.q))
        self.assertIn("already answered", r.rejected)
        self.assertEqual(self.s.get_question(self.q)["answer"], "first")

    def test_non_owner_answer_to_a_product_question_is_rejected(self):
        for actor, by in (("core", "you"), ("worker:helper", "worker:helper"), ("agent:manager", "agent:manager")):
            e = self.s.record(ev("question.answered", {"answer": "A", "by": by, "source": "docs"},
                                 question=self.q, actor=actor))
            self.assertIn("only the owner", e.rejected)
            self.assertEqual(self.s.get_question(self.q)["state"], "open")
        ok = self.s.record(ev("question.answered", {"answer": "A", "by": "you", "source": "cli"},
                              question=self.q, actor="owner"))
        self.assertIsNone(ok.rejected)
        self.assertEqual(self.s.get_question(self.q)["answered_by"], "you")

    def test_product_answer_uses_the_configured_owner_actor(self):
        s = Store.open(":memory:", owner_actor="pat")
        self.addCleanup(s.close)
        g = make_goal(s)
        qid = s.record(ev("question.asked", {"text": "Stake or Earn?", "tags": ["product"]}, goal=g)).question
        e = s.record(ev("question.answered", {"answer": "Earn", "by": "you"}, question=qid, actor="owner"))
        self.assertIn("only the owner", e.rejected)
        s.append(ev("question.answered", {"answer": "Earn", "by": "you"}, question=qid, actor="pat"))
        self.assertEqual(s.get_question(qid)["state"], "answered")
        # a lookup that reuses the owner's answer (source = that question) is allowed
        q2 = s.record(ev("question.asked", {"text": "Stake or Earn?", "tags": ["product"]}, goal=g)).question
        bad = s.record(ev("question.answered", {"answer": "Earn", "by": "lookup", "source": "guess"},
                          question=q2, actor="core"))
        self.assertIn("only the owner", bad.rejected)
        s.append(ev("question.answered", {"answer": "Earn", "by": "lookup", "source": qid},
                    question=q2, actor="core"))
        self.assertEqual(s.get_question(q2)["answered_by"], "lookup")
        self.assertEqual(s.rebuild(), len(s.events()))
        self.assertEqual((s.get_question(qid)["state"], s.get_question(q2)["state"]), ("answered", "answered"))

    def test_manager_answer_without_source_is_rejected(self):
        qid = self.plain()
        for body, actor in (({"answer": "8080", "by": "agent:manager"}, "core"),
                            ({"answer": "8080", "by": "agent:manager", "source": ""}, "core"),
                            ({"answer": "8080"}, "agent:manager")):
            e = self.s.record(ev("question.answered", body, question=qid, actor=actor))
            self.assertIn("must cite a source", e.rejected)
            self.assertEqual(self.s.get_question(qid)["state"], "open")
        self.s.append(ev("question.answered", {"answer": "8080", "by": "agent:manager", "source": "README"},
                         question=qid, actor="core"))
        self.assertEqual(self.s.get_question(qid)["source"], "README")

    def test_tap_unknown_option_rejected(self):
        e = self.s.record(ev("you.tapped", {"ref": self.q, "option": "Z", "via": "telegram"}))
        self.assertIn("no option", e.rejected)
        self.assertEqual(self.s.get_question(self.q)["state"], "open")

    def test_bad_shape_rejected(self):
        opts = [{"id": str(i), "label": "x"} for i in range(7)]
        e = self.s.record(ev("question.asked", {"text": "?", "options": opts}, goal=self.g))
        self.assertIn("at most 6", e.rejected)
        e = self.s.record(ev("question.asked", {"text": "?", "options": [
            {"id": "A", "label": "a", "recommended": True, "write": "linear"}]}, goal=self.g))
        self.assertIn("cannot be recommended", e.rejected)
        self.assertIsNone(self.s.get_question(e.question))


if __name__ == "__main__":
    unittest.main()
