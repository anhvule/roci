"""`InputDelivery` (`roci.runner.delivery`) called directly: no `Runner`, no store. What the runner does with it,
pass by pass, is in `test_typing_outcome.py`, `test_untyped_words.py`, `test_run_unsure.py`, `test_done_unsure.py`,
`test_talk_unsure.py`, `test_wake_limit.py` and `test_done_no_rest.py`."""

import unittest

from roci import ids
from roci.backends.base import BackendError, SessionSpec
from roci.backends.fake import FakeBackend
from roci.runner.client import ClientError
from roci.runner.delivery import NO_OUTCOME, InputDelivery

from ._util import QUEUED, SENT, T0, TYPED, UNCONFIRMED, UNSURE, Worlds

GOAL, JOB, SID, NAME = "G-1", "J-1", "S-1", "term-1"
SESSION = {"id": SID, "terminal_name": NAME}
WITHDRAWN = "session.input.withdrawn"


class Core:
    """The events, the inbox and the jobs that the class reads."""

    def __init__(self):
        self.stored, self.words, self.jobs = [], [], {JOB: {"id": JOB, "goal": GOAL, "mode": "run", "state": "running",
                                                            "attempt": 1}}

    def events(self, goal=None, type=None, all_pages=False):
        return [e for e in self.stored if type in (None, e["type"])]

    def inbox(self, jid):
        return list(self.words)

    def get_job(self, jid):
        return self.jobs.get(jid)


class Host:
    """All that `InputDelivery` needs of a runner. `faults`: event type -> what the core does with it: "down" (no
    answer), "lost" (stored, no answer) or "refused"."""

    source, owner_actor, resume_wait_s = "runner:m1", "owner", 60

    def __init__(self):
        self.client, self.now, self.logs, self.faults = Core(), T0, [], {}
        self.log = self.logs.append

    def clock(self):
        return self.now

    def emit(self, type_, body, *, job=None, key=None):
        ev = {"seq": 100 + len(self.client.stored), "type": type_, "body": body, "job": job, "goal": GOAL, "key": key,
              "source": self.source, "ts": self.now}
        how = self.faults.get(type_)
        if how == "refused":
            return {**ev, "body": {**body, "_rejected": "no"}}
        if how != "down":
            self.client.stored.append(ev)
        if how:
            raise ClientError("no answer")
        return ev


class DeliveryCase(Worlds):
    def setUp(self):
        self.host = Host()
        self.core = self.host.client
        self.delivery = InputDelivery(self.host)
        self.backend = FakeBackend("m1")
        self.ref = self.backend.start(SessionSpec(name=NAME, cwd="/", argv=["claude"], first_message="",
                                                  labels={"roci.job": JOB}, env={}, space=None, keep=True))
        self.terminal = self.backend.find(NAME)
        self.backend.set_status(NAME, "idle", turn=1)

    def type(self, seq=7, text="check CI", sender="owner", nudged=False, **item):
        """Whether the input was typed."""
        return self.delivery.type_input(self.core.jobs[JOB], self.backend, self.ref, self.backend.info(self.ref),
                                        {"seq": seq, "text": text, "sender": sender, **item}, SESSION, nudged=nudged)

    def fails(self, kind="timeout"):
        """The next typing fails."""
        send = self.backend.send

        def fail(ref, text, only_if=None):
            self.backend.send = send
            raise BackendError("no", kind)
        self.backend.send = fail

    def job(self, **kw):
        self.core.jobs[JOB].update(kw)

    def later(self, seconds):
        self.host.now = ids.add_seconds(self.host.now, seconds)

    def seen(self, status, turn):
        """The agent is seen at work, or on a later turn."""
        self.host.emit("session.status", {"session": SID, "status": status, "turn": turn}, job=JOB)

    def types(self):
        return [e["type"] for e in self.core.stored]

    def got(self, type_):
        return [e for e in self.core.stored if e["type"] == type_]

    def bodies(self, type_):
        return [e["body"] for e in self.got(type_)]

    def settled(self):
        d = self.delivery
        self.assertEqual((d.open, d.unsure, d.untyped, d.outbox, d.no_sign, d.untold), ({}, {}, {}, {}, set(), {}))


