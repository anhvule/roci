"""`SessionSleeper` (`roci.runner.sleeping`) called directly: no `Runner`, no store. What the runner does
with it, pass by pass, is in `test_sleep_runner.py`; the last class here checks how the runner holds it."""

import types
import unittest
from unittest import mock

from roci import ids
from roci.backends.base import BackendError, SessionSpec
from roci.backends.fake import FakeBackend
from roci.runner.sleeping import SessionSleeper

from ._util import T0, RunnerCase

GOAL, JOB, SID, NAME = "G-1", "J-1", "S-1", "term-1"
SLEEP = {"after_min": 10, "wake": "fresh", "while_waiting": ["parent"]}


class Client:
    """The reads the sleeper makes, from plain lists."""

    def __init__(self):
        self.log, self.words, self.asked = [], [], []
        self.job = {"id": JOB, "goal": GOAL, "state": "waiting", "waiting_on": {"on": "parent"}}
        self.session = {"id": SID, "job": JOB, "backend": "fake", "machine": "m1", "terminal_name": NAME,
                        "agent_host": "claude", "agent_session": "a-1", "closed": None}

    def add(self, type_, body, **kw):
        ev = {"type": type_, "body": dict(body), "seq": len(self.log) + 1, **kw}
        self.log.append(ev)
        return ev

    def events(self, *, goal=None, type=None, after=None, all_pages=False):
        return [e for e in self.log if type in (None, e["type"]) and e["seq"] > (after or 0)]

    def get_job(self, jid):
        return self.job if jid == JOB else None

    def sessions(self, jid):
        return [] if self.session["closed"] else [self.session]

    def inbox(self, jid):
        return self.words

    def questions(self, jid, state=None):
        return self.asked


class SleeperCase(unittest.TestCase):
    def setUp(self):
        self.now, self.machine, self.logs, self.unwatched, self.resumes = T0, "m1", [], [], []
        self.preflight, self.resumed, self.tokens, self.reads = True, True, None, 0
        self.client, self.backend = Client(), FakeBackend("m1")
        self.backends = {"fake": self.backend}
        self.backend.start(SessionSpec(name=NAME, cwd="/", argv=["x"], first_message="",
                                       labels={"roci": "1", "roci.job": JOB}))
        self.backend.set_status(NAME, "done", turn=2)
        self.worker = types.SimpleNamespace(host="claude", raw={"sleep": dict(SLEEP)})
        self.sleeper = SessionSleeper(
            now=lambda: self.now, client=lambda: self.client, backends=lambda: self.backends,
            machine=lambda: self.machine, context_reader=lambda: self.read_context, emit=self.emit,
            log=self.logs.append, adapter=lambda w: types.SimpleNamespace(resume_text=lambda job: "Go on."),
            locate=self.locate, drop_live_row=lambda *a: None, pending=lambda job: self.client.words,
            would_type=lambda job: self.client.words,
            preflight_ok=lambda *a: self.preflight, resume=self.resume, watching_stop=self.unwatched.append)

    def emit(self, type_, body, *, job=None, key=None):
        if type_ == "session.closed":
            self.client.session["closed"] = self.now
        return self.client.add(type_, body, job=job, key=key)

    def locate(self, backend, s, jid):
        ref = types.SimpleNamespace(target=NAME, terminal_address="", terminal_name=NAME)
        return ref, backend.info(ref)

    def resume(self, action, *a, first=None, before_emit=None, **kw):
        self.resumes.append((action.reason, action.fresh, first, kw))
        return self.resumed and (before_emit is None or before_emit())

    def read_context(self, host, agent_session, cwd):
        self.reads += 1
        return self.tokens

    def later(self, seconds):
        self.now = ids.add_seconds(self.now, seconds)

    def slept(self, **more):
        return self.client.add("session.slept", {"session": SID, "job": JOB, "after_min": 10, **more})

    def got(self, type_):
        return [e for e in self.client.log if e["type"] == type_]


