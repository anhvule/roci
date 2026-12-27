"""`TalkJobs` (`roci.runner.talking`) called directly: no `Runner`, no store. What the runner does with
it, pass by pass, is in `test_talk_runner.py`; the last class here checks how the runner holds it."""

import types
import unittest

from roci import ids
from roci.backends.base import BackendError, SessionInfo
from roci.runner import recovery
from roci.runner.talking import TALK_SILENT_S, TalkJobs

from ._util import T0, RunnerCase

JOB, NAME = "J-1", "term-1"
GOAL = {"id": "G-1", "title": "Fix the login page today please"}
AGENT = types.SimpleNamespace(name="claude", shown="Claude", session="assign", resume=["--resume", "{id}"])
WORDS = {"seq": 7, "text": "check CI"}


def job(jid=JOB, **inputs):
    return {"id": jid, "goal": "G-1", "mode": "talk", "state": "running", "attempt": 1, "inputs": inputs}


class TalkCase(unittest.TestCase):
    def setUp(self):
        self.now, self.logs, self.events, self.calls, self.words = T0, [], [], [], []
        self.waits = {"max_resumes": 3, "error_wait_s": 120, "resume_wait_s": 60, "talk_error_wait_s": 60}
        self.mem, self.usage_reported, self.usage, self.error, self.typed = {}, set(), None, None, True
        self.one_shot = ("headless",)
        self.worker = types.SimpleNamespace(name="agent", backend="fake", host="claude")
        self.session = {"id": "S-1", "terminal_name": NAME, "agent_host": "claude", "agent_session": None}

        def call(name):
            return lambda *a, **kw: self.calls.append((name, *a[1:]) if name == "do" else (name, a, kw))

        self.talking = TalkJobs(
            now=lambda: self.now, mem=lambda: self.mem, usage_reported=lambda: self.usage_reported,
            one_shot_backends=lambda: self.one_shot,
            **{k: (lambda k=k: self.waits[k]) for k in self.waits},
            emit=lambda type_, body, *, job=None, key=None: self.events.append((type_, body, job, key)),
            log=self.logs.append, adapter=lambda w: types.SimpleNamespace(resume_text=lambda j: "Go on."),
            agent_def=lambda name: AGENT, heartbeat=call("heartbeat"), start_session=self.start_session,
            lost=lambda j, reason, key_part: self.calls.append(("lost", j["id"], reason, key_part)),
            delivered=lambda jid: self.calls.append(("delivered", jid)), pending=lambda j: self.words,
            may_type=lambda j, backend, info, item: recovery.at_rest(info.status, info.agent),
            type_input=self.type_input, session_usage=lambda j, s: self.usage, workdir_ok=lambda s: True,
            do=lambda a, *rest: self.calls.append(("do", a.kind)))

    def start_session(self, j, worker, goal, first, **kw):
        self.calls.append(("start", j["id"], first, kw))
        if self.error:
            raise self.error

    def type_input(self, j, backend, ref, info, item, s):
        self.calls.append(("type", item["text"]))
        return self.typed

    def later(self, seconds):
        self.now = ids.add_seconds(self.now, seconds)

    def start(self, j=None):
        self.talking.start_talk(j or job(), self.worker, GOAL)

    def started(self):
        return [c[1] for c in self.calls if c[0] == "start"]

    def tend(self, status="idle", turn=0, mem=None, **info):
        info = SessionInfo(**{"status": status, "turn": turn, "alive": True, "agent": True, "exists": True,
                              "address": "t1", "name": NAME, "labels": {"roci.job": JOB}, **info})
        self.talking.tend_talk(job(), self.session, None, info, None, self.worker, mem)

    def memory(self, **kw):
        return recovery.Memory(talk_since=T0, **kw)


