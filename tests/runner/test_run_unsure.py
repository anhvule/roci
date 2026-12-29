"""The owner's words to an active run job that may not have arrived: beside the progress note the runner
stores `session.input.unsure`, waits the start grace for a sign that they arrived, else stores
`session.input.unconfirmed`, on which the core tells the owner. What the agent does after a nudge is no
sign. Typing stored by an older runner (no `nudged` in its `session.input.sent`) is only noted."""

import unittest

from roci.backends.base import BackendError
from roci.engine.talk import mark_answers
from roci.runner.client import ClientError
from roci.runner.talking import open_inputs, unsure_inputs

from ._util import SECOND, SENT, TYPED, UNCONFIRMED, UNSURE, WORDS
from ._words import NUDGE, TypingCase


class RunCase(TypingCase):
    def failed(self, how="lost", make=None):
        """Typing WORDS into an active run job failed just now; no nudge follows."""
        self.fails = {WORDS: how}
        j = (make or self.fresh)()
        self.queue(j)
        self.tick(2)
        return j

    def settled(self, j, *texts, noted=None):
        """`texts` are told, once each, also after another restart; the note stays; nothing typed twice."""
        self.wait()
        self.restart()
        self.wait()
        self.assertEqual(self.told(), list(texts))
        self.assertEqual(self.seqs(UNCONFIRMED), [self.seq(j, t) for t in texts])
        self.assertEqual(self.notes(j), [f"inbox:{self.seq(j, t)}:unsure" for t in (texts if noted is None else noted)])
        self.assertEqual((self.runner._open, self.runner._unsure, self.runner._no_sign), ({}, {}, set()))
        for text in set(self.tried) - {NUDGE}:
            self.assertEqual(self.tried.count(text), 1, "never typed again")


