"""The owner's answer to a job's question that is never typed, with the runner and the core step together:
he is told once, with the question and his answer, and the answer is never typed after that. An answer that
can still be typed is only waiting: he is told nothing. One whose typing may have started is ticket 16's
case (`test_answer_unsure.py`)."""

import unittest

from roci.model import PICK_VIA

from .test_answer_unsure import BY_MANAGER, V1, V2, AnswerCase
from .test_talk_runner import WORDS
from .test_typing_outcome import SENT

OVER = {"failed": ("job.result", {"verdict": "failed", "summary": "x"}), "lost": ("job.lost", {"reason": "lease"}),
        "cancelled": ("job.cancelled", {"reason": "stop"})}


class UndeliveredCase(AnswerCase):
    def setUp(self):
        super().setUp()
        self.fails = {}

    def new_core(self):
        super().new_core()
        self.core.tell_undelivered = True

    def busy(self, text="Which API?"):
        """An active run job whose agent works; its question is open."""
        self.g, j, _ = self.started()
        q = self.ask(j, text)
        self.at_rest(j, 1, "working")
        self.tick(2)
        return j, q

    def queued(self, answer=None):
        """His answer waits in the inbox, because the agent is busy."""
        j, q = self.busy()
        (answer or self.tap)(q)
        self.tick(2)
        self.assertEqual((self.tried, len(self.store.inbox(job=j))), ([], 1))
        return j, q

    def end(self, j, how="done"):
        """The job is over. The goal is parked, so that the workflow starts no next job here."""
        type_, body = OVER.get(how) or ("job.result", {"verdict": "ok", "summary": "x"})
        self.record(type_, body, job=j)
        if self.store.get_goal(self.g)["state"] != "parked":
            self.record("goal.state", {"state": "parked", "reason": "test"}, goal=self.g)

    def close(self, j):
        """The terminal of the job is gone."""
        del self.backend.terminals[self.t(j).address]

    def passes(self, n=3):
        for _ in range(n):
            self.tick(61)
            self.core.step(self.clock())

    def never(self):
        """The messages about answers that were never typed."""
        return [e["payload"]["text"] for e in self.store.list_effects(kind="telegram.send")
                if "did not reach" in e["payload"]["text"]]

    def told(self, *questions, why=None, typed=0):
        """One message per question and nothing typed, also after both programs started again."""
        self.passes()
        self.restart()
        self.new_core()
        self.passes()
        got = self.never()
        self.assertEqual([m.split(" did not")[0] for m in got], [f"{self.g}: your answer to {q}" for q in questions])
        self.assertEqual(self.messages(), [], "no message of ticket 16 beside it")
        self.assertEqual(len([t for t in self.tried if t in (V1, V2)]), typed)
        self.assertEqual([i for i in self.store.inbox() if str(i["sender"]).startswith("answer:")], [])
        if why:
            self.assertIn(f"did not reach the agent: {why}. Roci did not type it", got[0])
        return got


