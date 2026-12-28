"""The core's side of an answer that is never typed: which ones it tells the owner about, when it can be
sure, and that nothing happens where no runner types at all (the pack simulator)."""

import unittest
from unittest import mock

from roci.engine import talk as talk_apply
from roci.engine.core import Core
from roci.engine.sim import Simulator
from roci.store import Store

from .test_talk_core import Base


class UndeliveredTest(Base):
    def setUp(self):
        super().setUp()
        self.core.tell_undelivered = True
        self.step()
        self.new_goal()

    def new_goal(self):
        self.gid = self.goal(ticket="APP-1")
        [self.build] = [j["id"] for j in self.store.list_jobs(goal=self.gid)]
        self.session = self.start(self.build, "working")

    def ask(self, text="Which API?", job=None, **kw):
        return self.ev("question.asked", {"text": text}, job=job or self.build, **kw).question

    def answer(self, q, by="you", **body):
        self.ev("question.answered", {"answer": "v2", "by": by, "source": "board", **body}, question=q)
        return q

    def queue(self, q, job=None):
        return self.ev("session.input.queued", {"job": job or self.build, "text": "as typed", "from": f"answer:{q}"},
                       job=job or self.build, key=f"{q}:typed").seq

    def done(self, job=None):
        self.ev("job.result", {"verdict": "ok", "summary": "x"}, job=job or self.build)

    def told(self):
        return [e["payload"]["text"] for e in self.store.list_effects(kind="telegram.send")
                if "did not reach" in e["payload"]["text"]]

    def test_the_message_and_the_stored_events(self):
        q = self.answer(self.ask())
        self.done()
        for _ in range(3):
            self.step()
        self.assertEqual(self.told(), [
            f"{self.gid}: your answer to {q} did not reach the agent: {self.build} had already finished. Roci did not "
            "type it and will not. If it still matters, send it to the goal as a new message.\n"
            "The question was: Which API?\nYour answer was: v2"])
        [claim] = self.store.events(type="session.input.queued")
        [gone] = self.store.events(type="session.input.withdrawn")
        self.assertEqual((claim.key, claim.body), (f"{q}:typed", {"job": self.build, "text": "v2", "from": f"answer:{q}"}))
        self.assertEqual((gone.body["input_seq"], gone.body["reason"]),
                         (claim.seq, f"not delivered: {self.build} had already finished"))
        self.assertEqual(self.store.inbox(), [])
        sent = self.ev("session.input.sent", {"job": self.build, "input_seq": claim.seq, "turn": 0}, job=self.build)
        self.assertIn("already sent", sent.rejected, "a runner that read it before cannot type it")
        self.store.rebuild()
        self.step()
        self.assertEqual((len(self.told()), self.store.inbox()), (1, []))

    def test_an_answer_whose_typing_started_is_left_to_ticket_16(self):
        q = self.answer(self.ask())
        seq = self.queue(q)
        self.ev("session.input.sent", {"job": self.build, "input_seq": seq, "turn": 0}, job=self.build)
        self.done()
        self.ev("session.closed", {"session": self.session, "reason": "t"})
        self.step()
        self.assertEqual(self.told(), [])

    def test_a_runner_that_starts_typing_during_the_pass(self):
        seq = self.queue(self.answer(self.ask()))
        self.ev("job.lost", {"reason": "lease"}, job=self.build)
        before = self.store.inbox()
        self.ev("session.input.sent", {"job": self.build, "input_seq": seq, "turn": 0}, job=self.build)
        with mock.patch.object(self.store, "inbox", lambda **kw: before):
            self.assertEqual(talk_apply.undelivered(self.store, self.reg, self.now, self.store.last_seq()), [])
        self.assertEqual(self.told(), [])

    def test_a_lost_job_the_workflow_starts_again_at_once_keeps_its_answer(self):
        with mock.patch.object(self.reg.workflow("ticket-flow").steps["build"], "retries", 1):
            seq = self.queue(self.answer(self.ask()))
            self.ev("job.lost", {"reason": "lease"}, job=self.build)
            self.step()
            self.assertEqual((self.store.get_job(self.build)["state"], self.told()), ("ready", []))
            self.assertEqual([i["seq"] for i in self.store.inbox()], [seq], "typed into the new session, as before")
            self.ev("job.leased", {"runner": "r1", "until": "2026-01-02T00:00:00Z"}, job=self.build)
            self.ev("job.lost", {"reason": "lease"}, job=self.build)
            self.step()
            self.assertEqual((self.store.get_job(self.build)["state"], len(self.told())), ("lost", 1))

    def test_a_job_that_ends_after_the_last_round_is_looked_at_in_the_next_step(self):
        for type_, body in (("job.lost", {"reason": "lease"}), ("job.result", {"verdict": "failed", "summary": "x"})):
            with self.subTest(type_):
                n = len(self.told())
                self.new_goal()
                self.answer(self.ask())
                self.step()
                seen = self.store.last_seq()
                self.ev(type_, body, job=self.build)
                self.assertEqual(talk_apply.undelivered(self.store, self.reg, self.now, seen), [])
                self.step()
                self.assertEqual(len(self.told()), n + 1)

    def test_who_answered_and_who_asked(self):
        mine = self.answer(self.ask("Mine?"), by="pat")
        for by, source in (("agent:manager", "PRD.md"), ("worker:answerer", "job J-9"), ("lookup", mine)):
            self.answer(self.ask(), by=by, source=source)
        self.answer(self.ask(source="core"))
        self.queue(self.answer(self.ask(source="core")))
        self.answer(self.ev("question.asked", {"text": "No job"}, goal=self.gid).question)
        self.done()
        self.ev("session.closed", {"session": self.session, "reason": "t"})
        self.step()
        [text] = self.told()
        self.assertIn("Mine?", text)

    def test_a_sub_job_and_a_cleaned_job(self):
        sub = self.ev("job.created", {"step": "review", "mode": "delegate", "worker": "app-north-codex",
                                      "attempt": 1}, goal=self.gid).job
        self.start(sub, "idle")
        self.queue(self.answer(self.ask(job=sub)), job=sub)
        self.done(sub)
        self.step()
        self.assertIn(f"{sub} had already finished", self.told()[0], "its session is open, but no input is typed there")
        self.queue(self.answer(self.ask()))
        self.done()
        self.step()
        self.assertEqual(len(self.told()), 1, "the session of the run job is open: typed at rest")
        self.ev("job.cleaned", {}, job=self.build)
        self.step()
        self.assertIn(f"{self.build} is over and its session closed", self.told()[1])

    def test_an_answer_waiting_for_a_sleeping_session_wakes_it_as_before(self):
        q = self.answer(self.ask())
        self.queue(q)
        self.done()
        self.ev("session.slept", {"session": self.session, "job": self.build, "wake": "fresh", "after_min": 1},
                job=self.build)
        self.ev("session.closed", {"session": self.session, "reason": "sleep"})
        self.assertEqual(talk_apply.undelivered(self.store, self.reg, self.now, self.store.last_seq()), [],
                         "it fell asleep after this step's rehome pass")
        self.step()
        self.step()
        [item] = self.store.inbox()
        self.assertEqual((item["sender"], self.store.get_job(item["job"])["mode"], self.told()),
                         (f"answer:{q}", "talk", []))

    def test_a_question_from_before_the_first_step_stays_silent(self):
        self.store.kv_set(talk_apply.UNDELIVERED_CUTOVER, None)
        self.assertEqual(talk_apply.undelivered(self.store, self.reg, self.now, self.store.last_seq()), [])
        old = self.ask("Old?")
        self.step()
        self.answer(old)
        self.answer(self.ask("New?"))
        self.done()
        self.step()
        [text] = self.told()
        self.assertIn("New?", text)

    def test_an_error_does_not_stop_the_step(self):
        core = Core(self.store, self.reg, keep_sessions=False, tell_undelivered=True)
        with mock.patch.object(talk_apply, "undelivered", side_effect=RuntimeError("boom")), \
                self.assertLogs("roci.engine.core", "ERROR"):
            core.step(self.tick())
        self.assertEqual(self.store.kv_get("core:error:undelivered"), "RuntimeError: boom")


