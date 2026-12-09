import os
import unittest

from roci.backends.base import BackendError, SessionSpec
from roci.backends.fake import FakeBackend
from roci.runner.native import REPORT, NativeAdapter
from roci.config import parse_config
from roci.runner import recovery
from roci.runner.client import ClientError
from roci.runner.runner import Runner, format_answer, owner_actor, owner_name

from ._util import RunnerCase


class StartTest(RunnerCase):
    def test_start_builds_the_session(self):
        g, j, s = self.started()
        t = self.term(s)
        self.assertEqual(s["terminal_name"], "g1-agent-j1")
        self.assertEqual(t.name, "g1-agent-j1")
        self.assertEqual(t.labels, {"roci": "1", "roci.goal": g, "roci.job": j, "roci.worker": "agent",
                                    "roci.pack": "rtest", "roci.role": "worker",
                                    "herdr.space": "roci-g1", "herdr.tab": "g1-agent-j1"})
        self.assertEqual(t.space, "roci-g1")
        self.assertTrue(t.keep)
        self.assertEqual(t.argv, ["claude", "--model", "test-model", "--session-id", s["agent_session"],
                                  "--name", "J-1 Fix the thing"])
        self.assertTrue(t.first_message.startswith("Build ticket X-1."))
        self.assertIn(REPORT, t.first_message)
        self.assertEqual(t.env, {"ROCI_JOB": j, "ROCI_URL": "http://127.0.0.1:7624",
                                 "ROCI_MACHINE": self.runner.machine, "ROCI_TOKEN": "tok-J-1"})
        self.assertEqual(t.cwd, os.path.join(self.tmp, "results", j))
        self.assertTrue(os.path.isdir(t.cwd))
        self.assertEqual(self.store.get_job(j)["state"], "running")
        self.assertEqual(self.store.get_job(j)["session"], s["id"])
        self.assertEqual(s["agent_host"], "claude")
        self.assertEqual(s["attempt"], 1)
        self.assertIn(("roci-g1", "G-1 Fix the thing"), self.backend.groups)
        self.assertIn("runner.online", [e.type for e in self.store.events()])

    def test_shared_space(self):
        g = self.goal(space=None, kind="ticket")
        j = self.job(g)
        self.runner.start()
        s = self.store.session_for_job(j)
        self.assertEqual(s["space"], "roci-rtest")
        self.assertIn(("roci-rtest", "roci rtest"), self.backend.groups)

    def test_retry_gets_attempt_suffix_and_closes_the_old_terminal(self):
        g, j, s = self.started()
        self.record("job.lost", {"reason": "lease"}, job=j)
        self.record("job.retry", {"attempt": 2}, job=j)
        self.tick(5)
        s2 = self.store.session_for_job(j)
        self.assertEqual(s2["terminal_name"], "g1-agent-j1-a2")
        self.assertEqual(s2["attempt"], 2)
        self.assertIsNone(self.backend.find("g1-agent-j1"))
        self.assertIsNotNone(self.store.get_session(s["id"])["closed"])

    def test_retry_of_a_waiting_job_starts_fresh_and_drops_the_old_answer(self):
        """A stuck job waits on its question; the owner answers and retries at once. The retry
        must start a fresh session, and the answer goes into neither session."""
        g, j, s = self.started()
        q = self.record("question.asked", {"text": "J-1 is stuck: idle without a result."}, job=j).question
        self.record("question.routed", {"to": "you"}, question=q)
        self.assertEqual(self.store.get_job(j)["state"], "waiting")
        self.record("question.answered", {"answer": "Fixed it. Retry J-1.", "by": "you", "source": "cli"},
                    question=q)
        r = self.record("job.retry", {"attempt": 2}, job=j)
        self.assertIsNone(r.rejected)
        self.tick(5)
        s2 = self.store.session_for_job(j)
        self.assertEqual(s2["attempt"], 2)
        self.assertNotEqual(s2["id"], s["id"])
        self.assertIsNotNone(self.store.get_session(s["id"])["closed"])
        self.assertNotIn("job.resumed", self.types(j))
        self.backend.set_status(s2["terminal_name"], "idle", turn=1)
        self.tick(5)
        self.tick(5)
        self.assertFalse([x for x in self.term(s2).sent if "Retry J-1" in x], self.term(s2).sent)
        self.assertFalse([e for e in self.store.events(job=j, type="session.input.queued")
                          if "Retry J-1" in (e.body.get("text") or "")])

    def test_capacity_follows_cap(self):
        g = self.goal()
        jobs = [self.job(g) for _ in range(3)]
        self.runner.start()
        states = [self.store.get_job(j)["state"] for j in jobs]
        self.assertEqual(states, ["running", "running", "ready"])
        self.record("job.result", {"verdict": "ok", "summary": "done"}, job=jobs[0])
        self.tick(5)
        self.assertEqual(self.store.get_job(jobs[2])["state"], "running")

    def test_worker_not_live_is_never_started(self):
        g = self.goal()
        j = self.job(g, worker="sleeper")
        self.runner.start()
        self.tick(5)
        job = self.store.get_job(j)
        self.assertEqual(job["state"], "ready")
        self.assertEqual(job["progress"], "worker not live")
        self.assertEqual(len(self.store.events(job=j, type="job.progress")), 1)
        self.assertEqual(self.backend.terminals, {})

    def test_start_failure_marks_the_job_lost(self):
        g = self.goal()
        j = self.job(g)
        self.backend.fail_next_start = BackendError("no core")
        self.runner.start()
        self.assertEqual(self.store.get_job(j)["state"], "lost")
        self.assertIn("no core", self.store.events(job=j, type="job.lost")[-1].body["reason"])

    def test_missing_template_value_is_lost_not_crash(self):
        g = self.goal()
        j = self.job(g, inputs={})
        self.runner.start()
        self.assertEqual(self.store.get_job(j)["state"], "lost")

    def test_host_none_runs_its_args(self):
        g, j, s = self.started(worker="plain")
        self.assertEqual(self.term(s).argv, ["/bin/echo", "hello"])
        self.assertIsNone(s["agent_session"])

    def test_restart_reclaims_and_does_not_start_twice(self):
        g, j, s = self.started()
        r2 = Runner(self.client, self.registry, {"fake": self.backend}, machine="m1", state_dir=self.tmp,
                    clock=self.clock, log=self.logs.append)
        self.clock.advance(60)
        r2.start()
        self.assertIn(j, r2.held)
        self.assertEqual(r2.held[j].token, "tok-J-1")
        self.assertEqual(len(self.backend.terminals), 1)
        self.assertEqual(len(self.store.list_sessions(job=j)), 1)
        self.assertGreater(self.store.get_job(j)["lease_until"], "2026-11-22T10:01:30Z")

    def test_heartbeat_renews_leases(self):
        g, j, s = self.started()
        first = self.store.get_job(j)["lease_until"]
        self.tick(10)
        self.assertEqual(self.store.get_job(j)["lease_until"], first, "not before 30 s")
        self.tick(25)
        self.assertGreater(self.store.get_job(j)["lease_until"], first)

    def test_preflight_problem_pauses_and_tells(self):
        self.backend.problems = ["Claude is not logged in inside the hc core"]
        g = self.goal()
        j = self.job(g)
        self.runner.start()
        self.assertEqual(self.store.get_job(j)["state"], "ready")
        paused = self.store.events(type="core.paused")
        self.assertEqual(len(paused), 1)
        self.assertIn("not logged in", paused[0].body["reason"])
        self.tick(30)
        self.assertEqual(len(self.store.events(type="core.paused")), 1)
        self.backend.problems = []
        self.tick(600)
        self.assertEqual(len(self.store.events(type="core.resumed")), 1)
        self.assertEqual(self.store.get_job(j)["state"], "running")

    def test_preflight_runs_before_every_start_and_resume(self):
        g, j, s = self.started()
        n = self.backend.preflights
        g2 = self.goal(title="Other")
        self.job(g2)
        self.tick(1)
        self.assertGreaterEqual(self.backend.preflights, n + 1)
        n = self.backend.preflights
        self.backend.lose(s["terminal_name"])
        self.tick(1)
        self.assertGreaterEqual(self.backend.preflights, n + 1, "a resume runs its own preflight")
        self.assertEqual(len(self.store.events(job=j, type="session.resumed")), 1)

    def test_no_resume_while_the_preflight_fails(self):
        g, j, s = self.started()
        self.backend.problems = ["hc core not reachable"]
        self.backend.lose(s["terminal_name"])
        self.tick(1)
        self.assertEqual(self.store.events(job=j, type="session.resumed"), [])
        self.assertEqual(len(self.store.events(type="core.paused")), 1)
        self.backend.problems = []
        self.tick(1)
        self.assertEqual(len(self.store.events(job=j, type="session.resumed")), 1)

    def test_observe_runs_on_each_status_change(self):
        calls = []

        class Spy(NativeAdapter):
            def observe(self, job, session, ctx):
                calls.append(session["status"])
                return [{"type": "job.progress", "key": f"{job['id']}:spy:{session['status']}",
                         "body": {"text": f"saw {session['status']}"}}]

        self.runner.adapters["agent"] = Spy(self.registry.worker("agent"))
        g = self.goal()
        j = self.job(g)
        self.runner.start()
        s = self.store.session_for_job(j)
        self.assertEqual(calls, ["working"])
        self.tick(5)
        self.assertEqual(calls, ["working"], "no change, no observe")
        self.backend.set_status(s["terminal_name"], "idle", turn=1)
        self.tick(5)
        self.assertEqual(calls, ["working", "idle"])
        self.assertEqual(self.store.get_job(j)["progress"], "saw idle")
        ev = self.store.events(job=j, type="job.progress")[-1]
        self.assertEqual(ev.actor, "worker:agent")

    def test_observe_job_waiting_on_same_tick_skips_idle_nudge(self):
        class WaitParent(NativeAdapter):
            def observe(self, job, session, ctx):
                if session["status"] in ("idle", "done") and job.get("state") == "running":
                    return [{"type": "job.progress", "key": f"{job['id']}:phase:wait",
                             "body": {"text": "phase WAITING-PARENT"}},
                            {"type": "job.waiting", "key": f"{job['id']}:wait:parent",
                             "body": {"on": "parent", "ref": "WAITING-PARENT"}}]
                return []

        self.runner.adapters["agent"] = WaitParent(self.registry.worker("agent"))
        g = self.goal()
        j = self.job(g)
        self.runner.start()
        s = self.store.session_for_job(j)
        self.backend.set_status(s["terminal_name"], "done", turn=1)
        self.tick(5)
        self.assertEqual(self.store.get_job(j)["state"], "waiting")
        self.assertEqual(self.store.get_job(j)["waiting_on"], {"on": "parent", "ref": "WAITING-PARENT"})
        self.assertEqual(self.term(s).sent, [], "waiting job must not be nudged on the same tick")
        self.tick(5)
        self.assertEqual(self.term(s).sent, [], "still waiting, still no nudge")
        self.assertEqual(self.store.list_questions(job=j), [])

    def test_restart_reobserves_at_rest_job_before_idle_nudge(self):
        """A runner restarting on an already-at-rest running job (saved before a fix) re-runs
        observe before nudging so a waiting phase parks the job cleanly."""
        g, j, s = self.started()
        self.backend.set_status(s["terminal_name"], "done", turn=4)
        self.record("session.status", {"session": s["id"], "status": "done", "turn": 4}, job=j)

        class WaitParent(NativeAdapter):
            def observe(self, job, session, ctx):
                if job.get("state") == "running":
                    return [{"type": "job.waiting", "key": f"{job['id']}:wait:parent",
                             "body": {"on": "parent", "ref": "WAITING-PARENT"}}]
                return []

        fresh = Runner(self.client, self.registry, {"fake": self.backend}, machine=self.machine,
                       state_dir=self.tmp, clock=self.clock, log=self.logs.append,
                       workdir_exists=lambda p: p not in self.gone_dirs and os.path.isdir(p),
                       spawn=lambda fn: fn(), sleep=self._nap, mono=lambda: self._mono)
        fresh.adapters["agent"] = WaitParent(self.registry.worker("agent"))
        fresh.start(now=self.clock())
        self.assertEqual(self.store.get_job(j)["state"], "waiting")
        self.assertEqual(self.term(s).sent, [], "re-observe parked the job before any nudge")
        self.assertEqual(self.store.list_questions(job=j), [])


