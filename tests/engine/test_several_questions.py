"""An ask step with several questions: listed in the workflow file, or made by a hook from a job's outputs."""

import unittest

from roci.engine.evaluate import EngineError
from roci.engine.sim import run_test
from roci.model import Ask
from roci.packs import LoadError, load_packs

from ._util import SAMPLE, registry, run, sim_for

TWO = [{"id": "api", "text": "Which API for {goal.title}?",
        "options": [{"id": "A", "label": "v1"}, {"id": "B", "label": "v2", "recommended": True}]},
       {"id": "name", "text": "What is it called?", "allow_text": True}]
ANSWERS = {"api": {"option": "B"}, "name": {"text": "Basket"}}
JOB = {"type": "job", "worker": "w", "on": {"ok": "end.done", "partial": "end.done", "failed": "end.dropped",
                                            "lost": "end.dropped"}}


def flow(ask=None, start="round", **steps):
    ask = {"type": "ask", "text": "Round 1 of {goal.title}", "questions": TWO, "on": {"answered": "use"},
           **(ask or {})}
    use = {**JOB, "inputs": {"all": "{answers.round}", "api": "{answers.round.api.option}",
                             "name": "called {answers.round.name.text}"}}
    return {"name": "flow", "handles": ["thing"], "start": start, "step": {"round": ask, "use": use, **steps}}


def answered(q="Q-1", answers=ANSWERS):
    return {"type": "question.answered", "question": q, "actor": "you", "body": {"by": "you", "answers": answers}}


class ListedTest(unittest.TestCase):
    def test_the_next_step_sees_every_answer(self):
        sim, _ = sim_for(self, registry(flow()), title="shop")
        q = sim.store.get_question("Q-1")
        self.assertEqual((q["text"], q["asked_of"], q["options"]), ("Round 1 of shop", "you", []))
        self.assertEqual([p["text"] for p in q["questions"]], ["Which API for shop?", "What is it called?"])
        sim.feed(answered())
        self.assertEqual(sim.goal()["step"], "use")
        self.assertEqual(sim.store.get_job("J-1")["inputs"], {
            "all": {"api": {"option": "B", "text": "v2"}, "name": {"option": None, "text": "Basket"}},
            "api": "B", "name": "called Basket"})

    def test_an_answer_that_misses_a_question_moves_nothing(self):
        sim, _ = sim_for(self, registry(flow()))
        sim.feed(answered(answers={"api": {"option": "B"}}))
        self.assertEqual((sim.goal()["step"], sim.store.get_question("Q-1")["state"]), ("round", "open"))

    def test_a_pack_test_can_answer_it(self):
        res = run_test(registry(flow()), {"workflow": "flow", "events": [answered()], "match": "subset",
                                          "expect_commands": [{"type": "Ask"}, {"type": "StartJob"}],
                                          "expect_goal": {"step": "use"}})
        self.assertTrue(res.ok, res.failures)


