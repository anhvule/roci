"""One session that goes wrong does not stop the sleep pass (`SessionSleeper.tend_sleep`): it stays as
it is and is tried again, and the sessions after it are handled in the same pass."""

import unittest

from roci.backends.base import BackendError
from roci.runner.client import ClientError
from roci.runner.runner import Runner
from roci.runner.session_ids import SessionIds

from .test_sleep_runner import SleepRunnerCase

PASS_S = 20         # longer than `SLEEP_EVERY_S`: every tick is a sleep pass


class UnreadableCase(SleepRunnerCase):
    def setUp(self):
        super().setUp()
        self.errors = {}                    # terminal name -> what reading it raises
        self.real_info = self.backend.info
        self.backend.info = self.info

    def info(self, ref):
        if ref.terminal_name in self.errors:
            raise self.errors[ref.terminal_name]
        return self.real_info(ref)

    def done_sessions(self, n):
        """`n` done jobs at rest, each with an open session; none is marked asleep yet."""
        out = []
        for i in range(n):
            j = self.job(self.goal(), worker="napper")
            if i:
                self.tick(5)
            else:
                self.runner.start()
            s = self.store.session_for_job(j)
            self.assertIsNotNone(s, self.logs)
            self.record("job.result", {"verdict": "ok", "summary": "delivered"}, job=j, key=f"{j}:result:1")
            self.backend.set_status(s["terminal_name"], "done", turn=3)
            self.tick(5)
            out.append((j, s))
        return out

    def mark(self, pairs):
        for j, s in pairs:
            self.slept(j, s)

    def unreadable(self, s, error=None):
        self.errors[s["terminal_name"]] = error or BackendError("hc get timed out", "timeout")

    def restart(self):
        """The runner stops and a new one starts on the same store and terminals."""
        self.runner = Runner(self.client, self.registry, {"fake": self.backend}, machine=self.machine,
                             state_dir=self.tmp, clock=self.clock, log=self.logs.append,
                             workdir_exists=lambda p: True, spawn=lambda fn: fn(), sleep=self._nap,
                             mono=lambda: self._mono,
                             session_ids=SessionIds(codex_db=self.codex_db, agy_db=self.agy_db))
        self.clock.advance(PASS_S)
        self.runner.start()

    def closed(self, pairs):
        return [bool(self.store.get_session(s["id"])["closed"]) for _, s in pairs]

    def said(self, s):
        return [line for line in self.logs if s["terminal_name"] in line and "asleep after" not in line
                and "sleep" in line]

    def assert_left_alone(self, s):
        self.assertIsNone(self.store.get_session(s["id"])["closed"])
        self.assertIsNotNone(self.term(s), "its terminal still runs")
        self.assertIn(s["id"], self.runner._slept_todo, "its mark is kept")
        self.assertEqual([e for e in self.store.events(type="session.woke") if e.body["session"] == s["id"]], [])


