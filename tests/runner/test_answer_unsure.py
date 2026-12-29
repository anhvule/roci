"""The owner's answer to a job's question that may not have arrived, with the runner and the core step
together: he is told once, with the question and his answer. The runner treats an answer like his other
words (`test_run_unsure.py`, `test_done_unsure.py`); only the core knows who gave it."""

import unittest

from ._util import SENT, UNCONFIRMED, UNSURE, WORDS
from ._words import BY_MANAGER, V1, V2, CoreCase


class AnswerCase(CoreCase):
    def setUp(self):
        super().setUp()
        self.fails = {V2: "lost"}

    def asking(self, turn=0, text="Which API?"):
        """An active run job at rest that waits on its question. On turn 0 Roci does not nudge it."""
        self.g, j, _ = self.started()
        q = self.ask(j, text)
        self.at_rest(j, turn)
        self.tick(2)
        self.assertEqual(self.store.get_job(j)["state"], "waiting")
        return j, q

    def told_once(self, *questions):
        """One message per question, also after both programs started again; no answer typed twice."""
        self.wait()
        self.restart()
        self.new_core()
        self.wait()
        got = self.messages()
        self.assertEqual([m.split(" may not")[0] for m in got], [f"{self.g}: your answer to {q}" for q in questions])
        for text in set(self.tried) & {V1, V2, BY_MANAGER}:
            self.assertEqual(self.tried.count(text), 1, "never typed again")
        return got


class ToldTest(AnswerCase):
    def test_an_active_run_job_is_told_once_after_the_wait(self):
        j, q = self.asking()
        self.tap(q)
        self.tick(2)
        self.assertEqual(self.store.get_job(j)["state"], "running", "it does not wait on the question any more")
        self.tick(59)
        self.assertEqual(self.messages(), [])
        self.tick(1)
        self.assertEqual(self.messages(), [
            f"{self.g}: your answer to {q} may not have reached the agent. Roci could not confirm it and did not "
            "type it again. Look at the session, and send it again if it is missing.\n"
            "The question was: Which API?\nYour answer was: B: v2"])
        self.told_once(q)
        self.assertEqual((self.store.get_job(j)["state"], self.store.get_question(q)["state"]), ("running", "answered"))

    def test_a_done_job_is_told_once_and_stays_as_it_was(self):
        self.g, j, _ = self.started()
        q = self.ask(j)
        self.at_rest(j, 1, "working")
        self.tick(2)
        self.tap(q)
        self.tick(2)
        self.record("job.result", {"verdict": "ok", "summary": "x"}, job=j)
        self.at_rest(j, 1)
        self.tick(2)
        self.tick(2)
        before = self.store.get_job(j)
        self.assertEqual((before["state"], self.tried), ("done", [V2]), "typed after the job was done")
        self.told_once(q)
        self.assertEqual(self.store.get_job(j), before)

    def test_a_job_that_is_over_during_the_wait(self):
        for type_, body in (("job.result", {"verdict": "ok", "summary": "x"}), ("job.lost", {"reason": "lease"}),
                            ("job.cancelled", {"reason": "stop"})):
            for restarted in (False, True):
                with self.case(type=type_, restarted=restarted):
                    j, q = self.asking()
                    self.tap(q)
                    self.tick(2)
                    self.record(type_, body, job=j)
                    if restarted:
                        self.restart()
                    self.told_once(q)

    def test_just_before_a_nudge(self):
        j, q = self.asking(turn=1)
        self.tap(q)
        self.tick(2)
        self.assertEqual((self.nudged(j), self.messages()), (0, []))
        self.tick(2)
        self.assertEqual((self.nudged(j), len(self.messages())), (1, 1))
        self.at_rest(j, 2, "done")
        self.told_once(q)

    def test_a_restart_during_the_wait_waits_again(self):
        j, q = self.asking()
        self.tap(q)
        self.tick(2)
        self.tick(50)
        self.restart()
        self.new_core()
        self.tick(58)
        self.assertEqual(self.messages(), [])
        self.told_once(q)

    def test_a_runner_that_stops_while_it_types(self):
        j, q = self.asking()
        self.tap(q)
        self.stop_at(V2)
        self.stopped()
        self.restart()
        self.told_once(q)

    def test_several_answers_and_one_is_lost(self):
        for lost in (V1, V2):
            with self.case(lost=lost):
                self.fails = {lost: "lost"}
                self.g, j, _ = self.started()
                first, second = self.ask(j, "First?"), self.ask(j, "Second?")
                self.at_rest(j, 0)
                self.tick(2)
                self.tap(first, "A")
                self.tap(second, "B")
                self.tick(2)
                self.tick(2)
                self.tick(2)
                self.at_rest(j, 1, "done")
                self.tick(2)
                if lost == V2:
                    self.at_rest(j, 1, "done")
                    self.tick(2)
                self.assertEqual(sorted(self.tried)[-2:], [V1, V2])
                [text] = self.told_once(first if lost == V1 else second)
                self.assertIn("First?" if lost == V1 else "Second?", text)

    def test_a_talk_job_tells_the_question_and_the_answer(self):
        j = self.active_talk()
        q = self.ask(j)
        self.tap(q)
        self.tick(2)
        [text] = self.told_once(q)
        self.assertTrue(text.endswith("The question was: Which API?\nYour answer was: B: v2"))
        self.assertEqual(self.store.get_job(j)["result"]["verdict"], "partial")


