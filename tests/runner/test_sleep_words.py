"""Only words that would be typed into a session cancel its sleep (`SessionSleeper.tend_sleep`). What
`Runner._pending` leaves out does not: an answer to an earlier attempt's question, the line of a closed dialog
that another session had, a key press that an older core stored as input, and words for a step the goal is not
at. The sleep pass only looks: withdrawing them stays with the passes that type."""

import unittest

from roci.runner.client import ClientError

from .test_sleep_runner import WORDS, SleepRunnerCase

QUEUED, WITHDRAWN, WOKE = "session.input.queued", "session.input.withdrawn", "session.woke"
PASS_S = 20         # longer than `SLEEP_EVERY_S`: every tick is a sleep pass
KINDS = ("answer", "line", "press", "step")


class SleepWordsCase(SleepRunnerCase):
    def setUp(self):
        super().setUp()
        self.tried = []                     # each try to store a withdrawal: whether the sleep pass made it
        self.down = self.in_pass = False    # down: the core does not answer when a withdrawal is stored
        append, tend_sleep = self.client.append, self.runner.sleeping.tend_sleep

        def store(ev):
            if ev["type"] == WITHDRAWN:
                self.tried.append(self.in_pass)
                if self.down:
                    raise ClientError("no answer")
            return append(ev)

        def tend():
            self.in_pass = True
            try:
                tend_sleep()
            finally:
                self.in_pass = False
        self.client.append, self.runner.sleeping.tend_sleep = store, tend

    def second(self, state="waiting", line=False):
        """A job at rest in its second attempt: it waits on its parent, or is done. With `line` a dialog of
        the first attempt was closed, and its line still waits."""
        self.g, self.j, _ = self.started(worker="napper")
        self.q = self.record("question.asked", {"text": "Which API?"}, goal=self.g, job=self.j).question
        if line:
            self.put("Roci: the card was answered.", key=f"dialog:{self.j}:ask.json:closed")
        self.clock.advance(5)
        self.record("job.lost", {"reason": "lease"}, job=self.j)
        self.record("job.retry", {"attempt": 2}, job=self.j)
        self.tick(5)
        self.s = self.store.session_for_job(self.j)
        self.assertEqual(int(self.s["attempt"]), 2, self.logs)
        self.backend.set_status(self.s["terminal_name"], "done", turn=2)
        if state == "waiting":
            self.record("job.waiting", {"on": "parent"}, job=self.j)
        else:
            self.record("job.result", {"verdict": "ok", "summary": "delivered"}, job=self.j)
        self.tick(PASS_S)
        self.assertEqual(self.store.get_job(self.j)["state"], state)

    def put(self, text, sender="roci", key=None, **more):
        return self.record(QUEUED, {"job": self.j, "text": text, "from": sender, **more}, job=self.j, key=key).seq

    def answer(self):
        """The manager's answer to the question of the job's first attempt."""
        self.record("question.answered", {"answer": "v1", "by": "manager"}, question=self.q, actor="manager")
        self.put("Answer: v1", f"answer:{self.q}", key=f"{self.q}:typed")

    def left_out(self, kind, state="waiting"):
        """Words of this kind wait for a session at rest, and the core takes no withdrawal."""
        self.down = True
        self.second(state, line=kind == "line")
        if kind == "answer":
            self.answer()
        elif kind == "press":
            self.put("", "owner", keys="enter")
        elif kind == "step":
            self.put("restack yourself", only_at="review")
        self.assertEqual(len(self.store.inbox(job=self.j)), 1)

    def closed(self):
        return bool(self.store.get_session(self.s["id"])["closed"])

    def assert_sleeps(self):
        self.assertEqual([e.body["reason"] for e in self.store.events(type=WOKE)], [])
        self.assertTrue(self.closed(), self.logs)
        self.assertIsNone(self.term(self.s))
        self.assertNotIn(True, self.tried, "the sleep pass withdraws nothing")

    def assert_cancelled(self):
        self.assertEqual([e.body["reason"] for e in self.store.events(type=WOKE)],
                         ["sleep cancelled: words wait for it"])
        self.assertFalse(self.closed())
        self.assertNotIn(True, self.tried, "the sleep pass withdraws nothing")