class OneTerminalCannotBeReadTest(UnreadableCase):
    def check_position(self, bad):
        pairs = self.done_sessions(3)
        self.unreadable(pairs[bad][1])
        self.mark(pairs)
        self.tick(PASS_S)
        self.assertEqual(self.closed(pairs), [i != bad for i in range(3)], self.logs)
        self.assert_left_alone(pairs[bad][1])
        for _ in range(3):
            self.tick(PASS_S)
        self.assert_left_alone(pairs[bad][1])
        self.errors.clear()
        self.tick(PASS_S)
        self.assertEqual(self.closed(pairs), [True] * 3, self.logs)
        self.assertEqual(self.runner._slept_todo, {})
        self.assertEqual(len(self.store.events(type="session.closed")), 3, "each is closed once")

    def test_the_first(self):
        self.check_position(0)

    def test_between_others(self):
        self.check_position(1)

    def test_the_last(self):
        self.check_position(2)

    def test_two_of_three(self):
        pairs = self.done_sessions(3)
        self.unreadable(pairs[0][1])
        self.unreadable(pairs[1][1])
        self.mark(pairs)
        self.tick(PASS_S)
        self.assertEqual(self.closed(pairs), [False, False, True], self.logs)

    def test_a_session_marked_later_is_closed(self):
        pairs = self.done_sessions(2)
        self.unreadable(pairs[0][1])
        self.mark(pairs[:1])
        self.tick(PASS_S)
        self.mark(pairs[1:])
        self.tick(PASS_S)
        self.assertEqual(self.closed(pairs), [False, True], self.logs)

    def test_a_restart_in_between(self):
        pairs = self.done_sessions(2)
        self.unreadable(pairs[0][1])
        self.mark(pairs)
        self.tick(PASS_S)
        self.assertEqual(self.closed(pairs), [False, True], self.logs)
        self.restart()
        self.assertEqual(self.closed(pairs), [False, True], self.logs)
        self.assert_left_alone(pairs[0][1])
        self.errors.clear()
        self.tick(PASS_S)
        self.assertEqual(self.closed(pairs), [True, True], self.logs)
        self.assertEqual(len(self.store.events(type="session.closed")), 2, "each is closed once")

    def test_waiting_words_do_not_wake_it_unread(self):
        [(j, s)] = self.done_sessions(1)
        self.unreadable(s)
        self.mark([(j, s)])
        self.queue(j)
        self.tick(PASS_S)
        self.assert_left_alone(s)

    def test_an_agent_that_turned_busy_meanwhile_is_not_closed(self):
        [(j, s)] = self.done_sessions(1)
        self.unreadable(s)
        self.mark([(j, s)])
        self.tick(PASS_S)
        self.backend.set_status(s["terminal_name"], "working", turn=4)
        self.errors.clear()
        self.tick(PASS_S)
        self.assertEqual(self.closed([(j, s)]), [False])
        [woke] = self.store.events(type="session.woke")
        self.assertIn("busy", woke.body["reason"])