class ToldTest(RunCase):
    def test_a_known_failure_is_told_once_after_the_wait_and_the_note_stays(self):
        j = self.failed()
        self.assertEqual(self.store.get_job(j)["progress"], f"Queued input {self.seq(j, WORDS)} may not have reached "
                                                            "the agent: typing it failed (timeout).")
        self.assertEqual(self.store.events(type=UNSURE)[0].body,
                         {"job": j, "input_seq": self.seq(j, WORDS), "session": self.session(j)["id"],
                          "turn": 0, "error": "timeout"})
        self.record("job.progress", {"text": "Running the tests"}, job=j)
        self.tick(59)
        self.assertEqual(self.told(), [])
        self.tick(1)
        self.assertEqual(self.told(), [WORDS])
        self.assertEqual(self.store.get_job(j)["progress"], "Running the tests")
        self.running(j)
        self.settled(j, WORDS)

    def test_a_stop_while_typing_is_told_with_the_note_after_one_wait(self):
        j = self.fresh()
        self.queue(j)
        self.stop_at(WORDS)
        self.stopped()
        self.restart()
        self.tick(57)
        self.assertEqual((self.told(), self.notes(j)), ([], []))
        self.tick(3)
        self.assertEqual((self.told(), len(self.notes(j))), ([WORDS], 1))
        self.settled(j, WORDS)

    def test_a_core_that_does_not_take_one_of_the_events(self):
        for type_, answer_lost in ((t, a) for t in ("job.progress", UNSURE) for a in (False, True)):
            with self.case(type=type_, answer_lost=answer_lost):
                self.fails = {WORDS: "lost"}
                j = self.fresh()
                self.queue(j)
                back = self.refuse(type_, answer_lost=answer_lost)
                self.tick(2)
                back()
                self.wait()
                self.assertEqual(self.told(), [WORDS], "without a restart")
                self.settled(j, WORDS)

    def test_a_runner_that_stops_between_the_note_and_the_event(self):
        self.fails = {WORDS: "lost"}
        j = self.fresh()
        self.queue(j)
        back = self.refuse(UNSURE)
        self.tick(2)
        back()
        self.assertEqual((len(self.notes(j)), self.seqs(UNSURE)), (1, []))
        self.restart()
        self.settled(j, WORDS)

    def test_a_core_that_is_down_for_minutes(self):
        self.fails = {WORDS: "lost"}
        j = self.fresh()
        self.queue(j)
        send, back = self.backend.send, []

        def goes_down(*a, **kw):
            back.append(self.core_down())
            return send(*a, **kw)
        self.backend.send = goes_down
        self.down_tick(2)
        self.backend.send = send
        for _ in range(20):
            self.down_tick(15)
        back[0]()
        self.settled(j, WORDS)

    def test_a_lost_answer_to_the_stored_words(self):
        j = self.fresh()
        self.queue(j)
        back = self.refuse(SENT, answer_lost=True)
        self.tick(2)
        back()
        self.assertEqual(self.tried.count(WORDS), 0)
        self.tick(2)
        self.at_rest(j, 1, "done")
        self.settled(j)
        self.assertEqual(self.tried.count(WORDS), 1, "this runner knows that it did not type them")

    def test_words_the_agent_was_seen_to_act_on_are_not_told(self):
        for how, after in (("late", "working"), ("lost", "done")):
            with self.case(after=after):
                j = self.failed(how)
                if after == "working":
                    self.tick(2)
                self.at_rest(j, 1, "done")
                self.settled(j, noted=[WORDS])

    def test_the_first_of_two_is_lost(self):
        j = self.failed()
        self.queue(j, SECOND)
        self.tick(2)
        self.assertEqual(self.t(j).sent, [SECOND])
        self.at_rest(j, 1, "done")
        self.settled(j, WORDS)

    def test_the_second_of_two_is_lost(self):
        self.fails = {SECOND: "lost"}
        j = self.fresh()
        self.queue(j)
        self.queue(j, SECOND)
        self.tick(2)
        self.at_rest(j, 1, "done")
        self.tick(2)
        self.settled(j, SECOND)

    def test_a_restart_during_the_wait_waits_again(self):
        j = self.failed()
        self.tick(50)
        self.restart()
        self.tick(58)
        self.assertEqual(self.told(), [])
        self.settled(j, WORDS)

    def test_a_job_that_is_over_during_the_wait_does_not_hide_them(self):
        for type_, body, state in (("job.result", {"verdict": "ok", "summary": "x"}, "done"),
                                   ("job.lost", {"reason": "lease"}, "lost"),
                                   ("job.cancelled", {"reason": "stop"}, "cancelled")):
            for restarted in (False, True):
                with self.case(type=type_, restarted=restarted):
                    j = self.failed()
                    self.record(type_, body, job=j)
                    if restarted:
                        self.restart()
                    self.settled(j, WORDS)
                    self.assertEqual(self.store.get_job(j)["state"], state)

    def test_words_that_arrived_before_the_job_ended_are_not_told(self):
        j = self.failed("late")
        self.tick(2)
        self.record("job.result", {"verdict": "ok", "summary": "x"}, job=j)
        self.settled(j, noted=[WORDS])

    def test_a_finished_job_the_core_cannot_answer_for_does_not_hold_back_an_active_one(self):
        done = self.done_run()
        self.g = self.goal(title="Another")
        j = self.job(self.g)
        self.tick(2)
        self.at_rest(j, 0)
        self.fails = {WORDS: "lost"}
        self.queue(j)
        self.tick(2)
        read = self.client.sessions

        def sessions(jid):
            if jid == done:
                raise ClientError("no answer")
            return read(jid)
        self.client.sessions = sessions
        self.wait()
        self.assertEqual(self.seqs(UNCONFIRMED), [self.seq(j, WORDS)])

    def test_nor_one_that_was_lost_and_is_retried_meanwhile(self):
        """It is active again, but still among the finished jobs until a pass watches it."""
        done = self.done_run()
        self.g = self.goal(title="Another")
        j = self.job(self.g)
        self.tick(2)
        self.record("job.lost", {"reason": "lease"}, job=j)
        self.tick(2)
        self.assertIn(j, self.runner._finished)
        read = self.client.sessions

        def sessions(jid):
            if jid == done:
                raise ClientError("no answer")
            return read(jid)
        self.client.sessions = sessions
        self.assertIsNone(self.record("job.retry", {"attempt": 2}, job=j).rejected)
        self.tick(2)
        self.assertIn(j, self.runner._finished)
        self.running(j)
        self.at_rest(j, 0)
        self.fails = {WORDS: "lost"}
        self.queue(j)
        self.tick(2)
        self.wait()
        self.assertEqual(self.seqs(UNCONFIRMED), [self.seq(j, WORDS)])


