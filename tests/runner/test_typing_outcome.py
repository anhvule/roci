"""Words whose typing has no stored outcome: the runner stopped between storing `session.input.sent` and
the end of the typing, or the core did not take the outcome. The runner marks each `session.input.sent`
(`tracked`) and stores `session.input.typed` once the typing worked; a marked one with no outcome may not
have arrived and is followed up like a failed one. An unmarked one (an older runner's) never is."""

import unittest

from roci.runner.client import ClientError
from roci.runner.talking import open_inputs, unsure_inputs

from .test_done_unsure import UNCONFIRMED, UNSURE, DoneCase
from .test_talk_runner import CLAUDE_ID, WORDS
from .test_talk_unsure import SECOND

SENT, TYPED = "session.input.sent", "session.input.typed"


class Stopped(BaseException):
    """The runner's process ends here: nothing in the runner catches it."""


class OutcomeCase(DoneCase):
    def active_run(self):
        self.g, j, _ = self.started()
        self.at_rest(j, 1)
        return j

    def active_talk(self):
        self.g = self.goal()
        j = self.talk(self.g, resume={"agent": "claude", "id": CLAUDE_ID, "cwd": self.tmp}, text=None)
        self.runner.start()
        self.at_rest(j, 0)
        return j

    def stop_at(self, text, arrived=False):
        """The runner stops while it types `text`: before the words reach the terminal, or after."""
        send = self.backend.send

        def die(ref, words, only_if=None):
            if words != text:
                return send(ref, words, only_if)
            self.backend.send = send
            if arrived:
                send(ref, words, only_if)
            else:
                self.tried.append(words)
            raise Stopped
        self.backend.send = die

    def stopped(self, seconds=2):
        with self.assertRaises(Stopped):
            self.tick(seconds)

    def refuse(self, *types, answer_lost=False):
        """The core does not answer when one of `types` is stored; with `answer_lost` it did store it.
        Returns a function that ends this."""
        append = self.client.append

        def down(ev):
            if ev["type"] in types:
                if answer_lost:
                    append(ev)
                raise ClientError("no answer")
            return append(ev)
        self.client.append = down
        return lambda: setattr(self.client, "append", append)

    def core_down(self):
        """No call to the core is answered until the returned function is called."""
        self.assertNotIn("append", vars(self.client))
        names = [n for n in dir(type(self.client)) if not n.startswith("_") and callable(getattr(self.client, n))]

        def no(*a, **kw):
            raise ClientError("no answer")
        for n in names:
            setattr(self.client, n, no)
        return lambda: [delattr(self.client, n) for n in names]

    def down_tick(self, seconds):
        try:
            self.tick(seconds)
        except ClientError:         # `run_forever` logs it and goes on
            pass

    def notes(self, j):
        return [e.key for e in self.store.events(job=j, type="job.progress")
                if "may not have reached" in e.body["text"] and not e.rejected]

    def wait(self):
        for _ in range(3):
            self.tick(61)

    def once(self, *texts):
        for text in texts:
            self.assertEqual(self.tried.count(text), 1, "never typed again")


