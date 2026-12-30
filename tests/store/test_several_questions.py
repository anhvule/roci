"""An ask that carries several questions, in the fold: what is stored, what is refused, and that a database
written before such an ask existed is read and rebuilt to the same state."""

import os
import sqlite3
import tempfile
import unittest

from roci.model import validate_question
from roci.store import Store

from ._util import ev, make_goal, make_job, new_store, run_job

OLD = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures",
                   "db_before_several_questions.sql")
ROUND = [
    {"id": "api", "text": "Which API?", "options": [{"id": "A", "label": "v1"},
                                                    {"id": "B", "label": "v2", "recommended": True}]},
    {"id": "old", "text": "Keep the old one?", "allow_text": True,
     "options": [{"id": "yes", "label": "Keep it"}, {"id": "no", "label": "Remove it"}]},
    {"id": "name", "text": "What is it called?", "allow_text": True},
]
ANSWERS = {"api": {"option": "B"}, "old": {"text": "for one release"}, "name": {"text": "Basket"}}


class FoldTest(unittest.TestCase):
    def setUp(self):
        self.s = new_store(self)
        self.g = make_goal(self.s)

    def ask(self, **kw):
        body = {"text": "Round 1", "questions": ROUND, **kw}
        q = self.s.record(ev("question.asked", body, goal=self.g))
        self.assertFalse(q.rejected, q.rejected)
        self.s.append(ev("question.routed", {"to": "you"}, question=q.question))
        return q.question

    def answer(self, q, answers=None, actor="you", **body):
        if answers is not None:
            body["answers"] = answers
        return self.s.record(ev("question.answered", {"by": "you", "source": "board", **body}, question=q, actor=actor))

    def test_one_event_answers_every_question(self):
        q = self.ask()
        self.assertEqual(self.s.get_question(q)["questions"], ROUND)
        self.assertFalse(self.answer(q, ANSWERS).rejected)
        row = self.s.get_question(q)
        self.assertEqual((row["state"], row["answered_by"], row["source"], row["option"]),
                         ("answered", "you", "board", None))
        self.assertEqual(row["answers"], {"api": {"option": "B", "text": "v2"},
                                          "old": {"option": None, "text": "for one release"},
                                          "name": {"option": None, "text": "Basket"}})
        self.assertEqual(row["answer"], "1. Which API? -> v2\n2. Keep the old one? -> for one release\n"
                                        "3. What is it called? -> Basket")

    def test_what_is_refused(self):
        q = self.ask()
        for answers, why in (
                ({"api": {"option": "B"}}, "no answer for old, name"),
                ({**ANSWERS, "api": {"option": "Z"}}, "api has no option 'Z' (options: A, B)"),
                ({**ANSWERS, "api": {"text": "v3"}}, "api takes an option, not text"),
                ({**ANSWERS, "name": {"text": "  "}}, "name needs an option or a text"),
                ({**ANSWERS, "name": {"option": "A"}}, "name has no option 'A' (it takes text)"),
                ({**ANSWERS, "old": {"option": "yes", "text": "but not for long"}}, "old needs an option or a text"),
                ({**ANSWERS, "old": "yes"}, "old needs an option or a text"),
                ({**ANSWERS, "size": {"text": "L"}}, "no question 'size' (questions: api, old, name)"),
                ([], "it has 3 questions and needs answers for each: api, old, name")):
            with self.subTest(why=why):
                self.assertIn(why, self.answer(q, answers).rejected)
        self.assertEqual(self.s.get_question(q)["state"], "open")

    def test_one_answer_for_all_of_them_is_refused(self):
        """What every older way of answering sends."""
        q = self.ask()
        why = "it has 3 questions and needs answers for each: api, old, name"
        self.assertIn(why, self.answer(q, answer="v2").rejected)
        self.assertIn(why, self.answer(q, answer="v2", option="B").rejected)
        tap = self.s.record(ev("you.tapped", {"ref": q, "option": "B", "via": "telegram"}))
        self.assertIn(why, tap.rejected)
        self.assertEqual(self.s.get_question(q)["state"], "open")

    def test_answers_for_an_ask_without_questions_are_refused(self):
        q = self.s.record(ev("question.asked", {"text": "Which?"}, goal=self.g)).question
        self.assertIn("one question", self.answer(q, ANSWERS).rejected)
        self.assertFalse(self.answer(q, ANSWERS, answer="this one").rejected, "an extra key was always let through")
        self.assertIsNone(self.s.get_question(q)["answers"])

    def test_words_are_never_taken_for_the_whole_ask(self):
        self.assertIs(self.s.get_question(self.ask(allow_text=True))["allow_text"], False)

    def test_it_is_not_reframed(self):
        q = self.ask()
        self.assertIn("several questions",
                      self.s.record(ev("question.reframed", {"text": "Better"}, question=q)).rejected)

    def test_an_ask_of_a_job(self):
        j = make_job(self.s, self.g)
        run_job(self.s, j)
        q = self.s.record(ev("question.asked", {"text": "Round 1", "questions": ROUND}, job=j)).question
        self.assertEqual(self.s.get_job(j)["state"], "waiting")
        self.assertFalse(self.answer(q, ANSWERS).rejected)

    def test_rebuild_gives_the_same(self):
        self.answer(self.ask(), ANSWERS)
        self.ask()
        before = self.s.dump_projections()
        self.s.rebuild()
        self.assertEqual(self.s.dump_projections(), before)

    def test_an_ask_without_questions_has_none(self):
        q = self.s.record(ev("question.asked", {"text": "Which?"}, goal=self.g)).question
        self.answer(q, answer="this one")
        row = self.s.get_question(q)
        self.assertEqual((row["questions"], row["answers"], row["answer"]), (None, None, "this one"))
        stored = self.s.conn.execute("SELECT answer FROM questions WHERE id = ?", (q,)).fetchone()[0]
        self.assertNotIn("answers", stored, "stored as before")


