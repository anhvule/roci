"""The core's side of an answer that may not have reached its job: who gave it decides whether the owner
is told, and the message names the question and his answer."""

import unittest

from roci.engine import talk as talk_apply

from .test_talk_core import Base


class ToldAnswerTest(Base):
    def setUp(self):
        super().setUp()
        self.gid = self.goal(ticket="APP-1")
        [self.build] = [j["id"] for j in self.store.list_jobs(goal=self.gid)]
        self.start(self.build, "idle")
        self.step()

    def ask(self, text="Which API?", **body):
        return self.ev("question.asked", {"text": text, **body}, job=self.build).question

    def answered(self, q, answer, by="you", source="board", **body):
        self.ev("question.answered", {"answer": answer, "by": by, "source": source, **body}, question=q)
        return q

    def lost(self, q, times=1):
        """The answer to `q` was typed and no sign came that it arrived."""
        seq = self.ev("session.input.queued", {"job": self.build, "text": "as typed", "from": f"answer:{q}"},
                      job=self.build).seq
        self.ev("session.input.sent", {"job": self.build, "input_seq": seq, "turn": 0}, job=self.build,
                key=f"inbox:{seq}:sent")
        for _ in range(times):
            self.ev("session.input.unconfirmed", {"job": self.build, "input_seq": seq}, job=self.build)
            self.step()
        return seq

    def told(self):
        return [e["payload"]["text"] for e in self.store.list_effects(goal=self.gid, kind="telegram.send")
                if "may not have reached" in e["payload"]["text"]]

    def test_his_own_words(self):
        q = self.answered(self.ask(), "use v3")
        self.lost(q, times=2)
        self.assertEqual(self.told(), [
            f"{self.gid}: your answer to {q} may not have reached the agent. Roci could not confirm it and did not "
            "type it again. Look at the session, and send it again if it is missing.\n"
            "The question was: Which API?\nYour answer was: use v3"])
        [row] = self.store.list_effects(goal=self.gid, kind="telegram.send")
        self.assertEqual((row["payload"]["kind"], row["policy"]), ("problem", "auto"))

    def test_an_option_with_and_without_a_label(self):
        for options, shown in (([{"id": "B", "label": "v2"}], "B: v2"), ([{"id": "B", "label": "B"}], "B")):
            with self.subTest(shown):
                q = self.ask(options=options)
                self.ev("you.tapped", {"ref": q, "option": "B", "via": "telegram"})
                self.lost(q)
                self.assertTrue(self.told()[-1].endswith(f"\nYour answer was: {shown}"), self.told()[-1])

    def test_the_configured_owner_counts_too(self):
        self.lost(self.answered(self.ask(), "v3", by="pat"))
        self.assertEqual(len(self.told()), 1)

    def test_a_long_question_and_answer_are_cut(self):
        self.lost(self.answered(self.ask("q" * 900), "a" * 900))
        [text] = self.told()
        self.assertIn("q" * 299 + "…\nYour answer was: " + "a" * 299 + "…", text)
        self.assertLess(len(text), 900)

    def test_what_he_did_not_answer_himself_is_not_told(self):
        mine = self.answered(self.ask("First?"), "v2")
        for by, source in (("agent:manager", "PRD.md"), ("manager", "PRD.md"), ("worker:answerer", "job J-9"),
                           ("lookup", "pack lookup"), ("lookup", mine)):
            self.lost(self.answered(self.ask(), "v2", by=by, source=source))
        self.assertEqual(self.told(), [])

    def test_a_question_that_does_not_exist_or_has_no_answer(self):
        for q in ("Q-999", "", self.ask()):
            self.lost(q)
        self.assertEqual(self.told(), [])

    def test_only_an_answer_typed_after_the_first_step_counts(self):
        self.assertGreater(int(self.store.kv_get(talk_apply.ANSWERS_CUTOVER)), 0)
        self.store.kv_set(talk_apply.ANSWERS_CUTOVER, None)     # as if this code had just been deployed
        self.lost(self.answered(self.ask(), "v2"))
        cutover = self.store.kv_get(talk_apply.ANSWERS_CUTOVER)
        self.assertEqual(self.told(), [])
        self.lost(self.answered(self.ask(), "v2"))
        self.assertEqual((len(self.told()), self.store.kv_get(talk_apply.ANSWERS_CUTOVER)), (1, cutover))

    def test_without_a_cutover_or_the_typing_it_is_not_told(self):
        seq = self.lost(self.answered(self.ask(), "v2", by="agent:manager", source="PRD.md"))
        mine = self.answered(self.ask(), "v2")
        q = self.ev("session.input.queued", {"job": self.build, "text": "x", "from": f"answer:{mine}"}, job=self.build)
        late = self.ev("session.input.unconfirmed", {"job": self.build, "input_seq": q.seq}, job=self.build)
        self.step()
        self.assertEqual(self.told(), [], "nothing says when it was typed")
        self.ev("session.input.sent", {"job": self.build, "input_seq": q.seq}, job=self.build, key=f"inbox:{q.seq}:sent")
        for cutover, told in ((None, []), (seq, [q.seq])):
            self.store.kv_set(talk_apply.ANSWERS_CUTOVER, cutover)
            self.assertEqual(talk_apply.tell_unsure(self.store, self.reg, [late], self.now), told)

    def test_workflow_input_a_talk_job_could_not_confirm_is_told_as_before(self):
        talk = self.talk_job(self.gid)
        self.start(talk, "idle")
        seq = self.ev("session.input.queued", {"job": talk, "text": "Run the checks", "from": "roci"}, job=talk).seq
        self.ev("job.result", {"verdict": "partial", "summary": "x", "unsure_inputs": [seq]}, job=talk)
        self.step()
        [text] = self.told()
        self.assertTrue(text.startswith(f"{self.gid}: a message may not") and text.endswith("It was: Run the checks"))

    def test_the_job_and_the_question_stay_as_they_were_also_after_a_rebuild(self):
        q = self.answered(self.ask(), "v2")
        before = self.store.get_job(self.build), self.store.get_question(q)
        self.lost(q)
        self.assertEqual((self.store.get_job(self.build), self.store.get_question(q)), before)
        self.store.rebuild()
        self.assertEqual((self.store.get_job(self.build), self.store.get_question(q)), before)
        self.step()
        self.assertEqual(len(self.told()), 1)


if __name__ == "__main__":
    unittest.main()