class QueuedTest(UndeliveredCase):
    def test_the_session_of_a_done_job_is_gone(self):
        j, q = self.queued()
        self.end(j)
        self.close(j)
        before = self.store.get_job(j)
        self.assertEqual(self.told(q), [
            f"{self.g}: your answer to {q} did not reach the agent: {j} finished and its session closed first. "
            "Roci did not type it and will not. If it still matters, send it to the goal as a new message.\n"
            "The question was: Which API?\nYour answer was: B: v2"])
        self.assertEqual(self.store.get_job(j), before)

    def test_the_agent_exited_and_its_shell_is_still_open(self):
        j, q = self.queued()
        self.end(j)
        self.backend.kill_agent(self.session(j)["terminal_name"])
        self.told(q)
        self.assertEqual(self.store.events(type="session.closed")[-1].body["reason"], "agent exited")

    def test_the_job_failed_was_lost_or_was_cancelled(self):
        for how, why in (("failed", "failed"), ("lost", "was lost"), ("cancelled", "was cancelled")):
            for closed in (False, True):
                with self.subTest(how=how, closed=closed):
                    self.setUp()
                    j, q = self.queued()
                    self.end(j, how)
                    if closed:
                        self.close(j)
                    self.told(q, why=f"{j} {why}")

    def test_the_goal_is_over(self):
        j, q = self.queued()
        self.record("goal.state", {"state": "dropped", "reason": "stop"}, goal=self.g)
        self.core.step(self.clock())
        [text] = self.told(q)
        self.assertNotIn("send it to the goal", text, "a goal that is over takes no message")

    def test_a_later_retry_does_not_type_what_he_was_told_about(self):
        for how in ("failed", "lost"):
            with self.subTest(how=how):
                self.setUp()
                j, q = self.queued()
                self.end(j, how)
                self.core.step(self.clock())
                self.assertEqual(len(self.never()), 1)
                self.record("goal.state", {"state": "open", "reason": "test"}, goal=self.g)
                self.record("job.retry", {"attempt": 2}, job=j)
                self.tick(5)
                self.at_rest(j, 1)
                self.told(q)

    def retry(self, j, attempt=2):
        """The job is lost and started again before the core has looked at it."""
        self.record("job.lost", {"reason": "lease"}, job=j)
        self.record("job.retry", {"attempt": attempt}, job=j)
        self.tick(5)

    WHY = "{} was started again after the question, and the new session gets no answer to an older one"

    def test_a_retry_before_the_core_step_drops_it(self):
        for core_first in (False, True):
            with self.subTest(core_first=core_first):
                self.setUp()
                j, q = self.queued()
                self.retry(j)
                if core_first:
                    self.core.step(self.clock())
                self.at_rest(j, 1)
                self.tick(2)
                self.told(q, why=self.WHY.format(j))
                self.assertEqual(self.store.get_job(j)["state"], "running")

    def test_a_second_retry(self):
        j, q = self.queued()
        self.retry(j)
        self.retry(j, 3)
        self.at_rest(j, 1)
        self.tick(2)
        self.told(q, why=self.WHY.format(j))

    def test_words_behind_a_dropped_answer_are_typed(self):
        j, q = self.queued()
        self.queue(j)
        self.retry(j)
        self.at_rest(j, 1)
        self.tick(2)
        self.assertEqual([t for t in self.tried if t in (V1, V2, WORDS)], [WORDS])
        self.told(q)

    def test_an_answer_of_the_manager_is_dropped_without_a_message(self):
        j, q = self.queued(self.manager)
        self.retry(j)
        self.at_rest(j, 1)
        self.tick(2)
        self.assertNotIn(BY_MANAGER, self.tried)
        self.told()
        self.assertNotIn(BY_MANAGER, self.tried)

    def test_the_retried_job_is_done_before_the_core_looks(self):
        j, q = self.queued()
        self.retry(j)
        self.at_rest(j, 1, "working")
        self.tick(2)
        self.end(j)
        self.at_rest(j, 2, "done")
        self.tick(2)
        self.told(q, why=self.WHY.format(j))

    def test_an_answer_to_a_question_of_the_new_session_is_typed(self):
        j, _ = self.busy()
        self.retry(j)
        self.at_rest(j, 1, "working")
        self.clock.advance(5)
        q = self.ask(j, "And now?")
        self.tap(q)
        self.tick(2)
        self.core.step(self.clock())
        self.assertEqual(len(self.store.inbox(job=j)), 1, "it waits for the busy agent")
        self.at_rest(j, 2)
        self.tick(2)
        self.told(typed=1)

    def test_an_older_core_leaves_it_in_the_inbox(self):
        """It does not withdraw such an answer; the runner still does not type it, and words go on."""
        j, _ = self.queued()
        self.queue(j)
        self.retry(j)
        self.at_rest(j, 1)
        for _ in range(3):
            self.tick(61)
        self.assertEqual([t for t in self.tried if t in (V1, V2, WORDS)], [WORDS])

    def test_a_talk_job_that_is_over(self):
        for how, why in (("failed", "the talk job {} that held it ended failed"),
                         ("lost", "the talk job {} that held it ended lost"), ("cancelled", "{} was cancelled")):
            for who in ("tap", "manager"):
                with self.subTest(how=how, who=who):
                    self.setUp()
                    j = self.active_talk()
                    self.at_rest(j, 0, "working")
                    q = self.ask(j)
                    self.tick(2)
                    getattr(self, who)(q)
                    self.tick(2)
                    self.end(j, how)
                    if who == "tap":
                        self.told(q, why=why.format(j))
                    else:
                        self.passes()
                        self.assertEqual(self.store.list_effects(kind="telegram.send"), [])