class FromAJobTest(unittest.TestCase):
    """A grilling: a job reports the questions of the next round, or none when it is done."""

    @staticmethod
    def hooks(seen=None):
        def questions(view):
            return view.result("grill")["outputs"][0]["questions"]

        def more(view):
            if seen is not None:
                seen.append(view.answers())
            return {"answers": view.answers().get("round") or {}}
        return {"round_questions": questions, "grill_inputs": more}

    def flow(self):
        return flow({"questions": "round_questions", "on": {"answered": "grill"}}, start="grill",
                    grill={**JOB, "more_inputs": "grill_inputs", "on": {**JOB["on"], "ok": "round"}})

    def reports(self, sim, job, questions):
        run(sim, job, ("job.result", {"verdict": "ok", "summary": "s", "outputs": [
            {"name": "round", "questions": questions}]}))

    def test_two_rounds(self):
        seen = []
        sim, _ = sim_for(self, registry(self.flow(), hooks=self.hooks(seen)))
        self.reports(sim, "J-1", TWO)
        self.assertEqual(sim.store.get_question("Q-1")["questions"], TWO, "taken as the hook gave them")
        sim.feed(answered())
        self.assertEqual(sim.store.get_job("J-2")["inputs"]["answers"]["name"], {"option": None, "text": "Basket"})
        self.reports(sim, "J-2", [{"id": "size", "text": "How big?", "allow_text": True}])
        sim.feed(answered("Q-2", {"size": {"text": "small"}}))
        self.assertEqual(sim.store.get_job("J-3")["inputs"]["answers"], {"size": {"option": None, "text": "small"}},
                         "the newest round of the step")
        self.assertEqual(seen[0], {})

    def test_a_round_that_is_not_right_names_the_hook_and_the_fault(self):
        for questions, why in (([], "at least one question"), (None, "at least one question"),
                               ([{"id": "a", "text": "A?"}], "it needs options or allow_text")):
            with self.subTest(why=why, questions=questions):
                sim, _ = sim_for(self, registry(self.flow(), hooks=self.hooks()))
                with self.assertRaises(EngineError) as cm:
                    self.reports(sim, "J-1", questions)
                self.assertIn("hook round_questions: ", str(cm.exception))
                self.assertIn(why, str(cm.exception))

    def test_a_wait_hook_can_issue_the_ask_itself(self):
        def on_word(view, event, now):
            if event.type == "you.said":
                return [Ask(goal=view.id, question={"text": "Round 1", "questions": TWO}, key=view.key("round"))]
            return []
        wait = {"type": "wait", "for": ["you.said", "question.answered"], "do": "on_word",
                "on": {"question.answered": "use"}}
        use = {**JOB, "inputs": {"name": "{answers.listen.name.text}"}}
        sim, g = sim_for(self, registry(flow(start="listen", listen=wait, use=use), hooks={"on_word": on_word}))
        sim.feed({"type": "you.said", "body": {"text": "go", "reply_to": g, "via": "cli"}})
        sim.feed(answered())
        self.assertEqual(sim.store.get_job("J-1")["inputs"], {"name": "Basket"})


class LoadTest(unittest.TestCase):
    def test_what_a_workflow_file_may_not_say(self):
        yes = [{"id": "yes", "label": "Yes"}]
        for step, field, why in (
                ({"options": yes}, "step.round.options", "not both"),
                ({"allow_text": True}, "step.round.allow_text", "of each question"),
                ({"questions": []}, "step.round.questions", "at least one question"),
                ({"questions": [{"id": "a", "text": "A?"}]}, "step.round.questions", "options or allow_text"),
                ({"questions": [{**TWO[1], "optoins": yes}]}, "step.round.questions[0].optoins", "unknown field"),
                ({"questions": [{**TWO[1], "options": [{"id": "x"}]}]}, "step.round.questions[0].options[0].label",
                 "is required"),
                ({"questions": [{**TWO[1], "text": "{nope.x}"}]}, "step.round.questions", "must start with"),
                ({"questions": "no_hook"}, "step.round.questions", "hook 'no_hook'"),
                ({"on": {}}, "step.round.on.answered", "no transition"),
                ({"on": {"answered": "use", "text": "use"}}, "step.round.on.text", "only outcome")):
            with self.subTest(field=field, why=why):
                with self.assertRaises(LoadError) as cm:
                    registry(flow(step))
                self.assertIn(f"{field}: ", str(cm.exception))
                self.assertIn(why, str(cm.exception))

    def test_an_answers_template_names_a_step(self):
        bad = {**JOB, "inputs": {"x": "{answers.nowhere.api.text}"}}
        with self.assertRaises(LoadError) as cm:
            registry(flow(use=bad))
        self.assertIn("names no step", str(cm.exception))

    def test_an_ask_step_with_options_is_as_before(self):
        step = load_packs([SAMPLE]).workflow("sample-flow").steps["confirm"]
        self.assertIsNone(step.questions)
        self.assertEqual([o["id"] for o in step.options], ["yes", "no"])


if __name__ == "__main__":
    unittest.main()