class InboxTest(RunnerCase):
    def queue(self, j, text, key):
        self.record("session.input.queued", {"job": j, "text": text, "from": "you"}, job=j, key=key)

    def test_delivers_only_when_idle_in_order_once(self):
        g, j, s = self.started()
        self.queue(j, "first", "k1")
        self.queue(j, "second", "k2")
        self.tick(5)
        self.assertEqual(self.term(s).sent, [], "working: nothing sent")
        self.backend.set_status(s["terminal_name"], "blocked", turn=0)
        self.tick(5)
        self.assertEqual(self.term(s).sent, [], "blocked: nothing sent")
        self.backend.set_status(s["terminal_name"], "idle", turn=1)
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["first"])
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["first"], "the agent is working on it")
        self.backend.set_status(s["terminal_name"], "idle", turn=2)
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["first", "second"])
        self.backend.set_status(s["terminal_name"], "idle", turn=3)
        self.tick(5)
        self.assertEqual(self.store.inbox(job=j), [])
        sent = self.store.events(job=j, type="session.input.sent")
        self.assertEqual([e.body["turn"] for e in sent], [1, 2], "the at-rest turn the input follows")
        self.assertNotIn("first", self.term(s).sent[2:])

    def test_agent_that_stops_after_his_message_is_nudged(self):
        g, j, s = self.started()
        self.queue(j, "how is it going?", "k1")
        self.backend.set_status(s["terminal_name"], "idle", turn=1)
        self.tick(5)
        self.backend.set_status(s["terminal_name"], "idle", turn=2)
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["how is it going?", "Continue ticket X-1."])

    def test_input_and_nudge_only_at_rest(self):
        g, j, s = self.started()
        self.queue(j, "first", "k1")
        for status in ("working", "blocked", "error"):
            self.backend.set_status(s["terminal_name"], status, turn=3)
            self.tick(5)
        self.assertEqual(self.term(s).sent, [])
        self.backend.set_status(s["terminal_name"], "done", turn=4)
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["first"], "done with the agent running is at rest")
        self.backend.finish(s["terminal_name"])
        self.queue(j, "second", "k2")
        self.tick(5)
        self.assertNotIn("second", self.term(s).sent if self.term(s) else [])

    def test_sent_is_recorded_before_typing_and_nothing_typed_if_that_fails(self):
        g, j, s = self.started()
        self.queue(j, "first", "k1")
        self.backend.set_status(s["terminal_name"], "idle", turn=1)
        real_append = self.client.append

        def failing(ev):
            if ev["type"] == "session.input.sent":
                raise ClientError("POST /v1/events: connection refused")
            return real_append(ev)
        self.client.append = failing
        self.tick(5)
        self.assertEqual(self.term(s).sent, [], "not recorded, not typed")
        self.assertEqual(len(self.store.inbox(job=j)), 1)
        self.client.append = real_append
        seen = []
        real_send = self.backend.send

        def send(ref, text, only_if=None):
            seen.append(len(self.store.events(job=j, type="session.input.sent")))
            return real_send(ref, text, only_if)
        self.backend.send = send
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["first"])
        self.assertEqual(seen, [1], "session.input.sent was stored before the text was typed")

    def test_a_failed_send_after_recording_is_shown_on_the_board(self):
        g, j, s = self.started()
        self.queue(j, "first", "k1")
        self.backend.set_status(s["terminal_name"], "idle", turn=1)
        real_send = self.backend.send

        def timeout(ref, text, only_if=None):
            raise BackendError("hc send timed out", "timeout")
        self.backend.send = timeout
        self.tick(5)
        self.backend.send = real_send
        self.assertEqual(self.store.inbox(job=j), [], "at most once: not typed again")
        self.assertIn("may not have reached", self.store.get_job(j)["progress"])

    def test_answers_are_typed_and_the_job_resumes(self):
        g, j, s = self.started()
        q = self.record("question.asked", {"text": "Which API?", "options": [
            {"id": "A", "label": "v1"}, {"id": "B", "label": "v2"}]}, job=j).question
        self.record("question.routed", {"to": "you"}, question=q)
        self.assertEqual(self.store.get_job(j)["state"], "waiting")
        self.record("you.tapped", {"ref": q, "option": "B", "via": "telegram"})
        self.tick(5)
        self.assertEqual(self.store.get_job(j)["state"], "running")
        self.backend.set_status(s["terminal_name"], "idle", turn=1)
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["Owner chose B: v2"])
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["Owner chose B: v2"])

    def test_an_answer_ends_a_wait_with_no_question_linked(self):
        g, j, s = self.started()
        self.record("job.waiting", {"on": "you"}, job=j)
        q = self.record("question.asked", {"text": "Install the image?"}, job=j).question
        self.record("question.routed", {"to": "you"}, question=q)
        self.assertEqual(self.store.get_job(j)["state"], "waiting")
        self.record("question.answered", {"answer": "installed", "by": "you", "source": "board"}, question=q)
        self.tick(5)
        self.assertEqual(self.store.get_job(j)["state"], "running")

    def test_an_answer_does_not_end_a_wait_on_a_parent(self):
        g, j, s = self.started()
        self.record("job.waiting", {"on": "parent", "ref": "WAITING-PARENT"}, job=j)
        q = self.record("question.asked", {"text": "Side question?"}, job=j).question
        self.record("question.routed", {"to": "you"}, question=q)
        self.record("question.answered", {"answer": "ok", "by": "you", "source": "board"}, question=q)
        self.tick(5)
        self.assertEqual(self.store.get_job(j)["state"], "waiting")

    def test_done_with_an_agent_is_at_rest(self):
        """Claude under hc reports `done` after a turn and stays `done`; input still reaches it."""
        g, j, s = self.started()
        self.queue(j, "first", "k1")
        self.backend.set_status(s["terminal_name"], "done", turn=1)
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["first"])
        self.assertEqual(len(self.store.events(job=j, type="session.input.sent")), 1)

    def test_kept_shell_gets_no_input(self):
        g, j, s = self.started()
        self.queue(j, "first", "k1")
        self.backend.kill_agent(s["terminal_name"])
        self.tick(5)
        self.assertNotIn("first", self.term(s).sent)

    def test_idle_check_and_send_are_one_step(self):
        """The agent turns busy between the look and the send: nothing is typed, it waits."""
        g, j, s = self.started()
        self.queue(j, "first", "k1")
        self.backend.set_status(s["terminal_name"], "idle", turn=1)
        info = self.backend.info

        def racing_info(ref):
            got = info(ref)
            self.term(s).status = "working"
            return got
        self.backend.info = racing_info
        self.tick(5)
        self.backend.info = info
        self.assertEqual(self.term(s).sent, [])
        self.assertEqual(len(self.store.inbox(job=j)), 1)
        self.backend.set_status(s["terminal_name"], "idle", turn=2)
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["first"])