class DoneOutcome:
    """What the owner is told about words to the open session of a done job."""

    def test_a_stop_before_the_words_are_typed_is_told_once_after_the_wait(self):
        j = self.done()
        self.queue(j)
        self.stop_at(WORDS)
        self.stopped()
        self.restart()
        self.tick(57)
        self.assertEqual(self.told(), [])
        self.wait()
        self.ends(j, WORDS)
        self.assertEqual(self.store.events(type=UNSURE)[0].body,
                         {"job": j, "input_seq": self.seq(j, WORDS), "session": self.session(j)["id"],
                          "turn": 1, "error": "the runner stopped or the core did not answer"})
        self.restart()
        self.wait()
        self.ends(j, WORDS)

    def lost_unsure(self, how="lost", stored=True, down=0):
        """Typing failed, and the core's reply to `session.input.unsure` is lost; then the core answers
        nothing for `down` passes."""
        j = self.done((WORDS, how))
        self.queue(j)
        back = self.refuse(UNSURE, answer_lost=stored)
        self.down_tick(2)
        back()
        if down:
            del self.client.append          # what `refuse` left, so that `core_down` can replace it
            back = self.core_down()
            for _ in range(down):
                self.down_tick(2)
            back()
        return j

    def test_a_lost_reply_to_unsure_is_told_once_after_the_wait(self):
        for stored in (True, False):
            for down in (0, 40):
                with self.subTest(stored=stored, down=down):
                    if not stored or down:
                        self.setUp()
                    j = self.lost_unsure(stored=stored, down=down)
                    self.assertEqual(self.told(), [])
                    self.tick(2)
                    self.tick(57)
                    self.assertEqual(self.told(), [], "it waits for a sign")
                    self.wait()
                    self.ends(j, WORDS)
                    self.restart()
                    self.wait()
                    self.ends(j, WORDS)

    def test_a_lost_reply_to_unsure_for_words_that_arrived(self):
        for turn in (1, 2):
            with self.subTest(turn=turn):
                if turn > 1:
                    self.setUp()
                j = self.lost_unsure("late")
                self.tick(2)                        # at work on them
                self.at_rest(j, turn, "done")
                self.wait()
                self.ends(j)

    def test_words_that_arrived_and_a_core_that_was_down_meanwhile(self):
        j = self.lost_unsure("late", down=40)
        self.at_rest(j, 2, "done")
        self.wait()
        self.ends(j)

    def test_a_lost_reply_to_unsure_and_a_restart(self):
        j = self.lost_unsure()
        self.restart()
        self.wait()
        self.ends(j, WORDS)

    def test_a_lost_reply_to_unsure_and_to_what_follows(self):
        for stored in (True, False):
            with self.subTest(stored=stored):
                if not stored:
                    self.setUp()
                j = self.lost_unsure()
                self.tick(2)
                back = self.refuse(UNCONFIRMED, answer_lost=stored)
                self.down_tick(61)
                back()
                self.wait()
                self.ends(j, WORDS)

    def test_a_job_that_was_settled_is_not_followed_up_again(self):
        """The runner looks at the words only after another process settled them."""
        j = self.lost_unsure()
        self.record(UNCONFIRMED, {"job": j, "input_seq": self.seq(j, WORDS)}, job=j,
                    key=f"inbox:{self.seq(j, WORDS)}:unconfirmed", source=self.runner.source)
        self.tick(2)
        self.assertEqual(self.runner._unsure, {})
        self.ends(j, WORDS)

    def test_words_that_arrived_before_the_stop_are_not_told(self):
        j = self.done()
        self.queue(j)
        self.stop_at(WORDS, arrived=True)
        self.stopped()
        self.at_rest(j, 2, "done")
        self.restart()
        self.wait()
        self.ends(j)
        self.assertEqual(self.seqs(UNSURE), [])
        self.assertEqual([e.body for e in self.store.events(type=TYPED)],
                         [{"job": j, "input_seq": self.seq(j, WORDS), "seen": True}])

    def test_an_agent_still_busy_with_them_after_the_restart_is_a_sign(self):
        j = self.done()
        self.queue(j)
        self.stop_at(WORDS, arrived=True)
        self.stopped()
        self.restart()
        self.wait()
        self.ends(j)

    def test_a_second_restart_during_the_wait_waits_again_and_tells_once(self):
        j = self.done()
        self.queue(j)
        self.stop_at(WORDS)
        self.stopped()
        self.restart()
        self.tick(50)
        self.restart()
        self.tick(50)
        self.assertEqual(self.told(), [])
        self.wait()
        self.ends(j, WORDS)

    def test_the_first_of_two_is_lost_and_the_second_is_answered(self):
        j = self.done()
        self.queue(j)
        self.queue(j, SECOND)
        self.stop_at(WORDS)
        self.stopped()
        self.restart()
        self.tick(2)
        self.assertEqual(self.t(j).sent, [SECOND], "the others are typed as before")
        self.at_rest(j, 2, "done")
        self.wait()
        self.ends(j, WORDS)

    def test_the_second_of_two_is_lost(self):
        j = self.done()
        self.queue(j)
        self.queue(j, SECOND)
        self.stop_at(SECOND)
        self.tick(2)
        self.at_rest(j, 2, "done")
        self.stopped()
        self.restart()
        self.wait()
        self.ends(j, SECOND)

    def test_a_failure_the_core_does_not_take_is_told_once_it_does(self):
        j = self.done((WORDS, "lost"))
        self.queue(j)
        back = self.refuse(UNSURE)
        self.tick(2)
        self.tick(300)
        self.assertEqual((self.seqs(UNSURE), self.told()), ([], []))
        back()
        self.tick(2)
        self.assertEqual(self.store.events(type=UNSURE)[0].body["error"], "timeout")
        self.tick(58)
        self.assertEqual(self.told(), [], "the wait starts once it is stored")
        self.wait()
        self.ends(j, WORDS)

    def test_a_core_that_is_down_for_minutes(self):
        for how, told in (("lost", [WORDS]), ("late", [])):
            with self.subTest(how=how):
                if how == "late":
                    self.setUp()
                j = self.done((WORDS, how))
                self.queue(j)
                send, back = self.backend.send, []

                def goes_down(*a, _send=send, _back=back, **kw):
                    _back.append(self.core_down())
                    return _send(*a, **kw)
                self.backend.send = goes_down
                self.down_tick(2)
                self.backend.send = send
                if how == "late":
                    self.at_rest(j, 2, "done")
                for _ in range(20):
                    self.down_tick(15)
                back[0]()
                self.wait()
                self.ends(j, *told)

    def test_a_failure_the_core_never_took_survives_a_restart(self):
        j = self.done((WORDS, "lost"))
        self.queue(j)
        back = self.refuse(UNSURE)
        self.tick(2)
        back()
        self.restart()
        self.wait()
        self.ends(j, WORDS)

    def test_a_lost_answer_to_the_stored_words_is_not_told_and_they_are_typed(self):
        j = self.done()
        self.queue(j)
        back = self.refuse(SENT, answer_lost=True)
        self.tick(2)
        back()
        self.tick(2)
        self.at_rest(j, 2, "done")
        self.wait()
        self.ends(j)
        self.assertEqual(self.tried, [WORDS])

    def test_words_the_core_stores_after_the_answer_was_given_up_are_typed(self):
        j = self.done()
        self.queue(j)
        back = self.refuse(SENT)
        self.tick(2)
        back()
        self.at_rest(j, 1, "working")       # not typed again at once: the agent is busy
        self.tick(2)
        late = self.runner.emit(SENT, {"job": j, "input_seq": self.seq(j, WORDS), "turn": 2, "tracked": True},
                                job=j, key=f"inbox:{self.seq(j, WORDS)}:sent")
        self.assertNotIn("_rejected", late["body"])
        self.at_rest(j, 2, "done")
        self.tick(2)
        self.at_rest(j, 3, "done")
        self.wait()
        self.ends(j)
        self.assertEqual(self.tried, [WORDS])

    def test_words_the_core_never_stored_and_someone_withdrew_are_not_looked_at_for_ever(self):
        j = self.done()
        q = self.queue(j)
        back = self.refuse(SENT)
        self.tick(2)
        back()
        self.record("session.input.withdrawn", {"job": j, "input_seq": q.seq, "reason": "x"}, job=j)
        self.wait()
        self.ends(j)
        self.assertEqual(self.runner._open, {})

    def test_words_the_core_never_stored_are_typed_later_as_before(self):
        j = self.done()
        self.queue(j)
        back = self.refuse(SENT)
        self.tick(2)
        back()
        self.tick(2)
        self.assertEqual(self.t(j).sent, [WORDS])
        self.tick(2)
        self.at_rest(j, 2, "done")
        self.wait()
        self.ends(j)
        self.assertEqual(self.runner._open, {})

    def test_a_success_the_core_does_not_take_is_stored_later_and_tells_nothing(self):
        for restarted in (False, True):
            with self.subTest(restarted=restarted):
                if restarted:
                    self.setUp()
                j = self.done()
                self.queue(j)
                back = self.refuse(TYPED)
                self.tick(2)
                self.tick(2)
                self.assertEqual(self.seqs(TYPED), [])
                back()
                if restarted:
                    self.restart()
                self.at_rest(j, 2, "done")
                self.wait()
                self.ends(j)
                self.assertEqual(self.seqs(TYPED), [self.seq(j, WORDS)])

    def test_words_the_status_check_refused_are_queued_again_once_the_core_takes_it(self):
        j = self.done((WORDS, "lost"))
        self.kind = "status_mismatch"
        self.queue(j)
        back = self.refuse("session.input.queued")
        self.tick(2)
        back()
        self.fails = {}
        self.tick(2)
        self.at_rest(j, 2, "done")
        self.wait()
        self.assertEqual(self.t(j).sent, [WORDS])
        self.assertEqual((self.told(), self.seqs(UNSURE)), ([], []))

    def test_workflow_input_is_stored_but_not_told(self):
        j = self.done()
        self.queue(j, sender="roci")
        self.stop_at(WORDS)
        self.stopped()
        self.restart()
        self.wait()
        self.assertEqual((self.seqs(UNSURE), self.seqs(UNCONFIRMED)), ([self.seq(j, WORDS)],) * 2)
        self.assertEqual((self.told(), self.tried), ([], [WORDS]))

    def test_an_event_of_an_older_runner_tells_nothing(self):
        j = self.done()
        q = self.queue(j)
        self.record(SENT, {"job": j, "input_seq": q.seq, "turn": 1, "session": self.session(j)["id"]},
                    job=j, source="runner:m1", key=f"inbox:{q.seq}:sent")
        self.restart()
        self.wait()
        self.ends(j)
        self.assertEqual((self.seqs(UNSURE), self.seqs(TYPED)), ([], []))

    def test_another_machines_words_are_left_to_its_runner(self):
        j = self.done()
        q = self.queue(j)
        self.record(SENT, {"job": j, "input_seq": q.seq, "turn": 1, "tracked": True}, job=j, source="runner:m2")
        self.restart()
        self.wait()
        self.ends(j)

    def test_an_error_no_backend_should_raise_is_followed_up_too(self):
        j = self.done()
        self.queue(j)
        send = self.backend.send

        def broken(ref, text, only_if=None):
            self.tried.append(text)
            raise OSError("no pipe")
        self.backend.send = broken
        self.tick(2)
        self.backend.send = send
        self.wait()
        self.ends(j, WORDS)
        self.assertEqual(self.store.events(type=UNSURE)[0].body["error"], "OSError")