class NeverQueuedTest(UndeliveredCase):
    def test_he_answers_after_the_job_is_over(self):
        for how, why in (("done", "had already finished"), ("failed", "failed"), ("lost", "was lost"),
                         ("cancelled", "was cancelled")):
            for closed in (False, True):
                with self.subTest(how=how, closed=closed):
                    self.setUp()
                    j, q = self.busy()
                    self.end(j, how)
                    self.at_rest(j, 1)
                    if closed:
                        self.close(j)
                    self.passes()
                    self.assertEqual(self.never(), [], "the question is only open")
                    self.tap(q)
                    before = self.store.get_job(j)
                    self.told(q, why=f"{j} {why}")
                    self.assertEqual(self.store.get_job(j), before)

    def test_the_job_ends_before_the_runner_sees_the_answer(self):
        j, q = self.busy()
        self.tap(q)
        self.end(j)
        self.told(q)

    def test_a_question_that_does_not_block_a_goal_that_is_over(self):
        self.g, j, _ = self.started()
        q = self.record("question.asked", {"text": "Which API?", "blocking": False, "assumed": "v1",
                                           "options": [{"id": "B", "label": "v2"}]}, job=j).question
        self.record("job.result", {"verdict": "ok", "summary": "x"}, job=j)
        self.record("goal.state", {"state": "done", "reason": "x"}, goal=self.g)
        self.core.step(self.clock())
        self.tap(q)
        [text] = self.told(q)
        self.assertNotIn("send it to the goal", text)

    def test_a_runner_that_queues_it_after_he_was_told(self):
        """It read the job as active and the answer reaches the core only now."""
        j, q = self.busy()
        self.tap(q)
        active = self.store.get_job(j)
        self.end(j)
        self.core.step(self.clock())
        self.assertEqual(len(self.never()), 1)
        self.runner._queue_answers(active, self.session(j))
        self.at_rest(j, 1)
        self.told(q)

    def test_a_retry_drops_it(self):
        for first in ("answer", "retry"):
            with self.subTest(first=first):
                self.setUp()
                j, q = self.busy()
                if first == "answer":
                    self.tap(q)
                else:
                    self.record("job.lost", {"reason": "lease"}, job=j)
                self.record("job.retry", {"attempt": 2}, job=j)
                self.core.step(self.clock())
                self.assertEqual(self.never(), [], "the new session is not started yet")
                self.tick(5)
                self.at_rest(j, 1, "working")
                if first == "retry":
                    self.tap(q)
                self.told(q, why=f"{j} was started again after the question, and the new session gets no answer to "
                                 "an older one")
                self.assertEqual(self.store.get_job(j)["state"], "running")

    def test_a_session_that_fell_asleep_first_is_woken_with_it(self):
        self.g, j, _ = self.started()
        self.at_rest(j, 2)
        self.tick(2)
        self.record("job.waiting", {"on": "parent"}, job=j)
        q = self.ask(j)
        self.tick(2)
        self.tap(q)
        s = self.session(j)
        self.close(j)
        self.record("session.slept", {"session": s["id"], "job": j, "wake": "fresh", "after_min": 10}, job=j)
        self.record("session.closed", {"session": s["id"], "reason": "sleep"}, job=j)
        self.tick(2)
        self.assertEqual(self.store.inbox(), [], "the runner does not look for answers of a sleeping job")
        self.core.step(self.clock())
        self.tick(2)
        self.at_rest(j, 1)
        self.tick(2)
        self.told(typed=1)


class SeveralTest(UndeliveredCase):
    def test_one_message_for_each(self):
        self.g, j, _ = self.started()
        typed, waits, late = (self.ask(j, t) for t in ("First?", "Second?", "Third?"))
        self.at_rest(j, 0)
        self.tap(typed, "A")
        self.tick(2)
        self.tick(2)
        self.tap(waits)
        self.tick(2)
        self.assertEqual(self.tried, [V1])
        self.end(j)
        self.close(j)
        self.tap(late)
        got = self.told(waits, late, typed=1)
        self.assertIn("Second?", got[0])
        self.assertIn("Third?", got[1])

    def test_one_that_may_have_arrived_is_told_by_ticket_16_only(self):
        self.fails = {V2: "lost"}
        j, q = self.queued()
        self.at_rest(j, 1)
        self.tick(2)
        self.end(j)
        self.close(j)
        self.passes()
        self.assertEqual((len(self.messages()), self.never(), self.tried), (1, [], [V2]))


