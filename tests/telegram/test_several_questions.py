"""An ask with several questions in Telegram: one message with the count, a link to the form on the board and,
when every question has a recommended option, one button that takes them all."""

import unittest

from roci.engine.core import apply
from roci.model import Ask
from roci.telegram import html as H
from roci.telegram import render as R

from ._util import World, config, private, tap

BOARD = "https://board.example/"
API = {"id": "api", "text": "Which API?", "options": [{"id": "A", "label": "v1"},
                                                      {"id": "B", "label": "v2", "recommended": True}]}
OLD = {"id": "old", "text": "Keep the old one?", "allow_text": True,
       "options": [{"id": "yes", "label": "Keep it", "recommended": True}, {"id": "no", "label": "Remove it"}]}
NAME = {"id": "name", "text": "What is it called?", "allow_text": True}
ACCEPT = "Accept all recommended"


class SeveralQuestions(unittest.TestCase):
    def world(self, *questions, board=BOARD):
        w = World(self, cfg=config(f'[telegram]\nuser_id = 4242\nboard_url = "{board}"\n' if board else
                                   "[telegram]\nuser_id = 4242\n", user_id=None))
        gid = w.goal()
        apply(w.store, [Ask(key="k:round", goal=gid, question={"text": "Round 1", "questions": list(questions)})],
              w.clock(), w.reg)
        w.q = w.store.list_questions(goal=gid)[-1]["id"]
        w.g = gid
        w.svc.sync()
        w.row = w.svc.find(w.q, "question")
        return w

    def message(self, w):
        view = w.svc.view_for(w.row)
        out = R.finish(view, w.row["id"])
        self.assertIsNone(H.check(out.parts[0]), out.parts[0])
        return out.parts[0], [b for row in out.rows for b in row]

    def test_the_message(self):
        w = self.world(API, OLD)
        text, buttons = self.message(w)
        self.assertIn("Round 1", text)
        self.assertIn("2 questions", text)
        self.assertIn(f'<a href="{BOARD}#goal-{w.g}">', text)
        self.assertNotIn("Reply to this message", text)
        self.assertEqual([b["text"] for b in buttons], [ACCEPT, "Open the form"])
        self.assertEqual(buttons[1]["url"], f"{BOARD}#goal-{w.g}")
        self.assertEqual(len([m for m in w.bot.sent if "Round 1" in m["text"]]), 1, "one message")

    def test_without_a_board_url_it_says_where_the_form_is(self):
        text, buttons = self.message(self.world(API, OLD, board=None))
        self.assertIn("Answer them on the board", text)
        self.assertEqual([b["text"] for b in buttons], [ACCEPT])

    def test_accept_all_answers_the_ask(self):
        w = self.world(API, OLD)
        w.feed(tap(1, f"t:{w.row['id']}:0", w.row["msg_id"]))
        q = w.store.get_question(w.q)
        self.assertEqual((q["state"], q["answered_by"], q["source"]), ("answered", "you", "telegram"))
        self.assertEqual({k: a["option"] for k, a in q["answers"].items()}, {"api": "B", "old": "yes"})
        self.assertEqual(len(w.events("question.answered")), 1)
        w.feed(tap(2, f"t:{w.row['id']}:0", w.row["msg_id"]))
        self.assertEqual(len(w.events("question.answered")), 1, "a second tap does nothing")
        text, buttons = self.message(w)
        self.assertIn("Answered (you)", text)
        self.assertNotIn(ACCEPT, [b["text"] for b in buttons])

    def test_no_button_when_a_question_has_no_recommended_option(self):
        plain = {**API, "options": [{"id": "A", "label": "v1"}]}
        for other in (NAME, plain):
            with self.subTest(other=other["id"]):
                _, buttons = self.message(self.world(OLD, other))
                self.assertEqual([b["text"] for b in buttons], ["Open the form"])

    def test_answered_on_the_board_first(self):
        w = self.world(API)
        w.record("question.answered", {"by": "you", "answers": {"api": {"option": "A"}}}, question=w.q, actor="you",
                 source="board")
        w.feed(tap(1, f"t:{w.row['id']}:0", w.row["msg_id"]))
        self.assertEqual(w.store.get_question(w.q)["answers"]["api"]["option"], "A")

    def test_a_reply_in_words_answers_nothing(self):
        w = self.world(API, NAME)
        w.feed(private(5, "v2, and call it Basket", reply_to=w.row["msg_id"]))
        self.assertEqual(w.store.get_question(w.q)["state"], "open")

    def test_one_question_looks_as_before(self):
        w = World(self)
        q = w.ask(w.goal())
        w.svc.sync()
        w.row = w.svc.find(q, "question")
        text, buttons = self.message(w)
        self.assertIn("Reply to this message to answer in your own words.", text)
        self.assertEqual([b["text"] for b in buttons], ["A: Left", "B: Right"])


if __name__ == "__main__":
    unittest.main()
