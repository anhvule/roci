"""§ 4/§ 5: question.withdrawn, Ask holds_goal, and the store's since/before/desc reads."""

import unittest

from ._util import T0, ev, make_goal, new_store

T1 = "2026-01-01T00:05:00Z"


class WithdrawnTest(unittest.TestCase):
    def setUp(self):
        self.s = new_store(self)
        self.g = make_goal(self.s)

    def ask(self, **extra):
        qid = self.s.record(ev("question.asked", {"text": "Send to #chan?", **extra}, goal=self.g)).question
        self.s.append(ev("question.routed", {"to": "you"}, question=qid))
        return qid

    def test_withdrawn_clears_waiting_you_and_is_not_an_answer(self):
        qid = self.ask()
        self.assertEqual(self.s.get_goal(self.g)["state"], "waiting_you")
        e = self.s.record(ev("question.withdrawn", {"reason": "stale"}, question=qid, ts=T1))
        self.assertIsNone(e.rejected)
        self.assertEqual(e.goal, self.g)
        q = self.s.get_question(qid)
        self.assertEqual((q["state"], q["answer"], q["answered_by"]), ("withdrawn", None, None))
        self.assertEqual(self.s.get_goal(self.g)["state"], "open")

    def test_withdrawn_question_takes_no_answer_or_second_withdraw(self):
        qid = self.ask(options=[{"id": "A", "label": "Yes"}])
        self.s.append(ev("question.withdrawn", {"reason": "stale"}, question=qid))
        self.assertIn("withdrawn", self.s.record(ev("you.tapped", {"ref": qid, "option": "A",
                                                                   "via": "telegram"})).rejected)
        self.assertIn("withdrawn", self.s.record(ev("question.answered", {"answer": "x", "by": "you"},
                                                    question=qid, actor="owner")).rejected)
        self.assertIn("withdrawn", self.s.record(ev("question.withdrawn", {"reason": "again"},
                                                    question=qid)).rejected)

    def test_answered_question_cannot_be_withdrawn(self):
        qid = self.ask()
        self.s.append(ev("question.answered", {"answer": "ok", "by": "you"}, question=qid, actor="owner"))
        self.assertIn("answered", self.s.record(ev("question.withdrawn", {"reason": "late"},
                                                   question=qid)).rejected)

    def test_other_open_question_keeps_the_goal_waiting(self):
        a, _b = self.ask(), self.ask()
        self.s.append(ev("question.withdrawn", {"reason": "stale"}, question=a))
        self.assertEqual(self.s.get_goal(self.g)["state"], "waiting_you")


class ReframedTest(unittest.TestCase):
    def setUp(self):
        self.s = new_store(self)
        self.g = make_goal(self.s)

    def ask(self, text="Long raw technical dump", **extra):
        return self.s.record(ev("question.asked", {"text": text, **extra}, goal=self.g)).question

    def test_reframed_updates_text_options_and_preserves_original_in_tried(self):
        qid = self.ask("Long raw technical dump", tried="Checked logs",
                       options=[{"id": "A", "label": "Old A"}])
        new_opts = [{"id": "retry", "label": "Retry now", "recommended": True, "effect": "Starts a fresh attempt"},
                    {"id": "skip", "label": "Skip it"}]
        e = self.s.record(ev("question.reframed", {"text": "Should we retry the failed build?", "options": new_opts,
                                                   "note": "plain english"}, question=qid, ts=T1))
        self.assertIsNone(e.rejected)
        self.assertEqual(e.goal, self.g)
        q = self.s.get_question(qid)
        self.assertEqual(q["text"], "Should we retry the failed build?")
        self.assertEqual(q["tried"], "Checked logs\n\nOriginal question:\nLong raw technical dump")
        self.assertEqual(q["options"], new_opts)
        self.assertEqual(q["updated"], T1)
        before = self.s.dump_projections()
        self.s.rebuild()
        self.assertEqual(self.s.dump_projections(), before)

    def test_reframed_without_options_keeps_existing_options_and_sets_tried_when_empty(self):
        orig_opts = [{"id": "A", "label": "Keep A"}]
        qid = self.ask("Raw dump", options=orig_opts)
        e = self.s.record(ev("question.reframed", {"text": "Short question?"}, question=qid, ts=T1))
        self.assertIsNone(e.rejected)
        q = self.s.get_question(qid)
        self.assertEqual(q["text"], "Short question?")
        self.assertEqual(q["tried"], "Original question:\nRaw dump")
        self.assertEqual(q["options"], orig_opts)

    def test_reframed_rejects_bad_inputs_and_closed_questions(self):
        qid = self.ask("Raw dump")
        self.assertIn("non-empty text", self.s.record(ev("question.reframed", {"text": "  "}, question=qid)).rejected)
        self.assertIn("options must be a list",
                      self.s.record(ev("question.reframed", {"text": "Ok?", "options": "A"}, question=qid)).rejected)
        self.assertIn("at most one recommended",
                      self.s.record(ev("question.reframed", {"text": "Ok?", "options": [
                          {"id": "A", "label": "A", "recommended": True},
                          {"id": "B", "label": "B", "recommended": True}]}, question=qid)).rejected)
        self.s.append(ev("question.withdrawn", {"reason": "done"}, question=qid))
        self.assertIn("withdrawn", self.s.record(ev("question.reframed", {"text": "Late?"}, question=qid)).rejected)