class TypeTests(DeliveryCase):
    def test_sent_is_stored_before_the_words_are_typed_and_the_outcome_after(self):
        send, before = self.backend.send, []
        self.backend.send = lambda *a, **kw: (before.extend(self.types()), send(*a, **kw))[1]
        self.assertTrue(self.type())
        self.assertEqual((before, self.terminal.sent), ([SENT], ["check CI"]))
        [sent], [typed] = self.got(SENT), self.got(TYPED)
        self.assertEqual((sent["body"], sent["key"]), ({"job": JOB, "input_seq": 7, "turn": 1, "session": SID,
                                                        "nudged": False, "tracked": True}, "inbox:7:sent"))
        self.assertEqual((typed["body"], typed["key"]), ({"job": JOB, "input_seq": 7}, "inbox:7:typed"))
        self.settled()

    def test_only_words_into_an_active_run_job_say_whether_a_nudge_is_unanswered(self):
        for kw, nudged in (({}, True), ({"mode": "talk"}, None), ({"state": "done"}, None)):
            with self.case(**kw):
                self.job(**kw)
                self.type(nudged=True)
                self.assertIs(self.bodies(SENT)[0].get("nudged"), nudged)

    def test_an_agent_that_turned_busy_gets_nothing(self):
        info = self.backend.info(self.ref)
        info.status = "done"
        self.backend.set_status(NAME, "working")
        self.assertFalse(self.delivery.type_input(self.core.jobs[JOB], self.backend, self.ref, info,
                                                  {"seq": 7, "text": "check CI"}, SESSION))
        self.assertEqual((self.types(), self.terminal.sent), ([], []))
        self.assertEqual(self.host.logs, [f"{JOB}: input 7 waits: the agent is no longer at rest"])

    def test_words_whose_sent_is_refused_are_not_typed(self):
        self.host.faults[SENT] = "refused"
        self.assertFalse(self.type())
        self.assertEqual((self.types(), self.terminal.sent), ([], []))
        self.settled()

    def test_words_the_terminal_did_not_take_are_queued_again_as_they_were(self):
        self.fails("status_mismatch")
        self.assertFalse(self.type(order=3, body={"only_at": "build", "job": "J-0"}))
        [again] = self.got(QUEUED)
        self.assertEqual((again["body"], again["key"]), (
            {"only_at": "build", "job": JOB, "text": "check CI", "from": "owner", "order": 3}, "inbox:7:again"))
        self.settled()

    def test_an_outcome_the_core_does_not_take_is_stored_on_a_later_pass(self):
        self.host.faults[TYPED] = "down"
        self.assertTrue(self.type())
        self.delivery.store_outcomes()
        self.assertEqual(self.types(), [SENT])
        self.host.faults.clear()
        self.delivery.store_outcomes()
        self.delivery.store_outcomes()
        self.assertEqual(self.types(), [SENT, TYPED])
        self.settled()


