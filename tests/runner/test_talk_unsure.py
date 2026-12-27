"""A talk job whose words may not have reached the agent: typing them failed with anything but a
status mismatch. They are never typed again; the job ends `ok` only when the agent was seen to act on
them, else `partial`, naming them for the core (`engine.talk.tell_unsure`)."""

import unittest

from roci.backends.base import BackendError
from roci.engine import talk as talk_apply
from roci.runner.runner import Runner
from roci.runner.session_ids import SessionIds
from roci.runner.talking import unsure_inputs

from .test_talk_runner import CLAUDE_ID, WORDS
from .test_talk_runner import TalkCase as _TalkCase

SECOND = "Owner (via Roci): and rebase"


class UnsureCase(_TalkCase):
    def setUp(self):
        super().setUp()
        self.fails = {}             # text -> "lost" (never arrives) | "late" (arrives, then the call fails)
        self.kind = "timeout"
        self.tried = []
        real = self.backend.send

        def send(ref, text, only_if=None):
            self.tried.append(text)
            how = self.fails.get(text)
            if how == "late":
                real(ref, text, only_if)
            if how:
                raise BackendError("send failed", self.kind)
            return real(ref, text, only_if)
        self.backend.send = send

    def begin(self, *texts):
        """A talk job at rest with `texts` queued."""
        g = self.goal()
        j = self.talk(g, resume={"agent": "claude", "id": CLAUDE_ID, "cwd": self.tmp}, text=None)
        for text in texts:
            self.queue(j, text)
        self.runner.start()
        self.at_rest(j, 0)
        return j

    def at_rest(self, j, turn, status="idle"):
        self.backend.set_status(self.t(j).name, status, turn=turn)

    def restart(self):
        self.runner = Runner(self.client, self.registry, {"fake": self.backend}, machine="m1",
                             state_dir=self.tmp, clock=self.clock, log=self.logs.append,
                             session_ids=SessionIds(codex_db=self.codex_db))
        self.clock.advance(2)
        self.runner.start()

    def seq(self, j, text):
        return next(e.seq for e in self.store.events(job=j, type="session.input.queued") if e.body["text"] == text)

    def running(self, j):
        self.assertEqual(self.store.get_job(j)["state"], "running", self.logs[-3:])

    def ended_ok(self, j):
        job = self.store.get_job(j)
        self.assertEqual(job["state"], "done", self.logs[-3:])
        self.assertEqual(job["result"], {"verdict": "ok", "summary": "talk turn delivered"})

    def ended_unsure(self, j, summary, *texts):
        job = self.store.get_job(j)
        self.assertEqual(job["state"], "done", self.logs[-3:])
        self.assertEqual(job["result"], {"verdict": "partial", "summary": summary,
                                         "unsure_inputs": [self.seq(j, t) for t in texts]})
        self.assertNotIn(j, self.runner.held)
        self.assertIsNotNone(self.t(j), "the session stays open")
        for text in texts:
            self.assertEqual(self.tried.count(text), 1, "never typed again")

    ONE = "The message may not have reached the agent; it was not typed again"
    ONE_OF_TWO = "1 of 2 messages may not have reached the agent; not typed again"


