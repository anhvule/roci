"""The core stored `session.input.sent` but its answer was lost, so the runner typed nothing. A runner that is
still running knows that: it queues the words again (`inbox:<seq>:again`) in their old place, and they are typed
once. A runner that stopped in between does not know it any more: then they may have arrived, as before."""

import unittest

from roci.engine import talk as talk_apply
from roci.model import MessageGoal
from roci.engine.core import apply
from roci.runner.client import ClientError
from roci.runner.talking import open_inputs

from .test_done_unsure import UNCONFIRMED, UNSURE
from .test_talk_runner import WORDS
from .test_talk_unsure import SECOND
from .test_typing_outcome import SENT, TYPED, OutcomeCase, Stopped

QUEUED = "session.input.queued"
THIRD = "Owner (via Roci): and the docs"


def is_again(ev) -> bool:
    return ev["type"] == QUEUED and str(ev.get("key")).endswith(":again")


def is_sent(ev) -> bool:
    return ev["type"] == SENT


class UntypedCase(OutcomeCase):
    def begin(self):
        self.fails = {}
        talk_apply.mark_answers(self.store)
        self.store.kv_set(talk_apply.CUTOVER, 0)
        self.j = self.make()
        self.tried.clear()

    def lose(self, match, stored=True):
        """The core does not answer when an event that `match` accepts is stored; with `stored` it did
        store it. Returns a function that ends this. Two of them can overlap."""
        append, on = self.client.append, [True]

        def down(ev):
            if on and match(ev):
                if stored:
                    append(ev)
                raise ClientError("no answer")
            return append(ev)
        self.client.append = down
        return on.clear

    def lost(self, text=WORDS, again=False, **kw):
        """`text` is queued and the answer to its `sent` is lost. With `again` it is not queued again yet:
        returns a function that lets the core take that."""
        self.queue(self.j, text, **kw)
        back = self.lose(is_sent)
        held = self.lose(is_again, stored=False) if again else None
        self.tick(2)
        back()
        self.assertEqual(self.tried, [], "nothing is typed before the core answered")
        return held

    def go(self, n=8, seconds=20):
        """Passes; the agent answers what reached it and is at rest again."""
        for _ in range(n):
            self.down_tick(seconds)
            t = self.t(self.j) if self.session(self.j) else None
            if t is not None and t.status == "working":
                self.at_rest(self.j, t.turn, "done")

    def messages(self):
        """What the owner hears from every pass of the core that tells him about input."""
        for _ in range(2):
            talk_apply.tell_unsure(self.store, self.registry, self.store.events(), self.clock())
            talk_apply.rehome(self.store, self.registry, self.clock())
            talk_apply.undelivered(self.store, self.registry, self.clock(), self.store.last_seq())
        return [e["payload"]["text"] for e in self.store.list_effects(goal=self.g, kind="telegram.send")]

    def typed_once(self, *texts):
        """`texts` were typed once each, in this order; nobody is told; nothing is left over."""
        for restarted in (False, True):
            if restarted:
                self.restart()
                self.go(4)
            self.assertEqual([t for t in self.tried if t in (WORDS, SECOND, THIRD)], list(texts), self.logs[-5:])
            self.assertEqual(self.messages(), [])
            self.assertEqual((self.seqs(UNSURE), self.seqs(UNCONFIRMED), self.notes(self.j)), ([], [], []))
            self.assertEqual(self.store.inbox(self.j, unsent_only=True), [])
            self.assertEqual((self.runner._open, self.runner._unsure, self.runner._untyped, self.runner._no_sign),
                             ({}, {}, {}, set()))
            self.assertEqual(open_inputs([e.to_dict() for e in self.store.events(job=self.j)], self.j), set())

    def told_once(self, part):
        [text] = self.messages()
        self.assertIn(part, text)
        self.restart()
        self.go(4)
        self.assertEqual(self.messages(), [text])

    def answer(self, by="owner", again=True):
        """The answer to a question of the job, as the runner queues it, and its `sent` loses its answer."""
        q = self.record("question.asked", {"text": "Which colour?", "options": [], "blocking": False},
                        goal=self.g, job=self.j, source="runner:m1").question
        self.record("question.answered", {"answer": "blue", "by": by, "source": "telegram"}, question=q)
        self.runner.typed.add(q)
        return self.lost(again=again, sender=f"answer:{q}", key=f"{q}:typed")