class UntypedTests(DeliveryCase):
    """The answer to `sent` is lost, so nothing is typed."""

    def lose(self, sender="owner"):
        self.host.faults.update({SENT: "lost", QUEUED: "down"})
        self.assertFalse(self.type(sender=sender))
        self.host.faults.clear()
        self.assertEqual(self.terminal.sent, [])

    def test_they_are_queued_again_and_hold_back_the_others_until_then(self):
        self.lose()
        self.assertTrue(self.delivery.held_back(JOB, []))
        self.assertFalse(self.delivery.held_back(JOB, [{"seq": 7}]), "it still waits in the inbox")
        self.assertFalse(self.delivery.held_back("J-2", []))
        self.delivery.store_outcomes()
        self.assertEqual([e["key"] for e in self.got(QUEUED)], ["inbox:7:again"])
        self.assertFalse(self.delivery.held_back(JOB, []))
        self.delivery.settle()
        self.settled()

    def test_a_second_queueing_the_core_does_not_take_holds_back_too(self):
        self.fails("status_mismatch")
        self.host.faults[QUEUED] = "down"
        self.type()
        self.assertTrue(self.delivery.held_back(JOB, []))
        self.assertFalse(self.delivery.held_back("J-2", []))

    def test_words_that_are_still_in_the_inbox_are_left_there(self):
        self.core.words = [{"seq": 7}]
        self.host.faults[SENT] = "down"
        self.type()
        self.host.faults.clear()
        self.delivery.store_outcomes()
        self.assertEqual(self.types(), [])
        self.assertTrue(self.type())
        self.settled()

    def test_his_words_to_a_job_that_is_over_are_told_after_the_start_grace(self):
        for mode, state, sender, told in (("run", "cancelled", "owner", True), ("run", "lost", "you", True),
                                          ("run", "lost", "roci", False), ("run", "done", "owner", False),
                                          ("run", "lost", "answer:Q-1", False), ("talk", "lost", "roci", True),
                                          ("talk", "lost", "owner", False), ("talk", "cancelled", "owner", True)):
            with self.case(mode=mode, state=state, sender=sender):
                self.job(mode=mode)
                self.lose(sender)
                self.job(state=state)
                for _ in range(4):
                    self.delivery.store_outcomes()
                    self.seen("working", 2)         # no sign: they were never typed
                    self.delivery.settle()
                    self.later(31)
                self.delivery.settle()
                self.assertEqual((len(self.got(UNCONFIRMED)), len(self.got(QUEUED))), (1, 0) if told else (0, 1))
                self.later(61)
                self.delivery.settle()
                self.settled()


    def test_a_retry_after_that_wait_does_not_wait_again(self):
        self.lose()
        self.job(state="lost")
        for _ in range(3):
            self.delivery.store_outcomes()
            self.later(31)
        self.assertEqual(list(self.delivery.open), [7])
        self.job(state="running")
        self.delivery.settle()
        self.assertEqual(len(self.got(UNSURE)), 1)

    def test_input_that_is_typed_after_all_is_no_longer_open(self):
        self.fails()
        self.host.faults["job.progress"] = "down"
        self.type()
        self.host.faults.clear()
        self.assertEqual(list(self.delivery.open), [7])
        self.backend.set_status(NAME, "idle", turn=1)
        self.assertTrue(self.type())
        self.settled()


class UnsureTests(DeliveryCase):
    def test_an_active_run_job_gets_a_note_and_the_event(self):
        self.fails()
        self.assertFalse(self.type())
        [note], [unsure] = self.got("job.progress"), self.got(UNSURE)
        self.assertEqual((note["body"]["text"], note["key"]), (
            "Queued input 7 may not have reached the agent: typing it failed (timeout).", "inbox:7:unsure"))
        self.assertEqual((unsure["body"], unsure["key"]), (
            {"job": JOB, "input_seq": 7, "turn": 1, "session": SID, "error": "timeout"}, "inbox:7:unsure:done"))

    def test_a_talk_job_gets_the_note_and_a_done_job_the_event(self):
        for kw, types in (({"mode": "talk"}, ["job.progress"]), ({"state": "done"}, [UNSURE])):
            with self.case(**kw):
                self.job(**kw)
                self.fails()
                self.type()
                self.assertEqual(self.types()[1:], types)
                self.assertEqual(self.delivery.unsure_of(self.core.jobs[JOB]), ([7], 1, self.host.now))

    def test_it_is_unconfirmed_after_the_start_grace_unless_the_agent_was_seen_to_act(self):
        for sign in (None, ("working", 1), ("idle", 2), ("idle", 1)):
            with self.case(sign=sign):
                self.fails()
                self.type()
                if sign:
                    self.seen(*sign)
                self.later(59)
                self.delivery.settle()
                self.assertEqual((self.bodies(UNCONFIRMED), list(self.delivery.unsure)), ([], [7]))
                self.later(1)
                self.delivery.settle()
                self.assertEqual(len(self.got(UNCONFIRMED)), 0 if sign in (("working", 1), ("idle", 2)) else 1)
                self.settled()

    def test_the_jobs_to_skip_wait(self):
        self.fails()
        self.type()
        self.later(60)
        self.delivery.settle(skip={JOB})
        self.assertEqual(self.got(UNCONFIRMED), [])
        self.delivery.settle(skip={"J-2"})
        self.assertEqual(len(self.got(UNCONFIRMED)), 1)

    def test_a_failure_the_core_does_not_take_stays_open_with_its_error(self):
        self.fails()
        self.host.faults["job.progress"] = "down"
        self.type()
        self.host.faults.clear()
        self.delivery.settle()
        self.assertEqual(self.got(UNSURE), [])
        self.later(60)
        self.delivery.settle()
        self.assertEqual(self.bodies(UNSURE)[0]["error"], "timeout")
        self.assertEqual(len(self.got(UNCONFIRMED)), 1, "that was the wait")
        self.settled()

    def test_an_unsure_whose_answer_was_lost_is_followed_up(self):
        self.fails()
        self.host.faults[UNSURE] = "lost"
        self.type()
        self.host.faults.clear()
        for _ in range(3):
            self.later(31)
            self.delivery.settle()
        self.assertEqual((len(self.got(UNSURE)), len(self.got(UNCONFIRMED))), (1, 1))
        self.settled()