class AnotherErrorTest(UnreadableCase):
    """The errors here come only inside the sleep pass: the sweep after it reads the same things."""

    def setUp(self):
        super().setUp()
        self.in_pass, tend_sleep = False, self.runner.sleeping.tend_sleep

        def tend():
            self.in_pass = True
            try:
                tend_sleep()
            finally:
                self.in_pass = False

        self.runner.sleeping.tend_sleep = tend

    def info(self, ref):
        return super().info(ref) if self.in_pass else self.real_info(ref)

    def fail_for(self, name, job, error):
        """`client.<name>(job)` raises for this job only; returns what ends that."""
        real = getattr(self.client, name)

        def call(jid, *a, **kw):
            if jid == job and self.in_pass:
                raise error
            return real(jid, *a, **kw)

        setattr(self.client, name, call)
        return lambda: setattr(self.client, name, real)

    def test_an_unexpected_error_for_one_session(self):
        pairs = self.done_sessions(2)
        self.unreadable(pairs[0][1], ValueError("no such field"))
        self.mark(pairs)
        self.tick(PASS_S)
        self.assertEqual(self.closed(pairs), [False, True], self.logs)
        self.assert_left_alone(pairs[0][1])
        [line] = self.said(pairs[0][1])
        self.assertIn("ValueError: no such field", line)
        self.errors.clear()
        self.tick(PASS_S)
        self.assertEqual(self.closed(pairs), [True, True], self.logs)

    def test_an_unexpected_error_before_the_terminal_is_known(self):
        pairs = self.done_sessions(2)
        mend = self.fail_for("sessions", pairs[0][0], KeyError("rows"))
        self.mark(pairs)
        for _ in range(3):
            self.tick(PASS_S)
        self.assertEqual(self.closed(pairs), [False, True], self.logs)
        self.assertEqual(len([x for x in self.logs if pairs[0][0] in x and "KeyError: 'rows'" in x]), 1, self.logs)
        mend()
        self.tick(PASS_S)
        self.assertEqual(self.closed(pairs), [True, True], self.logs)

    def test_the_core_answers_with_an_error_for_one_session(self):
        pairs = self.done_sessions(2)
        mend = self.fail_for("sessions", pairs[0][0], ClientError("GET /v1/sessions: 400 bad row", 400))
        self.mark(pairs)
        self.tick(PASS_S)
        self.assertEqual(self.closed(pairs), [False, True], self.logs)
        self.assert_left_alone(pairs[0][1])
        mend()
        self.tick(PASS_S)
        self.assertEqual(self.closed(pairs), [True, True], self.logs)

    def test_the_core_does_not_answer(self):
        """The pass ends there, as nothing else would get an answer either, and nothing is dropped. The client
        takes a 5xx for no answer too (`ApiClient._answered`)."""
        for error in (ClientError("GET /v1/sessions: timed out"), ClientError("GET /v1/sessions: 502 bad gateway", 502)):
            with self.subTest(code=error.code):
                self.setUp()
                pairs = self.done_sessions(2)
                mend = self.fail_for("sessions", pairs[0][0], error)
                self.mark(pairs)
                self.tick(PASS_S)
                self.assertEqual(self.closed(pairs), [False, False])
                for _, s in pairs:
                    self.assert_left_alone(s)
                mend()
                self.tick(PASS_S)
                self.assertEqual(self.closed(pairs), [True, True], self.logs)

    def test_the_core_does_not_answer_once_the_terminal_is_stopped(self):
        pairs = self.done_sessions(2)
        self.mark(pairs)
        append, lost = self.client.append, []

        def once(event):
            if event["type"] == "session.closed" and not lost:
                lost.append(event)
                raise ClientError("POST /v1/events: timed out")
            return append(event)

        self.client.append = once
        self.tick(PASS_S)
        self.assertEqual(self.closed(pairs), [False, False])
        self.assertIsNone(self.term(pairs[0][1]))
        self.tick(PASS_S)
        self.assertEqual(self.closed(pairs), [True, True], self.logs)


class LogTest(UnreadableCase):
    def test_it_names_the_job_and_the_terminal_once(self):
        [(j, s)] = self.done_sessions(1)
        self.unreadable(s)
        self.mark([(j, s)])
        for _ in range(20):
            self.tick(PASS_S)
        [line] = self.said(s)
        self.assertIn(j, line)
        self.assertIn("hc get timed out", line)

    def test_each_terminal_and_each_new_error_has_its_line(self):
        pairs = self.done_sessions(2)
        for _, s in pairs:
            self.unreadable(s)
        self.mark(pairs)
        self.tick(PASS_S)
        self.unreadable(pairs[0][1], BackendError("hc get: no server", "error"))
        for _ in range(3):
            self.tick(PASS_S)
        self.assertEqual([len(self.said(s)) for _, s in pairs], [2, 1], self.logs)

    def test_a_later_sleep_is_logged_again(self):
        [(j, s)] = self.done_sessions(1)
        for n in (1, 2):
            self.unreadable(s)
            self.mark([(j, s)])
            self.tick(PASS_S)
            self.assertEqual(len(self.said(s)), n, self.logs)
            self.backend.set_status(s["terminal_name"], "working", turn=3 + n)
            self.errors.clear()
            self.tick(PASS_S)                   # busy: the sleep is cancelled, so this one is over
            self.assertEqual(self.runner._slept_todo, {})
            self.backend.set_status(s["terminal_name"], "done", turn=3 + n)

    def test_a_stop_that_keeps_failing_is_logged_once(self):
        [(j, s)] = self.done_sessions(1)
        self.mark([(j, s)])

        def stop(ref):
            raise BackendError("hc stop timed out", "timeout")

        self.backend.stop = stop
        for _ in range(5):
            self.tick(PASS_S)
        self.assert_left_alone(s)
        [line] = self.said(s)
        self.assertIn(j, line)


if __name__ == "__main__":
    unittest.main()