class NoRestStatusInboxTest(RunnerCase):
    """tmux shows no rest: queued input is typed on an answer or a CLI report (§ 12)."""

    def setUp(self):
        super().setUp()
        self.backend = FakeBackend(self.machine, rest_status=False)
        self.runner.backends["fake"] = self.backend

    def report(self, j, text="halfway"):
        self.record("job.progress", {"text": text}, job=j, actor="worker:agent")

    def test_his_message_waits_for_a_cli_report(self):
        g, j, s = self.started()
        self.report(j, "before")
        self.record("session.input.queued", {"job": j, "text": "first", "from": "owner"}, job=j, key="k1")
        self.tick(5)
        self.assertEqual(self.term(s).sent, [], "a report from before it was queued does not count")
        self.report(j)
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["first"])
        self.record("session.input.queued", {"job": j, "text": "second", "from": "owner"}, job=j, key="k2")
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["first"])
        self.report(j, "later")
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["first", "second"])
        self.assertNotIn("Continue ticket X-1.", self.term(s).sent, "never nudged")

    def test_answer_to_its_question_is_typed_while_the_program_runs(self):
        g, j, s = self.started()
        q = self.record("question.asked", {"text": "Which API?", "options": [
            {"id": "A", "label": "v1"}]}, job=j, actor="worker:agent").question
        self.record("question.routed", {"to": "you"}, question=q)
        self.record("you.tapped", {"ref": q, "option": "A", "via": "telegram"})
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["Owner chose A: v1"])

    def test_nothing_typed_once_the_program_ended(self):
        g, j, s = self.started()
        self.backend.kill_agent(s["terminal_name"])
        self.backend.late_agent = True          # keep the resumed program from reporting
        self.record("session.input.queued", {"job": j, "text": "first", "from": "owner"}, job=j, key="k1")
        self.report(j)
        self.tick(5)
        self.assertNotIn("first", self.term(s).sent)

    def test_adapter_observe_events_are_not_cli_reports(self):
        class Observer(NativeAdapter):
            def observe(self, job, session, ctx):
                return [{"type": "job.progress", "key": f"{job['id']}:obs:{session['turn']}",
                         "body": {"text": f"turn {session['turn']}"}}]

        self.runner.adapters["agent"] = Observer(self.registry.worker("agent"))
        g, j, s = self.started()
        self.record("session.input.queued", {"job": j, "text": "first", "from": "owner"}, job=j, key="k1")
        self.backend.set_status(s["terminal_name"], "working", turn=1)
        self.tick(5)
        obs = self.store.events(job=j, type="job.progress")[-1]
        self.assertEqual((obs.actor, obs.body["text"]), ("worker:agent", "turn 1"))
        self.assertEqual(obs.source, self.runner.observe_source)
        self.tick(5)
        self.assertEqual(self.term(s).sent, [], "the runner's own observe event is not a report")
        self.report(j)
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["first"])

    def test_a_cli_report_with_the_runner_source_counts(self):
        """Through the API a worker's report carries `runner:<machine>`, the runner's own source."""
        g, j, s = self.started()
        self.record("session.input.queued", {"job": j, "text": "first", "from": "owner"}, job=j, key="k1")
        self.record("job.progress", {"text": "halfway"}, job=j, actor="worker:agent",
                    source=self.runner.source)
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["first"])