class NudgeTest(RunCase):
    def test_it_is_told_just_before_a_nudge(self):
        j = self.failed(make=self.active_run)
        self.assertEqual((self.told(), self.nudged(j)), ([], 0))
        send, before = self.backend.send, []

        def nudge(*a, **kw):
            before.append(self.seqs(UNCONFIRMED))
            return send(*a, **kw)
        self.backend.send = nudge
        self.tick(2)
        self.assertEqual((self.nudged(j), before), (1, [[self.seq(j, WORDS)]]), "stored before the nudge is typed")
        self.at_rest(j, 2, "done")
        self.settled(j, WORDS)

    def test_a_sign_before_the_nudge_counts(self):
        j = self.failed("late", make=self.active_run)
        self.at_rest(j, 2, "done")
        self.tick(2)
        self.assertEqual(self.nudged(j), 1)
        self.settled(j, noted=[WORDS])

    def test_a_restart_during_the_wait_that_nudges_in_its_first_pass(self):
        self.g, j, _ = self.started()
        self.at_rest(j, 1)
        self.tick(2)
        self.at_rest(j, 2)
        self.tick(2)
        self.assertEqual(self.nudged(j), 1)
        self.fails = {WORDS: "lost"}
        self.queue(j)
        self.tick(2)
        self.assertEqual(self.told(), [])
        self.restart()
        self.assertEqual((self.nudged(j), self.told()), (2, [WORDS]))
        self.at_rest(j, 3, "done")
        self.settled(j, WORDS)

    def test_the_turn_of_a_nudge_typed_before_the_words_is_no_sign(self):
        for stops in (True, False):
            with self.case(stops=stops):
                self.g, j, _ = self.started()
                self.at_rest(j, 1)
                self.tick(2)
                self.assertEqual(self.nudged(j), 1)
                self.at_rest(j, 1)              # not seen busy with the nudge yet
                self.queue(j)
                if stops:
                    self.stop_at(WORDS)
                    self.stopped()
                    self.at_rest(j, 2, "done")
                    self.restart()
                else:
                    self.fails = {WORDS: "lost"}
                    self.tick(2)
                    self.at_rest(j, 2, "done")
                self.settled(j, WORDS)

    def test_a_core_that_takes_nothing_just_before_the_nudge(self):
        for type_ in ("job.progress", UNSURE, UNCONFIRMED):
            with self.case(type=type_):
                self.fails = {WORDS: "lost"}
                j = self.active_run()
                self.queue(j)
                back = self.refuse(type_)
                self.tick(2)
                self.tick(2)
                self.assertEqual(self.nudged(j), 1, "the nudge does not wait")
                back()
                self.tick(2)
                self.at_rest(j, 2, "done")
                self.settled(j, WORDS)

    def test_a_nudge_that_was_not_typed_leaves_the_agents_turn_a_sign(self):
        self.fails = {WORDS: "late"}
        j = self.active_run()
        self.queue(j)
        self.tick(2)
        self.at_rest(j, 1)
        send = self.backend.send

        def busy(*a, **kw):
            self.at_rest(j, 1, "working")
            raise BackendError("busy", "status_mismatch")
        self.backend.send = busy
        back = self.refuse(UNCONFIRMED)
        self.tick(2)
        back()
        self.backend.send = send
        self.tick(2)
        self.at_rest(j, 2, "done")
        self.settled(j, noted=[WORDS])

    def test_a_nudge_of_another_job_changes_nothing(self):
        for how, told in (("lost", [WORDS]), ("late", [])):
            with self.case(how=how):
                j = self.failed(how)
                other = self.job(self.goal())
                self.tick(2)
                self.at_rest(other, 1)
                self.tick(2)
                self.assertEqual((self.nudged(other), self.nudged(j), self.told()), (1, 0, []))
                if how == "late":
                    self.at_rest(j, 1, "done")
                self.settled(j, *told, noted=[WORDS])

    def test_the_job_is_nudged_and_goes_to_the_manager_as_before(self):
        asked = []
        for fails in ({}, {WORDS: "lost"}):
            with self.case(fails=fails):
                j = self.active_run()
                self.fails = fails
                if fails:
                    self.queue(j)
                    self.tick(2)
                self.tick(2)
                self.at_rest(j, 2)
                self.tick(2)
                self.tick(20 * 60)
                asked.append((self.nudged(j), len(self.store.list_questions(state="open")), self.store.get_job(j)["state"]))
        self.assertEqual(asked[0], asked[1])


