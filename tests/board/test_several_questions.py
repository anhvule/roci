"""The board's form for an ask with several questions, on a phone and on a desktop width."""

import json
import unittest

from .test_browser import CHROME, OVERFLOW, _InBrowser

ROUND = [{"id": "api", "text": "Which API?", "options": [
            {"id": "A", "label": "v1"}, {"id": "B", "label": "v2", "recommended": True, "effect": "drops v1"}]},
         {"id": "old", "text": "Keep the old one?", "allow_text": True,
          "options": [{"id": "yes", "label": "Keep it"}, {"id": "no", "label": "Remove it"}]},
         {"id": "name", "text": "What is it called?", "allow_text": True}]


@unittest.skipUnless(CHROME, "no Chrome found (or ROCI_SKIP_BROWSER is set)")
class SeveralQuestions(_InBrowser):
    def ask(self, questions=ROUND):
        q = self.append("question.asked", {"text": "Round 1", "questions": questions}, goal=self.s["g_wait"]).question
        self.append("question.routed", {"to": "you"}, question=q)
        self.form = f'[data-answer-form="{q}"]'
        return q

    def js(self, selector, do):
        return self.page.eval(f"(() => {{ const el = document.querySelector({json.dumps(selector)}); return {do}; }})()")

    def pick(self, qid, option):
        self.js(f'{self.form} [data-part="{qid}"] input[type=radio][value="{option}"]', "el.click(), 1")

    def type(self, qid, words):
        self.js(f'{self.form} [data-part="{qid}"] input[type=text]',
                f"(el.focus(), el.value = {json.dumps(words)}, el.dispatchEvent(new Event('input', {{bubbles: true}})), 1)")

    def submit(self):
        self.js(self.form + " button[type=submit]", "el.click(), 1")

    def picked(self):
        return json.loads(self.page.eval(
            f"JSON.stringify([...document.querySelectorAll({json.dumps(self.form + ' input[type=radio]:checked')})]"
            ".map((e) => e.closest('[data-part]').dataset.part + '=' + e.value))"))

    def test_one_form_and_one_submit(self):
        for view, width, mobile in (("now", 390, True), ("goal-" + self.s["g_wait"], 1200, False)):
            with self.subTest(view=view):
                q = self.ask()
                self.open(view, width=width, mobile=mobile)
                self.assertEqual(self.picked(), ["api=B"], "the recommended option is chosen")
                self.assertIn("Recommended", self.text(self.form + ' [data-part="api"]'))
                self.assertFalse(self.has(self.form + ' [data-part="api"] input[type=text]'), "no words where not allowed")
                self.assertEqual(json.loads(self.page.eval(OVERFLOW))["bad"], [])
                self.type("old", "for one release")
                self.type("name", "Basket")
                self.submit()
                self.page.wait_for(f"!document.querySelector({json.dumps(self.form)})")
                row = self.store.get_question(q)
                self.assertEqual((row["state"], row["source"]), ("answered", "board"))
                self.assertEqual({k: (a["option"], a["text"]) for k, a in row["answers"].items()},
                                 {"api": ("B", "v2"), "old": (None, "for one release"), "name": (None, "Basket")})
                self.no_errors()
                self.page.close()
                self.page = None

    def test_a_missing_answer_stops_the_submit(self):
        q = self.ask()
        self.open("now")
        self.type("name", "Basket")
        self.submit()                                   # nothing picked for `old`
        self.assertFalse(self.js(self.form, "el.checkValidity()"))
        self.pick("old", "")                            # "Other", with an empty box
        self.submit()
        self.assertEqual(self.store.events(type="question.answered", goal=self.s["g_wait"]), [])
        self.pick("old", "no")
        self.submit()
        self.page.wait_for(f"!document.querySelector({json.dumps(self.form)})")
        self.assertEqual(self.store.get_question(q)["answers"]["old"]["option"], "no")
        self.no_errors()

    def test_a_live_refresh_keeps_what_was_chosen(self):
        self.ask()
        self.open("now")
        self.pick("api", "A")
        self.type("old", "for one release")
        self.c.post("/v1/goals", {"kind": "sample", "title": "Another goal comes", "via": "cli", "inputs": {}})
        self.page.wait_for("document.body.textContent.includes('Another goal comes')")
        self.assertEqual(self.picked(), ["api=A", "old="])
        self.assertEqual(self.js(self.form + ' [data-part="old"] input[type=text]', "el.value"), "for one release")
        self.no_errors()

    def test_the_answers_are_shown_on_the_goal(self):
        q = self.ask()
        self.append("question.answered", {"by": "you", "source": "telegram", "answers": {
            "api": {"option": "B"}, "old": {"option": "no"}, "name": {"text": "Basket"}}}, question=q, actor="you")
        self.open("goal-" + self.s["g_wait"])
        self.assertIn("Which API?v2", self.text(f'[data-question="{q}"] [data-answers]'))
        self.assertFalse(self.has(self.form))

    def test_one_question_looks_as_before(self):
        self.open("now")
        self.assertTrue(self.has(f'[data-answer="{self.s["q3"]}"][data-option="yes"]'))
        self.assertFalse(self.has(f'[data-answer-form="{self.s["q3"]}"]'))


if __name__ == "__main__":
    unittest.main()
