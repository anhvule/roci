"""Front door turns end to end on a fake `claude`: every action and refusal."""

import json
import unittest

from ._util import World


class FrontDoorTest(unittest.TestCase):
    def setUp(self):
        self.w = World(self)
        self.gid = self.w.goal(topic="login")
        self.jid = self.w.store.list_jobs(goal=self.gid)[0]["id"]
        self.w.run_job(self.jid)

    def turn(self, text, *actions):
        self.w.claude.add({"actions": list(actions), "reason": "test"})
        self.w.say(text)
        self.w.once()

    def replies(self):
        return [e["payload"]["text"] for e in self.w.store.list_effects(kind="telegram.send")]

    def test_new_goal_starts_without_a_tap(self):
        self.turn("please fix the signup page", {"type": "new_goal", "kind": "task", "title": "Fix signup",
                                                 "inputs": {"topic": "signup"}, "links": {"ticket": "T-9"}})
        g = [g for g in self.w.store.list_goals() if g["title"] == "Fix signup"][0]
        self.assertEqual((g["kind"], g["words"], g["inputs"], g["links"]),
                         ("task", "please fix the signup page", {"topic": "signup"}, {"ticket": "T-9"}))
        self.assertEqual(g["state"], "open")
        self.assertEqual(len(self.w.store.list_jobs(goal=g["id"])), 1)

    def test_new_goal_of_a_kind_no_pack_offers_is_refused(self):
        before = len(self.w.store.list_goals())
        self.turn("deploy prod", {"type": "new_goal", "kind": "deploy", "title": "Deploy"})
        self.assertEqual(len(self.w.store.list_goals()), before)
        self.assertIn("no loaded pack offers goal kind 'deploy'", self.replies()[0])

    def test_set_inputs_changes_a_goal_with_no_running_job(self):
        st = self.w.store
        st.record({"type": "job.result", "job": self.jid, "source": "test",
                   "body": {"verdict": "failed", "summary": "broke"}})
        self.turn("build that one with the other agent", {"type": "set_inputs", "goal": self.gid, "set": {"ai": "codex"}})
        self.assertEqual(st.get_goal(self.gid)["inputs"].get("agent"), "codex")
        self.assertIn("agent=codex", self.replies()[-1])

    def test_set_inputs_outside_the_allow_list_is_refused(self):
        st = self.w.store
        st.record({"type": "job.result", "job": self.jid, "source": "test",
                   "body": {"verdict": "failed", "summary": "broke"}})
        self.turn("let it touch more", {"type": "set_inputs", "goal": self.gid, "set": {"allowed_paths": "src/**"}})
        self.assertNotIn("allowed_paths", st.get_goal(self.gid)["inputs"])
        self.assertIn("cannot be changed", self.replies()[-1])

    def test_set_inputs_is_refused_while_its_job_runs(self):
        self.turn("switch it", {"type": "set_inputs", "goal": self.gid, "set": {"ai": "codex"}})
        self.assertNotIn("ai", self.w.store.get_goal(self.gid)["inputs"])
        self.assertIn("is running", self.replies()[-1])

    def test_send_to_job_asks_once_then_sends_his_words_on_send(self):
        self.turn("tell the login session to use v3", {"type": "send_to_job", "job": self.jid})
        self.assertEqual(self.w.store.inbox(self.jid), [], "nothing is sent before his tap")
        [q] = self.w.store.list_questions(state="open", asked_of="you")
        self.assertTrue(q["text"].startswith("Send to "))
        self.assertEqual([o["id"] for o in q["options"]], ["send", "skip"])
        self.assertIn("approval", q["tags"])
        self.assertIsNone(q["job"], "the target check does not hold up the job")
        self.w.ev("you.tapped", {"ref": q["id"], "option": "send", "via": "telegram"}, actor="pat")
        self.w.once()
        self.assertEqual([i["text"] for i in self.w.store.inbox(self.jid)],
                         ["Pat (via Roci): tell the login session to use v3"])
        self.w.once()
        self.assertEqual(len(self.w.store.inbox(self.jid)), 1)
        self.assertEqual(len(self.w.claude.calls), 1)

    def test_target_check_does_not_hold_the_goal(self):
        self.turn("tell it x", {"type": "send_to_job", "job": self.jid})
        [ask] = [e for e in self.w.store.events(type="question.asked")]
        self.assertIs(ask.body["holds_goal"], False)
        self.assertEqual(self.w.store.get_goal(self.gid)["state"], "open", "the goal is not waiting_you")

    def test_ready_job_of_a_worker_that_is_not_live_is_no_target(self):
        gid = self.w.goal(kind="idle", title="idle one")
        [idle] = self.w.store.list_jobs(goal=gid)
        self.assertEqual(idle["state"], "ready")
        self.turn("tell the idle one x", {"type": "send_to_job", "job": idle["id"]})
        self.assertEqual(self.w.store.list_questions(state="open", asked_of="you"), [])
        self.assertIn(f"{idle['id']} waits for worker idle, which is not live", self.replies()[0])
        prompt = self.w.claude.prompts[0]
        ctx = json.loads(prompt.split("<context>\n", 1)[1].rsplit("\n</context>", 1)[0])
        self.assertNotIn(idle["id"], [j["id"] for j in ctx["jobs"]])

    def test_limit_stopping_a_retry_reports_limited(self):
        w = World(self, turns_per_hour=1)
        w.claude.add("garbage", {"actions": [{"type": "none"}]})
        w.say("hello")
        w.once()
        self.assertEqual(len(w.claude.calls), 1, "the retry did not run")
        [e] = w.store.list_effects(kind="telegram.send")
        self.assertTrue(e["payload"]["text"].startswith("Limited (rate limit: 1 turns in the last hour (limit 1)"))
        self.assertIn("did not finish reading", e["payload"]["text"])
        [skip] = [t for t in w.turns_of("frontdoor") if t.body.get("skipped")]
        self.assertIn("the retry after a failed attempt did not run", skip.body["error"])

    def test_send_to_job_skip_sends_nothing(self):
        self.turn("tell it x", {"type": "send_to_job", "job": self.jid})
        [q] = self.w.store.list_questions(state="open", asked_of="you")
        self.w.ev("you.tapped", {"ref": q["id"], "option": "skip", "via": "telegram"}, actor="pat")
        self.w.once()
        self.assertEqual(self.w.store.inbox(self.jid), [])

    def test_target_check_is_withdrawn_when_the_job_ends(self):
        self.turn("tell it x", {"type": "send_to_job", "job": self.jid})
        [q] = self.w.store.list_questions(state="open", asked_of="you")
        self.w.ev("job.result", {"verdict": "ok", "summary": "s"}, job=self.jid)
        self.w.once()
        row = self.w.store.get_question(q["id"])
        self.assertEqual((row["state"], row["answered_by"], row["answer"]), ("withdrawn", None, None))
        [ev] = self.w.store.events(type="question.withdrawn")
        self.assertEqual((ev.question, ev.body), (q["id"], {"reason": f"{self.jid} is done"}))
        self.assertFalse(ev.rejected)
        self.assertEqual(self.w.store.events(type="question.answered"), [], "no fake answer")
        self.assertEqual(self.w.store.list_questions(state="open", asked_of="you"), [])
        self.assertEqual(self.w.store.kv_keys("agents:confirm:"), [])
        self.assertEqual(self.w.store.inbox(self.jid), [])

    def test_send_to_a_job_that_died_before_the_tap(self):
        self.turn("tell it x", {"type": "send_to_job", "job": self.jid})
        [q] = self.w.store.list_questions(state="open", asked_of="you")
        self.w.ev("job.result", {"verdict": "ok", "summary": "s"}, job=self.jid)
        self.w.ev("you.tapped", {"ref": q["id"], "option": "send", "via": "telegram"}, actor="pat")
        self.w.once()
        self.assertEqual(self.w.store.inbox(self.jid), [])
        self.assertIn(f"Nothing was sent: {self.jid} is done.", self.replies())

    def test_cannot_target_a_dead_job(self):
        self.w.ev("job.result", {"verdict": "ok", "summary": "s"}, job=self.jid)
        self.turn("tell it x", {"type": "send_to_job", "job": self.jid})
        self.assertEqual(self.w.store.list_questions(state="open", asked_of="you"), [])
        self.assertIn(f"{self.jid!r}: not a live job", self.replies()[0])

    def test_answer_question(self):
        q = self.w.ev("question.asked", {"text": "Which color?", "tags": ["product"], "allow_text": True},
                      job=self.jid).question
        self.w.ev("question.routed", {"to": "you"}, question=q)
        self.turn("blue, like the logo", {"type": "answer_question", "question": q})
        row = self.w.store.get_question(q)
        self.assertEqual((row["state"], row["answer"], row["answered_by"]), ("answered", "blue, like the logo", "you"))

    def _button_question(self):
        q = self.w.ev("question.asked", {"text": "Review it?", "tags": ["approval"], "allow_text": False,
                                         "options": [{"id": "start", "label": "Start"},
                                                     {"id": "skip", "label": "Skip"}]},
                      goal=self.gid).question
        self.w.ev("question.routed", {"to": "you"}, question=q)
        return q

    def test_reply_picks_a_button_of_a_question_that_takes_no_text(self):
        q = self._button_question()
        self.w.claude.add({"actions": [{"type": "answer_question", "question": q, "option": "skip"}],
                           "reason": "test"})
        self.w.say("no, I will take it over myself", reply_to=q)
        self.w.once()
        row = self.w.store.get_question(q)
        self.assertEqual((row["state"], row["option"], row["answered_by"]), ("answered", "skip", "you"))

    def test_reply_that_leaves_the_question_open_says_so(self):
        q = self._button_question()
        self.w.claude.add({"actions": [{"type": "reply", "text": "ok"}], "reason": "test"})
        self.w.say("hmm", reply_to=q)
        self.w.once()
        self.assertEqual(self.w.store.get_question(q)["state"], "open")
        self.assertTrue(any(f"{q} is still open" in r for r in self.replies()), self.replies())

    def test_answer_a_question_not_waiting_on_him(self):
        q = self.w.ev("question.asked", {"text": "Which color?", "allow_text": True}, job=self.jid).question
        self.turn("blue", {"type": "answer_question", "question": q})
        self.assertEqual(self.w.store.get_question(q)["state"], "open")
        self.assertIn("refused answer_question", self.replies()[0])

    def test_reply(self):
        self.turn("status?", {"type": "reply", "text": "One goal is building."})
        [e] = self.w.store.list_effects(kind="telegram.send")
        self.assertEqual(e["payload"], {"kind": "reply", "text": "One goal is building.",
                                        "reply_to": e["payload"]["reply_to"]})
        self.assertEqual(e["policy"], "auto")

    def test_none(self):
        self.turn("thanks", {"type": "none", "reason": "thanks"})
        self.assertEqual(self.w.store.list_effects(), [])

    def test_failed_turn_says_so(self):
        self.w.claude.add("garbage", "garbage")
        self.w.say("hm")
        self.w.once()
        self.assertEqual(len(self.w.claude.calls), 2, "a failed turn is tried once more")
        self.assertIn("could not work out", self.replies()[0])

    def test_context(self):
        self.turn("hi", {"type": "none"})
        prompt = self.w.claude.prompts[0]
        ctx = json.loads(prompt.split("<context>\n", 1)[1].rsplit("\n</context>", 1)[0])
        self.assertEqual([i["kind"] for i in ctx["intake"]], ["brief", "notify", "task", "idle"])
        self.assertEqual([j["id"] for j in ctx["jobs"]], [self.jid])
        self.assertEqual(ctx["jobs"][0]["title"]["untrusted_data"], "terminal title")
        argv = self.w.claude.calls[0]["argv"]
        system = argv[argv.index("--system-prompt") + 1]
        self.assertIn("front door of Roci", system)
        self.assertIn("Pat", system)
        self.assertNotIn("{owner}", system)


if __name__ == "__main__":
    unittest.main()
