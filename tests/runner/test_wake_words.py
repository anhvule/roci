"""Queued words that begin with the worker's resume text and wake a sleeping, waiting job: they are typed at
most once, whatever fails. The terminal starts with nothing typed and the normal path types the words at
rest, storing `session.input.sent` first, so tickets 12 to 16 hold for them too. `arrived` lists what
reached a terminal, as a first message or typed."""

import unittest

from roci.backends.base import BackendError, SessionSpec
from roci.engine import talk as talk_apply
from roci.runner.client import ClientError
from roci.runner.runner import Runner
from roci.runner.session_ids import SessionIds

from .test_sleep_runner import WORDS, SleepRunnerCase
from .test_typing_outcome import Stopped

CMD = "Continue ticket X-1."
READY = CMD + " — Roci: stacked parent is ready."
SENT, TYPED, WOKE = "session.input.sent", "session.input.typed", "session.woke"


class WakeCase(SleepRunnerCase):
    wake = "fresh"

    def setUp(self):
        super().setUp()
        self.registry.worker("napper").raw["sleep"]["wake"] = self.wake
        self.arrived = []
        start, send = self.backend.start, self.backend.send

        def started(spec):
            ref = start(spec)
            if spec.first_message:
                self.arrived.append(spec.first_message)
            return ref

        def typed(ref, text, only_if=None):
            turn = send(ref, text, only_if)
            self.arrived.append(text)
            return turn
        self.backend.start, self.backend.send = started, typed

    def asleep(self, *texts, sender="owner"):
        """A waiting job whose session is asleep, then `texts` queued for it."""
        self.g, self.j, s = self.started(worker="napper")
        self.sid, self.name = s["id"], s["terminal_name"]
        self.backend.set_status(self.name, "done", turn=2)
        self.record("job.waiting", {"on": "parent"}, job=self.j)
        self.tick(5)
        self.slept(self.j, s)
        self.tick(20)
        self.assertIsNotNone(self.row()["closed"], self.logs)
        self.arrived.clear()
        self.queued = [self.queue(self.j, t, sender=sender).seq for t in texts]

    def row(self):
        return self.store.get_session(self.sid)

    def restart(self):
        n = iter(range(5000, 10_000))
        self.runner = Runner(self.client, self.registry, {"fake": self.backend}, machine=self.machine,
                             state_dir=self.tmp, clock=self.clock,
                             new_uuid=lambda: f"00000000-0000-4000-8000-{next(n):012d}",
                             log=self.logs.append, workdir_exists=lambda p: True,
                             session_ids=SessionIds(codex_db=self.codex_db, agy_db=self.agy_db))
        self.clock.advance(2)
        self.runner.start()

    def passes(self, n=8):
        """Passes 20 s apart; the agent answers what reached it and is at rest again."""
        for _ in range(n):
            self.tick(20)
            t = self.backend.find(self.name)
            if t is not None and t.status == "working":
                self.backend.set_status(t.name, "done", turn=t.turn)

    def stop_when(self, type_):
        """The runner stops when it is about to store an event of this type."""
        append = self.client.append

        def die(ev):
            if ev["type"] == type_:
                self.client.append = append
                raise Stopped
            return append(ev)
        self.client.append = die

    def refuse(self, type_, times=1, answer_lost=False):
        """The core does not answer when `type_` is stored; with `answer_lost` it did store it."""
        append, left = self.client.append, [times]

        def down(ev):
            if ev["type"] == type_ and left[0]:
                left[0] -= 1
                if answer_lost:
                    append(ev)
                raise ClientError("no answer")
            return append(ev)
        self.client.append = down

    def told(self):
        for _ in range(2):          # the same events again tell nothing new
            talk_apply.tell_unsure(self.store, self.registry, self.store.events(), self.clock())
        return [e["payload"]["text"].split("It was: ")[1]
                for e in self.store.list_effects(goal=self.g, kind="telegram.send")]

    def ends(self, *arrived, told=()):
        """`arrived` reached the agent in this order, also after a restart; `told` is what the owner hears."""
        self.passes()
        self.restart()
        self.passes()
        self.assertEqual(self.arrived, list(arrived), self.logs[-5:])
        self.assertEqual(self.told(), list(told))
        self.assertEqual(self.store.inbox(self.j), [])
        self.assertIsNone(self.row()["closed"], "the session is awake")
        self.assertEqual(self.store.get_job(self.j)["state"], "waiting")
        self.assertEqual((self.runner._open, self.runner._unsure), ({}, {}))


