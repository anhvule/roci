"""`POST /v1/questions/<Q>/answer` for an ask with several questions, and what the routes show of it."""

import unittest

from roci.cli.client import ClientError
from roci.model import Event

from ._util import ServerCase

ROUND = [{"id": "api", "text": "Which API?", "options": [{"id": "A", "label": "v1"},
                                                         {"id": "B", "label": "v2", "recommended": True}]},
         {"id": "name", "text": "What is it called?", "allow_text": True}]


class AnswerTest(ServerCase):
    def setUp(self):
        super().setUp()
        self.g = self.c.post("/v1/goals", {"kind": "sample", "title": "Demo", "inputs": {}})["goal"]

    def ask(self, **body):
        q = self.store.record(Event("question.asked", {"text": "Round 1", **body}, goal=self.g, source="core",
                                    ts=self.clock())).question
        self.store.append(Event("question.routed", {"to": "you"}, question=q, source="core", ts=self.clock()))
        return q

    def refused(self, q, body, status=400):
        with self.assertRaises(ClientError) as cm:
            self.c.post(f"/v1/questions/{q}/answer", {"via": "board", **body})
        self.assertEqual(cm.exception.status, status)
        return cm.exception.message

    def test_one_post_answers_every_question(self):
        q = self.ask(questions=ROUND)
        self.assertEqual(self.c.get("/v1/now")["questions"][0]["questions"], ROUND)
        answers = {"api": {"option": "B"}, "name": {"text": "Basket"}}
        self.c.post(f"/v1/questions/{q}/answer", {"answers": answers, "via": "board"})
        ev = self.store.events(type="question.answered")[-1]
        self.assertEqual((ev.actor, ev.source, ev.question), ("owner", "board", q))
        self.assertEqual(ev.body, {"by": "you", "source": "board", "answers": answers,
                                   "answer": "1. Which API? -> v2\n2. What is it called? -> Basket"})
        row = self.c.get("/v1/questions", state="answered")["questions"][0]
        self.assertEqual(row["answers"]["api"], {"option": "B", "text": "v2"})

    def test_what_is_refused(self):
        q = self.ask(questions=ROUND)
        self.assertEqual(self.refused(q, {"answers": {"api": {"option": "B"}}}), f"{q}: no answer for name")
        self.assertEqual(self.refused(q, {"answers": {"api": {"option": "Z"}, "name": {"text": "x"}}}),
                         f"{q}: api has no option 'Z' (options: A, B)")
        for body in ({"option": "B"}, {"text": "v2"}, {}, {"answers": "B"}):
            self.assertEqual(self.refused(q, body), f"{q}: it has 2 questions and needs answers for each: api, name")
        self.assertEqual(self.store.events(type="question.answered"), [], "nothing is stored")

    def test_an_ask_without_questions_is_as_before(self):
        q = self.ask(options=ROUND[0]["options"], allow_text=False)
        self.assertIn("one question", self.refused(q, {"answers": {"api": {"option": "B"}}}))
        self.assertIn("has no option 'Z'", self.refused(q, {"option": "Z"}))
        self.assertIn("takes an option", self.refused(q, {"text": "v2"}))
        self.c.post(f"/v1/questions/{q}/answer", {"option": "B", "via": "board"})
        self.assertEqual(self.store.events(type="you.tapped")[-1].body, {"ref": q, "option": "B", "via": "board"})


if __name__ == "__main__":
    unittest.main()
