"""A sleep or wake event is stored before the terminal changes (`SessionSleeper.tend_asleep` and
`maybe_rotate_context`): whatever the core does with it, no pass starts or stops a terminal again and
again, and words are typed once. `did` counts what the runner did to terminals."""

import unittest

from roci.backends.base import BackendError, SessionSpec
from roci.runner.client import ClientError

from .test_sleep_runner import WORDS
from .test_sleeping import SID, SleeperCase
from .test_typing_outcome import Stopped
from .test_wake_words import CMD, READY, WakeCase

SLEPT, WOKE, CLOSED, RESUMED = "session.slept", "session.woke", "session.closed", "session.resumed"
EVER = 10_000


class OrderCase(WakeCase):
    def fault(self, type_, how, times=EVER):
        """What the core does with the next `times` events of this type: it refuses them, does not
        answer, or stores them and its answer is lost. Returns the function that ends it."""
        append, left = self.client.append, [times]

        def faulty(ev):
            if ev["type"] != type_ or not left[0]:
                return append(ev)
            left[0] -= 1
            if how == "refused":
                return {**ev, "body": {**ev["body"], "_rejected": "409 no"}}
            if how == "lost":
                append(ev)
            raise ClientError("the core does not answer")
        self.client.append = faulty
        return lambda: left.__setitem__(0, 0)

    def stop_after(self, type_):
        """The runner stops right after the core stored an event of this type."""
        append = self.client.append

        def die(ev):
            out = append(ev)
            if ev["type"] == type_:
                self.client.append = append
                raise Stopped
            return out
        self.client.append = die

    def did(self):
        return tuple(sum(c[0] == k for c in self.backend.calls) - self.before[k] for k in ("start", "stop"))

    def count_from_here(self):
        self.before = {k: sum(c[0] == k for c in self.backend.calls) for k in ("start", "stop")}

    def quick(self, n=10):
        """Passes 5 s apart, so most of them are no sleep pass."""
        for _ in range(n):
            self.tick(5)
            t = self.backend.find(self.name)
            if t is not None and t.agent and t.status == "working":
                self.backend.set_status(t.name, "done", turn=t.turn)

    def each(self, *cases):
        """The cases of one test, each on a new store."""
        for i, case in enumerate(cases):
            if i:
                self.setUp()
            self.logs.append(f"case: {case}")
            yield case