class TendSleepTests(SleeperCase):
    def test_a_session_at_rest_is_closed(self):
        self.slept()
        self.sleeper.tend_sleep()
        [ev] = self.got("session.closed")
        self.assertEqual((ev["body"], ev["job"], ev["key"]),
                         ({"session": SID, "reason": "sleep"}, JOB, f"{SID}:closed:sleep:0"))
        self.assertIsNone(self.backend.find(NAME))
        self.assertEqual(self.unwatched, [JOB])
        self.assertEqual(self.logs, [f"{JOB}: {NAME} asleep after 10 min at rest; terminal closed (wakes fresh)"])

    def test_it_looks_every_15_seconds(self):
        self.sleeper.tend_sleep()
        self.slept()
        self.later(14)
        self.sleeper.tend_sleep()
        self.assertEqual(self.got("session.closed"), [])
        self.later(1)
        self.sleeper.tend_sleep()
        self.assertEqual(len(self.got("session.closed")), 1)

    def test_a_busy_agent_or_waiting_words_cancel(self):
        for status, words, why in (("working", [], "the agent turned busy"), ("done", [{"seq": 9}], "words wait for it")):
            with self.subTest(why):
                self.setUp()
                self.backend.set_status(NAME, status)
                self.client.words = words
                mark = self.slept()
                self.sleeper.tend_sleep()
                [ev] = self.got("session.woke")
                self.assertEqual((ev["body"]["reason"], ev["key"]),
                                 (f"sleep cancelled: {why}", f"{SID}:woke:cancel:{mark['seq']}"))
                self.assertEqual(self.got("session.closed"), [])
                self.assertIsNotNone(self.backend.find(NAME))

    def test_a_failed_stop_is_tried_again(self):
        stop, self.backend.stop = self.backend.stop, mock.Mock(side_effect=BackendError("no", "timeout"))
        self.slept()
        self.sleeper.tend_sleep()
        self.assertEqual(self.got("session.closed"), [])
        self.assertEqual(self.logs, [f"{JOB}: sleep stop {NAME} failed: no"])
        self.backend.stop = stop
        self.later(15)
        self.sleeper.tend_sleep()
        self.assertEqual(len(self.got("session.closed")), 1)

    def test_a_session_of_another_machine_is_left_alone(self):
        self.machine = "m2"
        self.slept()
        self.sleeper.tend_sleep()
        self.assertEqual(self.got("session.closed"), [])
        self.assertIsNotNone(self.backend.find(NAME))

    def test_asleep_follows_the_newest_mark(self):
        def asleep():
            return self.sleeper.asleep(self.client.session, self.client.job)

        self.assertFalse(asleep())
        self.slept()
        self.assertTrue(asleep())
        self.client.add("session.woke", {"session": SID})
        self.assertFalse(asleep())
        self.slept()
        self.assertTrue(asleep())


class TendAsleepTests(SleeperCase):
    def wake(self, text=None):
        self.client.words = [{"seq": 7, "text": text}] if text else []
        self.sleeper.tend_asleep(self.client.job, self.client.session, self.backend, self.worker)

    def test_nothing_happens_without_words_or_while_paused(self):
        self.wake()
        self.preflight = False
        self.wake("hello")
        self.assertEqual((self.resumes, self.client.log), ([], []))

    def test_words_wake_it_with_the_resume_command(self):
        self.wake("hello")
        self.assertEqual(self.resumes, [("woke from sleep", True, "Go on.", {})])
        [ev] = self.got("session.woke")
        self.assertEqual((ev["body"], ev["key"]), (
            {"session": SID, "reopen": True, "reason": "input 7 queued"}, f"{SID}:woke:7"))
        self.assertEqual(self.got("session.input.sent"), [], "the words follow at rest")

    def test_words_that_open_with_the_command_go_in_first(self):
        self.wake("Go on. The parent is ready.")
        self.assertEqual(self.resumes[0][2], "", "typed at rest, with no command before them")
        self.assertIs(self.got("session.woke")[0]["body"]["typed"], False)
        self.assertEqual(self.got("session.input.sent"), [], "the runner stores it when it types them")

    def test_wake_by_id(self):
        self.worker.raw["sleep"]["wake"] = "resume"
        self.wake("hello")
        self.assertIs(self.resumes[0][1], False)

    def test_a_failed_start_marks_nothing_sent(self):
        self.resumed = False
        self.wake("Go on. Now.")
        self.assertEqual((len(self.resumes), self.client.log, self.logs), (1, [], []))