class OneMessageTest(UnsureCase):
    def test_words_that_never_arrive_do_not_end_the_job_ok(self):
        self.fails = {WORDS: "lost"}
        j = self.begin(WORDS)
        self.tick(2)
        self.tick(2)
        self.tick(59)
        self.running(j)
        self.tick(1)
        self.ended_unsure(j, self.ONE, WORDS)

    def test_a_send_that_took_longer_than_the_wait_still_gets_the_wait(self):
        self.fails = {WORDS: "lost"}
        j = self.begin(WORDS)
        send = self.backend.send

        def slow(*a, **kw):
            self.clock.advance(120)
            return send(*a, **kw)
        self.backend.send = slow
        self.tick(2)
        self.tick(2)
        self.running(j)
        self.at_rest(j, 1, "done")
        self.tick(2)
        self.ended_ok(j)

    def test_the_wait_counts_from_the_failure_not_from_the_start(self):
        self.fails = {WORDS: "lost"}
        j = self.begin()
        self.queue(j, WORDS)
        self.at_rest(j, 0, "working")
        self.tick(300)
        self.at_rest(j, 1)
        self.tick(2)
        self.tick(2)
        self.tick(59)
        self.running(j)
        self.tick(1)
        self.ended_unsure(j, self.ONE, WORDS)

    def test_words_that_arrived_after_all_end_it_ok(self):
        self.fails = {WORDS: "late"}
        j = self.begin(WORDS)
        self.tick(2)
        self.tick(100)
        self.running(j)
        self.at_rest(j, 1, "done")
        self.tick(2)
        self.ended_ok(j)
        self.assertEqual(self.tried, [WORDS])

    def test_a_turn_that_ended_between_two_looks_is_a_sign_too(self):
        self.fails = {WORDS: "lost"}
        j = self.begin(WORDS)
        self.tick(2)
        self.at_rest(j, 1, "done")
        self.tick(61)
        self.ended_ok(j)

    def test_every_other_kind_of_failure_counts(self):
        self.fails = {WORDS: "lost"}
        for kind in ("error", "blocked", "spawn"):
            with self.subTest(kind=kind):
                self.kind, self.tried = kind, []
                j = self.begin(WORDS)
                self.tick(2)
                self.tick(2)
                self.tick(60)
                self.ended_unsure(j, self.ONE, WORDS)

    def test_a_status_mismatch_is_typed_again_as_before(self):
        self.fails, self.kind = {WORDS: "lost"}, "status_mismatch"
        j = self.begin(WORDS)
        self.tick(2)
        self.fails = {}
        self.tick(2)
        self.tick(2)
        self.at_rest(j, 1, "done")
        self.tick(2)
        self.ended_ok(j)
        self.assertEqual(self.tried, [WORDS, WORDS])

    def test_a_terminal_lost_at_the_send_and_resumed_is_no_sign(self):
        self.fails, self.kind = {WORDS: "lost"}, "not_found"
        j = self.begin(WORDS)
        self.tick(2)
        self.backend.lose(self.t(j).name)
        self.tick(2)
        self.tick(2)                    # the resumed agent boots: `working`
        self.at_rest(j, 1)
        self.tick(61)
        self.ended_unsure(j, self.ONE, WORDS)


class SeveralMessagesTest(UnsureCase):
    def test_the_answer_to_the_second_says_nothing_about_the_first(self):
        self.fails = {WORDS: "lost"}
        j = self.begin(WORDS, SECOND)
        self.tick(2)
        self.tick(2)
        self.assertEqual(self.t(j).sent, [SECOND], "the others are typed as before")
        self.tick(2)
        self.at_rest(j, 1, "done")
        self.tick(2)
        self.ended_unsure(j, self.ONE_OF_TWO, WORDS)

    def test_the_answer_to_the_first_says_nothing_about_the_second(self):
        self.fails = {SECOND: "lost"}
        j = self.begin(WORDS, SECOND)
        self.tick(2)
        self.tick(2)
        self.at_rest(j, 1, "done")
        self.tick(2)
        self.tick(2)
        self.tick(59)
        self.running(j)
        self.tick(1)
        self.ended_unsure(j, self.ONE_OF_TWO, SECOND)

    def test_the_first_arrived_late_and_the_second_was_typed(self):
        self.fails = {WORDS: "late"}
        j = self.begin(WORDS, SECOND)
        self.tick(2)
        self.tick(2)
        self.at_rest(j, 1, "done")
        self.tick(2)
        self.tick(2)
        self.at_rest(j, 2, "done")
        self.tick(2)
        self.ended_ok(j)

    def test_both_fail(self):
        self.fails = {WORDS: "lost", SECOND: "lost"}
        j = self.begin(WORDS, SECOND)
        self.tick(2)
        self.tick(2)
        self.tick(2)
        self.tick(60)
        self.ended_unsure(j, "2 of 2 messages may not have reached the agent; not typed again", WORDS, SECOND)


class RestartTest(UnsureCase):
    def test_a_restart_after_the_failure_waits_again_and_ends_the_same(self):
        self.fails = {WORDS: "lost"}
        j = self.begin(WORDS)
        self.tick(2)
        self.tick(50)
        self.restart()
        self.tick(58)
        self.running(j)
        self.tick(3)
        self.ended_unsure(j, self.ONE, WORDS)

    def test_a_sign_seen_before_the_restart_still_counts(self):
        self.fails = {WORDS: "late"}
        j = self.begin(WORDS)
        self.tick(2)
        self.tick(2)
        self.restart()
        self.at_rest(j, 1, "done")
        self.tick(61)
        self.ended_ok(j)

    def test_a_sign_seen_after_the_restart_counts(self):
        self.fails = {WORDS: "late"}
        j = self.begin(WORDS)
        self.tick(2)
        self.restart()
        self.at_rest(j, 1, "done")
        self.tick(61)
        self.ended_ok(j)

    def test_a_restart_between_two_messages(self):
        self.fails = {WORDS: "lost"}
        j = self.begin(WORDS, SECOND)
        self.tick(2)
        self.restart()
        self.assertEqual(self.t(j).sent, [SECOND])
        self.tick(2)
        self.at_rest(j, 1, "done")
        self.tick(61)
        self.ended_unsure(j, self.ONE_OF_TWO, WORDS)


