"""A context rotation that cannot go ahead (the runner is paused, the agent cannot start, the old terminal
cannot be stopped) is tried again with the context check, once in 60 s, and logged once. Until then the job is
tended like any other: the waiting words go into the terminal that runs, once, and recovery sees the job."""

import unittest
from unittest import mock

from roci.backends.base import BackendError

from ._sleep import CLOSED, CMD, RESUMED, RotationCase
from ._util import WORDS

LATER = "Owner (via Roci): and the docs too"


class Hosts:
    """The agent's login on this machine."""

    def __init__(self):
        self.ok = True

    def login(self, host):
        return self.ok

    def missing_model(self, check, model):
        return False


class WaitCase(RotationCase):
    def setUp(self):
        super().setUp()
        self.runner.hosts = self.hosts = Hosts()
        self.hooks = []
        self.runner.adapter(self.registry.worker("napper")).before_start = \
            lambda *a: self.hooks.append(self.clock())

    def waiting(self):
        s = super().waiting()
        self.hooks.clear()          # the job's own start
        return s

    def hold(self, how):
        """No rotation can go ahead from now on. Returns the function that ends it."""
        if how == "paused":
            self.backend.problems = ["hc is not there"]
            return self.backend.problems.clear
        if how == "logged out":
            self.hosts.ok = False
            return lambda: setattr(self.hosts, "ok", True)
        stop = self.backend.stop

        def fail(ref):
            self.stops.append(self.clock())
            raise BackendError("stop timed out", "timeout")
        self.stops, self.backend.stop = [], fail
        return lambda: setattr(self.backend, "stop", stop)

    def running(self):
        """A running job at rest and over the cap, with nothing to type."""
        self.old = self.waiting()["agent_session"]
        self.record("job.resumed", {}, job=self.j)

    def rotations(self):
        return [e for e in self.store.events(type=RESUMED) if e.body.get("reason") == "context_limit"]

    def said(self):
        return [line for line in self.logs if "rotation" in line or "resume waits" in line]


class WaitTest(WaitCase):
    def test_it_does_not_spin(self):
        """60 passes in five minutes: a check a minute, and one more after each turn (the words, "go on")."""
        for how in ("paused", "logged out"):
            with self.case(how=how):
                self.running()
                self.queue(self.j, WORDS)
                self.hold(how)
                self.quick(60)
                self.assertLessEqual(len(self.reads), 8)
                [line] = self.said()
                self.assertIn(self.j, line)
                self.assertIn(self.name, line)
                self.assertEqual((self.did(), self.hooks, self.rotations()), ((0, 0), [], []))

    def test_the_words_go_into_the_terminal_that_runs(self):
        for how in ("paused", "logged out"):
            with self.case(how=how):
                self.over()
                self.hold(how)
                self.quick(1)
                self.assertEqual((self.arrived, self.store.inbox(self.j)), ([WORDS], []))
                self.record("job.resumed", {}, job=self.j)
                self.queue(self.j, LATER)
                self.quick(30)
                self.assertEqual([x for x in self.arrived if x != CMD], [WORDS, LATER])
                self.assertEqual((self.did(), self.store.inbox(self.j)), ((0, 0), []))

    def test_it_rotates_when_the_wait_ends(self):
        for how in ("paused", "logged out"):
            with self.case(how=how):
                self.running()
                over = self.hold(how)
                self.quick(30)
                self.assertEqual((self.did(), self.rotations()), ((0, 0), []))
                self.queue(self.j, WORDS)
                self.quick(3)
                over()
                self.quick(30)
                self.assertEqual((self.did(), len(self.rotations())), ((1, 1), 1))
                self.assertEqual((self.arrived.count(WORDS), self.store.inbox(self.j)), (1, []))
                self.assertNotEqual(self.row()["agent_session"], self.old)

    def test_words_that_come_after_the_wait_are_typed_once_in_the_new_terminal(self):
        """The wait ends between two checks: the words need not wait for the next one."""
        self.running()
        over = self.hold("paused")
        self.quick(30)
        over()
        self.quick(13)
        self.assertEqual(len(self.rotations()), 1)
        self.queue(self.j, WORDS)
        self.quick(5)
        self.assertEqual((self.arrived.count(WORDS), self.terminals()[0].sent.count(WORDS)), (1, 1))

    def test_a_quiet_job_sleeps_at_the_cap_while_paused(self):
        """Closing starts nothing, so once the words are answered it does not wait for the pause to end."""
        self.over()
        self.hold("paused")
        self.quick(30)
        self.assertEqual((self.arrived, self.did()), ([WORDS], (0, 1)))
        [ev] = self.store.events(type=CLOSED)
        self.assertEqual(ev.body["reason"], "context_limit")

    def test_recovery_sees_the_job(self):
        """A running agent that stopped without a result is told to go on, as under the cap."""
        for how in ("paused", "logged out"):
            with self.case(how=how):
                self.running()
                self.hold(how)
                self.quick(30)
                self.assertEqual(self.arrived, [CMD])

    def test_a_second_wait_is_logged_again(self):
        self.running()
        over = self.hold("paused")
        self.quick(30)
        over()
        self.quick(15)
        self.assertEqual(len(self.rotations()), 1)
        first = len(self.said())
        self.old = self.row()["agent_session"]
        self.hold("paused")
        self.quick(30)
        self.assertEqual(len([x for x in self.said()[first:] if "waits" in x]), 1)

    def test_the_runner_restarts_while_it_waits(self):
        self.over()
        over = self.hold("paused")
        self.quick(3)
        self.restart()
        self.quick(3)
        self.assertEqual((self.arrived, self.store.inbox(self.j)), ([WORDS], []))
        over()
        self.record("job.resumed", {}, job=self.j)
        self.quick(30)
        self.assertEqual(self.arrived.count(WORDS), 1)
        self.assertLessEqual(self.did()[0], 1)