class NotToldTest(RunCase):
    def old_sent(self, j, **extra):
        q = self.queue(j)
        self.record(SENT, {"job": j, "input_seq": q.seq, "turn": 0, "session": self.session(j)["id"], **extra},
                    job=j, source="runner:m1", key=f"inbox:{q.seq}:sent")
        return q.seq

    def test_a_note_stored_before_this(self):
        for extra in ({}, {"tracked": True}):
            with self.case(**extra):
                j = self.fresh()
                seq = self.old_sent(j, **extra)
                self.record("job.progress", {"text": f"Queued input {seq} may not have reached the agent: typing it "
                                                     "failed (timeout)."}, job=j, source="runner:m1",
                            key=f"inbox:{seq}:unsure")
                self.restart()
                self.settled(j, noted=[WORDS])
                self.assertEqual(self.seqs(UNSURE), [])

    def test_typing_with_no_outcome_stored_before_this_is_only_noted(self):
        j = self.fresh()
        self.old_sent(j, tracked=True)
        self.restart()
        self.settled(j, noted=[WORDS])
        self.assertEqual(self.seqs(UNSURE), [])

    def test_workflow_input_and_an_answer_he_did_not_give_are_stored_but_not_told(self):
        for sender in ("roci", "answer:Q-1", "agent:manager"):
            with self.case(sender=sender):
                mark_answers(self.store)
                self.fails = {WORDS: "lost"}
                j = self.fresh()
                if sender == "answer:Q-1":      # a question of another job: only the queued input below is typed
                    q = self.record("question.asked", {"text": "Which API?"}, job=self.job(self.goal())).question
                    self.record("question.answered", {"answer": "v2", "by": "agent:manager", "source": "PRD.md"},
                                question=q)
                    self.assertEqual(self.store.get_question("Q-1")["state"], "answered")
                self.queue(j, sender=sender)
                self.tick(2)
                self.wait()
                self.assertEqual((self.told(), self.seqs(UNCONFIRMED)), ([], [self.seq(j, WORDS)]))

    def test_a_key_press_stored_as_input_is_neither_typed_nor_noted(self):
        for key, text in (("enter", ""), ("y", "y")):
            with self.case(key=key):
                self.backend.send = lambda ref, words, only_if=None: self.lose(words)
                j = self.fresh()
                self.record("session.input.queued", {"job": j, "text": text, "from": "owner", "keys": key}, job=j)
                self.tick(2)
                self.wait()
                self.assertEqual((self.notes(j), self.told(), self.seqs(UNSURE)), ([], [], []))
                self.assertNotIn(text, self.tried)

    def test_input_without_text_is_only_noted(self):
        self.backend.send = lambda ref, words, only_if=None: self.lose(words)
        j = self.fresh()
        q = self.record("session.input.queued", {"job": j, "text": "", "from": "owner"}, job=j)
        self.tick(2)
        self.wait()
        self.assertEqual((self.notes(j), self.told(), self.seqs(UNSURE)), ([f"inbox:{q.seq}:unsure"], [], []))

    def lose(self, words):
        self.tried.append(words)
        raise BackendError("send failed", "timeout")

    def test_words_the_status_check_refused_are_typed_again_and_not_told(self):
        self.kind = "status_mismatch"
        j = self.failed()
        self.fails = {}
        self.tick(2)
        self.tick(2)
        self.at_rest(j, 1, "done")
        self.wait()
        self.restart()
        self.wait()
        self.assertEqual((self.t(j).sent.count(WORDS), self.told(), self.notes(j)), (1, [], []))
        again = self.store.events(type="session.input.queued")[-1].seq
        self.assertEqual((self.runner._open, self.seqs(TYPED)), ({}, [again]))

    def test_talk_and_done_jobs_store_what_they_did(self):
        for make in (self.active_talk, self.done_run, self.done_talk):
            with self.case(make=make.__name__):
                j = make()
                self.fails = {WORDS: "lost"}
                self.queue(j)
                self.tick(2)
                self.wait()
                self.assertEqual(self.told(), [WORDS])
                self.assertNotIn("nudged", self.store.events(type=SENT)[-1].body)
                self.assertEqual(self.seqs(UNSURE), [] if make == self.active_talk else [self.seq(j, WORDS)])

    def test_words_that_were_typed_store_nothing_more(self):
        j = self.fresh()
        self.queue(j)
        self.tick(2)
        self.tick(2)
        self.at_rest(j, 1, "done")
        self.settled(j)
        self.assertEqual((self.seqs(UNSURE), self.seqs(TYPED)), ([], [self.seq(j, WORDS)]))
        self.assertIs(self.store.events(type=SENT)[0].body["nudged"], False)


class PureTest(unittest.TestCase):
    def ev(self, type_, key=None, **body):
        return {"job": "J-1", "type": type_, "key": key, "ts": "t1", "body": body}

    def test_a_note_is_the_whole_outcome_only_for_an_older_runner(self):
        note = self.ev("job.progress", key="inbox:1:unsure")
        for extra, still in (({}, set()), ({"nudged": False}, {1}), ({"nudged": True}, {1})):
            sent = self.ev(SENT, input_seq=1, turn=3, tracked=True, **extra)
            self.assertEqual(open_inputs([sent, note], "J-1"), still)
            self.assertEqual(open_inputs([sent, note, self.ev(UNSURE, input_seq=1)], "J-1"), set())

    def test_nothing_is_a_sign_for_words_typed_while_a_nudge_is_unanswered(self):
        busy = self.ev("session.status", status="working", turn=3)
        for nudged, unsure in ((True, [1]), (False, [])):
            sent = self.ev(SENT, input_seq=1, turn=3, tracked=True, nudged=nudged)
            self.assertEqual(unsure_inputs([sent, self.ev(UNSURE, input_seq=1), busy], "J-1")[0], unsure)


if __name__ == "__main__":
    unittest.main()