class HoldsGoalTest(unittest.TestCase):
    def setUp(self):
        self.s = new_store(self)
        self.g = make_goal(self.s)

    def test_holds_goal_false_does_not_make_the_goal_waiting_you(self):
        qid = self.s.record(ev("question.asked", {"text": "Send to J-1?", "holds_goal": False},
                               goal=self.g)).question
        self.s.append(ev("question.routed", {"to": "you"}, question=qid))
        self.assertEqual(self.s.get_question(qid)["asked_of"], "you")
        self.assertEqual(self.s.get_goal(self.g)["state"], "open")
        # a held question still does
        q2 = self.s.record(ev("question.asked", {"text": "Real?"}, goal=self.g)).question
        self.s.append(ev("question.routed", {"to": "you"}, question=q2))
        self.assertEqual(self.s.get_goal(self.g)["state"], "waiting_you")
        self.s.append(ev("question.answered", {"answer": "y", "by": "you"}, question=q2, actor="owner"))
        self.assertEqual(self.s.get_goal(self.g)["state"], "open")

    def test_survives_rebuild(self):
        qid = self.s.record(ev("question.asked", {"text": "Send?", "holds_goal": False}, goal=self.g)).question
        self.s.append(ev("question.routed", {"to": "you"}, question=qid))
        before = self.s.dump_projections()
        self.s.rebuild()
        self.assertEqual(self.s.dump_projections(), before)
        self.assertEqual(self.s.get_goal(self.g)["state"], "open")

    def test_holds_goal_must_be_a_bool(self):
        e = self.s.record(ev("question.asked", {"text": "x", "holds_goal": "no"}, goal=self.g))
        self.assertIn("holds_goal", e.rejected)


class ReadFiltersTest(unittest.TestCase):
    def setUp(self):
        self.s = new_store(self)
        self.g1 = make_goal(self.s, ts=T0)
        self.g2 = make_goal(self.s, ts=T1)
        self.q1 = self.s.record(ev("question.asked", {"text": "a"}, goal=self.g1, ts=T0)).question
        self.q2 = self.s.record(ev("question.asked", {"text": "b"}, goal=self.g2, ts=T1)).question

    def test_since_filters_on_updated(self):
        self.assertEqual([g["id"] for g in self.s.list_goals(since=T1)], [self.g2])
        self.assertEqual(len(self.s.list_goals(since=T0)), 2)
        self.assertEqual([q["id"] for q in self.s.list_questions(since=T1)], [self.q2])

    def test_events_desc_and_before(self):
        seqs = [e.seq for e in self.s.events()]
        self.assertEqual([e.seq for e in self.s.events(desc=True)], seqs[::-1])
        self.assertEqual([e.seq for e in self.s.events(desc=True, limit=2)], seqs[::-1][:2])
        self.assertEqual([e.seq for e in self.s.events(before=seqs[2], desc=True)], seqs[:2][::-1])


if __name__ == "__main__":
    unittest.main()