class StartTests(TalkCase):
    def test_a_fresh_session_gets_no_first_message_and_a_note(self):
        self.start()
        self.assertEqual(self.calls, [("start", JOB, "", {})])
        self.assertEqual(self.events, [
            ("job.progress", {"text": "Fresh Claude session (no session id found). To reload the run, type: Go on."},
             JOB, f"{JOB}:a1:fresh:{T0}")])

    def test_a_wake_command_is_the_first_message(self):
        self.start(job(wake=" Continue X-1. "))
        self.assertEqual(self.calls, [("start", JOB, "Continue X-1.", {})])
        self.assertEqual([e[3] for e in self.events], [f"{JOB}:a1:woke"])

    def test_a_one_shot_worker_is_refused(self):
        self.worker.backend = "headless"
        self.start()
        self.assertEqual(self.calls, [("lost", JOB, "talk: worker agent runs one-shot sessions; there is no "
                                                    "terminal to talk to", "start")])

    def test_two_starts_a_tick_with_a_heartbeat_between(self):
        self.talking.new_pass()
        for n in range(3):
            self.start(job(f"J-{n}"))
        self.assertEqual([c[0] for c in self.calls], ["start", "heartbeat", "start"])
        self.assertEqual(self.calls[1], ("heartbeat", (), {"force": True}))

    def test_a_tick_at_the_same_clock_time_keeps_the_count_and_a_start_resets_it(self):
        self.talking.new_pass()
        for n in range(2):
            self.start(job(f"J-{n}"))
        self.talking.begin_tick()
        self.start(job("J-2"))
        self.assertEqual(self.started(), ["J-0", "J-1"])
        self.talking.new_pass()
        self.start(job("J-2"))
        self.start(job("J-3"))
        self.assertEqual(self.started(), ["J-0", "J-1", "J-2", "J-3"])
        self.later(1)
        self.talking.begin_tick()
        self.start(job("J-4"))
        self.assertEqual(self.started()[-1], "J-4")

    def test_a_failed_start_is_tried_once_a_tick_three_times(self):
        self.error = BackendError("hc busy", "timeout")
        for tries in (1, 2):
            self.talking.begin_tick()
            self.start()
            self.start()            # the same tick: not tried again
            self.assertEqual(len(self.started()), tries)
            self.later(2)
        self.start()
        self.assertEqual(self.logs, [f"{JOB}: talk start failed (try {n} of 3), again next tick: hc busy"
                                     for n in (1, 2)])
        self.assertIn(("lost", JOB, "start: hc busy", "start"), self.calls)

    def test_a_start_that_works_forgets_the_failed_tries(self):
        for error in (BackendError("no"), BackendError("no"), None, BackendError("no"), BackendError("no")):
            self.error = error
            self.later(2)
            self.talking.begin_tick()
            self.start()
        self.assertNotIn("lost", [c[0] for c in self.calls])

    def test_another_error_loses_the_job_at_once(self):
        self.error = ValueError("bad template")
        self.start()
        self.assertEqual(self.calls[-1], ("lost", JOB, "start: ValueError: bad template", "start"))


class RetryTests(TalkCase):
    def test_starts_and_resumes_are_counted_apart(self):
        got = [self.talking.talk_retry(job(), what, "e") for what in ("start", "resume", "start", "resume", "resume")]
        self.assertEqual(got, [True, True, True, True, False])

    def test_a_resume_that_worked_is_counted_from_zero(self):
        self.talking.talk_retry(job(), "resume", "e")
        self.talking.talk_retry(job(), "resume", "e")
        self.talking.talk_worked(JOB, "resume")
        self.assertTrue(self.talking.talk_retry(job(), "resume", "e"))


class TabTests(TalkCase):
    def test_the_ticket_or_the_first_four_words(self):
        self.assertEqual(self.talking.talk_tab(job(ticket="X-1"), GOAL, AGENT), "G-1 X-1 claude")
        self.assertEqual(self.talking.talk_tab(job(), GOAL, None), "G-1 Fix the login page")
        self.assertEqual(len(self.talking.talk_tab(job(ticket="x" * 99), GOAL, AGENT)), 60)