class RequeueOrderTest(RunnerCase):
    def test_a_refused_send_keeps_its_place_in_the_inbox(self):
        g, j, s = self.started()
        for text, key in (("first", "k1"), ("second", "k2")):
            self.record("session.input.queued", {"job": j, "text": text, "from": "you"}, job=j, key=key)
        self.backend.set_status(s["terminal_name"], "idle", turn=1)
        real_send = self.backend.send
        refused = []

        def refuse_once(ref, text, only_if=None):
            if not refused:
                refused.append(text)
                raise BackendError("not idle", "status_mismatch")
            return real_send(ref, text, only_if)
        self.backend.send = refuse_once
        self.tick(5)
        self.assertEqual(refused, ["first"])
        again = self.store.events(job=j, type="session.input.queued")[-1]
        self.assertEqual(again.body["text"], "first")
        self.assertLess(again.body["order"], again.seq)
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["first"], "the re-queued item goes before later ones")
        self.backend.set_status(s["terminal_name"], "idle", turn=2)
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["first", "second"])

    def test_a_requeued_item_keeps_only_at(self):
        g, j, s = self.started()
        step = self.store.get_goal(g)["step"]
        self.record("session.input.queued", {"job": j, "text": "first", "from": "roci", "only_at": step},
                    job=j, key="k1")
        self.backend.set_status(s["terminal_name"], "idle", turn=1)

        def refuse(ref, text, only_if=None):
            raise BackendError("not idle", "status_mismatch")
        self.backend.send = refuse
        self.tick(5)
        again = self.store.events(job=j, type="session.input.queued")[-1]
        self.assertEqual((again.body["text"], again.body.get("only_at")), ("first", step))

    def test_a_second_refusal_keeps_the_first_place(self):
        g, j, s = self.started()
        for text, key in (("first", "k1"), ("second", "k2")):
            self.record("session.input.queued", {"job": j, "text": text, "from": "you"}, job=j, key=key)
        self.backend.set_status(s["terminal_name"], "idle", turn=1)
        real_send = self.backend.send
        refused = []

        def refuse_twice(ref, text, only_if=None):
            if len(refused) < 2:
                refused.append(text)
                raise BackendError("not idle", "status_mismatch")
            return real_send(ref, text, only_if)
        self.backend.send = refuse_twice
        self.tick(5)
        self.tick(5)
        self.assertEqual(refused, ["first", "first"])
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["first"])