class StopFailsTest(WaitCase):
    """The old terminal cannot be stopped: it still runs, so that is a wait too."""

    def test_it_is_tried_once_a_minute_and_the_words_are_typed(self):
        self.running()
        self.hold("stop")
        self.queue(self.j, WORDS)
        self.quick(60)
        self.assertEqual((self.arrived.count(WORDS), self.store.inbox(self.j)), (1, []))
        self.assertLessEqual(len(self.stops), 8)
        self.assertEqual((self.did()[0], self.rotations()), (0, []))

    def test_the_agent_is_not_told_to_go_on_after_every_try(self):
        self.running()
        self.hold("stop")
        self.quick(60)
        self.assertEqual(self.arrived, [CMD])

    def test_it_is_no_resume_of_the_attempt(self):
        """A crash after it is recovered as before, with a fresh agent."""
        self.running()
        self.hold("stop")
        self.quick(60)
        self.backend.lose(self.name)
        self.quick(3)
        self.assertEqual((self.did()[0], len(self.store.events(type=RESUMED))), (1, 1))
        self.assertNotEqual(self.row()["agent_session"], self.old)

    def test_a_stop_that_timed_out_but_worked(self):
        self.over()
        stop = self.backend.stop

        def late(ref):
            self.backend.stop = stop
            stop(ref)
            raise BackendError("stop timed out", "timeout")
        self.backend.stop = late
        self.rotated(starts=1, stops=1)

    def test_it_rotates_once_it_can(self):
        self.running()
        over = self.hold("stop")
        self.queue(self.j, WORDS)
        self.quick(20)
        over()
        self.quick(20)
        self.assertEqual((self.did(), len(self.rotations())), ((1, 1), 1))
        self.assertEqual((self.arrived.count(WORDS), self.store.inbox(self.j)), (1, []))


class StaysTest(WaitCase):
    def test_without_a_wait_the_words_go_into_the_new_terminal(self):
        self.over()
        self.rotated()
        self.assertEqual(self.terminals()[0].sent, [WORDS])
        self.assertEqual(len(self.hooks), 1)

    def test_a_rotation_whose_start_fails_is_recovered(self):
        self.over()
        self.backend.fail_next_start = BackendError("hc run failed", "error")
        self.rotated(starts=2, stops=1)
        self.assertEqual(self.runner.mem[(self.j, 1)].resumes, 2, "the failed start counts, as before")

    def test_a_pause_that_begins_after_the_check(self):
        """The check before the start passes and the one in `_resume` does not: nothing is stopped."""
        self.running()
        ok = self.runner._preflight_ok
        answers = iter([True, False])
        with mock.patch.object(self.runner, "_preflight_ok", lambda *a: next(answers, None) or ok(*a)):
            self.hold("paused")
            self.quick(30)
        self.assertEqual((self.did(), self.rotations()), ((0, 0), []))
        self.assertLessEqual(len(self.reads), 5)


if __name__ == "__main__":
    unittest.main()
