"""What the core reads on each step for answers and key presses stays flat while settled ones are added, and
an answer or a press that still waits among them is not missed."""

import unittest
from unittest import mock

from roci.engine import presses
from roci.engine import talk as talk_apply
from roci.engine.core import Core
from roci.keypress import MISSED, QUEUED, SENT, claim_key
from roci.model import PICK_VIA

from .test_talk_core import Base


class SettledTest(Base):
    def setUp(self):
        super().setUp()
        self.core.tell_undelivered = True
        self.step()
        self.gid, self.job, self.session = self.new_job()

    def new_job(self):
        gid = self.goal(ticket="APP-1")
        [jid] = [j["id"] for j in self.store.list_jobs(goal=gid)]
        session = self.start(jid, "working")
        self.assertTrue(self.store.renew_lease(jid, "r1", "2027-01-01T00:00:00Z"))     # no step here loses it
        return gid, jid, session

    def ask(self, job, text="Which API?", **kw):
        return self.ev("question.asked", {"text": text, "options": [{"id": "B", "label": "v2"}], **kw.pop("body", {})},
                       job=job, **kw).question

    def answer(self, q, by="you", source="board"):
        self.ev("question.answered", {"answer": "v2", "by": by, "source": source}, question=q)
        return q

    def end(self, job):
        self.ev("job.result", {"verdict": "ok", "summary": "x"}, job=job)

    def press(self, job=None, session=None):
        return self.ev(QUEUED, {"job": job or self.job, "keys": "y", "from": "you",
                                "session": session or self.session}, job=job or self.job).seq

    def told(self, words):
        return [e["payload"]["text"] for e in self.store.list_effects(kind="telegram.send")
                if words in e["payload"]["text"]]

    def settled_answers(self, n):
        """n answers of each kind that no pass has anything left to do for, on a job of their own."""
        _, job, _ = self.new_job()
        for _ in range(n):
            self.answer(self.ask(job, body={"tags": ["blocked"]}))
            self.answer(self.ask(job), source=PICK_VIA)
            self.answer(self.ask(job, source="core"))
            self.answer(self.ask(job), by="agent:manager", source="PRD.md")
            q = self.answer(self.ask(job))
            seq = self.ev("session.input.queued", {"job": job, "text": "v2", "from": f"answer:{q}"}, job=job,
                          key=f"{q}:typed").seq
            self.ev("session.input.sent", {"job": job, "input_seq": seq, "turn": 0}, job=job)
        self.end(job)

    def settled_presses(self, n):
        for _ in range(n):
            for kind in (SENT, MISSED):
                seq = self.press()
                self.ev(kind, {"job": self.job, "keys_seq": seq, "reason": "t"}, job=self.job, key=claim_key(seq))

    def work(self, fn):
        """How many instructions SQLite runs for `fn`: it grows with each row looked at, read or skipped."""
        n = [0]

        def count():
            n[0] += 1
        self.store.conn.set_progress_handler(count, 1)
        try:
            fn()
        finally:
            self.store.conn.set_progress_handler(None, 0)
        return n[0]

    def answers_pass(self):
        return talk_apply.undelivered(self.store, self.reg, self.now, self.store.last_seq())

    def flat(self, add, fn):
        got = []
        for n in (5, 60):
            add(n)
            self.step()
            self.step()
            got.append(self.work(fn))
        self.assertEqual(got[0], got[1])

    def test_settled_answers_cost_nothing(self):
        self.flat(self.settled_answers, self.answers_pass)

    def test_settled_answers_cost_nothing_while_one_waits(self):
        self.answer(self.ask(self.job, "Mine?"))
        self.flat(self.settled_answers, self.answers_pass)
        self.end(self.job)
        self.step()
        self.assertEqual(len(self.told("Mine?")), 1, "it still waited")

    def test_settled_answers_of_the_same_job_cost_nothing_while_one_waits(self):
        self.answer(self.ask(self.job))

        def add(n):
            for _ in range(n):
                self.answer(self.ask(self.job, body={"tags": ["blocked"]}))
        self.flat(add, self.answers_pass)

    def test_settled_presses_cost_nothing(self):
        self.flat(self.settled_presses, lambda: presses.give_up(self.store, self.now))

    def test_a_whole_step_does_not_grow_with_them(self):
        def add(n):
            self.settled_answers(n)
            self.settled_presses(n)
        self.flat(add, self.step)

    def test_a_step_with_nothing_new_writes_nothing(self):
        self.settled_answers(2)
        self.settled_presses(2)
        self.answer(self.ask(self.job))
        self.step()
        self.step()
        before = self.store.conn.total_changes
        self.step()
        self.assertEqual(self.store.conn.total_changes, before)

    def test_an_answer_that_waits_is_told_after_later_ones_are_settled(self):
        self.answer(self.ask(self.job, "Mine?"))
        for _ in range(3):
            self.settled_answers(2)
            self.step()
        self.assertEqual(self.told("Mine?"), [])
        self.core = Core(self.store, self.reg, strict=True, keep_sessions=False, tell_undelivered=True)
        self.end(self.job)
        for _ in range(3):
            self.step()
        self.assertEqual(len(self.told("Mine?")), 1)

    def test_an_old_question_that_is_answered_late(self):
        old, tapped = self.ask(self.job, "Old?"), self.ask(self.job, "Tapped?")
        self.settled_answers(3)
        self.end(self.job)
        self.step()
        self.answer(old)
        self.ev("you.tapped", {"ref": tapped, "option": "B", "via": "telegram"})
        for _ in range(2):
            self.step()
        self.assertEqual((len(self.told("Old?")), len(self.told("Tapped?"))), (1, 1))

    def test_another_owner_actor_in_the_config(self):
        """Which answers are his is asked again: it was settled for the actor before."""
        self.answer(self.ask(self.job, "Kim's?"), by="kim")
        self.step()
        self.store.owner_actor = "kim"
        self.end(self.job)
        for _ in range(2):
            self.step()
        self.assertEqual(len(self.told("Kim's?")), 1)

    def test_several_are_told_in_the_order_they_were_asked(self):
        first, second = self.ask(self.job, "First?"), self.ask(self.job, "Second?")
        self.answer(second)
        self.answer(first)
        self.step()
        self.end(self.job)
        self.step()
        self.assertEqual(["First?" in t for t in self.told("did not reach")], [True, False])

    def test_a_pass_that_fails_looks_again(self):
        self.core.strict = False
        self.end(self.job)
        self.answer(self.ask(self.job, "One?"))
        self.answer(self.ask(self.job, "Two?"))
        real = talk_apply._tell_undelivered

        def fails(store, registry, gid, q, *a):
            if q["text"] == "Two?":
                raise RuntimeError("boom")
            return real(store, registry, gid, q, *a)
        with mock.patch.object(talk_apply, "_tell_undelivered", fails), self.assertLogs("roci.engine.core", "ERROR"):
            self.step()
        self.assertEqual((len(self.told("One?")), len(self.told("Two?"))), (1, 0))
        for _ in range(2):
            self.step()
        self.assertEqual((len(self.told("One?")), len(self.told("Two?"))), (1, 1))

    def test_a_press_that_waits_is_given_up_after_later_ones_are_settled(self):
        waits = self.press()
        self.settled_presses(3)
        self.step()
        self.assertIsNone(self.store.event_by_key(claim_key(waits)))
        self.settled_presses(3)
        self.tick(60)
        for _ in range(2):
            self.step()
        self.assertEqual(self.store.event_by_key(claim_key(waits)).type, MISSED)
        self.assertEqual(len(self.told("was not pressed")), len(self.store.events(type=MISSED)))

    def test_a_database_without_the_marks_gives_the_same(self):
        """What an older core wrote, and what `rebuild` leaves: everything is looked at once more."""
        self.settled_answers(2)
        self.settled_presses(2)
        self.answer(self.ask(self.job, "Mine?"))
        press = self.press()
        self.step()
        self.store.rebuild()
        self.assertEqual(self.store.kv_keys("core:settled:"), [])
        before = self.store.last_seq()
        self.step()
        self.assertEqual(self.store.last_seq(), before, "nothing is told or stored again")
        self.end(self.job)
        for _ in range(2):
            self.step()
        self.assertEqual((len(self.told("Mine?")), self.store.event_by_key(claim_key(press)).type), (1, MISSED))

    def test_unqueued_answers_gives_what_it_always_gave(self):
        """The core does not call it any more, a pack may: settled answers are in it, however often a step ran."""
        self.answer(self.ask(self.job, "Too early?"))
        start = self.store.last_seq()
        first, second = self.ask(self.job), self.ask(self.job)
        self.answer(second)
        self.answer(first)
        blocked = self.answer(self.ask(self.job, body={"tags": ["blocked"]}))
        typed = self.answer(self.ask(self.job))
        self.ev("session.input.queued", {"job": self.job, "text": "v2", "from": f"answer:{typed}"}, job=self.job,
                key=f"{typed}:typed")
        self.ask(self.job, "Still open?")
        self.answer(self.ev("question.asked", {"text": "Of no job?"}, goal=self.gid).question)
        for _ in range(2):
            self.step()
        self.assertEqual(self.store.unqueued_answers(start), [self.store.get_question(q) for q in
                                                              (first, second, blocked)])

    def test_unclaimed_keys_gives_what_it_always_gave(self):
        """The core does not call it any more, a pack may: no argument, and a list of events."""
        self.assertEqual(self.store.unclaimed_keys(), [])
        first = self.press()
        self.settled_presses(2)
        second = self.press()
        self.step()
        self.assertEqual(self.store.unclaimed_keys(), [self.store.get_event(s) for s in (first, second)])


if __name__ == "__main__":
    unittest.main()