class NotToldTest(UndeliveredCase):
    def test_an_answer_that_only_waits(self):
        for over in (False, True):
            with self.subTest(done=over):
                self.setUp()
                j, q = self.queued()
                if over:
                    self.end(j)
                self.restart()
                self.new_core()
                self.passes(5)
                self.assertEqual((self.never(), len(self.store.inbox(job=j))), ([], 1))
                self.at_rest(j, 1)
                self.tick(2)
                self.told(typed=1)

    def test_an_answer_he_did_not_give(self):
        for late in (False, True):
            with self.subTest(late=late):
                self.setUp()
                j, q = self.busy() if late else self.queued(self.manager)
                self.end(j)
                self.close(j)
                if late:
                    self.manager(q)
                self.passes()
                self.assertEqual(self.store.list_effects(kind="telegram.send"), [])
                self.assertNotIn(BY_MANAGER, self.tried)

    def test_an_answer_he_did_not_give_leaves_the_shell_of_an_exited_agent_open(self):
        j, q = self.queued(self.manager)
        self.end(j)
        self.backend.kill_agent(self.session(j)["terminal_name"])
        self.passes()
        self.assertIsNone(self.session(j)["closed"])
        self.assertEqual(self.store.list_effects(kind="telegram.send"), [])

    def test_what_is_never_typed_by_design(self):
        for how in ("blocked", "dialog", "core"):
            with self.subTest(how=how):
                self.setUp()
                self.g, j, _ = self.started()
                q = self.record("question.asked", {"text": "Which API?", "options": [{"id": "B", "label": "v2"}],
                                                   "tags": ["blocked"] if how == "blocked" else []}, job=j,
                                source="core" if how == "core" else "test").question
                self.record("you.tapped", {"ref": q, "option": "B", "via": PICK_VIA if how == "dialog" else "board"},
                            source="runner:m1")
                self.end(j)
                self.told()

    def test_from_before_the_update(self):
        """A question from before it stays silent, also when he answers it later."""
        for queued in (False, True):
            for late in (False, True):
                if queued and late:
                    continue
                with self.subTest(queued=queued, late=late):
                    self.setUp()
                    self.store.kv_set("core:undelivered:cutover", None)
                    j, q = self.queued() if queued else self.busy()
                    if not queued and not late:
                        self.tap(q)
                    self.end(j)
                    self.close(j)
                    self.new_core()
                    self.core.step(self.clock())
                    if late:
                        self.tap(q)
                    self.passes()
                    self.restart()
                    self.new_core()
                    self.passes()
                    self.assertEqual((self.never(), self.tried), ([], []))
                    self.assertEqual(self.store.events(type=SENT), [])

    def test_what_waited_before_the_update_is_not_typed_either(self):
        """In a sleeping session of an active job, in a done session he used, and in an exited agent's shell."""
        for how in ("asleep", "used", "shell"):
            with self.subTest(how=how):
                self.setUp()
                self.store.kv_set("core:undelivered:cutover", None)
                j, q = self.busy()
                if how == "asleep":
                    s = self.session(j)
                    self.close(j)
                    self.record("session.slept", {"session": s["id"], "job": j, "wake": "fresh"}, job=j)
                    self.record("session.closed", {"session": s["id"], "reason": "sleep"}, job=j)
                else:
                    self.end(j)
                    self.at_rest(j, 1)
                    self.tick(2)
                    self.at_rest(j, 5)
                    self.record("session.input.queued", {"job": j, "text": V2, "from": f"answer:{q}"}, job=j,
                                key=f"{q}:typed")
                self.tap(q)
                if how == "shell":
                    self.backend.kill_agent(self.session(j)["terminal_name"])
                self.new_core()
                self.core.step(self.clock())
                self.restart()
                self.passes()
                self.assertEqual((self.never(), self.tried), ([], []))


if __name__ == "__main__":
    unittest.main()