class UnsureInputsTest(unittest.TestCase):
    """The rules read from the events alone."""

    def read(self, *steps):
        """`("sent", seq)`, `("unsure" | "again", seq)`, `("status", status, turn)`, `("resumed",)`."""
        events = []
        for n, (what, *a) in enumerate(steps):
            e = {"job": "J-1", "ts": f"t{n}"}
            if what == "sent":
                e.update(type="session.input.sent", body={"input_seq": a[0], "turn": 3})
            elif what == "unsure":
                e.update(type="job.progress", key=f"inbox:{a[0]}:unsure", body={})
            elif what == "again":
                e.update(type="session.input.queued", key=f"inbox:{a[0]}:again", body={})
            elif what == "status":
                e.update(type="session.status", body={"status": a[0], "turn": a[1]})
            else:
                e.update(type="session.resumed", body={})
            events += [e, {**e, "job": "J-2"}]      # another job of the goal changes nothing
        return unsure_inputs(events, "J-1")

    def test_what_is_a_sign_that_it_arrived(self):
        failed = [("sent", 1), ("unsure", 1)]
        for status, turn, sign in (("working", 3, True), ("blocked", 3, True), ("done", 4, True), ("idle", 3, False),
                                   ("error", 3, False), ("gone", 4, False)):
            with self.subTest(status=status, turn=turn):
                self.assertEqual(self.read(*failed, ("status", status, turn)),
                                 ([], 1, None) if sign else ([1], 1, "t1"))

    def test_a_sign_while_an_earlier_input_is_unanswered_says_nothing(self):
        self.assertEqual(self.read(("sent", 1), ("sent", 2), ("unsure", 2), ("status", "working", 3)),
                         ([2], 2, "t2"))
        self.assertEqual(self.read(("sent", 1), ("status", "working", 3), ("sent", 2), ("unsure", 2),
                                   ("status", "done", 4)), ([], 2, None))

    def test_an_input_typed_later_ends_the_wait_for_the_one_before(self):
        self.assertEqual(self.read(("sent", 1), ("unsure", 1), ("sent", 2), ("status", "working", 3)), ([1], 2, None))

    def test_a_resumed_terminal_is_no_sign(self):
        self.assertEqual(self.read(("sent", 1), ("unsure", 1), ("resumed",), ("status", "working", 0)),
                         ([1], 1, "t1"))

    def test_an_input_the_status_check_refused_was_not_typed(self):
        self.assertEqual(self.read(("sent", 1), ("again", 1), ("sent", 2), ("unsure", 2), ("status", "working", 3)),
                         ([], 1, None))

    def test_a_refused_event_does_not_count(self):
        sent = {"job": "J-1", "type": "session.input.sent", "body": {"input_seq": 1, "_rejected": "already sent"}}
        self.assertEqual(unsure_inputs([sent], "J-1"), ([], 0, None))


class OtherJobsTest(UnsureCase):
    def test_a_run_job_does_as_before(self):
        self.fails = {SECOND: "lost"}
        g, run, s = self.started()
        self.queue(run, SECOND)
        self.backend.set_status(s["terminal_name"], "idle", turn=1)
        self.tick(5)
        self.assertEqual(self.store.inbox(job=run), [])
        self.assertIn("may not have reached", self.store.get_job(run)["progress"])
        self.assertEqual(self.store.get_job(run)["state"], "running")
        self.assertEqual(self.tried, [SECOND])

    def test_later_words_to_a_done_talk_job_leave_its_result_alone(self):
        self.fails = {SECOND: "lost"}
        j = self.begin(WORDS)
        self.tick(2)
        self.tick(2)
        self.at_rest(j, 1, "done")
        self.tick(2)
        self.ended_ok(j)
        self.queue(j, SECOND)
        self.tick(2)
        self.tick(61)
        self.ended_ok(j)
        self.assertEqual(self.tried, [WORDS, SECOND])


class ToldTest(UnsureCase):
    def test_what_the_runner_reports_is_what_the_core_tells(self):
        self.fails = {WORDS: "lost"}
        j = self.begin(WORDS, SECOND)
        self.tick(2)
        self.tick(2)
        self.tick(2)
        self.at_rest(j, 1, "done")
        self.tick(2)
        talk_apply.tell_unsure(self.store, self.registry, self.store.events(), self.clock())
        [told] = self.store.list_effects(kind="telegram.send")
        self.assertIn(WORDS, told["payload"]["text"])
        self.assertNotIn(SECOND, told["payload"]["text"])


if __name__ == "__main__":
    unittest.main()
