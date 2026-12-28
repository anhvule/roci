"""Later words typed into the open session of a job that is already `done`, when typing them fails
with anything but a status mismatch: the runner stores `session.input.unsure`, waits the start grace
for a sign that they arrived, else stores `session.input.unconfirmed`, on which the core tells the owner
(`engine.talk.tell_unsure`). Never typed again; the job keeps its state and result."""

import unittest

from roci.engine import talk as talk_apply
from roci.runner.client import ClientError
from roci.runner.talking import unsure_inputs

from .test_talk_runner import CLAUDE_ID, WORDS
from .test_talk_unsure import SECOND, UnsureCase

UNSURE, UNCONFIRMED = "session.input.unsure", "session.input.unconfirmed"


class DoneCase(UnsureCase):
    def done_run(self):
        g, j, _ = self.started()
        self.record("job.result", {"verdict": "ok", "summary": "delivered"}, job=j, key=f"{j}:result:1")
        return self.rest(g, j)

    def done_talk(self):
        g = self.goal()
        j = self.talk(g, resume={"agent": "claude", "id": CLAUDE_ID, "cwd": self.tmp}, text=None)
        self.runner.start()
        self.at_rest(j, 0)
        self.tick(61)
        return self.rest(g, j)

    def rest(self, g, j):
        """The job is done and its session at rest on turn 1."""
        self.at_rest(j, 1)
        self.tick(2)
        self.tick(2)
        self.before = self.store.get_job(j)
        self.assertEqual(self.before["state"], "done", self.logs[-3:])
        self.g = g
        return j

    def done(self, *fails):
        """The done job of this class; typing each `(text, how)` of `fails` fails."""
        self.fails = dict(fails)
        return self.make()

    def told(self):
        for _ in range(2):          # the same events again tell nothing new
            talk_apply.tell_unsure(self.store, self.registry, self.store.events(), self.clock())
        return [e["payload"]["text"].split("It was: ")[1]
                for e in self.store.list_effects(goal=self.g, kind="telegram.send")]

    def seqs(self, type_):
        return [e.body["input_seq"] for e in self.store.events(type=type_)]

    def ends(self, j, *texts):
        """`texts` are told, once each; nothing was typed twice; the job is as it was."""
        self.assertEqual(self.told(), list(texts))
        self.assertEqual(self.seqs(UNCONFIRMED), [self.seq(j, t) for t in texts])
        self.assertEqual(self.runner._unsure, {}, "settled: not looked at again")
        for text in set(self.tried):
            self.assertEqual(self.tried.count(text), 1, "never typed again")
        job = self.store.get_job(j)
        self.assertEqual((job["state"], job["result"]), (self.before["state"], self.before["result"]))