class WakeTest(OrderCase):
    def asleep(self, *texts, **kw):
        super().asleep(*texts, **kw)
        self.count_from_here()

    def woken(self):
        return self.store.events(type=WOKE)

    def test_no_terminal_while_the_core_does_not_take_the_wake(self):
        for how, text in self.each(("refused", READY), ("refused", WORDS), ("down", READY), ("down", WORDS)):
            self.asleep(text)
            over = self.fault(WOKE, how)
            self.quick()
            self.assertEqual((self.did(), self.arrived, len(self.store.inbox(self.j))), ((0, 0), [], 1))
            self.assertIsNotNone(self.row()["closed"], "still asleep")
            over()
            self.ends(*([READY] if text == READY else [CMD, WORDS]))
            self.assertEqual((self.did(), len(self.woken())), ((1, 0), 1))

    def test_a_refused_wake_is_logged_once(self):
        self.asleep(READY)
        self.fault(WOKE, "refused")
        self.quick()
        [line] = [line for line in self.logs if "409 no" in line]
        self.assertIn(self.j, line)
        self.assertIn(self.name, line)

    def test_no_answer_once_or_a_lost_one_starts_one_terminal(self):
        for how, times in self.each(("down", 1), ("lost", 1), ("lost", EVER)):
            self.asleep(READY)
            self.fault(WOKE, how, times)
            self.ends(READY)
            self.assertEqual((self.did(), len(self.woken())), ((1, 0), 1))

    def test_the_runner_stops_between_the_wake_and_the_terminal(self):
        for wake, text in self.each(("fresh", READY), ("fresh", WORDS), ("resume", READY)):
            self.registry.worker("napper").raw["sleep"]["wake"] = wake
            self.asleep(text)
            self.stop_after(WOKE)
            with self.assertRaises(Stopped):
                self.quick()
            self.assertEqual(self.did(), (0, 0))
            self.restart()
            self.assertIn("--session-id" if wake == "fresh" else "--resume", self.backend.find(self.name).argv)
            self.ends(*([READY] if text == READY else [CMD, WORDS]))
            self.assertEqual((self.did(), len(self.woken())), ((1, 0), 1))

    def test_a_start_that_fails_after_the_wake_is_tried_again(self):
        for restart, text in self.each((False, READY), (True, READY), (False, WORDS)):
            self.asleep(text)
            start, fails = self.backend.start, [5]

            def fail(spec, start=start, fails=fails):
                if fails[0]:
                    fails[0] -= 1
                    raise BackendError("hc run failed", "error")
                return start(spec)
            self.backend.start = fail
            self.quick(3)
            self.assertEqual((self.arrived, len(self.woken()), len(self.store.inbox(self.j))), ([], 1, 1))
            if restart:
                self.restart()
            self.quick(4)
            self.ends(*([READY] if text == READY else [CMD, WORDS]))
            self.assertEqual((self.did(), len(self.woken())), ((1, 0), 1))
            self.assertEqual(self.store.list_questions(goal=self.g), [], "no manager or owner is asked")

    def test_a_terminal_that_started_although_the_start_failed_is_kept(self):
        for restart in self.each(False, True):
            self.asleep(READY)
            start = self.backend.start

            def fail(spec, start=start, restart=restart):
                self.backend.start = start
                self.backend.late_agent = True
                start(spec)
                raise Stopped if restart else BackendError("hc run timed out", "timeout")
            self.backend.start = fail
            if restart:
                with self.assertRaises(Stopped):
                    self.tick(2)
                self.restart()
            self.quick(8)               # its agent takes a while to show itself
            self.assertEqual((self.did(), self.arrived), ((1, 0), []))
            self.assertEqual([c for c in self.backend.calls if c[0] == "send_line"], [], "nothing goes into it")
            self.backend.report(self.name, "idle")
            self.ends(READY)
            self.assertEqual(self.did(), (1, 0))
            [woke], [resumed] = self.store.events(type=WOKE), self.store.events(type=RESUMED)
            self.assertEqual(resumed.key, f"{woke.key}:resumed", "the same one from every runner")

    def test_a_kept_terminal_is_not_measured_by_the_agent_before_the_sleep(self):
        """That agent was over the context cap; with its id the new terminal would be replaced at once."""
        for how in self.each("no answer", "timeout", "stop"):
            self.asleep(READY)
            old = self.row()["agent_session"]
            self.registry.worker("napper").raw["sleep"]["max_context_tokens"] = 100

            def read(host, agent, cwd, old=old):
                return 500 if agent == old else 1
            self.runner.context_reader = read
            start = self.backend.start

            def fail(spec, start=start, how=how):
                self.backend.start = start
                start(spec)
                raise Stopped if how == "stop" else BackendError("hc run timed out", "timeout")
            if how == "no answer":
                self.fault(RESUMED, "down", 1)
            else:
                self.backend.start = fail
            try:
                self.tick(2)
            except Stopped:
                self.restart()
                self.runner.context_reader = read
            self.passes()
            self.assertEqual((self.did(), self.arrived), ((1, 0), [READY]), self.logs[-5:])
            row = self.row()
            self.assertEqual((row["agent_session"], row["terminal_address"]),
                             (None, self.backend.find(self.name).address))

    def test_a_kept_terminal_whose_resume_the_core_refuses_still_gets_the_words(self):
        self.asleep(READY)
        self.fault(RESUMED, "refused")
        self.ends(READY)
        self.assertEqual(self.did(), (1, 0))

    def test_each_wake_stores_its_own_agent(self):
        """Also after a restart, when the runner counts its resumes from the start again."""
        self.asleep(READY)
        self.passes()
        first = self.row()["agent_session"]
        self.slept(self.j, self.row())
        self.passes(2)
        self.assertIsNotNone(self.row()["closed"])
        self.restart()
        self.queue(self.j, WORDS)
        self.ends(READY, CMD, WORDS)
        self.assertEqual((self.did(), len(self.store.events(type=RESUMED))), ((2, 1), 2))
        self.assertNotEqual(self.row()["agent_session"], first)
        self.assertIn(self.row()["agent_session"], self.backend.find(self.name).argv)

    def test_a_kept_terminal_with_the_address_of_the_closed_one(self):
        """A backend may give an address again: the label tells that a wake started it."""
        self.asleep(READY)
        self.stop_when(RESUMED)
        with self.assertRaises(Stopped):
            self.tick(2)
        self.backend.move(self.name, self.row()["terminal_address"])
        self.restart()
        self.ends(READY)
        self.assertEqual(self.did(), (1, 0))

    def test_a_terminal_from_before_the_sleep_is_replaced(self):
        """It was never closed, and the runner stops before it starts the new one."""
        self.asleep(READY)
        s = self.row()
        self.backend.start(SessionSpec(name=self.name, cwd="/", argv=["old"], first_message="",
                                       labels=dict(s["labels"])))
        self.backend.move(self.name, s["terminal_address"])
        self.count_from_here()
        self.stop_after(WOKE)
        with self.assertRaises(Stopped):
            self.tick(2)
        self.restart()
        self.ends(READY)
        self.assertEqual(self.did(), (1, 1))
        self.assertNotEqual(self.backend.find(self.name).argv, ["old"])

    def test_the_runner_stops_in_a_later_wake(self):
        """The `session.resumed` of the wake before is not taken for this one's."""
        self.asleep(READY)
        self.passes()
        self.slept(self.j, self.row())
        self.passes(2)
        self.queue(self.j, READY + " Again.")
        self.stop_after(WOKE)
        with self.assertRaises(Stopped):
            self.tick(2)
        self.restart()
        self.ends(READY, READY + " Again.")
        self.assertEqual(self.did(), (2, 1))

    def test_words_withdrawn_before_the_terminal_started(self):
        self.asleep(READY)
        self.stop_after(WOKE)
        with self.assertRaises(Stopped):
            self.tick(2)
        self.record("session.input.withdrawn", {"job": self.j, "input_seq": self.queued[0], "reason": "x"},
                    job=self.j)
        self.restart()
        self.quick()
        self.assertEqual((self.did(), self.arrived), ((0, 0), []), "the job only waits")
        self.queue(self.j, WORDS)
        self.ends(CMD, WORDS)
        self.assertEqual(self.did(), (1, 0))

    def test_other_words_come_first_after_a_stop_at_the_wake(self):
        """Nothing was started for the words that are withdrawn since: the next ones wake it, alone."""
        self.asleep()
        self.record("session.input.queued", {"job": self.j, "text": WORDS, "from": "roci", "only_at": "build"},
                    job=self.j)
        self.queue(self.j, READY)
        self.stop_when(WOKE)
        with self.assertRaises(Stopped):
            self.tick(2)
        self.record("goal.step", {"from": "build", "to": "review"}, goal=self.g)
        self.restart()
        self.ends(READY)

    def test_an_older_runners_wake_whose_terminal_is_gone(self):
        """It had typed the words, but stored neither `session.resumed` nor `session.input.sent`: they are
        not typed again."""
        self.asleep(READY)
        self.arrived.append(READY)
        self.record(WOKE, {"session": self.sid, "reopen": True, "reason": "x"}, job=self.j,
                    key=f"{self.sid}:woke:{self.queued[0]}")
        self.restart()
        self.ends(READY, CMD)
        self.assertEqual(self.did(), (1, 0))

    def test_a_crash_after_the_wake_is_recovered_as_before(self):
        for seen in self.each(True, False):
            self.asleep(READY)
            self.passes(3 if seen else 0)
            if not seen:
                self.tick(2)
            self.backend.lose(self.name)
            self.passes()
            self.assertIsNotNone(self.backend.find(self.name))
            self.assertEqual((self.did()[0], self.arrived.count(READY)), (2, 1))