class TendTests(TalkCase):
    def test_words_are_typed_at_rest_and_the_job_ends_on_a_later_turn(self):
        mem, self.words, self.usage = self.memory(), [WORDS], {"input_tokens": 5}
        self.tend("working", mem=mem)
        self.assertEqual(self.calls, [], "busy: his words wait")
        self.tend("idle", turn=3, mem=mem)
        self.assertEqual(self.calls, [("type", "check CI")])
        self.assertEqual((mem.input_turn, mem.busy_seen, mem.typed_here), (3, False, 1))
        self.words = []
        self.tend("idle", turn=3, mem=mem)
        self.assertEqual(self.events, [], "the reply has not begun")
        self.tend("done", turn=4, mem=mem)
        self.assertEqual(self.events, [("job.result", {"verdict": "ok", "summary": "talk turn delivered",
                                                       "usage": {"input_tokens": 5}}, JOB, f"{JOB}:a1:talk:result")])
        self.assertEqual(self.calls[-1], ("delivered", JOB))
        self.assertEqual(self.usage_reported, {(JOB, 1)})
        self.assertEqual(self.logs, [f"{JOB}: talk turn delivered; its session stays open"])

    def test_words_not_typed_change_nothing(self):
        mem, self.words, self.typed = self.memory(input_turn=2), [WORDS], False
        self.tend("idle", turn=5, mem=mem)
        self.assertEqual((mem.input_turn, mem.typed_here), (2, 0))

    def test_after_a_wake_command_words_wait_for_its_turn_or_the_grace(self):
        self.words = [WORDS]
        for later, turn, busy, typed in ((59, 0, False, False), (60, 0, False, True), (1, 1, False, True),
                                         (1, 0, True, True)):
            with self.subTest(later=later, turn=turn, busy=busy):
                self.now, self.calls = ids.add_seconds(T0, later), []
                self.tend("idle", turn=turn, mem=self.memory(talk_wait_first=True, busy_seen=busy))
                self.assertEqual(self.calls, [("type", "check CI")] if typed else [])

    def test_with_nothing_typed_it_ends_after_the_grace_the_runner_has_now(self):
        self.later(30)
        self.tend(mem=self.memory())
        self.assertEqual(self.events, [])
        self.waits["resume_wait_s"] = 30
        self.tend(mem=self.memory())
        self.assertEqual([e[0] for e in self.events], ["job.result"])

    def test_a_terminal_without_the_jobs_label_ends_nothing(self):
        self.later(61)
        self.tend(mem=self.memory(), labels={})
        self.assertEqual(self.events, [])

    def test_a_silent_agent_is_lost_after_ten_minutes(self):
        mem = self.memory()
        self.later(TALK_SILENT_S - 1)
        self.tend("working", mem=mem, raw={"turn": 0})
        self.assertEqual(self.calls, [])
        self.later(1)
        self.tend("working", mem=mem, raw={"turn": 0})
        self.assertEqual([e[3] for e in self.events], [f"{JOB}:a1:talk:silent"])
        self.assertEqual(self.calls, [("lost", JOB, "talk: the agent never reported a status", "silent")])

    def test_one_reported_status_is_enough(self):
        mem = self.memory()
        self.tend("working", mem=mem, raw={"status": {"state": "working"}})
        self.later(TALK_SILENT_S)
        self.tend("working", mem=mem, raw={"turn": 0})
        self.assertEqual(self.calls, [])

    def test_an_agent_that_stays_in_error_is_lost(self):
        self.waits["talk_error_wait_s"] = 5
        self.tend("error", mem=self.memory())
        self.assertEqual(self.calls, [])
        self.later(5)
        self.tend("error", mem=self.mem[(JOB, 1)])
        self.assertEqual(self.events, [("job.progress", {"text": f"Talk agent in {NAME} stayed in error for 5s; "
                                                                 "ending talk job."}, JOB, f"{JOB}:a1:talk:error")])
        self.assertEqual(self.calls, [("lost", JOB, "talk: agent error", "agent-error")])

    def test_a_lost_terminal_is_resumed_unless_the_last_resume_failed(self):
        self.tend("gone", mem=self.memory(), exists=False, alive=False, agent=False)
        self.assertEqual(self.calls, [("do", "new_terminal")])
        self.tend("gone", mem=self.memory(resume_failed=True), exists=False, alive=False, agent=False)
        self.assertEqual(self.calls[-1], ("lost", JOB, "talk: the resumed agent did not come back", "resume"))


class HeldByTheRunnerTests(RunnerCase):
    def test_it_asks_the_runner_at_the_call(self):
        r, t, lines = self.runner, self.runner.talking, []
        r.log, r.now, r.resume_wait_s, r.mem = lines.append, "2026-11-22T11:00:00Z", 5, {}
        t.talk_retry(job(), "start", "e")
        self.assertEqual(len(lines), 1)
        self.assertEqual((t.now, t.resume_wait_s), (r.now, 5))
        self.assertIs(t.mem, r.mem)

    def test_a_delivered_job_is_let_go_and_its_session_watched(self):
        self.runner.held[JOB] = object()
        self.runner._talk_delivered(JOB)
        self.assertNotIn(JOB, self.runner.held)
        self.assertIn(JOB, self.runner._finished)
        self.assertIn(JOB, self.runner._finished_inbox)


if __name__ == "__main__":
    unittest.main()