class EveryJob:
    """On every kind of job."""

    def test_typed_once_whoever_sent_them(self):
        for i, sender in enumerate(("owner", "roci")):
            with self.subTest(sender=sender):
                if i:
                    self.setUp()
                    self.begin()
                self.lost(sender=sender)
                self.go()
                self.typed_once(WORDS)
                self.assertEqual(self.seqs(TYPED), [e.seq for e in self.store.events(type=QUEUED)
                                                    if str(e.key).endswith(":again")])

    def test_his_answer_to_a_question(self):
        self.answer(again=False)
        self.go()
        self.typed_once(WORDS)

    def test_the_answer_to_the_second_queueing_is_lost_too(self):
        self.queue(self.j)
        back, back2 = self.lose(is_sent), self.lose(is_again)
        self.tick(2)
        back()
        self.go(3)
        back2()
        self.go()
        self.typed_once(WORDS)

    def test_the_answer_to_sent_is_lost_three_times(self):
        self.queue(self.j)
        append, left = self.client.append, [3]

        def down(ev):
            if is_sent(ev) and left[0]:
                left[0] -= 1
                append(ev)
                raise ClientError("no answer")
            return append(ev)
        self.client.append = down
        self.go(12)
        self.assertEqual(left, [0])
        self.typed_once(WORDS)

    def test_several_items_keep_their_order_while_the_second_queueing_fails(self):
        self.queue(self.j)
        self.queue(self.j, SECOND)
        self.queue(self.j, THIRD)
        seq = self.seq(self.j, SECOND)
        back = self.lose(lambda ev: is_sent(ev) and ev["body"]["input_seq"] == seq)
        back2 = self.lose(is_again, stored=False)
        self.go(5)
        self.assertEqual([t for t in self.tried if t in (SECOND, THIRD)], [], "the third waits for the second")
        back()
        self.go(3)
        self.assertNotIn(THIRD, self.tried)
        self.assertEqual(self.messages(), [])
        self.assertEqual(self.store.get_job(self.j)["state"], self.state, "a talk job does not end")
        back2()
        self.go()
        self.typed_once(WORDS, SECOND, THIRD)

    def test_a_core_that_is_down_for_minutes(self):
        self.queue(self.j)
        self.queue(self.j, SECOND)
        append, back = self.client.append, []

        def goes_down(ev):
            if is_sent(ev):
                append(ev)
                self.client.__dict__.pop("append", None)
                back.append(self.core_down())
                raise ClientError("no answer")
            return append(ev)
        self.client.append = goes_down
        self.tick(2)
        for _ in range(20):
            self.down_tick(15)
        back[0]()
        self.go()
        self.typed_once(WORDS, SECOND)

    def test_a_stop_before_the_second_queueing_is_told_once(self):
        self.lost(again=True)()
        self.restart()
        self.go()
        self.assertEqual(self.tried.count(WORDS), 0, "this runner cannot know that they were not typed")
        self.told_once("may not have reached the agent")

    def test_a_stop_after_the_second_queueing(self):
        self.lost()
        self.restart()
        self.go()
        self.typed_once(WORDS)

    def test_a_stop_while_the_requeued_words_are_typed_is_told_once(self):
        self.lost()
        self.stop_at(WORDS)
        with self.assertRaises(Stopped):
            self.go()
        self.restart()
        self.go()
        self.assertEqual(self.tried.count(WORDS), 1)
        self.told_once("may not have reached the agent")

    def test_an_agent_that_is_busy_for_long_and_a_restart(self):
        self.lost()
        self.at_rest(self.j, 1, "working")
        for _ in range(6):
            self.tick(600)
        self.assertEqual((self.tried, self.messages()), ([], []), "nothing is told while they only wait")
        self.restart()
        self.at_rest(self.j, 2, "done")
        self.go()
        self.typed_once(WORDS)

    def test_what_the_agent_did_before_they_were_typed_is_no_sign(self):
        self.lost()
        self.at_rest(self.j, 1, "working")
        self.tick(2)
        self.at_rest(self.j, 2, "done")
        self.fails = {WORDS: "lost"}
        self.go()
        self.assertEqual(self.tried.count(WORDS), 1)
        self.told_once("may not have reached the agent")

    def test_the_core_stores_sent_minutes_later(self):
        self.queue(self.j)
        append, late = self.client.append, []

        def slow(ev):
            if is_sent(ev):
                late.append(ev)
                raise ClientError("no answer")
            return append(ev)
        self.client.append = slow
        self.tick(2)
        self.client.append = append
        self.at_rest(self.j, 1, "working")
        self.tick(200)
        self.tick(200)
        append(late[0])
        self.tick(2)
        self.at_rest(self.j, 2, "done")
        self.go()
        self.typed_once(WORDS)

    def test_words_that_were_withdrawn_are_never_typed(self):
        """The core did not store `sent`; when it comes late it is refused."""
        for i, late in enumerate((False, True)):
            with self.subTest(late=late):
                if i:
                    self.setUp()
                q = self.queue(self.j)
                back = self.lose(is_sent, stored=False)
                self.tick(2)
                back()
                self.record("session.input.withdrawn", {"job": self.j, "input_seq": q.seq, "reason": "x"}, job=self.j)
                if late:
                    ev = self.runner.emit(SENT, {"job": self.j, "input_seq": q.seq, "turn": 1, "tracked": True},
                                          job=self.j, key=f"inbox:{q.seq}:sent")
                    self.assertIn("_rejected", ev["body"])
                self.go()
                self.typed_once()

    def test_words_behind_ones_the_status_check_refused_wait_too(self):
        self.queue(self.j)
        self.queue(self.j, SECOND)
        self.fails, self.kind = {WORDS: "lost"}, "status_mismatch"
        back = self.lose(is_again, stored=False)
        self.tick(2)
        self.fails = {}
        self.go(3)
        self.assertEqual(self.tried, [WORDS])
        back()
        self.go()
        self.assertEqual([t for t in self.tried if t in (WORDS, SECOND)], [WORDS, WORDS, SECOND],
                         "the first try was refused, so it typed nothing")
        self.assertEqual(self.messages(), [])

    def test_the_restarted_runner_cannot_read_the_events_at_first(self):
        """It looks for what the runner before it left open; its own untyped words are not among that."""
        self.restart()
        self.go(4)
        self.tried.clear()
        self.runner._open_seeded = False
        seed, self.runner._seed_open = self.runner._seed_open, self.fail_read
        self.lost(again=True)
        self.runner._seed_open = seed
        self.tick(2)
        self.assertEqual(self.runner._open, {})

    def fail_read(self):
        raise ClientError("no answer")


