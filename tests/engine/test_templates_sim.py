import copy
import json
import os
import shutil
import tempfile
import unittest

from roci.engine.sim import Simulator, format_results, replay, run_pack_tests, run_test
from roci.engine.templates import TemplateError, paths, render
from roci.packs import load_packs

from ._util import SAMPLE

CTX = {"goal": {"id": "G-1", "title": "T", "inputs": {"ticket": "X-1", "n": 3}, "links": {}},
       "result": {"build": {"summary": "ok", "outputs": [{"name": "PR", "url": "u/1"}]}},
       "facts": {"pr": {"state": "open"}}}


class Templates(unittest.TestCase):
    def test_full_value_keeps_type(self):
        self.assertEqual(render("{goal.inputs.n}", CTX), 3)
        self.assertEqual(render({"a": ["{goal.inputs.ticket}"]}, CTX), {"a": ["X-1"]})

    def test_parts_and_lists(self):
        self.assertEqual(render("PR {result.build.outputs.0.url} is {facts.pr.state}", CTX), "PR u/1 is open")

    def test_escape(self):
        self.assertEqual(render("{{literal}} {goal.id}", CTX), "{literal} G-1")

    def test_missing_raises(self):
        for t in ("{goal.inputs.nope}", "{result.review.summary}", "{secret.x}", "{result.build.outputs.5.url}"):
            with self.assertRaises(TemplateError):
                render(t, CTX)

    def test_paths(self):
        self.assertEqual(paths({"a": "x {goal.id} {facts.pr}", "b": ["{{no}}"]}), ["goal.id", "facts.pr"])


class SamplePack(unittest.TestCase):
    def test_sample_pack_tests_pass(self):
        results = run_pack_tests(SAMPLE)
        self.assertEqual(len(results), 3)
        self.assertTrue(all(r.ok for r in results), format_results(results))

    def test_a_test_may_load_a_built_in_pack_besides(self):
        with tempfile.TemporaryDirectory() as tmp:
            pack = shutil.copytree(SAMPLE, os.path.join(tmp, "sample"))
            path = os.path.join(pack, "tests", "timeout.json")
            with open(path, encoding="utf-8") as f:
                test = json.load(f)
            for packs, ok in ((["jira"], True), (["jira", "core"], True), ([], True), (["no-such-pack"], False)):
                with open(path, "w", encoding="utf-8") as f:
                    json.dump({**test, "packs": packs}, f)
                results = {r.name: r for r in run_pack_tests(pack)}
                self.assertEqual((len(results), results["timeout.json"].ok), (3, ok), packs)
            self.assertIn("no-such-pack", results["timeout.json"].failures[0])

    def test_wrong_expectation_fails_with_a_readable_message(self):
        reg = load_packs([SAMPLE])
        with open(os.path.join(SAMPLE, "tests", "timeout.json")) as f:
            test = json.load(f)
        bad = copy.deepcopy(test)
        bad["expect_commands"][1]["to"] = "confirm"
        r = run_test(reg, bad, "bad")
        self.assertFalse(r.ok)
        self.assertIn("command #2 differs", r.failures[0])
        short = copy.deepcopy(test)
        short["expect_commands"].pop()
        self.assertIn("extra command #3", run_test(reg, short).failures[0])
        self.assertIn("FAIL bad", format_results([r]))

    def test_broken_workflow_is_a_failure_not_a_crash(self):
        reg = load_packs([SAMPLE])
        r = run_test(reg, {"workflow": "sample-flow", "goal": {"inputs": {"parts": ["a"]}},
                           "events": [{"type": "you.said", "body": {"text": "go", "via": "cli", "reply_to": "G-1"}}]})
        self.assertFalse(r.ok)
        self.assertIn("goal.inputs.count", r.failures[0])

    def test_replay_gives_the_same_commands(self):
        reg = load_packs([SAMPLE])
        sim = Simulator(reg)
        self.addCleanup(sim.store.close)
        sim.start_goal("sample-flow", title="Demo", inputs={"count": 2, "parts": ["a", "b"]})
        sim.feed({"type": "you.said", "body": {"text": "go", "via": "cli", "reply_to": "G-1"}})
        sim.feed({"type": "you.tapped", "body": {"ref": "Q-1", "option": "yes", "via": "telegram"}})
        sim.feed({"type": "job.leased", "job": "J-1", "body": {"runner": "r", "until": "2026-01-01T00:01:30Z"}})
        sim.feed({"type": "job.started", "job": "J-1", "body": {"session": "S-1"}})
        sim.feed({"type": "job.result", "job": "J-1", "body": {"verdict": "ok", "summary": "s"}})
        events = [e.to_dict() for e in sim.store.events()]
        self.assertEqual(replay(events, reg), sim.commands)


if __name__ == "__main__":
    unittest.main()
