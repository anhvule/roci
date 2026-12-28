"""A terminal whose `session.resumed` is not stored (no answer, refused, a start that timed out, a runner
that stopped): a context rotation ends, the waiting words are typed once, and no terminal that runs is
missed. `did` counts the starts and stops the runner tried."""

import unittest
from unittest import mock

from roci.backends.base import BackendError
from roci.store import fold

from .test_sleep_runner import WORDS
from .test_sleep_wake_order import CLOSED, RESUMED, OrderCase
from .test_typing_outcome import Stopped


class UnstoredCase(OrderCase):
    def setUp(self):
        super().setUp()
        self.registry.worker("napper").raw["sleep"]["max_context_tokens"] = 100
        self.old, self.reads = None, []
        self.runner.context_reader = self.read

    def read(self, host, agent_session, cwd):
        """Only the agent from before (`old`) is over the cap."""
        self.reads.append(agent_session)
        return 500 if agent_session == self.old else 1

    def restart(self):
        with mock.patch("roci.runner.runner.read_context_tokens", self.read):     # also for its first pass
            super().restart()

    def waiting(self):
        """A job that waits quietly, its session at rest."""
        self.g, self.j, s = self.started(worker="napper")
        self.sid, self.name = s["id"], s["terminal_name"]
        self.backend.set_status(self.name, "done", turn=2)
        self.record("job.waiting", {"on": "parent"}, job=self.j)
        self.arrived.clear()
        self.count_from_here()
        self.queued = []
        return s

    def over(self):
        """`waiting`, over the context cap, with words to type: the next pass rotates."""
        self.old = self.waiting()["agent_session"]
        self.queued = [self.queue(self.j, WORDS).seq]

    def timeout_but_started(self):
        start = self.backend.start

        def late(spec):
            self.backend.start = start
            start(spec)
            raise BackendError("hc run timed out", "timeout")
        self.backend.start = late

    def stop_at_start(self, started):
        start = self.backend.start

        def die(spec):
            self.backend.start = start
            if started:
                start(spec)
            raise Stopped
        self.backend.start = die

    def terminals(self):
        return [t for t in self.backend.terminals.values() if t.labels.get("roci.job") == self.j]

    def rotated(self, starts=1, stops=None, stored=True):
        """The words were typed once into the one terminal that runs, and no pass does it again."""
        self.quick(30)
        self.assertEqual(self.did(), (starts, starts if stops is None else stops), self.logs[-5:])
        self.assertEqual((self.arrived.count(WORDS), self.store.inbox(self.j)), (1, []), self.logs[-5:])
        [t] = self.terminals()
        self.assertEqual(t.name, self.name)
        self.assertIsNone(self.row()["closed"])
        if stored:
            self.assertEqual(self.row()["terminal_address"], t.address)
            self.assertNotEqual(self.row()["agent_session"], self.old)
            self.assertIn(self.row()["agent_session"], t.argv)


