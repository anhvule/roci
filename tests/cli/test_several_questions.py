"""An ask with several questions on the command line: `roci goal` shows it, `roci answer` answers it."""

import unittest

from roci.model import Event

from ._util import ServerCase
from .test_cli import run

ROUND = [{"id": "api", "text": "Which API?", "options": [{"id": "A", "label": "v1"},
                                                         {"id": "B", "label": "v2", "recommended": True}]},
         {"id": "old", "text": "Keep the old one?", "allow_text": True,
          "options": [{"id": "yes", "label": "Keep it"}, {"id": "no", "label": "Remove it"}]},
         {"id": "name", "text": "What is it called?", "allow_text": True}]


class SeveralQuestions(ServerCase):
    def setUp(self):
        super().setUp()
        self.g = self.c.post("/v1/goals", {"kind": "sample", "title": "Demo", "inputs": {}})["goal"]

    def ask(self, **body):
        q = self.store.record(Event("question.asked", body, goal=self.g, source="core", ts=self.clock())).question
        self.store.append(Event("question.routed", {"to": "you"}, question=q, source="core", ts=self.clock()))
        return q

    def cli(self, *argv):
        return run(list(argv), {"ROCI_URL": self.srv.url})

    def test_it_is_shown_with_every_question(self):
        q = self.ask(text="Round 1", questions=ROUND)
        _, out, _ = self.cli("now")
        self.assertIn(f"{q}  {self.g}  Round 1  [3 questions: roci goal {self.g}]", out)
        _, out, _ = self.cli("goal", self.g)
        self.assertIn(f"  {q}  open  Round 1 (asked of you)\n"
                      "    api   Which API?  [A=v1, B=v2 (recommended)]\n"
                      "    old   Keep the old one?  [yes=Keep it, no=Remove it, or words]\n"
                      "    name  What is it called?  [words]\n"
                      f"    answer: roci answer {q} api=… old=… --text name=\"…\"\n", out)

    def test_it_is_answered_in_one_command(self):
        q = self.ask(text="Round 1", questions=ROUND)
        rc, out, err = self.cli("answer", q, "api=B", "--text", "old=yes, if a = b", "--text", "name=Basket")
        self.assertEqual((rc, err), (0, ""))
        self.assertIn(f"answered {q}", out)
        self.assertEqual(self.store.get_question(q)["answers"], {
            "api": {"option": "B", "text": "v2"}, "old": {"option": None, "text": "yes, if a = b"},
            "name": {"option": None, "text": "Basket"}})
        _, out, _ = self.cli("goal", self.g)
        self.assertIn("    api   Which API?  -> v2\n", out)
        self.assertNotIn("roci answer", out)

    def test_what_is_refused(self):
        q = self.ask(text="Round 1", questions=ROUND)
        for argv, why in ((["api=B"], "no answer for old, name"),
                          (["api=Z", "old=no", "--text", "name=x"], "api has no option 'Z' (options: A, B)"),
                          (["B"], "3 questions"), (["--text", "v2"], "3 questions"),
                          (["api=A", "api=B"], "api is answered twice"),
                          ([], "3 questions")):
            with self.subTest(argv=argv):
                rc, _, err = self.cli("answer", q, *argv)
                self.assertNotEqual(rc, 0)
                self.assertIn(why, err)
        self.assertEqual(self.store.get_question(q)["state"], "open")

    def test_one_question_is_answered_as_before(self):
        opts = [{"id": "x=1", "label": "one"}, {"id": "b", "label": "two"}]
        q = self.ask(text="Which?", options=opts, allow_text=True)
        self.assertEqual(self.cli("answer", q, "x=1")[0], 0)
        self.assertEqual(self.store.get_question(q)["option"], "x=1")
        q = self.ask(text="Which?", options=opts, allow_text=True)
        self.assertEqual(self.cli("answer", q, "--text", "a = b")[0], 0)
        self.assertEqual(self.store.get_question(q)["answer"], "a = b")
        q = self.ask(text="Which?", options=opts, allow_text=True)
        for argv in ([], ["b", "--text", "x"], ["b", "x=1"]):
            rc, _, err = self.cli("answer", q, *argv)
            self.assertEqual(rc, 2)
            self.assertIn("give an option id or --text, not both", err)


if __name__ == "__main__":
    unittest.main()