class ContextCapTest(OrderCase):
    def setUp(self):
        super().setUp()
        self.registry.worker("napper").raw["sleep"]["max_context_tokens"] = 100
        self.tokens = 500
        self.runner.context_reader = lambda *a: self.tokens

    def restart(self):
        super().restart()
        self.runner.context_reader = lambda *a: self.tokens

    def waiting(self):
        """A job that waits quietly, its session at rest and over the cap."""
        self.g, self.j, s = self.started(worker="napper")
        self.sid, self.name = s["id"], s["terminal_name"]
        self.backend.set_status(self.name, "done", turn=2)
        self.record("job.waiting", {"on": "parent"}, job=self.j)
        self.arrived.clear()
        self.count_from_here()
        self.queued = []

    def closes(self):
        """The session ends asleep with its terminal closed once and none started; words wake it once."""
        self.quick()
        self.assertEqual((self.did(), self.arrived), ((0, 1), []), self.logs[-5:])
        self.assertIsNotNone(self.row()["closed"])
        self.assertIsNone(self.backend.find(self.name))
        self.assertEqual((len(self.store.events(type=SLEPT)), len(self.store.events(type=CLOSED))), (1, 1))
        self.tokens = 1
        self.queue(self.j, READY)
        self.ends(READY)
        self.assertEqual(self.did(), (1, 1))

    def test_the_mark_is_stored_before_the_terminal_stops(self):
        self.waiting()
        stop, marks = self.backend.stop, []

        def stopped(ref):
            marks.append(len(self.store.events(type=SLEPT)))
            return stop(ref)
        self.backend.stop = stopped
        self.closes()
        self.assertEqual(marks, [1])

    def test_no_terminal_stops_while_the_core_does_not_take_the_mark(self):
        for how in self.each("refused", "down"):
            self.waiting()
            t = self.backend.find(self.name)
            over = self.fault(SLEPT, how)
            self.quick(30)
            self.assertEqual(self.did(), (0, 0))
            self.assertIs(self.backend.find(self.name), t)
            self.assertIsNone(self.row()["closed"])
            over()
            self.quick(15)
            self.closes()

    def test_a_refused_mark_is_logged_once(self):
        self.waiting()
        self.fault(SLEPT, "refused")
        self.quick(40)
        [line] = [line for line in self.logs if "409 no" in line]
        self.assertIn(self.j, line)
        self.assertIn(self.name, line)

    def test_a_refused_mark_is_tried_again_once_a_minute(self):
        self.waiting()
        append, tries = self.client.append, []

        def refuse(ev):
            if ev["type"] != SLEPT:
                return append(ev)
            tries.append(self.clock())
            return {**ev, "body": {**ev["body"], "_rejected": "409 no"}}
        self.client.append = refuse
        self.quick(36)                  # three minutes
        self.assertIn(len(tries), (3, 4))

    def test_words_during_a_refusal_are_typed_once(self):
        self.waiting()
        self.fault(SLEPT, "refused")
        self.quick()
        self.tokens = 1
        self.queue(self.j, READY)
        self.ends(READY)
        self.assertEqual(self.did(), (0, 0))

    def test_no_answer_once_or_a_lost_one(self):
        for how, times in self.each(("down", 1), ("lost", 1), ("lost", EVER)):
            self.waiting()
            self.fault(SLEPT, how, times)
            self.quick(15)
            self.closes()

    def test_the_runner_stops_at_each_point(self):
        """After the mark, and after the terminal stopped: closed later, and never taken for a crash."""
        for at in self.each(SLEPT, "stop", CLOSED):
            self.waiting()
            if at == "stop":
                stop = self.backend.stop

                def die(ref, stop=stop):
                    self.backend.stop = stop
                    raise Stopped
                self.backend.stop = die
            elif at == SLEPT:
                self.stop_after(SLEPT)
            else:
                self.stop_when(CLOSED)
            with self.assertRaises(Stopped):
                self.quick()
            self.restart()
            self.closes()

    def test_the_core_does_not_answer_when_the_session_is_closed(self):
        for how, times in self.each(("down", 1), ("down", 6), ("lost", 1)):
            self.waiting()
            self.fault(CLOSED, how, times)
            self.quick(20)
            self.closes()

    def test_words_that_come_after_the_terminal_stopped(self):
        """They wake it like any sleeping session: one terminal, no command before them."""
        self.waiting()
        self.fault(CLOSED, "down", 1)
        self.tick(5)
        self.assertEqual((self.did(), self.row()["closed"]), ((0, 1), None))
        self.tokens = 1
        self.queue(self.j, READY)
        self.ends(READY)
        self.assertEqual(self.did(), (1, 1))

    def test_a_stop_that_fails_is_tried_again(self):
        self.waiting()
        stop, fails = self.backend.stop, [3]

        def fail(ref):
            if fails[0]:
                fails[0] -= 1
                raise BackendError("hc stop timed out", "timeout")
            return stop(ref)
        self.backend.stop = fail
        self.quick(20)
        self.closes()