class NotToldTest(AnswerCase):
    def test_an_answer_that_arrived(self):
        for how in ("late", None):
            with self.case(how=how):
                self.fails = {V2: how} if how else {}
                j, q = self.asking()
                self.tap(q)
                self.tick(2)
                self.tick(2)
                self.at_rest(j, 1, "done")
                self.told_once()

    def test_an_answer_he_did_not_give(self):
        for make in ("run", "talk"):
            with self.case(make=make):
                self.fails = {BY_MANAGER: "lost"}
                if make == "run":
                    j, q = self.asking()
                else:
                    j = self.active_talk()
                    q = self.ask(j)
                self.manager(q)
                self.tick(2)
                self.told_once()
                self.assertEqual(self.tried.count(BY_MANAGER), 1)
                if make == "run":
                    self.assertEqual(self.seqs(UNCONFIRMED), [self.seq(j, BY_MANAGER)], "stored all the same")
                else:
                    self.assertEqual(self.store.get_job(j)["result"]["verdict"], "partial")

    def test_an_answer_typed_before_the_update(self):
        """The core of the version before stored it, up to each of these events, and did not step since."""
        for last in (SENT, UNSURE, UNCONFIRMED):
            with self.case(last=last):
                self.store.kv_set("core:answers:cutover", None)
                self.fails = {}
                j, q = self.asking()
                self.tap(q)
                seq = self.queue(j, V2, sender=f"answer:{q}", key=f"{q}:typed").seq
                body = {"job": j, "input_seq": seq, "turn": 0, "session": self.session(j)["id"]}
                for type_, key in ((SENT, "sent"), (UNSURE, "unsure:done"), (UNCONFIRMED, "unconfirmed")):
                    extra = {"tracked": True, "nudged": False} if type_ == SENT else {}
                    self.record(type_, {**body, **extra}, job=j, source="runner:m1", key=f"inbox:{seq}:{key}")
                    if type_ == last:
                        break
                self.new_core()
                self.assertEqual(self.messages(), [])
                self.restart()
                self.told_once()
                self.assertEqual(self.seqs(UNCONFIRMED), [seq], "the runner settles it as before")

    def test_an_answer_queued_before_the_update_and_typed_after_it_is_told(self):
        self.store.kv_set("core:answers:cutover", None)
        j, q = self.asking()
        self.at_rest(j, 0, "working")
        self.tap(q)
        self.tick(2)
        self.assertEqual((self.tried, len(self.store.inbox(job=j))), ([], 1))
        self.new_core()
        self.core.step(self.clock())
        self.at_rest(j, 0)
        self.tick(2)
        self.told_once(q)


class AsBeforeTest(AnswerCase):
    def test_his_other_words_and_workflow_input(self):
        for sender, told in (("owner", 1), ("roci", 0)):
            with self.case(sender=sender):
                self.fails = {WORDS: "lost"}
                j = self.fresh()
                self.queue(j, sender=sender)
                self.tick(2)
                self.wait()
                got = self.messages()
                self.assertEqual(len(got), told)
                self.assertTrue(all(t.endswith(f"It was: {WORDS}") for t in got))

    def test_the_job_is_nudged_and_goes_to_the_manager_as_before(self):
        seen = []
        for who in (self.tap, self.manager):        # his is told, the manager's is not: nothing else differs
            with self.case(who=who.__name__):
                self.fails = {V2: "lost", BY_MANAGER: "lost"}
                j, q = self.asking(turn=1)
                who(q)
                self.tick(2)
                self.tick(2)
                self.at_rest(j, 2)
                self.tick(2)
                self.tick(20 * 60)
                job = self.store.get_job(j)
                seen.append((len(self.messages()), self.nudged(j), job["state"], job["attempt"], job["result"],
                             len(self.store.list_questions(state="open"))))
        self.assertEqual([s[0] for s in seen], [1, 0])
        self.assertEqual(seen[0][1:], seen[1][1:])


if __name__ == "__main__":
    unittest.main()