class ActiveRunTest(EveryJob, UntypedCase):
    make, state = UntypedCase.active_run, "running"

    def setUp(self):
        super().setUp()
        self.begin()

    def test_a_nudge_waits_for_the_second_queueing(self):
        back = self.lost(again=True)
        self.go(12, 60)
        self.assertEqual((self.tried, self.notes(self.j)), ([], []))
        back()
        self.go()
        self.typed_once(WORDS)

    def test_other_jobs_are_not_held_back(self):
        self.lost(again=True)
        other = self.job(self.goal())
        self.tick(2)
        self.at_rest(other, 1)
        self.queue(other, SECOND)
        self.go(3)
        self.assertEqual(self.t(other).sent[-1:], [SECOND])
        self.assertNotIn(WORDS, self.tried)

    def test_a_job_that_ends_in_between(self):
        back = self.lost(again=True)
        self.record("job.result", {"verdict": "ok", "summary": "x"}, job=self.j)
        back()
        self.go()
        self.typed_once(WORDS)

    def test_a_job_that_is_lost_and_retried(self):
        back = self.lost(again=True)
        self.record("job.lost", {"reason": "lease"}, job=self.j)
        back()
        self.tick(5)
        self.record("job.retry", {}, job=self.j)
        self.go(12)
        self.typed_once(WORDS)

    def test_workflow_input_of_a_lost_job_waits_for_a_retry(self):
        back = self.lost(again=True, sender="roci")
        self.record("job.lost", {"reason": "lease"}, job=self.j)
        back()
        self.go()
        self.assertEqual((self.tried, self.messages()), ([], []))
        self.record("job.retry", {}, job=self.j)
        self.go(12)
        self.typed_once(WORDS)

    def test_a_key_press_stays_one(self):
        first = self.record(QUEUED, {"job": self.j, "text": "y", "keys": "y", "from": "owner"}, job=self.j)
        back = self.lose(is_sent)
        self.tick(2)
        back()
        again = self.store.events(type=QUEUED)[-1]
        self.assertEqual((again.key, again.body), (f"inbox:{first.seq}:again", {**first.body, "order": first.seq}))
        self.fails = {"y": "lost"}
        self.go()
        self.assertEqual((self.tried.count("y"), self.messages()), (1, []), "it has no words to quote")

    def test_a_key_press_on_a_lost_job_is_not_told(self):
        self.record(QUEUED, {"job": self.j, "text": "y", "keys": "y", "from": "owner"}, job=self.j)
        back, back2 = self.lose(is_sent), self.lose(is_again, stored=False)
        self.tick(2)
        self.record("job.lost", {"reason": "lease"}, job=self.j)
        back()
        back2()
        self.go()
        self.assertEqual((self.tried, self.messages()), ([], []))