class CancelTest(OrderCase):
    def test_a_refused_cancel_keeps_the_mark(self):
        """The core still has the session asleep, so it is closed once the agent is at rest again."""
        self.g, self.j, s = self.started(worker="napper")
        self.sid, self.name = s["id"], s["terminal_name"]
        self.record("job.waiting", {"on": "parent"}, job=self.j)
        self.count_from_here()
        self.slept(self.j, s)
        self.fault(WOKE, "refused")
        for _ in range(3):
            self.tick(20)               # the agent is busy
        self.assertEqual((self.did(), self.row()["closed"]), ((0, 0), None))
        self.quick()
        self.assertEqual(self.did(), (0, 1))
        self.assertIsNotNone(self.row()["closed"])


    def test_a_terminal_that_dies_in_its_work_is_recovered(self):
        """The agent got words, or went on by itself, after the mark; then its terminal died before the sleep pass
        saw that. It did not go to sleep: it is started again, also by a runner that did not see the crash. Once
        that agent is at rest too it may sleep."""
        for how, restart, late in self.each(*((h, r, w) for h in ("typed", "typed and seen", "by itself")
                                              for r in (0, 1) for w in (0, 1))):
            self.waits()
            self.slept(self.j, self.row())
            if how != "by itself":
                self.queue(self.j, WORDS)
                self.tick(3)
                self.assertEqual(self.arrived, [WORDS])
            if how != "typed":
                self.backend.set_status(self.name, "working", turn=3)
                self.tick(3)
            self.assertEqual(self.store.events(type=WOKE), [], "the sleep pass did not run in between")
            self.backend.lose(self.name)
            self.arrived.clear()
            if late:
                self.clock.advance(20)      # the sleep pass is due, and comes before the job's own
            if restart:
                self.restart()
            self.tick(3)
            self.assertEqual(self.did()[0], 1, "on the next pass")
            self.quick(20)
            self.assertEqual((self.did()[0], self.arrived), (1, [CMD]), self.logs[-5:])

    def test_the_sleep_pass_leaves_a_crash_to_the_runner(self):
        """The job's own pass did not get to it, so the sleep pass sees the missing terminal first."""
        self.waits()
        self.slept(self.j, self.row())
        self.queue(self.j, WORDS)
        self.tick(3)
        self.backend.lose(self.name)
        self.runner.sleeping._sleep_at = None       # due
        self.runner.sleeping.tend_sleep()
        [woke] = self.store.events(type=WOKE)
        self.assertIn("at work", woke.body["reason"])
        self.assertIsNone(self.row()["closed"])
        self.quick(20)
        self.assertEqual(self.did(), (1, 0))

    def test_a_terminal_that_dies_at_rest_stays_asleep(self):
        """Also when words were typed after the mark and the agent was seen at rest again after them."""
        for words in self.each(False, True):
            self.waits()
            self.slept(self.j, self.row())
            if words:
                self.queue(self.j, WORDS)
                self.tick(3)
                self.backend.set_status(self.name, "done", turn=3)
                self.tick(3)
            self.backend.lose(self.name)
            self.quick(20)
            self.assertEqual(self.did()[0], 0)
            self.assertIsNotNone(self.row()["closed"])

    def test_a_refused_close_is_tried_again(self):
        self.waits()
        self.slept(self.j, self.row())
        over = self.fault(CLOSED, "refused")
        self.quick(20)
        self.assertEqual((self.did(), self.row()["closed"]), ((0, 1), None))
        self.assertEqual(len([line for line in self.logs if "409 no" in line]), 1)
        self.assertEqual([line for line in self.logs if "terminal closed" in line], [])
        over()
        self.quick()
        self.assertIsNotNone(self.row()["closed"])
        self.queue(self.j, READY)
        self.ends(READY)
        self.assertEqual(self.did(), (1, 1))

    def waits(self):
        self.g, self.j, s = self.started(worker="napper")
        self.sid, self.name = s["id"], s["terminal_name"]
        self.backend.set_status(self.name, "done", turn=2)
        self.record("job.waiting", {"on": "parent"}, job=self.j)
        self.tick(20)                   # a sleep pass: the next one is 15 s away
        self.arrived.clear()
        self.count_from_here()


class WakingTest(SleeperCase):
    def test_only_a_reopened_session_with_no_sign_of_its_terminal_is_waking(self):
        def waking(status="starting", closed=None):
            return self.sleeper.waking(self.client.job, dict(self.client.session, status=status, closed=closed))

        self.assertIsNone(waking(), "it never slept")
        self.slept()
        self.client.add(WOKE, {"session": SID})
        self.assertIsNone(waking(), "a sleep that was cancelled")
        self.client.add(WOKE, {"session": SID, "reopen": True, "_rejected": "no"})
        self.assertIsNone(waking(), "the core did not take it")
        woke = self.client.add(WOKE, {"session": SID, "reopen": True})
        self.assertIs(waking(), woke)
        self.assertIsNone(waking(closed="2026-11-22T10:00:00Z"))
        for status in ("working", "done", "gone"):
            self.assertIsNone(waking(status), "its terminal was seen: a crash since is a crash")
        self.client.add(RESUMED, {"session": SID})
        self.assertIsNone(waking())


if __name__ == "__main__":
    unittest.main()