class ShapeTest(unittest.TestCase):
    def errors(self, questions, **kw):
        return "; ".join(validate_question({"text": "Round 1", "questions": questions, **kw}))

    def test_good(self):
        self.assertEqual(self.errors(ROUND), "")
        self.assertEqual(self.errors(ROUND, options=[], allow_text=True), "")

    def test_bad(self):
        a = {"id": "a", "text": "A?", "allow_text": True}
        two = [{"id": "1", "label": "x", "recommended": True}, {"id": "2", "label": "y", "recommended": True}]
        for questions, why in (
                ("a", "questions must be a list of at least one question"),
                ([], "questions must be a list of at least one question"),
                (["a"], "questions[0]: question must be an object"),
                ([{"text": "A?", "allow_text": True}], "questions[0]: id must be"),
                ([{**a, "id": "a.b"}], "questions[0]: id must be"),
                ([a, a], "duplicate question id 'a'"),
                ([{**a, "text": ""}], "question 'a': text is required"),
                ([{"id": "a", "text": "A?"}], "question 'a': it needs options or allow_text"),
                ([{**a, "options": two}], "question 'a': at most one recommended option"),
                ([{**a, "questions": [a]}], "question 'a': a question holds no questions of its own")):
            with self.subTest(why=why):
                self.assertIn(why, self.errors(questions))
        self.assertIn("options or questions, not both", self.errors([a], options=two[:1]))


class OldDatabaseTest(unittest.TestCase):
    """`db_before_several_questions.sql` was written by the code before this change, projections included."""

    def setUp(self):
        self.path = os.path.join(self.enterContext(tempfile.TemporaryDirectory()), "roci.db")
        conn = sqlite3.connect(self.path)
        with open(OLD, encoding="utf-8") as f:
            conn.executescript(f.read())
        self.before = {t: self.rows(conn, t) for t in ("goals", "jobs", "questions", "sessions", "timers")}
        self.events = conn.execute("SELECT * FROM events ORDER BY seq").fetchall()
        conn.close()

    @staticmethod
    def rows(conn, table):
        cur = conn.execute(f"SELECT * FROM {table} ORDER BY id")
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]

    def test_it_is_read_and_rebuilt_to_the_same_state(self):
        self.assertEqual([q["state"] for q in self.before["questions"]],
                         ["answered"] * 4 + ["withdrawn", "open", "open"])
        s = Store.open(self.path, "tester")
        self.addCleanup(s.close)
        for step in ("opened", "rebuilt"):
            with self.subTest(step):
                now = {t: self.rows(s.conn, t) for t in self.before}
                for q in now["questions"]:
                    self.assertIsNone(q.pop("questions"))
                self.assertEqual(now, self.before)
            s.rebuild()
        self.assertEqual(s.conn.execute("SELECT * FROM events ORDER BY seq").fetchall(), self.events)


if __name__ == "__main__":
    unittest.main()