class DoneRunOutcomeTest(DoneOutcome, OutcomeCase):
    make = DoneCase.done_run


class EndedOutcomeTest(OutcomeCase):
    def test_a_job_that_is_cancelled_during_the_typing_and_a_lost_reply_to_unsure(self):
        for make in (self.active_talk, self.active_run):
            with self.subTest(make=make.__name__):
                if make != self.active_talk:
                    self.setUp()
                self.fails = {WORDS: "lost"}
                j = make()
                send = self.backend.send

                def cancelled(ref, text, only_if=None):
                    if text == WORDS:
                        self.record("job.cancelled", {"reason": "stop"}, job=j)
                    return send(ref, text, only_if)
                self.backend.send = cancelled
                self.queue(j)
                back = self.refuse(UNSURE, answer_lost=True)
                self.down_tick(2)
                back()
                self.wait()
                self.assertEqual((self.told(), self.tried.count(WORDS)), ([WORDS], 1))
                self.restart()
                self.wait()
                self.assertEqual((self.told(), self.tried.count(WORDS)), ([WORDS], 1))


class DoneTalkOutcomeTest(DoneOutcome, OutcomeCase):
    make = DoneCase.done_talk


class ActiveTalkOutcomeTest(OutcomeCase):
    def check_unsure(self, j, summary, *texts):
        self.ended_unsure_result(j, summary, *texts)
        self.wait()
        self.restart()
        self.wait()
        self.assertEqual(self.told(), list(texts))
        self.assertEqual((self.seqs(UNSURE), self.seqs(UNCONFIRMED)), ([], []), "its result named them")

    def ended_unsure_result(self, j, summary, *texts):
        job = self.store.get_job(j)
        self.assertEqual(job["state"], "done", self.logs[-3:])
        self.assertEqual(job["result"], {"verdict": "partial", "summary": summary,
                                         "unsure_inputs": [self.seq(j, t) for t in texts]})

    def test_a_stop_before_the_words_are_typed_ends_it_partial(self):
        j = self.active_talk()
        self.queue(j)
        self.stop_at(WORDS)
        self.stopped()
        self.restart()
        self.tick(57)
        self.running(j)
        self.tick(5)
        self.check_unsure(j, self.ONE, WORDS)
        self.once(WORDS)

    def test_words_that_arrived_before_the_stop_end_it_ok(self):
        j = self.active_talk()
        self.queue(j)
        self.stop_at(WORDS, arrived=True)
        self.stopped()
        self.at_rest(j, 1, "done")
        self.restart()
        self.wait()
        self.ended_ok(j)
        self.assertEqual((self.told(), self.seqs(UNSURE)), ([], []))
        self.assertEqual(self.runner._open, {})

    def test_the_first_of_two_is_lost(self):
        j = self.active_talk()
        self.queue(j)
        self.queue(j, SECOND)
        self.stop_at(WORDS)
        self.stopped()
        self.restart()
        self.tick(2)
        self.at_rest(j, 1, "done")
        self.wait()
        self.check_unsure(j, self.ONE_OF_TWO, WORDS)
        self.once(WORDS, SECOND)

    def test_a_second_restart_during_the_wait(self):
        j = self.active_talk()
        self.queue(j)
        self.stop_at(WORDS)
        self.stopped()
        self.restart()
        self.tick(50)
        self.restart()
        self.tick(50)
        self.running(j)
        self.tick(10)
        self.check_unsure(j, self.ONE, WORDS)

    def test_a_failure_the_core_does_not_take(self):
        self.fails = {WORDS: "lost"}
        j = self.active_talk()
        self.queue(j)
        back = self.refuse("job.progress")
        self.tick(2)
        back()
        self.tick(2)
        self.tick(58)
        self.running(j)
        self.tick(5)
        self.check_unsure(j, self.ONE, WORDS)
        self.once(WORDS)

    def test_a_core_that_is_down_for_minutes(self):
        self.fails = {WORDS: "lost"}
        j = self.active_talk()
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
        self.tick(2)
        self.running(j)
        self.wait()
        self.check_unsure(j, self.ONE, WORDS)
        self.once(WORDS)

    def test_a_lost_answer_to_the_stored_words(self):
        j = self.active_talk()
        self.queue(j)
        back = self.refuse(SENT, answer_lost=True)
        self.tick(2)
        back()
        self.tick(2)
        self.at_rest(j, 1, "done")
        self.wait()
        self.ended_ok(j)
        self.assertEqual((self.tried, self.told()), ([WORDS], []))

    def test_a_job_that_is_lost_after_the_stop_does_not_hide_them(self):
        j = self.active_talk()
        self.queue(j)
        self.stop_at(WORDS)
        self.stopped()
        self.record("job.lost", {"reason": "lease"}, job=j)
        self.restart()
        self.wait()
        self.assertEqual(self.told(), [WORDS])
        self.once(WORDS)

    def test_an_active_talk_job_names_them_in_its_result_not_in_a_note(self):
        j = self.active_talk()
        self.queue(j)
        self.stop_at(WORDS)
        self.stopped()
        self.restart()
        self.backend.find(self.session(j)["terminal_name"]).labels["roci.job"] = "J-other"   # cannot end
        self.wait()
        self.running(j)
        self.assertEqual((self.notes(j), self.seqs(UNSURE)), ([], []))

    def test_an_event_of_an_older_runner_still_ends_it_ok(self):
        j = self.active_talk()
        q = self.queue(j)
        self.record(SENT, {"job": j, "input_seq": q.seq, "turn": 0, "session": self.session(j)["id"]},
                    job=j, source="runner:m1", key=f"inbox:{q.seq}:sent")
        self.restart()
        self.wait()
        self.ended_ok(j)
        self.assertEqual(self.told(), [])