class ScrubEventsTest(RunnerCase):
    def test_lost_reason_from_a_backend_error_is_scrubbed(self):
        g = self.goal()
        j = self.job(g)
        self.backend.fail_next_start = BackendError("hc said token ghp_abcdefghijklmnop1234 is bad")
        self.runner.start()
        reason = self.store.events(job=j, type="job.lost")[-1].body["reason"]
        self.assertNotIn("ghp_abcdefghijklmnop1234", reason)
        self.assertIn("[secret]", reason)

    def test_lost_reason_hides_the_job_token(self):
        g = self.goal()
        j = self.job(g)
        self.backend.fail_next_start = BackendError(f"env ROCI_TOKEN=tok-{j} rejected")
        self.runner.start()
        self.assertNotIn(f"tok-{j}", self.store.events(job=j, type="job.lost")[-1].body["reason"])

    def test_observe_event_strings_are_scrubbed(self):
        class Leaky(NativeAdapter):
            def observe(self, job, session, ctx):
                return [{"type": "job.progress", "key": f"{job['id']}:leak",
                         "body": {"text": "key sk-abcdefgh12345678 seen",
                                  "items": ["Bearer abcdefghijklmnopqrstuvwx", 3]}}]

        self.runner.adapters["agent"] = Leaky(self.registry.worker("agent"))
        g, j, s = self.started()
        body = self.store.events(job=j, type="job.progress")[-1].body
        self.assertEqual(body["text"], "key [secret] seen")
        self.assertEqual(body["items"], ["Bearer [secret]", 3])


class AnswerTextTest(unittest.TestCase):
    def test_forms(self):
        opts = [{"id": "A", "label": "Use v1"}]
        self.assertEqual(format_answer({"answered_by": "you", "option": "A", "answer": "Use v1",
                                        "options": opts}, "Pat"), "Pat chose A: Use v1")
        self.assertEqual(format_answer({"answered_by": "you", "answer": "use v3 instead"}, "Pat"),
                         "Pat (via Roci): use v3 instead")
        self.assertEqual(format_answer({"answered_by": "pat", "answer": "ok"}, "Pat", "pat"),
                         "Pat (via Roci): ok")
        self.assertEqual(format_answer({"answered_by": "pat", "answer": "ok"}, "Pat"),
                         "Answer (pat, source none): ok", "only the configured actor is the owner")
        self.assertEqual(format_answer({"answered_by": "owner", "answer": "ok"}), "Owner (via Roci): ok")
        self.assertEqual(format_answer({"answered_by": "agent:manager", "answer": "v2", "source": "PRD.md"}),
                         "Answer (agent:manager, source PRD.md): v2")


class OwnerTest(unittest.TestCase):
    def test_owner_name_comes_from_the_instance_config(self):
        cfg = parse_config('[owner]\nactor = "pat"\nname = "Pat"\n')
        self.assertEqual(owner_name(cfg), "Pat")
        self.assertEqual(owner_actor(cfg), "pat")
        self.assertEqual(owner_name(parse_config("")), "Owner")
        self.assertEqual(owner_actor(parse_config("")), "owner")
        self.assertEqual(owner_name(None), "Owner")


class OwnerAnswerTest(RunnerCase):
    def test_an_answer_by_the_configured_owner_actor_is_typed_as_his(self):
        cfg = parse_config('[owner]\nactor = "pat"\nname = "Pat"\n')
        self.runner = Runner(self.client, self.registry, {"fake": self.backend}, machine=self.machine,
                             config=cfg, state_dir=self.tmp, clock=self.clock, log=self.logs.append)
        g, j, s = self.started()
        q = self.record("question.asked", {"text": "Which API?"}, job=j).question
        self.record("question.routed", {"to": "you"}, question=q)
        self.record("question.answered", {"answer": "v3 please", "by": "pat", "source": "telegram"},
                    question=q, actor="pat")
        self.backend.set_status(s["terminal_name"], "idle", turn=1)
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["Pat (via Roci): v3 please"])


class ManagerRequestTest(RunnerCase):
    def idle_twice(self, s):
        self.backend.set_status(s["terminal_name"], "idle", turn=1)
        self.tick(5)
        self.backend.set_status(s["terminal_name"], "idle", turn=2)
        self.tick(5)
        self.tick(recovery.IDLE_GRACE_S)

    def test_api_without_the_manager_route_asks_a_question(self):
        def missing(**kw):
            raise ClientError("POST /v1/runner/manager: 404 no route", 404)
        self.client.request_manager = missing
        g, j, s = self.started()
        self.idle_twice(s)
        qs = self.store.list_questions(job=j)
        self.assertEqual(len(qs), 1)
        self.assertIn("idle without a result", qs[0]["text"])
        self.assertEqual(qs[0]["tags"], ["recovery"])
        self.assertEqual(self.store.get_job(j)["state"], "waiting")
        self.tick(5)
        self.assertEqual(len(self.store.list_questions(job=j)), 1, "asked once")

    def test_a_failed_request_is_tried_again_and_other_jobs_are_tended(self):
        calls = []
        real = self.client.request_manager

        def flaky(**kw):
            calls.append(kw["reason"])
            if len(calls) == 1:
                raise ClientError("POST /v1/runner/manager: connection refused")
            return real(**kw)
        self.client.request_manager = flaky
        g, j, s = self.started()
        g2 = self.goal(title="Other")
        j2 = self.job(g2)
        self.tick(5)
        s2 = self.store.session_for_job(j2)
        self.idle_twice(s)
        self.assertEqual(len(calls), 1)
        self.backend.set_status(s2["terminal_name"], "idle", turn=1)
        self.tick(5)
        self.assertEqual(len(calls), 2, "asked again on the next tick")
        self.assertEqual(self.term(s2).sent, ["Continue ticket X-1."], "the other job was tended")
        self.assertEqual(len(self.store.commands(type="AgentTurn")), 1)

    def test_one_job_failing_does_not_stop_the_tick(self):
        g, j, s = self.started()
        g2 = self.goal(title="Other")
        j2 = self.job(g2)
        real = self.runner.tend

        def tend(jid):
            if jid == j:
                raise ClientError("GET /v1/jobs: 500")
            return real(jid)
        self.runner.tend = tend
        self.tick(5)
        self.assertIsNotNone(self.store.session_for_job(j2))
        self.assertTrue(any("500" in m for m in self.logs))