class OneMessage:
    def test_words_that_never_arrive_are_told_once_after_the_wait(self):
        j = self.done((WORDS, "lost"))
        self.queue(j)
        self.tick(2)
        self.assertEqual(self.seqs(UNSURE), [self.seq(j, WORDS)])
        self.assertEqual(self.store.events(type=UNSURE)[0].body,
                         {"job": j, "input_seq": self.seq(j, WORDS), "session": self.session(j)["id"],
                          "turn": 1, "error": "timeout"})
        self.tick(59)
        self.assertEqual(self.told(), [])
        self.tick(1)
        self.assertEqual(self.told(), [WORDS])
        for _ in range(3):
            self.tick(61)
        self.ends(j, WORDS)
        self.assertEqual([e for e in self.store.events(job=j) if e.rejected], [], "no refused note")

    def test_words_that_arrived_after_all_are_not_told(self):
        j = self.done((WORDS, "late"))
        self.queue(j)
        self.tick(2)
        self.tick(2)
        self.at_rest(j, 2, "done")
        self.tick(61)
        self.tick(61)
        self.ends(j)

    def test_a_turn_that_ended_between_two_looks_is_a_sign_too(self):
        j = self.done((WORDS, "lost"))
        self.queue(j)
        self.tick(2)
        self.at_rest(j, 2, "done")
        self.tick(61)
        self.ends(j)

    def test_a_send_that_took_longer_than_the_wait_still_gets_the_wait(self):
        j = self.done((WORDS, "lost"))
        send = self.backend.send

        def slow(*a, **kw):
            self.clock.advance(120)
            return send(*a, **kw)
        self.backend.send = slow
        self.queue(j)
        self.tick(2)
        self.tick(2)
        self.assertEqual(self.told(), [])
        self.tick(58)
        self.ends(j, WORDS)

    def test_a_status_mismatch_is_typed_again_as_before(self):
        j = self.done((WORDS, "lost"))
        self.kind = "status_mismatch"
        self.queue(j)
        self.tick(2)
        self.fails = {}
        self.tick(2)
        self.tick(61)
        self.assertEqual(self.tried, [WORDS, WORDS])
        self.assertEqual((self.told(), self.seqs(UNSURE), self.seqs(UNCONFIRMED)), ([], [], []))

    def test_a_terminal_lost_at_the_send_is_told(self):
        j = self.done((WORDS, "lost"))
        self.kind = "not_found"
        self.queue(j)
        self.tick(2)
        self.backend.lose(self.t(j).name)
        self.tick(2)
        self.tick(60)
        self.ends(j, WORDS)

    def test_a_goal_that_ends_during_the_wait_does_not_hide_it(self):
        j = self.done((WORDS, "lost"))
        self.queue(j)
        self.tick(2)
        self.record("goal.state", {"state": "dropped"}, goal=self.g)
        self.record("job.cleaned", {"reason": "goal dropped"}, job=j)
        self.before = self.store.get_job(j)
        self.tick(61)
        self.ends(j, WORDS)

    def test_a_core_that_does_not_answer_gets_it_on_a_later_tick(self):
        j = self.done((WORDS, "lost"))
        self.queue(j)
        self.tick(2)
        append = self.client.append

        def down(ev):
            if ev["type"] == UNCONFIRMED:
                raise ClientError("no answer")
            return append(ev)
        self.client.append = down
        self.queue(j, SECOND)
        self.tick(61)
        self.assertEqual(self.told(), [])
        self.assertEqual(self.t(j).sent, [SECOND], "the other words are still typed")
        self.client.append = append
        self.tick(2)
        self.ends(j, WORDS)

    def test_workflow_input_that_fails_is_stored_but_not_told(self):
        j = self.done((WORDS, "lost"))
        self.queue(j, sender="roci")
        self.tick(2)
        self.tick(61)
        self.assertEqual((self.seqs(UNSURE), self.seqs(UNCONFIRMED)), ([self.seq(j, WORDS)],) * 2)
        self.assertEqual((self.told(), self.tried), ([], [WORDS]))


class SeveralMessages:
    def test_the_answer_to_the_second_says_nothing_about_the_first(self):
        j = self.done((WORDS, "lost"))
        self.queue(j)
        self.queue(j, SECOND)
        self.tick(2)
        self.tick(2)
        self.assertEqual(self.t(j).sent, [SECOND], "the others are typed as before")
        self.tick(2)
        self.at_rest(j, 2, "done")
        self.tick(61)
        self.ends(j, WORDS)

    def test_only_the_second_fails(self):
        j = self.done((SECOND, "lost"))
        self.queue(j)
        self.queue(j, SECOND)
        self.tick(2)
        self.tick(2)
        self.at_rest(j, 2, "done")
        self.tick(2)
        self.tick(2)
        self.tick(61)
        self.ends(j, SECOND)

    def test_both_fail(self):
        j = self.done((WORDS, "lost"), (SECOND, "lost"))
        self.queue(j)
        self.queue(j, SECOND)
        self.tick(2)
        self.tick(2)
        self.tick(61)
        self.ends(j, WORDS, SECOND)

    def test_the_first_arrived_late_and_the_second_was_typed(self):
        j = self.done((WORDS, "late"))
        self.queue(j)
        self.queue(j, SECOND)
        self.tick(2)
        self.tick(2)
        self.at_rest(j, 2, "done")
        self.tick(2)
        self.tick(61)
        self.assertEqual(self.t(j).sent, [WORDS, SECOND])
        self.ends(j)


