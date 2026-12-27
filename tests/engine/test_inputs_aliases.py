"""Changing a goal's inputs (`goal.inputs`, `job.worker`), worker aliases and shared caps (`cap_group`)."""

import unittest

from roci.model import Pack, WorkerDef
from roci.packs import LoadError, check_registry, parse_worker

from ._util import registry, run, sim_for


def route(view):
    return {"codex": "w", "claude": "w2", "none": None}.get((view.inputs or {}).get("ai"), "w") \
        if (view.inputs or {}).get("mc") != "nowhere" else None


def routed_flow():
    return {"name": "flow", "handles": ["thing"], "start": "build", "manager_may": ["build"],
            "step": {"build": {"type": "job", "worker": "@route", "retries": 0,
                               "on": {"ok": "clean", "partial": "end.done", "failed": "manager",
                                      "lost": "manager"}},
                     "clean": {"type": "job", "worker": "@same", "mode": "cleanup",
                               "on": {"ok": "end.done", "partial": "end.done", "failed": "manager",
                                      "lost": "manager"}}}}


class InputsTest(unittest.TestCase):
    def setUp(self):
        self.reg = registry(routed_flow(), hooks={"route": route})

    def inputs(self, sim, gid, **sets):
        return sim.feed({"type": "goal.inputs", "goal": gid, "source": "cli", "actor": "owner",
                         "body": {"set": sets}})

    def test_merges_and_removes_inputs(self):
        sim, g = sim_for(self, self.reg, title="t", inputs={"ai": "codex", "stacked": True})
        self.inputs(sim, g, ai="claude", stacked=None)
        self.assertEqual(sim.goal(g)["inputs"], {"ai": "claude"})
        sim.store.rebuild()
        self.assertEqual(sim.goal(g)["inputs"], {"ai": "claude"})

    def test_only_the_allow_list_may_change(self):
        sim, g = sim_for(self, self.reg, title="t", inputs={"ai": "codex"})
        for sets in ({"allowed_paths": ["**"]}, {"auto_merge": "yes"}, {"ticket": "X-1"}, {"worker": "w2"},
                     {"machine": "other"}, {"repo": "r"}, {"ai": "gpt"}, {"stacked": "yes"}, {"mc": "Bad Slug"}):
            ev = sim.store.record({"type": "goal.inputs", "goal": g, "source": "cli", "body": {"set": sets}})
            self.assertTrue(ev.body.get("_rejected"), sets)
        # auto_merge is owner-only: non-owner actor is rejected
        ev = sim.store.record({"type": "goal.inputs", "goal": g, "source": "core", "actor": "core",
                               "body": {"set": {"auto_merge": True}}})
        self.assertTrue(ev.body.get("_rejected"))
        self.assertEqual(sim.goal(g)["inputs"], {"ai": "codex"})
        self.inputs(sim, g, mc="my-task.2", stacked=False, auto_merge=True)
        self.assertEqual(sim.goal(g)["inputs"], {"ai": "codex", "mc": "my-task.2", "stacked": False,
                                                 "auto_merge": True})

    def test_auto_merge_may_change_while_a_job_runs(self):
        sim, g = sim_for(self, self.reg, title="t", inputs={"ai": "codex"})
        job = sim.store.list_jobs(goal=g)[0]["id"]
        run(sim, job)
        ev = sim.store.record({"type": "goal.inputs", "goal": g, "source": "board", "actor": "you",
                               "body": {"set": {"auto_merge": True}}})
        self.assertFalse(ev.body.get("_rejected"))
        self.assertTrue(sim.goal(g)["inputs"]["auto_merge"])

    def test_no_worker_for_the_new_route_leaves_the_job_and_says_so_once(self):
        sim, g = sim_for(self, self.reg, title="t", inputs={"ai": "codex"})
        job = sim.store.list_jobs(goal=g)[0]
        got = self.inputs(sim, g, mc="nowhere")
        said = [c for c in got if c["type"] == "RequestEffect" and c["kind"] == "telegram.send"]
        self.assertEqual(len(said), 1)
        self.assertIn(f"job {job['id']} was not moved", said[0]["payload"]["text"])
        self.assertEqual(sim.store.get_job(job["id"])["worker"], "w")

    def test_a_ready_job_moves_to_the_new_route(self):
        sim, g = sim_for(self, self.reg, title="t", inputs={"ai": "codex"})
        job = sim.store.list_jobs(goal=g)[0]
        self.assertEqual(job["worker"], "w")
        got = self.inputs(sim, g, ai="claude")
        self.assertIn(("SetJobWorker", job["id"], "w2"), [(c["type"], c.get("job"), c.get("worker")) for c in got])
        self.assertEqual(sim.store.get_job(job["id"])["worker"], "w2")

    def test_refused_while_a_job_runs_and_the_job_keeps_its_worker(self):
        sim, g = sim_for(self, self.reg, title="t", inputs={"ai": "codex"})
        job = sim.store.list_jobs(goal=g)[0]["id"]
        run(sim, job)
        ev = sim.store.record({"type": "goal.inputs", "goal": g, "source": "cli", "body": {"set": {"ai": "claude"}}})
        self.assertIn("is running", ev.body.get("_rejected", ""))
        self.assertEqual(sim.goal(g)["inputs"], {"ai": "codex"})
        self.assertEqual(sim.store.get_job(job)["worker"], "w")

    def test_a_failed_job_is_retried_on_the_new_worker(self):
        sim, g = sim_for(self, self.reg, title="t", inputs={"ai": "codex"})
        job = sim.store.list_jobs(goal=g)[0]["id"]
        run(sim, job, ("job.result", {"verdict": "failed", "summary": "broke"}))
        self.inputs(sim, g, ai="claude")
        self.assertEqual(sim.store.get_job(job)["worker"], "w2")
        sim.feed({"type": "job.retry", "job": job, "body": {"attempt": 2}})
        self.assertEqual(sim.store.get_job(job)["state"], "ready")
        self.assertEqual(sim.store.get_job(job)["worker"], "w2")

    def test_job_worker_is_refused_on_a_running_job(self):
        sim, g = sim_for(self, self.reg, title="t", inputs={"ai": "codex"})
        job = sim.store.list_jobs(goal=g)[0]["id"]
        run(sim, job)
        ev = sim.store.record({"type": "job.worker", "job": job, "source": "core", "body": {"worker": "w2"}})
        self.assertTrue(ev.body.get("_rejected"))

    def test_cleanup_keeps_the_worker_the_build_used(self):
        sim, g = sim_for(self, self.reg, title="t", inputs={"ai": "codex"})
        job = sim.store.list_jobs(goal=g)[0]["id"]
        run(sim, job, ("job.result", {"verdict": "ok", "summary": "done"}))
        self.inputs(sim, g, ai="claude")
        clean = [j for j in sim.store.list_jobs(goal=g) if j["step"] == "clean"][0]
        self.assertEqual(clean["worker"], "w")