class ActiveRunOutcomeTest(OutcomeCase):
    """An active run job gets the note of a known failure, and the owner is told once."""

    def noted(self, j, *texts):
        self.assertEqual(self.notes(j), [f"inbox:{self.seq(j, t)}:unsure" for t in texts])
        self.assertEqual((self.told(), self.seqs(UNSURE)), (list(texts), [self.seq(j, t) for t in texts]))
        self.assertEqual(self.runner._open, {})

    def test_a_stop_before_the_words_are_typed_is_noted_once(self):
        j = self.active_run()
        self.queue(j)
        self.stop_at(WORDS)
        self.stopped()
        self.restart()
        self.wait()
        self.noted(j, WORDS)
        self.once(WORDS)
        self.restart()
        self.wait()
        self.noted(j, WORDS)

    def test_without_a_nudge_the_note_waits_the_grace(self):
        self.g, j, _ = self.started()
        self.at_rest(j, 0)
        self.queue(j)
        self.stop_at(WORDS)
        self.stopped()
        self.restart()
        self.tick(57)
        self.assertEqual(self.notes(j), [])
        self.wait()
        self.noted(j, WORDS)

    def test_words_that_arrived_before_the_stop_are_not_noted(self):
        j = self.active_run()
        self.queue(j)
        self.stop_at(WORDS, arrived=True)
        self.stopped()
        self.at_rest(j, 2, "done")
        self.restart()
        self.wait()
        self.noted(j)

    def test_the_first_of_two_is_lost(self):
        j = self.active_run()
        self.queue(j)
        self.queue(j, SECOND)
        self.stop_at(WORDS)
        self.stopped()
        self.restart()
        self.at_rest(j, 2, "done")
        self.wait()
        self.noted(j, WORDS)
        self.once(WORDS, SECOND)

    def test_a_failure_the_core_does_not_take(self):
        self.fails = {WORDS: "lost"}
        j = self.active_run()
        self.queue(j)
        back = self.refuse("job.progress")
        self.tick(2)
        back()
        self.wait()
        self.noted(j, WORDS)
        self.once(WORDS)

    def test_a_lost_answer_to_the_stored_words(self):
        j = self.active_run()
        self.queue(j)
        back = self.refuse(SENT, answer_lost=True)
        self.tick(2)
        back()
        self.tick(2)
        self.at_rest(j, 2, "done")
        self.wait()
        self.noted(j)
        self.once(WORDS)

    def test_a_nudge_of_another_job_does_not_cut_the_wait_short(self):
        self.g, j, _ = self.started()
        self.at_rest(j, 0)
        other = self.job(self.goal())
        self.tick(2)
        self.at_rest(other, 1)
        self.queue(j)
        self.stop_at(WORDS)
        self.stopped()
        self.restart()
        self.assertTrue(self.t(other).sent, "nudged")
        self.assertEqual(self.notes(j), [])
        self.wait()
        self.noted(j, WORDS)

    def test_a_job_cancelled_while_his_words_are_typed_is_told(self):
        self.fails = {WORDS: "lost"}
        j = self.active_run()
        self.queue(j)
        send = self.backend.send

        def cancelled_first(*a, **kw):
            self.record("job.cancelled", {"reason": "stop"}, job=j)
            return send(*a, **kw)
        self.backend.send = cancelled_first
        self.tick(2)
        self.wait()
        self.assertEqual((self.store.get_job(j)["state"], self.told()), ("cancelled", [WORDS]))
        self.once(WORDS)

    def test_a_job_that_ended_while_the_runner_was_down_is_told(self):
        j = self.active_run()
        self.queue(j)
        self.stop_at(WORDS)
        self.stopped()
        self.record("job.result", {"verdict": "ok", "summary": "delivered"}, job=j, key=f"{j}:result:1")
        self.before = self.store.get_job(j)
        self.restart()
        self.wait()
        self.ends(j, WORDS)