class SpaceNameTest(RunnerCase):
    def setUp(self):
        super().setUp()
        self.spawned, self.slept = [], []
        self.t = [0.0]
        self.runner.spawn = self.spawned.append              # run the naming by hand
        self.runner.sleep = lambda s: (self.slept.append(s), self.t.__setitem__(0, self.t[0] + s))
        self.runner.mono = lambda: self.t[0]

    def run_naming(self):
        while self.spawned:
            self.spawned.pop(0)()

    def test_named_after_the_start_in_the_background(self):
        answers = [False, False, True]
        seen = []

        def group(space, name):
            seen.append((space, name, bool(self.backend.terminals)))
            return answers.pop(0) if answers else True
        self.backend.group = group
        g, j, s = self.started()
        self.assertEqual(seen, [], "never inside the start")
        self.assertEqual(len(self.spawned), 2)          # the space, then the tab
        self.run_naming()
        self.assertEqual(seen, [("roci-g1", "G-1 Fix the thing", True)] * 3, "after the terminal exists")
        self.assertEqual(self.slept, [2, 2])

    def test_gives_up_after_the_wait_and_logs_once(self):
        seen = []
        self.backend.group = lambda space, name: seen.append(space) or False
        self.started()
        self.run_naming()
        self.assertEqual(len(seen), 31)                     # 0, 2, … 60 s
        self.assertEqual(len([m for m in self.logs if "keeps its own name" in m]), 1)

    def test_another_error_stops_at_once(self):
        seen = []
        self.backend.group = lambda space, name: seen.append(space) or None
        self.started()
        self.run_naming()
        self.assertEqual(seen, ["roci-g1"])
        self.assertEqual(self.slept, [])

    def test_a_later_job_in_the_space_keeps_its_name(self):
        seen = []
        self.backend.group = lambda space, name: seen.append((space, name)) or True
        g, j, s = self.started()
        self.run_naming()
        self.record("goal.step", {"from": "build", "to": "build", "reason": "x"}, goal=g)
        self.job(g)
        self.tick(5)
        self.assertEqual(len(self.store.list_sessions(open_only=True)), 2)
        self.run_naming()
        self.assertEqual(seen, [("roci-g1", "G-1 Fix the thing")], "named once")

    def test_slug_space_gets_clean_display_name(self):
        seen = []
        self.backend.group = lambda space, name: seen.append((space, name)) or True
        self.registry.pack("rtest").space_by_input = "topic"
        g = self.goal(title="Build it", space="roci-builds", inputs={"topic": "earn-tab"})
        self.job(g)
        self.tick(0)
        self.run_naming()
        self.assertEqual(seen, [("roci-s-earn-tab", "Roci · earn-tab")])
        self.assertEqual(self.store.list_sessions(open_only=True)[0]["space"], "roci-s-earn-tab")

    def test_child_in_parents_per_goal_space_keeps_parents_title(self):
        seen = []
        self.backend.group = lambda space, name: seen.append((space, name)) or True
        parent = self.goal(title="Coordinate alpha", space="@own")
        child = self.record("goal.created", {"kind": "ticket", "pack": "rtest", "workflow": "flow",
                                             "title": "Child", "words": "", "inputs": {}, "links": {},
                                             "space": "roci-g1", "step": "build", "parent": parent}).goal
        self.job(child)
        self.tick(0)
        self.run_naming()
        self.assertEqual(seen, [("roci-g1", "G-1 Coordinate alpha")])


class TabNameTest(RunnerCase):
    def setUp(self):
        super().setUp()
        self.spawned, self.slept = [], []
        self.t = [0.0]
        self.runner.spawn = self.spawned.append
        self.runner.sleep = lambda s: (self.slept.append(s), self.t.__setitem__(0, self.t[0] + s))
        self.runner.mono = lambda: self.t[0]

    def run_naming(self):
        while self.spawned:
            self.spawned.pop(0)()

    def test_tab_gets_the_goal_title_after_the_start(self):
        g, j, s = self.started()
        self.assertEqual(self.backend.tabs, [], "never inside the start")
        self.run_naming()
        self.assertEqual(self.backend.tabs, [(j, f"{g} X-1 agent")])

    def test_restart_repairs_the_saved_title_of_a_finished_ticket_session(self):
        g, j, s = self.started()
        self.run_naming()
        self.record("job.result", {"verdict": "ok", "summary": "PR open"}, job=j)
        self.tick(5)
        terminal = self.term(s)
        self.backend.tabs.clear()

        def rename(ref, job, title, *, previous_title=None):
            self.backend.tabs.append((ref.target, job, title, previous_title))

        self.backend.rename_tab = rename
        restarted = Runner(self.client, self.registry, {"fake": self.backend}, machine=self.machine,
                           state_dir=self.tmp, clock=self.clock, spawn=self.spawned.append)
        restarted.start()
        self.run_naming()
        self.assertEqual(self.backend.tabs, [(terminal.address, j, f"{g} X-1 agent", "X-1 agent")])
        self.assertIs(self.term(s), terminal)
        self.assertEqual(self.store.get_job(j)["state"], "done")

    def test_replacement_terminal_gets_the_prefixed_title(self):
        g, j, s = self.started()
        self.run_naming()
        self.backend.tabs.clear()
        self.backend.lose(s["terminal_name"])
        self.tick(5)
        self.run_naming()
        self.assertEqual(self.backend.tabs, [(j, f"{g} X-1 agent")])

    def test_tab_is_placed_beside_its_goal_family(self):
        parent = self.goal(title="Investigate", space="roci-mc")
        child = self.record("goal.created", {"kind": "ticket", "pack": "rtest", "workflow": "ticket-flow",
                                             "title": "Build it", "inputs": {"ticket": "X-2"}, "links": {},
                                             "space": "roci-mc", "step": "build", "parent": parent}).goal
        self.goal(title="Unrelated", space="roci-mc")         # G-3: never family
        jobs = []
        for g in (parent, child):
            jobs.append(self.job(g))
            self.tick(5)
            self.run_naming()
        mine = [p for p in self.backend.placed if p[0] == jobs[1]]
        self.assertTrue(mine, f"placed: {self.backend.placed}")
        last = mine[-1][1]
        self.assertEqual(len(last), 2, f"the child's family is itself and its parent: {last}")
        self.assertFalse(any(n.startswith("g3-") for n in last))

    def test_a_tab_not_listed_yet_is_asked_again(self):
        answers = [BackendError("not yet", "refused"), BackendError("not yet", "refused")]
        seen = []

        def rename(ref, job, title, *, previous_title=None):
            seen.append(title)
            if answers:
                raise answers.pop(0)
        self.backend.rename_tab = rename
        self.started()
        self.run_naming()
        self.assertEqual(len(seen), 3)
        self.assertEqual(self.slept, [2, 2])

    def test_gives_up_after_the_wait(self):
        def rename(ref, job, title, *, previous_title=None):
            raise BackendError("not yet", "refused")
        self.backend.rename_tab = rename
        self.started()
        self.run_naming()
        self.assertEqual(len([m for m in self.logs if "tab not named" in m]), 1)