class AliasCapTest(unittest.TestCase):
    def pack(self, *workers):
        p = Pack(name="t", version="1", path="/virtual/t")
        for w in workers:
            p.workers[w.name] = w
        return p

    def test_alias_resolves_and_cap_key_groups(self):
        a = WorkerDef(name="h-one", backend="fake", cap=2, cap_group="h", aliases=["h"])
        b = WorkerDef(name="h-two", backend="fake", cap=2, cap_group="h")
        c = WorkerDef(name="solo", backend="fake")
        reg = check_registry([self.pack(a, b, c)])
        self.assertIs(reg.worker("h"), a)
        self.assertEqual(reg.canonical("h"), "h-one")
        self.assertEqual(reg.canonical("nope"), "nope")
        self.assertEqual(reg.cap_key("h-two"), "h")
        self.assertEqual(reg.cap_key("h"), "h")
        self.assertEqual(reg.cap_key("solo"), "solo")

    def test_an_alias_may_not_shadow_a_worker_or_repeat(self):
        a = WorkerDef(name="x", backend="fake", aliases=["y"], path="/v/x.toml")
        b = WorkerDef(name="y", backend="fake", path="/v/y.toml")
        with self.assertRaises(LoadError):
            check_registry([self.pack(a, b)])
        c = WorkerDef(name="z", backend="fake", aliases=["y"], path="/v/z.toml")
        with self.assertRaises(LoadError):
            check_registry([self.pack(a, c)])

    def test_one_cap_group_needs_one_cap(self):
        a = WorkerDef(name="a", backend="fake", cap=2, cap_group="g", path="/v/a.toml")
        b = WorkerDef(name="b", backend="fake", cap=3, cap_group="g", path="/v/b.toml")
        with self.assertRaises(LoadError) as cm:
            check_registry([self.pack(a, b)])
        self.assertIn("needs one cap", str(cm.exception))

    def test_parse_worker_checks_the_new_keys(self):
        w = parse_worker({"name": "a", "backend": "fake", "cap_group": "g", "aliases": ["old"]}, "/v/a.toml")
        self.assertEqual((w.cap_group, w.aliases), ("g", ["old"]))
        with self.assertRaises(LoadError):
            parse_worker({"name": "a", "backend": "fake", "cap_group": ""}, "/v/a.toml")
        with self.assertRaises(LoadError):
            parse_worker({"name": "a", "backend": "fake", "aliases": "old"}, "/v/a.toml")

    def test_start_job_with_an_alias_records_the_worker_name(self):
        from roci.engine.core import apply
        from roci.engine.sim import Simulator
        from roci.model import StartJob
        reg = registry(routed_flow(), hooks={"route": route})
        reg.aliases["old-w"] = "w"
        sim = Simulator(reg)
        self.addCleanup(sim.store.close)
        g = sim.start_goal("flow", title="t", inputs={"ai": "codex"})
        apply(sim.store, [StartJob(key="k-alias", goal=g, step="build", worker="old-w")], sim.now, reg)
        self.assertEqual([j["worker"] for j in sim.store.list_jobs(goal=g)][-1], "w")


if __name__ == "__main__":
    unittest.main()