class OpenInputsTest(unittest.TestCase):
    def ev(self, type_, key=None, **body):
        return {"job": "J-1", "type": type_, "key": key, "ts": "t1", "body": body}

    def test_only_a_marked_event_with_no_outcome_is_open(self):
        sent = self.ev(SENT, input_seq=1, turn=3, tracked=True)
        self.assertEqual(open_inputs([sent], "J-1"), {1})
        self.assertEqual(open_inputs([sent], "J-2"), set())
        self.assertEqual(unsure_inputs([sent], "J-1"), ([1], 1, "t1"))
        for outcome in (self.ev(TYPED, input_seq=1), self.ev(UNSURE, input_seq=1),
                        self.ev("job.progress", key="inbox:1:unsure"),
                        self.ev("session.input.queued", key="inbox:1:again"),
                        self.ev("job.result", unsure_inputs=[1])):
            self.assertEqual(open_inputs([sent, outcome], "J-1"), set(), outcome)
        self.assertEqual(open_inputs([self.ev(SENT, input_seq=1, turn=3)], "J-1"), set())
        self.assertEqual(open_inputs([self.ev(SENT, input_seq=1, tracked=True, _rejected="x")], "J-1"), set())
        self.assertEqual(unsure_inputs([sent, self.ev(TYPED, input_seq=1)], "J-1"), ([], 1, None))


del DoneCase


if __name__ == "__main__":
    unittest.main()