class LeftOutTest(SleepWordsCase):
    """Words that are never typed into this session do not keep it open."""

    def check(self, kind):
        for state in ("waiting", "done"):
            with self.subTest(state=state):
                self.setUp()
                self.left_out(kind, state)
                self.slept(self.j, self.s)
                self.tick(PASS_S)
                self.assert_sleeps()
                self.down = False
                for _ in range(3):
                    self.tick(PASS_S)
                self.assert_sleeps()        # nor do they wake it
                # the core withdraws an answer to an earlier attempt, not the runner (ticket 21)
                self.assertEqual(len(self.store.inbox(job=self.j)), int(kind == "answer"), self.logs)

    def test_an_answer_to_an_earlier_attempt(self):
        self.check("answer")

    def test_the_line_of_a_dialog_another_session_had(self):
        self.check("line")

    def test_a_key_press_an_older_core_stored(self):
        self.check("press")

    def test_words_for_another_step(self):
        self.check("step")

    def test_words_that_came_after_the_job_was_looked_at(self):
        """No pass that types has seen them yet: the sleep pass leaves them as they are."""
        for kind in ("answer", "press", "step"):
            with self.subTest(kind):
                self.setUp()
                self.left_out(kind)
                self.down = False
                self.slept(self.j, self.s)
                self.clock.advance(PASS_S)
                self.runner.now = self.clock()
                self.runner.sleeping.tend_sleep()
                self.assert_sleeps()
                self.assertEqual((self.tried, len(self.store.inbox(job=self.j))), ([], 1))


class TypedTest(SleepWordsCase):
    """Words that would be typed cancel the sleep as before."""

    def cancels(self):
        """The agent is at rest, but the pass that types has not come to the words yet."""
        self.slept(self.j, self.s)
        self.clock.advance(PASS_S)
        self.runner.now = self.clock()
        self.runner.sleeping.tend_sleep()
        self.assert_cancelled()

    def test_words_behind_those_left_out(self):
        for kind in KINDS:
            with self.subTest(kind):
                self.setUp()
                self.left_out(kind)
                self.queue(self.j)
                self.cancels()
                self.tick(PASS_S)
                self.assertEqual(self.term(self.s).sent, [WORDS], self.logs)

    def test_words_for_the_step_the_goal_is_at(self):
        self.second()
        self.put("build again", only_at="build")
        self.cancels()

    def test_an_answer_to_a_question_of_this_session(self):
        self.second()
        self.clock.advance(5)
        self.q = self.record("question.asked", {"text": "Which one?"}, goal=self.g, job=self.j).question
        self.answer()
        self.cancels()

    def test_words_wake_it_although_others_are_left_out(self):
        self.left_out("answer")
        self.slept(self.j, self.s)
        self.tick(PASS_S)
        self.assert_sleeps()
        self.queue(self.j)
        self.tick(2)
        t = self.term(self.store.get_session(self.s["id"]))
        self.backend.set_status(t.name, "done", turn=1)
        for _ in range(3):
            self.tick(5)
        self.assertEqual(t.sent, [WORDS])


class StepWithdrawalTest(SleepWordsCase):
    """The core does not answer when words for another step are withdrawn: they are only left out, like an old
    key press and the line of a closed dialog, and looked at again on the next pass."""

    def test_the_words_behind_them_go_on(self):
        for state in ("waiting", "done"):
            with self.subTest(state=state):
                self.setUp()
                self.left_out("step", state)
                self.put(WORDS, "owner")
                self.tick(5)
                self.assertEqual(self.term(self.s).sent, [WORDS], self.logs)

    def test_a_done_job_is_looked_at_again(self):
        """Also when nothing else waits for it. The same for the kinds that had the guard before."""
        for kind in ("line", "press", "step"):
            with self.subTest(kind):
                self.setUp()
                self.left_out(kind, "done")
                for _ in range(3):
                    self.tick(5)
                self.assertEqual(len(self.store.inbox(job=self.j)), 1)
                self.assertEqual(len([x for x in self.logs if "not withdrawn yet" in x]), 1, self.logs)
                self.down = False
                self.tick(5)
                self.assertEqual(self.store.inbox(job=self.j), [], self.logs)
                n = len(self.tried)
                self.tick(5)
                self.assertEqual((len(self.tried), self.term(self.s).sent), (n, []), "withdrawn once, never typed")
                self.assertNotIn(self.j, self.runner._finished_inbox, "nothing is left to do for it")


if __name__ == "__main__":
    unittest.main()