class Restart:
    def test_a_restart_during_the_wait_waits_again_and_tells_once(self):
        j = self.done((WORDS, "lost"))
        self.queue(j)
        self.tick(2)
        self.tick(50)
        self.restart()
        self.tick(58)
        self.assertEqual(self.told(), [])
        self.tick(3)
        self.ends(j, WORDS)

    def test_a_sign_before_or_after_the_restart_counts(self):
        for before in (True, False):
            with self.subTest(before=before):
                if not before:
                    self.setUp()
                j = self.done((WORDS, "late"))
                self.queue(j)
                self.tick(2)
                if before:
                    self.tick(2)
                self.restart()
                self.at_rest(j, 2, "done")
                self.tick(61)
                self.tick(61)
                self.ends(j)

    def test_a_restart_after_it_was_told_tells_nothing_more(self):
        j = self.done((WORDS, "lost"))
        self.queue(j)
        self.tick(2)
        self.tick(61)
        self.restart()
        self.assertEqual(self.runner._unsure, {}, "it has its outcome")
        self.tick(61)
        self.tick(61)
        self.ends(j, WORDS)

    def test_another_machines_failure_is_left_to_its_runner(self):
        j = self.done()
        q = self.queue(j)
        self.record("session.input.sent", {"job": j, "input_seq": q.seq, "turn": 1}, job=j)
        self.record(UNSURE, {"job": j, "input_seq": q.seq, "turn": 1}, job=j, source="runner:m2")
        self.restart()
        self.tick(61)
        self.ends(j)


class DoneTalkTest(OneMessage, SeveralMessages, Restart, DoneCase):
    make = DoneCase.done_talk


class DoneRunTest(OneMessage, SeveralMessages, Restart, DoneCase):
    make = DoneCase.done_run


class JobStateTest(DoneCase):
    def test_a_run_job_that_ends_while_his_words_are_typed(self):
        self.g, j, s = self.started()
        self.fails = {WORDS: "lost"}
        self.at_rest(j, 1)
        self.queue(j)
        send = self.backend.send

        def ends_first(*a, **kw):
            self.record("job.result", {"verdict": "ok", "summary": "delivered"}, job=j, key=f"{j}:result:1")
            return send(*a, **kw)
        self.backend.send = ends_first
        self.tick(2)
        self.before = self.store.get_job(j)
        self.assertEqual(self.before["state"], "done")
        self.tick(61)
        self.ends(j, WORDS)

    def test_an_active_run_job_keeps_its_note_and_is_told_once(self):
        self.g, j, s = self.started()
        self.fails = {WORDS: "lost"}
        self.at_rest(j, 1)
        self.queue(j)
        self.tick(2)
        self.assertIn("may not have reached the agent", self.store.get_job(j)["progress"])
        self.record("job.result", {"verdict": "ok", "summary": "delivered"}, job=j, key=f"{j}:result:1")
        self.tick(2)
        self.tick(61)
        self.restart()
        self.tick(61)
        self.assertEqual((self.told(), self.seqs(UNSURE), self.seqs(UNCONFIRMED)),
                         ([WORDS], [self.seq(j, WORDS)], [self.seq(j, WORDS)]))


class UnsureInputsTest(unittest.TestCase):
    def test_the_event_of_a_done_job_counts_like_the_note_of_an_active_one(self):
        sent = {"job": "J-1", "type": "session.input.sent", "body": {"input_seq": 1, "turn": 3}}
        failed = {"job": "J-1", "type": UNSURE, "ts": "t1", "body": {"input_seq": 1}}
        self.assertEqual(unsure_inputs([sent, failed], "J-1"), ([1], 1, "t1"))
        busy = {"job": "J-1", "type": "session.status", "body": {"status": "working", "turn": 3}}
        self.assertEqual(unsure_inputs([sent, failed, busy], "J-1"), ([], 1, None))


if __name__ == "__main__":
    unittest.main()