class RotateTests(SleeperCase):
    def setUp(self):
        super().setUp()
        self.worker.raw["sleep"]["max_context_tokens"] = 1000
        self.tokens = 1000

    def rotate(self, pending=()):
        ref, info = self.locate(self.backend, None, JOB)
        return self.sleeper.maybe_rotate_context(self.client.job, self.client.session, ref, info, self.backend,
                                                 self.worker, list(pending))

    def test_a_quiet_wait_goes_to_sleep(self):
        self.assertTrue(self.rotate())
        self.assertEqual([e["type"] for e in self.client.log], ["session.slept", "session.closed", "job.progress"])
        self.assertEqual((self.resumes, self.unwatched), ([], [JOB]))
        self.assertIsNone(self.backend.find(NAME))

    def test_waiting_words_or_a_running_job_get_a_fresh_session(self):
        for state, pending in (("waiting", [{"seq": 7}]), ("running", [])):
            with self.subTest(state):
                self.setUp()
                self.client.job["state"] = state
                self.assertTrue(self.rotate(pending))
                self.assertEqual(self.resumes, [("context_limit", True, None,
                                                 {"count_resume": False, "resume_reason": "context_limit"})])
                self.assertEqual([e["type"] for e in self.client.log], ["job.progress"])

    def test_it_never_rotates_under_the_cap_or_while_the_owner_is_asked(self):
        self.tokens = 999
        self.assertFalse(self.rotate())
        self.tokens = 1000
        self.later(60)
        self.client.asked = [{"id": "Q-1"}]
        self.assertFalse(self.rotate())
        self.client.asked, self.client.job["waiting_on"] = [], {"on": "you"}
        self.assertFalse(self.rotate())
        self.assertEqual((self.resumes, self.client.log), ([], []))

    def test_the_context_is_read_every_60_seconds_or_after_a_new_turn(self):
        self.tokens = 1
        for seconds, turn, reads in ((0, 2, 1), (59, 2, 1), (1, 2, 2), (1, 3, 3)):
            self.later(seconds)
            self.backend.set_status(NAME, "done", turn=turn)
            self.assertFalse(self.rotate())
            self.assertEqual(self.reads, reads)


class HeldByTheRunnerTests(RunnerCase):
    def test_slept_todo_on_the_runner_is_the_sleepers_own_dict(self):
        self.assertIs(self.runner._slept_todo, self.runner.sleeping._slept_todo)
        self.runner.sleeping._slept_todo["S-1"] = {}
        self.assertIn("S-1", self.runner._slept_todo)

    def test_what_is_set_on_a_running_runner_counts_at_once(self):
        r, sleeper = self.runner, self.runner.sleeping
        for name in ("now", "client", "backends", "machine", "context_reader"):
            with self.subTest(name):
                new = object()
                setattr(r, name, new)
                self.assertIs(getattr(sleeper, name), new)
        for name in ("emit", "log", "adapter", "_locate", "_drop_live_row", "_pending", "_preflight_ok",
                     "_resume", "_watching_stop"):
            with self.subTest(name):
                new = object()
                setattr(r, name, lambda *a, new=new: new)
                self.assertIs(getattr(sleeper, name)("x"), new)


if __name__ == "__main__":
    unittest.main()