class RotationTest(UnstoredCase):
    def test_a_rotation_that_is_stored(self):
        self.over()
        self.rotated()
        [ev] = self.store.events(type=RESUMED)
        self.assertEqual((ev.body["how"], ev.body["reason"]), ("fresh", "context_limit"))

    def test_no_answer_once_or_a_lost_one(self):
        for how, times in self.each(("down", 1), ("lost", 1), ("down", 5)):
            self.over()
            self.fault(RESUMED, how, times)
            self.rotated()
            [ev] = self.store.events(type=RESUMED)
            self.assertEqual((ev.body["how"], ev.body["reason"]), ("fresh", "context_limit"))

    def test_the_core_never_answers_or_refuses(self):
        for how, restart in self.each(("down", False), ("down", True), ("refused", False), ("refused", True)):
            self.over()
            over = self.fault(RESUMED, how)
            self.quick(4)
            if restart:
                self.restart()
            self.rotated(stored=False)
            self.assertEqual(self.store.events(type=RESUMED), [])
            over()
            self.quick()
            self.assertEqual(self.row()["terminal_address"], self.terminals()[0].address)
            self.assertEqual(self.did(), (1, 1))

    def test_a_refusal_is_logged_once(self):
        self.over()
        self.fault(RESUMED, "refused")
        self.quick(40)
        [line] = [line for line in self.logs if "409 no" in line]
        self.assertIn(self.j, line)
        self.assertIn(self.name, line)

    def test_a_refusal_that_the_store_keeps(self):
        """The core stores a refused event under its key, so the same key is never taken later."""
        self.over()
        append = self.client.append

        def kept(ev):
            if ev["type"] != RESUMED or ev["body"].get("reason") != "context_limit":
                return append(ev)
            with mock.patch.dict(fold.HANDLERS, {RESUMED: refuse}):
                return append(ev)

        def refuse(conn, ev):
            raise fold.Rejected("not now")
        self.client.append = kept
        self.quick(5)
        self.restart()
        self.rotated(stored=False)
        [ev] = self.store.events(type=RESUMED)
        self.assertEqual(ev.body["_rejected"], "not now")
        self.assertEqual(self.row()["agent_session"], self.old, "the row does not know the new agent")
        self.assertNotIn(self.old, self.reads[-5:], "but its context is what is read")

    def test_the_label_of_another_session_is_not_this_ones(self):
        self.waiting()
        [t] = self.terminals()
        t.labels.update({"roci.resumed": "S-other:rotate:1:abc", "roci.agent_session": "not-mine"})
        row = self.row()
        self.quick(10)
        self.assertEqual(self.store.events(type=RESUMED), [])
        self.assertEqual(self.row()["agent_session"], row["agent_session"])

    def test_the_events_are_read_once_for_a_stored_terminal(self):
        self.over()
        self.rotated()
        events, asked = self.client.events, []

        def counted(**kw):
            asked.append(kw.get("type"))
            return events(**kw)
        self.client.events = counted
        self.quick(20)
        self.assertEqual(asked.count(RESUMED), 0)

    def test_an_agent_that_is_slow_to_show_itself_is_waited_for_once(self):
        """The start grace counts from when its terminal was found, and does not begin again on every pass."""
        self.over()
        self.fault(RESUMED, "refused")
        self.backend.late_agent = True
        self.timeout_but_started()
        self.tick(5)
        self.tick(5)
        mem = self.runner.mem[(self.j, 1)]
        since = mem.start_since
        self.assertFalse(mem.resume_failed, "it did start")
        self.assertIsNotNone(since)
        self.tick(5)
        self.assertEqual(self.runner.mem[(self.j, 1)].start_since, since)

    def test_a_start_that_timed_out_but_started(self):
        for restart in self.each(False, True):
            self.over()
            self.timeout_but_started()
            self.quick(1)
            if restart:
                self.restart()
            self.rotated()
            self.assertEqual(self.store.list_questions(goal=self.g), [])

    def test_the_runner_stops_before_it_stores_the_new_terminal(self):
        for at in self.each("start", "store"):
            self.over()
            if at == "start":
                self.stop_at_start(started=True)
            else:
                self.stop_when(RESUMED)
            with self.assertRaises(Stopped):
                self.quick()
            self.restart()
            self.rotated()

    def test_the_runner_stops_after_it_stored_the_new_terminal(self):
        self.over()
        self.stop_after(RESUMED)
        with self.assertRaises(Stopped):
            self.quick()
        self.restart()
        self.rotated()
        self.assertEqual(len(self.store.events(type=RESUMED)), 1)

    def test_the_runner_stops_before_the_terminal_starts(self):
        """Nothing runs: the agent from before is resumed, then rotated: one terminal more."""
        self.over()
        self.stop_at_start(started=False)
        with self.assertRaises(Stopped):
            self.quick()
        self.restart()
        self.quick(30)
        self.assertEqual((self.arrived.count(WORDS), self.store.inbox(self.j), len(self.terminals())), (1, [], 1))
        self.assertLessEqual(self.did()[0], 3)      # the try that died, the resume, the rotation
        self.assertNotEqual(self.row()["agent_session"], self.old)

    def test_a_start_that_really_failed_is_tried_again(self):
        self.over()
        self.backend.fail_next_start = BackendError("hc run failed", "error")
        self.rotated(starts=2, stops=1)

    def test_a_terminal_without_the_label_is_replaced_once(self):
        """One an older runner started: the stop reaches it, and the loop ends."""
        self.over()
        self.fault(RESUMED, "down", 1)
        self.quick(1)
        [t] = self.terminals()
        for label in ("roci.resumed", "roci.agent_session"):
            t.labels.pop(label, None)
        self.restart()
        self.rotated(starts=2)

    def test_the_new_agent_is_rotated_when_it_is_over_the_cap_itself(self):
        self.over()
        self.fault(RESUMED, "down", 1)
        self.rotated()
        self.old = self.row()["agent_session"]
        self.queued.append(self.queue(self.j, WORDS + " again").seq)
        self.tick(90)               # the cap is read once a minute for the same turn
        self.quick(30)
        self.assertEqual(self.did(), (2, 2))
        self.assertNotEqual(self.row()["agent_session"], self.old)


class CrashRecoveryTest(UnstoredCase):
    """The same after a crash recovery: the row kept the address of the terminal that is gone."""

    def lost(self, how="down", times=1):
        self.old = None
        self.waiting()
        over = self.fault(RESUMED, how, times)
        self.backend.lose(self.name)
        self.backend.calls.clear()
        self.count_from_here()
        return over

    def test_the_terminal_is_kept_and_stored(self):
        for how, times in self.each(("down", 1), ("lost", 1), ("down", 5)):
            self.lost(how, times)
            self.quick(20)
            self.assertEqual(self.did(), (1, 0))
            self.assertEqual(self.row()["terminal_address"], self.terminals()[0].address)
            [ev] = self.store.events(type=RESUMED)
            self.assertEqual(ev.body["how"], "new_terminal")

    def test_a_sleep_stops_the_terminal_of_a_row_that_is_not_stored(self):
        for kind, how in self.each(("idle", "down"), ("idle", "refused"), ("context", "down"),
                                   ("context", "refused")):
            self.lost(how, 10_000)
            self.quick(1)
            agent = self.row()["agent_session"]     # resumed by id: the same agent
            self.backend.set_status(self.name, "done", turn=3)
            if kind == "context":
                self.old = agent
            else:
                self.slept(self.j, self.row())
            self.quick(20)
            self.assertIsNotNone(self.row()["closed"], self.logs[-5:])
            self.assertEqual(self.terminals(), [], "no terminal runs on for a closed session")
            self.assertEqual(self.did()[0], 1)
            self.assertEqual(len(self.store.events(type=CLOSED)), 1)

    def test_a_rotation_after_it_does_not_loop(self):
        self.lost("down", 10_000)
        self.quick(1)
        self.old = self.row()["agent_session"]
        self.backend.set_status(self.name, "done", turn=3)
        self.queued = [self.queue(self.j, WORDS).seq]
        self.rotated(starts=2, stops=1, stored=False)


if __name__ == "__main__":
    unittest.main()