class NoRunnerTest(Base):
    def test_a_core_without_a_runner_tells_nothing(self):
        gid = self.goal(ticket="APP-1")
        [j] = [j["id"] for j in self.store.list_jobs(goal=gid)]
        self.start(j)
        q = self.ev("question.asked", {"text": "Which API?"}, job=j).question
        self.ev("question.answered", {"answer": "v2", "by": "you", "source": "board"}, question=q)
        self.ev("job.result", {"verdict": "ok", "summary": "x"}, job=j)
        self.step()
        self.assertEqual(self.store.list_effects(), [])
        self.assertEqual(self.store.events(type="session.input.queued"), [])

    def test_the_pack_simulator_sees_the_same_commands_as_before(self):
        sim = Simulator(self.reg)
        self.addCleanup(sim.store.close)
        sim.start_goal("ticket-flow", inputs={"ticket": "APP-1"})
        for ev in (
                {"type": "job.leased", "job": "J-1", "body": {"runner": "r", "until": "2026-01-02T00:00:00Z"}},
                {"type": "session.started", "job": "J-1", "body": {"job": "J-1", "attempt": 1}},
                {"type": "job.started", "job": "J-1", "body": {"session": "S-1"}},
                {"type": "question.asked", "job": "J-1", "body": {"text": "Which API?"}},
                {"type": "question.answered", "question": "Q-1", "body": {"answer": "v2", "by": "you", "source": "cli"}},
                {"type": "job.result", "job": "J-1", "body": {"verdict": "ok", "summary": "x"}}):
            sim.feed(ev)
        self.assertEqual(sim.store.get_question("Q-1")["state"], "answered")
        self.assertNotIn("RequestEffect", [c["type"] for c in sim.commands])
        self.assertEqual(sim.goal()["step"], "review")

    def test_the_daemon_turns_it_on(self):
        from roci.daemon import Daemon

        from ..runtime._util import SAMPLE, config, tmpdir
        store = Store.open(":memory:")
        self.addCleanup(store.close)
        cfg = config(f'machine = "test"\nstate_dir = "{tmpdir(self)}"\n[owner]\nname = "Pat"\n[api]\nport = 0\n[packs]\npaths = ["{SAMPLE}"]\n')
        core = Daemon(cfg, store=store, service_modules=(), factories=[]).core
        self.assertEqual((core.tell_undelivered, core.owner_name), (True, cfg.owner_name))


if __name__ == "__main__":
    unittest.main()