class Faults:
    """One fault each: typed once and nobody is told."""

    def test_no_fault(self):
        self.asleep(READY)
        self.tick(2)
        t = self.backend.find(self.name)
        self.assertEqual((t.first_message, t.sent), ("", []))
        self.assertIn("--session-id" if self.wake == "fresh" else "--resume", t.argv)
        self.ends(READY)
        [sent] = self.store.events(type=SENT)
        self.assertEqual((sent.body["input_seq"], sent.body["session"], sent.body["tracked"]),
                         (self.queued[0], self.sid, True))
        self.assertEqual([e.body["input_seq"] for e in self.store.events(type=TYPED)], self.queued)

    def test_the_core_does_not_take_an_event(self):
        for i, type_ in enumerate((SENT, WOKE, "session.resumed", TYPED)):
            for times in (1, 4):
                with self.subTest(type=type_, times=times):
                    if i or times > 1:
                        self.setUp()
                    self.asleep(READY)
                    self.refuse(type_, times)
                    self.ends(READY)

    def test_the_core_took_the_event_but_its_answer_is_lost(self):
        for i, type_ in enumerate((WOKE, "session.resumed", TYPED)):
            with self.subTest(type=type_):
                if i:
                    self.setUp()
                self.asleep(READY)
                self.refuse(type_, answer_lost=True)
                self.ends(READY)

    def test_the_runner_stops_at_an_event(self):
        for i, type_ in enumerate((WOKE, "session.resumed", SENT)):
            with self.subTest(type=type_):
                if i:
                    self.setUp()
                self.asleep(READY)
                self.stop_when(type_)
                with self.assertRaises(Stopped):
                    self.passes()
                self.restart()
                self.ends(READY)

    def test_the_runner_stops_before_and_as_the_terminal_starts(self):
        for started in (False, True):
            with self.subTest(started=started):
                if started:
                    self.setUp()
                self.asleep(READY)
                start = self.backend.start

                def die(spec, start=start, started=started):
                    self.backend.start = start
                    if started:
                        start(spec)
                    raise Stopped
                self.backend.start = die
                with self.assertRaises(Stopped):
                    self.tick(2)
                self.restart()
                self.ends(READY)

    def test_the_start_fails_or_times_out_after_it_started(self):
        for started in (False, True):
            with self.subTest(started=started):
                if started:
                    self.setUp()
                self.asleep(READY)
                start = self.backend.start

                def fail(spec, start=start, started=started):
                    self.backend.start = start
                    if started:
                        start(spec)
                    raise BackendError("hc run timed out", "timeout")
                self.backend.start = fail
                self.tick(2)
                self.assertEqual((self.arrived, len(self.store.inbox(self.j))), ([], 1))
                self.ends(READY)

    def test_the_wake_is_refused(self):
        self.asleep(READY)
        emit, left = self.runner.emit, [1]

        def refuse(type_, body, **kw):
            if type_ == WOKE and left[0]:
                left[0] = 0
                return {"type": type_, "body": {**body, "_rejected": "conflict"}}
            return emit(type_, body, **kw)
        self.runner.emit = refuse
        self.tick(2)
        self.assertIsNone(self.backend.find(self.name))
        self.ends(READY)


class FreshTest(Faults, WakeCase):
    pass


class ByIdTest(Faults, WakeCase):
    wake = "resume"