class CloseTest(RunnerCase):
    def test_cancel_closes_the_session(self):
        g, j, s = self.started()
        self.record("job.cancelled", {"reason": "stop"}, job=j)
        self.tick(5)
        self.assertEqual(self.backend.terminals, {})
        self.assertIsNotNone(self.store.get_session(s["id"])["closed"])
        self.assertNotIn(j, self.runner.held)

    def test_done_keeps_the_terminal_until_cleaned(self):
        g, j, s = self.started()
        self.record("job.result", {"verdict": "ok", "summary": "PR open"}, job=j)
        self.tick(5)
        self.assertIsNotNone(self.term(s))
        self.record("job.cleaned", {}, job=j)
        self.tick(5)
        self.assertEqual(self.backend.terminals, {})
        self.assertIsNotNone(self.store.get_session(s["id"])["closed"])


class SweepTest(RunnerCase):
    def test_sweep_removes_only_cleaned_or_cancelled_job_terminals(self):
        g, j, s = self.started()
        g2 = self.goal(title="other")
        j2 = self.job(g2)
        self.tick(5)
        self.backend.start(SessionSpec(name="roci-core", cwd="/", argv=["x"],
                                       labels={"roci": "1", "roci.role": "system"}))
        self.backend.start(SessionSpec(name="his-shell", cwd="/", argv=["zsh"], labels={}))
        self.record("job.result", {"verdict": "ok", "summary": "x"}, job=j)
        self.tick(5)
        self.record("job.cleaned", {}, job=j)
        self.runner.held.clear()           # only the sweep can find it now
        self.tick(5)
        names = sorted(t.name for t in self.backend.terminals.values())
        self.assertEqual(names, ["g2-agent-j2", "his-shell", "roci-core"])
        self.assertIsNotNone(self.store.get_session(s["id"])["closed"])

    def test_stop_refuses_unlabelled_terminals(self):
        self.backend.start(SessionSpec(name="his-shell", cwd="/", argv=["zsh"], labels={"roci": "1"}))
        with self.assertRaises(BackendError):
            self.backend.stop(self.backend.list({})[0])


class CleanupTest(RunnerCase):
    def test_cleanup_without_text_closes_target_sessions(self):
        g, j, s = self.started()
        self.record("job.result", {"verdict": "ok", "summary": "merged"}, job=j)
        c = self.job(g, worker="janitor", mode="cleanup", step="cleanup")
        self.tick(5)
        self.assertEqual(self.store.get_job(j)["state"], "cleaned")
        self.assertEqual(self.store.get_job(c)["state"], "cleaned")
        self.assertEqual(self.store.get_job(c)["result"]["verdict"], "ok")
        self.assertEqual(self.backend.terminals, {})
        self.assertIsNotNone(self.store.get_session(s["id"])["closed"])

    def test_cleanup_with_text_runs_a_session_then_closes(self):
        g, j, s = self.started()
        self.record("job.result", {"verdict": "ok", "summary": "merged"}, job=j)
        c = self.job(g, worker="sweeper", mode="cleanup", step="cleanup")
        self.tick(5)
        cs = self.store.session_for_job(c)
        self.assertEqual(self.term(cs).first_message, "Remove the worktree of X-1.")
        self.assertEqual(self.store.get_job(j)["state"], "done")
        self.record("job.result", {"verdict": "ok", "summary": "worktree removed"}, job=c)
        self.tick(5)
        self.assertEqual(self.store.get_job(j)["state"], "cleaned")
        self.assertEqual(self.store.get_job(c)["state"], "cleaned")
        self.assertEqual(self.backend.terminals, {})


class HeadlessWorkerTest(RunnerCase):
    def test_one_shot_job_reports_from_its_exit(self):
        from roci.backends.headless import HeadlessBackend
        hb = HeadlessBackend("m1", timeout=30)
        self.runner.backends["headless"] = hb
        g = self.goal()
        j = self.job(g, worker="oneshot")
        self.runner.start()
        s = self.store.session_for_job(j)
        hb.wait(hb.list({"roci.job": j})[0], 10)
        self.tick(5)
        job = self.store.get_job(j)
        self.assertEqual(job["state"], "done")
        self.assertIn("finished", job["result"]["summary"])
        self.assertIn("brief X-1", job["result"]["summary"])
        self.assertEqual(s["backend"], "headless")

    def test_one_shot_agent_without_result_fails_and_keeps_start_of_text(self):
        from roci.backends.base import SessionInfo, SessionRef
        g = self.goal()
        j = self.job(g, worker="oneshot")
        self.record("job.leased", {"runner": "m1", "until": "2099-01-01T00:00:00Z"}, job=j)
        self.record("job.started", {"session": "S-1"}, job=j)
        long_err = "I couldn't write the brief because Bash was denied. " + ("x" * 700)

        class FakeOneShot:
            def read(self, ref, lines):
                return long_err

        info = SessionInfo(exists=True, alive=False, status="done", turn=0, address="a1")
        ref = SessionRef("headless", "m1", "t1", "a1")
        self.runner._one_shot_done(self.store.get_job(j), FakeOneShot(), ref, info,
                                   session={"agent_host": "claude"})
        job = self.store.get_job(j)
        self.assertEqual(job["state"], "failed")
        self.assertEqual(job["result"]["verdict"], "failed")
        self.assertIn("Worker exited without calling roci result: I couldn't write", job["result"]["summary"])
        self.assertLessEqual(len(job["result"]["summary"]), 600)


