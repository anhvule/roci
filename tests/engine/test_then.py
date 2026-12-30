"""A job step's `then` hook: called when the job is over, it may record facts and say where the goal goes."""

import unittest

from roci.engine import apply
from roci.engine.evaluate import EngineError
from roci.engine.sim import run_test
from roci.model import Advance, RetryJob, SetFact
from roci.packs import LoadError

from ._util import job_flow, registry, run, sim_for

DATA = {"verdict": "ok", "summary": "s", "outputs": [{"name": "data", "data": {"again": True}}]}


def after(view, job, now):
    data = ((job.get("result") or {}).get("outputs") or [{}])[0].get("data") or {}
    out = [SetFact(goal=view.id, name="seen", value=[job["id"], job["state"]], key=view.key("seen"))]
    if data.get("again"):
        out.append(Advance(goal=view.id, to="build", reason="once more", key=view.key("goto")))
    return out


class ThenTest(unittest.TestCase):
    def start(self, hook=after, **step):
        return sim_for(self, registry(job_flow(then="after", **step), hooks={"after": hook}))[0]

    def test_it_decides_where_the_goal_goes(self):
        sim = self.start()
        run(sim, "J-1", ("job.result", DATA))
        self.assertEqual((sim.goal()["step"], sim.goal()["facts"]["seen"]), ("build", ["J-1", "done"]))
        self.assertEqual(sim.store.get_job("J-2")["state"], "ready", "a new visit, a new job")

    def test_without_an_advance_the_step_goes_on_as_the_file_says(self):
        sim = self.start()
        run(sim, "J-1", ("job.result", {"verdict": "ok", "summary": "s"}))
        self.assertEqual((sim.goal()["state"], sim.goal()["facts"]["seen"]), ("done", ["J-1", "done"]))

    def test_it_sees_a_failed_job_but_not_a_lost_one_that_is_retried(self):
        sim = self.start(retries=1)
        run(sim, "J-1", ("job.lost", {"reason": "gone"}))
        self.assertNotIn("seen", sim.goal()["facts"])
        run(sim, "J-1", ("job.result", {"verdict": "failed", "summary": "no"}))
        self.assertEqual((sim.goal()["state"], sim.goal()["facts"]["seen"]), ("dropped", ["J-1", "failed"]))

    def test_it_also_follows_a_job_the_manager_retried(self):
        flow = job_flow(then="after", on={"ok": "end.done", "partial": "end.done", "failed": "manager", "lost": "manager"})
        sim = sim_for(self, registry(flow, hooks={"after": after}))[0]
        run(sim, "J-1", ("job.result", {"verdict": "failed", "summary": "no"}))
        self.assertEqual(sim.goal()["step"], "manager")
        apply(sim.store, [RetryJob(key="agent:retry:1", job="J-1")], sim.now, sim.registry)
        run(sim, "J-1", ("job.result", DATA))
        self.assertEqual((sim.goal()["step"], sim.goal()["facts"]["seen"]), ("build", ["J-1", "done"]))
        self.assertEqual(sim.store.events(type="goal.step")[-1].body["via"], "build")

    def test_a_result_that_is_not_a_command_is_an_error(self):
        sim = self.start(hook=lambda view, job, now: ["build"])
        with self.assertRaises(EngineError) as cm:
            run(sim, "J-1", ("job.result", DATA))
        self.assertIn("hook after returned str", str(cm.exception))

    def test_an_unknown_hook_fails_the_load(self):
        with self.assertRaises(LoadError) as cm:
            registry(job_flow(then="nope"), hooks={"after": after})
        self.assertIn("step.build.then: hook 'nope' is not in hooks.py", str(cm.exception))


class PackTestConfigTest(unittest.TestCase):
    """A pack test may say what the instance's config would: `"config": {...}`."""

    def test_the_hooks_see_the_config_of_the_test(self):
        def after(view, job, now):
            return [SetFact(goal=view.id, name="size", value=view.registry.pack("t").config.get("size"),
                            key=view.key("size"))]
        reg = registry(job_flow(then="after"), hooks={"after": after})
        test = {"workflow": "flow", "match": "subset", "expect_goal": {"facts": {"size": 7}}, "config": {"size": 7},
                "events": [{"type": "job.leased", "job": "J-1", "body": {"runner": "r", "until": "2026-01-01T00:01:30Z"}},
                           {"type": "job.started", "job": "J-1", "body": {"session": "S-1"}},
                           {"type": "job.result", "job": "J-1", "body": {"verdict": "ok", "summary": "s"}}]}
        res = run_test(reg, test)
        self.assertTrue(res.ok, res.failures)
        self.assertEqual(reg.pack("t").config, {}, "the test's config is the test's only")


if __name__ == "__main__":
    unittest.main()