class MaybeLostTest(WakeCase):
    """Once the typing may have started the words are never typed again: the owner is told once."""

    def test_the_answer_to_sent_is_lost(self):
        """The runner did not type them, so they are queued again."""
        self.asleep(READY)
        self.refuse(SENT, answer_lost=True)
        self.ends(READY)

    def test_the_typing_fails_or_is_cut_short(self):
        for i, (error, arrived) in enumerate(((BackendError("no", "timeout"), False), (Stopped(), False),
                                              (Stopped(), True))):
            with self.subTest(error=type(error).__name__, arrived=arrived):
                if i:
                    self.setUp()
                self.asleep(READY)
                send = self.backend.send

                def fail(ref, text, only_if=None, send=send, error=error, arrived=arrived):
                    self.backend.send = send
                    if arrived:
                        send(ref, text, only_if)
                    raise error
                self.backend.send = fail
                try:
                    self.passes()
                except Stopped:
                    self.restart()
                self.ends(*([READY] if arrived else []), told=[] if arrived else [READY])

    def test_workflow_input_whose_sent_lost_its_answer_is_typed(self):
        self.asleep(READY, sender="roci")
        self.refuse(SENT, answer_lost=True)
        self.ends(READY)
        self.assertEqual(self.store.events(type="session.input.unconfirmed"), [])

    def test_nothing_is_told_while_they_only_wait(self):
        self.asleep(READY)
        self.tick(2)
        for _ in range(20):
            self.tick(60)           # the agent stays busy from its start on
        self.assertEqual((self.arrived, self.told(), len(self.store.inbox(self.j))), ([], [], 1))
        self.ends(READY)


class SeveralTest(WakeCase):
    def test_each_is_typed_once_in_order(self):
        third = CMD + " third"
        self.asleep(READY, WORDS, third)
        self.refuse(SENT)
        self.ends(READY, WORDS, third)

    def test_an_answer_behind_the_words(self):
        self.asleep(READY)
        self.queue(self.j, "Owner chose a: Yes", sender="answer:Q-1")
        self.refuse(SENT)
        self.ends(READY, "Owner chose a: Yes")

    def test_other_words_first_still_start_with_the_command(self):
        self.asleep(WORDS, READY)
        self.refuse(WOKE)           # the first terminal, with the command only, is replaced
        self.ends(CMD, CMD, WORDS, READY)

    def test_words_that_are_only_the_command(self):
        self.asleep(CMD)
        self.ends(CMD)

    def test_a_job_that_ends_right_after_the_wake(self):
        self.asleep(READY)
        self.tick(2)
        self.record("job.result", {"verdict": "ok", "summary": "x"}, job=self.j)
        self.passes()
        self.restart()
        self.passes()
        self.assertEqual((self.arrived, self.told()), ([READY], []))