class NudgeTests(DeliveryCase):
    def test_the_last_look_does_not_wait(self):
        self.fails()
        self.type()
        self.assertEqual(self.delivery.last_look("J-2"), set())
        self.assertEqual(self.got(UNCONFIRMED), [])
        self.assertEqual(self.delivery.last_look(JOB), set())
        self.assertEqual(len(self.got(UNCONFIRMED)), 1)
        self.settled()

    def test_what_the_core_did_not_take_then_has_no_sign_after_the_nudge(self):
        self.fails()
        self.type()
        self.host.faults[UNCONFIRMED] = "down"
        left = self.delivery.last_look(JOB)
        self.assertEqual(left, {7})
        self.delivery.mark_no_sign(left)
        self.host.faults.clear()
        self.seen("working", 2)
        self.later(60)
        self.delivery.settle()
        self.assertEqual(len(self.got(UNCONFIRMED)), 1)
        self.settled()


class RestartTests(DeliveryCase):
    def restart(self):
        self.delivery = InputDelivery(self.host)
        self.delivery.store_outcomes()

    def sent(self, seq=7, source="runner:m1", **body):
        ev = self.host.emit(SENT, {"job": JOB, "input_seq": seq, "turn": 1, "nudged": False, **body}, job=JOB,
                            key=f"inbox:{seq}:sent")
        ev["source"] = source

    def test_only_its_own_tracked_input_with_no_outcome_is_open(self):
        self.sent(1, tracked=True)
        self.sent(2)                                        # an older runner's
        self.sent(3, tracked=True, source="runner:m2")
        self.sent(4, tracked=True)
        self.host.emit(TYPED, {"job": JOB, "input_seq": 4}, job=JOB, key="inbox:4:typed")
        self.sent(5, tracked=True, _rejected="no")
        self.restart()
        self.assertEqual(list(self.delivery.open), [1])

    def test_open_input_the_agent_acted_on_was_typed(self):
        self.sent(tracked=True)
        self.seen("working", 1)
        self.restart()
        self.delivery.settle()
        self.assertEqual(self.bodies(TYPED), [{"job": JOB, "input_seq": 7, "seen": True}])
        self.settled()

    def test_open_input_with_no_sign_is_unsure_and_then_unconfirmed(self):
        self.sent(tracked=True)
        self.restart()
        self.delivery.settle()
        self.later(60)
        self.delivery.settle()
        self.assertEqual(self.bodies(UNSURE)[0]["error"], NO_OUTCOME)
        self.assertEqual(len(self.got(UNCONFIRMED)), 1)
        self.settled()

    def test_an_active_talk_job_settles_its_own_when_it_ends(self):
        self.job(mode="talk")
        self.sent(tracked=True)
        self.restart()
        self.later(600)
        self.delivery.settle()
        self.assertEqual((self.types(), list(self.delivery.open)), ([SENT], [7]))

    def test_unsure_input_waits_again(self):
        self.fails()
        self.type()
        self.later(59)
        self.restart()
        self.later(59)
        self.delivery.settle()
        self.assertEqual(self.got(UNCONFIRMED), [])
        self.later(1)
        self.delivery.settle()
        self.assertEqual(len(self.got(UNCONFIRMED)), 1)

    def test_events_that_cannot_be_read_are_read_on_a_later_pass(self):
        self.sent(tracked=True)
        read, self.core.events = self.core.events, lambda **kw: self.fail_read()
        self.restart()
        self.assertEqual((self.delivery.open, self.delivery.open_seeded), ({}, False))
        self.core.events = read
        self.delivery.store_outcomes()
        self.assertEqual((list(self.delivery.open), self.delivery.open_seeded), ([7], True))

    def fail_read(self):
        raise ClientError("no answer")