class ActiveTalkTest(EveryJob, UntypedCase):
    make, state = UntypedCase.active_talk, "running"

    def setUp(self):
        super().setUp()
        self.begin()

    def test_it_ends_ok(self):
        self.lost()
        self.go()
        self.assertEqual(self.store.get_job(self.j)["result"], {"verdict": "ok", "summary": "talk turn delivered"})

    def test_a_lost_job_says_that_they_were_not_delivered(self):
        back = self.lost(again=True)
        self.record("job.lost", {"reason": "lease"}, job=self.j)
        back()
        self.go()
        self.told_once("your words were not delivered")

    def test_workflow_input_of_a_lost_job_is_not_told_as_his_words(self):
        back = self.lost(again=True, sender="roci")
        self.record("job.lost", {"reason": "lease"}, job=self.j)
        back()
        self.go()
        self.assertEqual((self.tried, self.messages()), ([], []))


class DoneRunTest(EveryJob, UntypedCase):
    make, state = UntypedCase.done_run, "done"

    def setUp(self):
        super().setUp()
        self.begin()

    def test_a_workflow_message_to_the_goal_moves_on_when_the_session_closes(self):
        apply(self.store, [MessageGoal(key="m1", goal=self.g, text=WORDS, sender="roci")], self.clock(),
              self.registry)
        back = self.lose(is_sent)
        self.tick(2)
        back()
        self.at_rest(self.j, 1, "working")
        self.tick(2)
        self.backend.lose(self.t(self.j).name)
        self.go(2)
        self.assertEqual(self.messages(), [])
        [new] = [j["id"] for j in self.store.list_jobs(goal=self.g) if j["id"] != self.j]
        self.assertEqual([i["text"] for i in self.store.inbox(new, unsent_only=True)], [WORDS])

    def test_the_untyped_words_do_not_count_as_a_turn_of_roci(self):
        """Workflow input is held once someone used the session after the result."""
        self.lost(sender="roci")
        self.go(3)
        self.assertEqual(self.tried, [WORDS])
        self.at_rest(self.j, self.t(self.j).turn + 1, "done")
        self.tick(2)
        self.queue(self.j, SECOND, sender="roci")
        self.go()
        self.assertEqual(self.tried, [WORDS])

    def test_another_machine_that_typed_them(self):
        q = self.queue(self.j)
        back = self.lose(is_sent, stored=False)
        self.tick(2)
        back()
        self.record(SENT, {"job": self.j, "input_seq": q.seq, "turn": 1, "tracked": True}, job=self.j,
                    source="runner:m2", key=f"inbox:{q.seq}:sent")
        self.go()
        self.assertEqual((self.tried, self.messages(), self.runner._untyped), ([], [], {}))


class DoneTalkTest(EveryJob, UntypedCase):
    make, state = UntypedCase.done_talk, "done"

    def setUp(self):
        super().setUp()
        self.begin()


class BothActive:
    """What happens to them when their job is over before they are queued again."""

    def setUp(self):
        super().setUp()
        self.begin()

    def test_his_words_to_a_cancelled_job_are_told_once(self):
        back = self.lost(again=True)
        self.record("job.cancelled", {"reason": "x"}, job=self.j)
        back()
        self.tick(30)
        self.assertEqual(self.messages(), [])
        self.go()
        self.assertEqual(self.tried, [])
        self.told_once("may not have reached the agent")

    def test_his_answer_to_a_job_that_is_over_did_not_arrive(self):
        for i, (type_, body) in enumerate((("job.cancelled", {"reason": "x"}), ("job.lost", {"reason": "lease"}))):
            with self.subTest(type=type_):
                if i:
                    self.setUp()
                back = self.answer()
                self.record(type_, body, job=self.j)
                back()
                self.go()
                self.assertEqual(self.tried, [])
                self.told_once("did not reach the agent")


class RunOverTest(BothActive, UntypedCase):
    make = UntypedCase.active_run

    def test_his_words_to_a_lost_job_are_told_once_whatever_the_agent_does(self):
        back = self.lost(again=True)
        self.record("job.lost", {"reason": "lease"}, job=self.j)
        self.at_rest(self.j, 5, "working")
        back()
        self.go()
        self.assertEqual(self.tried, [])
        self.told_once("may not have reached the agent")


class TalkOverTest(BothActive, UntypedCase):
    make = UntypedCase.active_talk


class OnlyAtTest(UntypedCase):
    make = UntypedCase.active_run

    def setUp(self):
        super().setUp()
        self.begin()

    def test_it_is_kept_and_a_step_that_passed_drops_them(self):
        for left in (False, True):
            with self.subTest(left=left):
                if left:
                    self.setUp()
                self.record(QUEUED, {"job": self.j, "text": WORDS, "from": "roci", "only_at": "build"}, job=self.j)
                back = self.lose(is_sent)
                self.tick(2)
                back()
                if left:
                    self.record("goal.step", {"from": "build", "to": "review"}, goal=self.g)
                self.go()
                self.typed_once(*([] if left else [WORDS]))


if __name__ == "__main__":
    unittest.main()