class OtherRunnerTest(WakeCase):
    """What a runner of another version left behind when it stopped during a wake."""

    def left(self, first, *, woke, labels=(), body=()):
        """That runner started the terminal with `first`; `woke`: it also reopened the session."""
        s = self.row()
        ref = self.backend.start(SessionSpec(name=self.name, cwd="/", argv=["claude"], first_message=first,
                                             labels={**s["labels"], **dict(labels)}))
        if woke:
            self.record(WOKE, {"session": self.sid, "reopen": True, "reason": "x", **dict(body)}, job=self.j,
                        key=f"{self.sid}:woke:{self.queued[0]}")
            self.record("session.resumed", {"session": self.sid, "how": "fresh", "agent_session": "a",
                                            "status": "starting", "terminal_name": self.name,
                                            "terminal_address": ref.terminal_address}, job=self.j)

    def test_an_older_runner_that_handed_the_words_over(self):
        for woke in (False, True):
            with self.subTest(woke=woke):
                if woke:
                    self.setUp()
                self.asleep(READY)
                self.left(READY, woke=woke)
                t = self.backend.find(self.name)
                self.restart()
                self.ends(READY)
                self.assertIs(self.backend.find(self.name), t, "the agent at work on them is left alone")
                [sent] = self.store.events(type=SENT)
                self.assertNotIn("tracked", sent.body, "nobody is told about words from before the update")

    def test_an_older_runners_words_to_a_job_that_is_done_since(self):
        self.asleep(READY)
        self.left(READY, woke=True)
        self.record("job.result", {"verdict": "ok", "summary": "x"}, job=self.j)
        self.restart()
        self.passes()
        self.assertEqual((self.arrived, self.told(), self.store.inbox(self.j)), ([READY], [], []))

    def test_an_older_runners_core_does_not_answer(self):
        self.asleep(READY)
        self.left(READY, woke=True)
        self.refuse(SENT, 3)
        self.ends(READY)

    def test_words_behind_the_ones_an_older_runner_handed_over(self):
        self.asleep(READY, WORDS)
        self.left(READY, woke=True)
        self.restart()
        self.ends(READY, WORDS)

    def test_an_older_runner_that_typed_only_the_command(self):
        """Other words woke it: they still have to be typed."""
        self.asleep(WORDS)
        self.left(CMD, woke=True)
        self.restart()
        self.ends(CMD, WORDS)

    def test_an_older_runner_that_stopped_before_it_reopened_the_session_for_other_words(self):
        self.asleep(WORDS)
        self.left(CMD, woke=False)
        self.restart()
        self.ends(CMD, CMD, WORDS)      # as before: a new terminal, the command again, the words once

    def test_words_that_come_first_only_after_this_version_started_the_terminal(self):
        """The words the terminal was started for are withdrawn: it still holds none of the next ones."""
        self.asleep()
        self.record("session.input.queued", {"job": self.j, "text": WORDS, "from": "roci", "only_at": "build"},
                    job=self.j)
        self.queue(self.j, READY)
        self.stop_when(WOKE)
        with self.assertRaises(Stopped):
            self.tick(2)
        self.record("goal.step", {"from": "build", "to": "review"}, goal=self.g)
        self.assertEqual(self.store.get_goal(self.g)["step"], "review")
        self.restart()
        self.ends(CMD, READY)

    def test_the_command_is_the_one_of_the_sessions_agent(self):
        self.asleep(READY)
        self.left(READY, woke=True)
        self.restart()
        asked, job_worker = [], self.runner._job_worker

        def worker_of(job, agent=None):
            asked.append(agent)
            return job_worker(job, agent)
        self.runner._job_worker = worker_of
        self.passes()
        self.assertNotIn(None, asked)
        self.assertEqual(self.arrived, [READY])

    def test_an_old_terminal_that_was_never_closed_holds_no_words(self):
        """The same address as before the sleep: nobody started it for these words."""
        self.asleep(READY)
        self.left("", woke=False)
        t = self.backend.find(self.name)
        self.backend.move(self.name, self.row()["terminal_address"])
        self.ends(READY)
        self.assertIsNot(self.backend.find(self.name), t)

    def test_a_wake_of_this_version_is_told_apart(self):
        self.asleep(READY)
        self.tick(2)
        [woke] = self.store.events(type=WOKE)
        self.assertIs(woke.body["typed"], False)
        self.assertIn("roci.wake", self.backend.find(self.name).labels)


class NoRestStatusTest(WakeCase):
    def test_a_backend_without_a_rest_status_gets_the_command_first(self):
        """It types words only once the worker reported something, so an empty agent would wait for ever."""
        self.asleep(READY)
        self.backend.rest_status = False
        self.tick(2)
        self.tick(20)
        self.assertEqual(self.arrived, [CMD])
        self.record("job.progress", {"text": "reloaded"}, job=self.j, actor=f"worker:{self.j}", source="cli")
        self.tick(20)
        self.tick(20)
        self.assertEqual(self.arrived, [CMD, READY])


if __name__ == "__main__":
    unittest.main()