class UntoldTests(DeliveryCase):
    def passes(self, *seconds):
        for s in seconds:
            self.later(s)
            self.delivery.store_outcomes()

    def reasons(self):
        return [(b["input_seq"], b["reason"]) for b in self.bodies(WITHDRAWN)]

    def test_words_that_are_given_up_are_withdrawn_and_told_at_once(self):
        self.delivery.give_up(JOB, [7, 8], "nobody is there")
        self.assertEqual(self.reasons(), [(7, "not delivered: nobody is there"), (8, "not delivered: nobody is there")])
        self.assertEqual([b["input_seq"] for b in self.bodies(UNCONFIRMED)], [7, 8])
        self.settled()

    def test_words_whose_withdrawal_is_refused_are_not_told(self):
        self.host.faults[WITHDRAWN] = "refused"
        self.delivery.give_up(JOB, [7], "nobody is there")
        self.assertEqual(self.types(), [])

    def test_a_core_that_does_not_answer_is_asked_again(self):
        self.host.faults[WITHDRAWN] = "down"
        self.delivery.give_up(JOB, [7], "nobody is there")
        self.host.faults.clear()
        self.passes(5, 5)
        self.assertEqual(self.types(), [WITHDRAWN, UNCONFIRMED])

    def test_his_words_to_a_session_that_did_not_wake_are_told_once_its_job_is_over(self):
        self.core.words = [{"seq": 7, "sender": "owner"}, {"seq": 8, "sender": "roci"}]
        self.delivery.not_woken(JOB)
        self.passes(5, 100)
        self.job(state="lost")
        self.passes(5, 59)
        self.assertEqual(self.types(), [], "the job may be retried")
        self.job(attempt=2)
        self.passes(1)
        self.delivery.not_woken(JOB)            # said again: the wait goes on
        self.passes(59)
        self.assertEqual(self.types(), [], "the retry ended too: it waits again")
        self.passes(1)
        self.assertEqual(self.reasons(), [(7, "not delivered: its session could not be woken")])
        self.settled()

    def test_a_session_that_woke_or_a_job_that_is_done_has_nothing_to_tell(self):
        self.core.words = [{"seq": 7, "sender": "owner"}]
        self.delivery.not_woken(JOB)
        self.delivery.woken(JOB)
        self.settled()
        self.delivery.not_woken(JOB)
        self.job(state="done")
        self.passes(5, 100)
        self.assertEqual(self.types(), [])
        self.settled()


class HostTests(DeliveryCase):
    def test_what_is_set_on_a_running_host_counts_at_once(self):
        self.fails()
        self.type()
        lines, self.host.resume_wait_s = [], 5
        self.host.log = lines.append
        self.later(5)
        self.host.faults[UNCONFIRMED] = "down"
        self.delivery.settle()
        self.assertEqual(lines, [f"{JOB}: whether input 7 arrived is not settled, again next tick: no answer"])


if __name__ == "__main__":
    unittest.main()