class WatchTest(RunnerCase):
    def test_terminal_changes_wake_the_runner(self):
        g, j, s = self.started()
        self.runner._ensure_watches()
        self.assertFalse(self.runner.wake.is_set())
        self.backend.set_status(s["terminal_name"], "idle", turn=1)
        self.assertTrue(self.runner.wake.is_set())

    def test_title_changes_do_not_wake_the_runner(self):
        # An agent's spinner rewrites its tab title ~10 times a second; a tick per change made
        # the runner and the core spin. Only changes a tick acts on wake it.
        hc_title = {"jsonrpc": "2.0", "method": "event",
                    "params": {"type": "title", "terminal": "t1", "data": {"title": "⠧ x"}}}
        self.runner._on_terminal_event(hc_title)
        self.runner._on_terminal_event({"type": "title"})
        self.assertFalse(self.runner.wake.is_set())
        self.runner._on_terminal_event({"params": {"type": "status", "terminal": "t1"}})
        self.assertTrue(self.runner.wake.is_set())

    def test_a_burst_of_changes_is_one_tick(self):
        import threading
        import time as _t
        ticks = []
        self.runner.tick = lambda now=None: ticks.append(_t.monotonic())
        self.runner.watch_core = lambda: None
        self.runner._ensure_watches = lambda: None
        self.runner.tick_s, self.runner.wake_min_s = 30, 0.3
        stop = threading.Event()
        th = threading.Thread(target=self.runner.run_forever, args=(stop,), daemon=True)
        th.start()
        _t.sleep(0.05)
        end = _t.monotonic() + 0.9
        while _t.monotonic() < end:             # 10 changes a second, like a spinner
            self.runner.wake.set()
            _t.sleep(0.01)
        stop.set()
        self.runner.wake.set()
        th.join(2)
        # 1 start tick + at most one per 0.3 s over 0.9 s, not one per change (~90)
        self.assertLessEqual(len(ticks), 5, ticks)
        self.assertGreaterEqual(len(ticks), 2)



class FinishedJobInputTest(RunnerCase):
    """Input queued for a `done` run job reaches its still-open session when it is at rest."""

    def finish(self, j):
        self.record("job.result", {"verdict": "ok", "summary": "delivered"}, job=j, key=f"{j}:result:1")

    def test_typed_into_the_open_session_of_a_done_job(self):
        g, j, s = self.started()
        self.finish(j)
        self.tick(5)
        self.record("session.input.queued", {"job": j, "text": "restack yourself", "from": "roci"},
                    job=j, key="ask1")
        self.backend.set_status(s["terminal_name"], "working", turn=0)
        self.tick(5)
        self.assertEqual(self.term(s).sent, [], "busy: it waits")
        self.backend.set_status(s["terminal_name"], "idle", turn=0)
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["restack yourself"])
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["restack yourself"], "at most once")
        self.assertEqual(self.store.inbox(job=j), [])

    def test_a_gone_session_gets_nothing(self):
        g, j, s = self.started()
        self.finish(j)
        self.tick(5)
        self.backend.lose(s["terminal_name"])
        self.record("session.input.queued", {"job": j, "text": "restack yourself", "from": "roci"},
                    job=j, key="ask1")
        self.tick(5)
        self.assertEqual(len(self.store.inbox(job=j)), 1)


    def test_a_session_used_after_its_result_is_not_typed_into(self):
        g, j, s = self.started()
        self.finish(j)
        self.backend.set_status(s["terminal_name"], "idle", turn=1)
        self.tick(5)
        self.backend.set_status(s["terminal_name"], "idle", turn=3)
        self.record("session.input.queued", {"job": j, "text": "restack yourself", "from": "roci"},
                    job=j, key="ask1")
        self.tick(5)
        self.assertEqual(self.term(s).sent, [])
        self.assertEqual(len(self.store.inbox(job=j)), 1)
        self.assertTrue(any("held" in ln for ln in self.logs), self.logs)

    def test_input_for_a_step_the_goal_left_is_withdrawn(self):
        g, j, s = self.started()
        self.finish(j)
        self.tick(5)
        self.record("session.input.queued", {"job": j, "text": "restack yourself", "from": "roci",
                                             "only_at": "review"}, job=j, key="ask1")
        self.backend.set_status(s["terminal_name"], "idle", turn=0)
        self.tick(5)
        self.assertEqual(self.term(s).sent, [])
        self.assertEqual(self.store.inbox(job=j), [])
        self.assertEqual(len(self.store.events(type="session.input.withdrawn")), 1)


    def test_the_status_of_a_done_jobs_session_stays_fresh(self):
        g, j, s = self.started()
        self.backend.set_status(s["terminal_name"], "working", turn=0)
        self.tick(5)
        self.finish(j)
        self.tick(5)
        self.assertEqual(self.store.get_session(s["id"])["status"], "working")
        self.backend.set_status(s["terminal_name"], "done", turn=1)
        self.tick(5)
        self.assertEqual((self.store.get_session(s["id"])["status"], self.store.get_session(s["id"])["turn"]),
                         ("done", 1), "the runner reports it with no session.status fed by the test")
        self.backend.set_status(s["terminal_name"], "working", turn=1)
        self.tick(5)
        self.assertEqual(self.store.get_session(s["id"])["status"], "working")

    def test_a_trusted_first_turn_counts_from_the_first_rest_after_the_result(self):
        g, j, s = self.started()
        self.finish(j)
        self.backend.set_status(s["terminal_name"], "done", turn=1)
        self.tick(5)
        self.record("session.input.queued", {"job": j, "text": "restack yourself", "from": "roci"},
                    job=j, key="ask1")
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["restack yourself"], "turn 1 at rest is the base, not use")
        held = [ln for ln in self.logs if "held" in ln]
        self.assertEqual(held, [])

    def test_a_held_input_is_logged_once(self):
        g, j, s = self.started()
        self.finish(j)
        self.backend.set_status(s["terminal_name"], "idle", turn=1)
        self.tick(5)
        self.backend.set_status(s["terminal_name"], "idle", turn=4)
        self.record("session.input.queued", {"job": j, "text": "x", "from": "roci"}, job=j, key="ask1")
        self.tick(5)
        self.tick(5)
        self.assertEqual(len([ln for ln in self.logs if "held" in ln]), 1)


if __name__ == "__main__":
    unittest.main()


class StateDirCwdTest(RunnerCase):
    def test_state_dir_in_a_worker_cwd_is_this_instances_own(self):
        self.assertEqual(self.runner._state_cwd("{state_dir}/smoke-agent"), os.path.join(self.tmp, "smoke-agent"))
        self.assertEqual(self.runner._state_cwd("~/x"), "~/x")
        self.assertIsNone(self.runner._state_cwd(None))
