"""Phase 1 (Machine Capability Matrix, per-machine caps, `machine = "auto"` routing & `@same`
affinity) and Phase 2 (Generic Pack Store API + on-demand fallback hook) tests."""

from __future__ import annotations

import dataclasses
import os
import tempfile
import unittest

from roci.api import ApiServer
from roci.cli.client import Client, ClientError
from roci.config import machine_priority, machine_worker_overrides, parse_config
from roci.engine.core import Core
from roci.model import Event, Step, WorkerDef, Workflow
from roci.packs import Pack, Registry
from roci.runner.runner import Runner
from roci.backends.fake import FakeBackend
from roci.store import Store

from ._util import STOP_POLL_S


class FakeClock:
    def __init__(self, ts="2026-11-23T12:00:00Z"):
        self.ts = ts

    def __call__(self):
        return self.ts


def _make_registry(fallback_ref: str | None = None, pre_build_ref: str | None = None):
    w = WorkerDef(name="builder", backend="fake", agents=["codex", "claude", "agy"],
                  cap=2, live=True, pack="sample", kickoff="build {ticket}", cleanup="clean {ticket}")
    wf = Workflow(
        name="build", pack="sample", handles=["ticket"], start="build",
        steps={
            "build": Step(id="build", type="job", worker="builder", mode="run",
                          inputs={"ticket": "{goal.inputs.ticket}"}, on={"ok": "clean"}),
            "clean": Step(id="clean", type="job", worker="@same", mode="cleanup",
                          inputs={"ticket": "{goal.inputs.ticket}"}, on={"ok": "end.done"}),
        },
    )
    raw = {"name": "sample"}
    if fallback_ref or pre_build_ref:
        raw["store"] = {k: v for k, v in (("fallback", fallback_ref), ("pre_build", pre_build_ref)) if v}
    p = Pack(name="sample", version="0.1.0", path="/tmp", workflows={"build": wf}, workers={"builder": w}, raw=raw)
    return Registry([p])


class MachineCapabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="roci-phase1-")
        self.clock = FakeClock()
        self.store = Store.open(":memory:")
        self.reg = _make_registry()
        self.cfg = parse_config(
            'machine = "m5"\n'
            f'state_dir = "{self.tmp}"\n'
            '[machines.laptop]\n'
            'url = "http://127.0.0.1:7624"\n'
            'priority = 10\n'
            '[machines.laptop.workers.builder]\n'
            'cap = 1\n'
            'agents = ["codex", "claude"]\n'
        )
        self.srv = ApiServer(self.store, self.reg, results_dir=os.path.join(self.tmp, "results"),
                             state_dir=self.tmp, port=0, machine="m5", clock=self.clock,
                             machines=["m5", "laptop"], config=self.cfg,
                             stop_poll_s=STOP_POLL_S).start()
        self.c = Client(self.srv.url)

    def tearDown(self):
        self.srv.stop()
        self.store.close()

    def _create_auto_job(self, ticket="T-1", agent="codex", machine="auto"):
        g = self.c.post("/v1/goals", {"kind": "ticket", "title": ticket,
                                      "inputs": {"ticket": ticket, "agent": agent, "machine": machine},
                                      "via": "cli"})["goal"]
        Core(self.store, self.reg).step(self.clock())
        return g, self.store.list_jobs(goal=g)[0]["id"]

    def test_config_overrides_and_priority(self):
        self.assertEqual(machine_priority(self.cfg, "m5"), 0)
        self.assertEqual(machine_priority(self.cfg, "laptop"), 10)
        ov = machine_worker_overrides(self.cfg, "laptop")
        self.assertEqual(ov["builder"]["cap"], 1)
        self.assertEqual(ov["builder"]["agents"], ["codex", "claude"])

    def test_capabilities_advertised_and_listed(self):
        self.c.post("/v1/runner/heartbeat", {
            "runner": "m5", "machine": "m5", "jobs": [],
            "capabilities": {
                "priority": 0,
                "workers": {"builder": {"cap": 2, "busy": 0, "free": 2, "agents": ["codex", "claude", "agy"], "blocked": {}}},
                "agents": {"codex": {"logged_in": True}},
            },
        })
        self.c.post("/v1/runner/heartbeat", {
            "runner": "laptop", "machine": "laptop", "jobs": [],
            "capabilities": {
                "priority": 10,
                "workers": {"builder": {"cap": 1, "busy": 0, "free": 1, "agents": ["codex", "claude"], "blocked": {}}},
                "agents": {"codex": {"logged_in": True}},
            },
        })
        ms = self.c.get("/v1/machines")["machines"]
        self.assertEqual([m["machine"] for m in ms], ["m5", "laptop"])
        self.assertTrue(all(m["online"] for m in ms))
        self.assertEqual(ms[1]["workers"]["builder"]["cap"], 1)
        self.assertEqual(ms[1]["workers"]["builder"]["agents"], ["codex", "claude"])

    def test_auto_routing_prefers_home_then_spills_to_laptop_and_pins_cleanup(self):
        # Both machines advertise live capabilities: m5 has pri=0 (free=2), laptop has pri=10 (free=1)
        m5_caps = {"priority": 0, "workers": {"builder": {"cap": 2, "busy": 0, "free": 2, "agents": ["codex", "claude", "agy"], "blocked": {}}}}
        lp_caps = {"priority": 10, "workers": {"builder": {"cap": 1, "busy": 0, "free": 1, "agents": ["codex", "claude"], "blocked": {}}}}
        self.c.post("/v1/runner/heartbeat", {"runner": "m5", "machine": "m5", "jobs": [], "capabilities": m5_caps})
        self.c.post("/v1/runner/heartbeat", {"runner": "laptop", "machine": "laptop", "jobs": [], "capabilities": lp_caps})

        g1, j1 = self._create_auto_job("T-1", agent="codex", machine="auto")
        # Laptop yields because higher-priority m5 has free capacity
        r_lp = self.c.post("/v1/runner/lease", {
            "runner": "laptop", "machine": "laptop", "workers": ["builder"],
            "capacity": {"builder": 1}, "reclaim": [], "agents": {"builder": ["codex", "claude"]},
            "capabilities": lp_caps,
        })
        self.assertEqual(r_lp["jobs"], [])
        self.assertIn("preferred machine m5 available", r_lp["skipped"][0]["reason"])

        # Now m5 reports busy=2, free=0 -> laptop picks up the auto job!
        m5_full = {"priority": 0, "workers": {"builder": {"cap": 2, "busy": 2, "free": 0, "agents": ["codex", "claude", "agy"], "blocked": {}}}}
        self.c.post("/v1/runner/heartbeat", {"runner": "m5", "machine": "m5", "jobs": [], "capabilities": m5_full})
        r_lp2 = self.c.post("/v1/runner/lease", {
            "runner": "laptop", "machine": "laptop", "workers": ["builder"],
            "capacity": {"builder": 1}, "reclaim": [], "agents": {"builder": ["codex", "claude"]},
            "capabilities": lp_caps,
        })
        self.assertEqual([j["id"] for j in r_lp2["jobs"]], [j1])
        # Fold pinned the job's machine to "laptop"
        self.assertEqual(self.store.get_job(j1)["machine"], "laptop")

        # Complete build job -> @same cleanup job inherits "laptop" (session affinity!)
        self.store.record(Event("job.started", {"session": None}, source="runner:laptop", job=j1, ts=self.clock()))
        self.store.record(Event("job.result", {"verdict": "ok", "summary": "done"}, source="runner:laptop", job=j1, ts=self.clock()))
        Core(self.store, self.reg).step(self.clock())
        clean_jobs = [j for j in self.store.list_jobs(goal=g1) if j["mode"] == "cleanup"]
        self.assertEqual(len(clean_jobs), 1)
        self.assertEqual(clean_jobs[0]["machine"], "laptop")

    def test_per_machine_caps_do_not_block_other_machine(self):
        # Worker cap=1 on both machines: m5 holding 1 must NOT block laptop from leasing its own job
        self.reg.workers["builder"] = dataclasses.replace(self.reg.workers["builder"], cap=1)
        g_m5, j_m5 = self._create_auto_job("T-M5", agent="codex", machine="m5")
        g_lp, j_lp = self._create_auto_job("T-LP", agent="codex", machine="laptop")
        r1 = self.c.post("/v1/runner/lease", {"runner": "m5", "machine": "m5", "workers": ["builder"], "capacity": {"builder": 1}, "reclaim": []})
        r2 = self.c.post("/v1/runner/lease", {"runner": "laptop", "machine": "laptop", "workers": ["builder"], "capacity": {"builder": 1}, "reclaim": []})
        self.assertEqual([j["id"] for j in r1["jobs"]], [j_m5])
        self.assertEqual([j["id"] for j in r2["jobs"]], [j_lp])

    def test_runner_respects_worker_agent_narrowing_in_host_checks(self):
        # Laptop narrows builder to ["codex", "claude"], excluding "agy" -> agy is never probed on laptop
        probed = []
        class FakeHosts:
            def login(self, h):
                probed.append(h)
                return True
            def missing_model(self, c, m):
                return False
        from roci.runner.client import StoreClient
        cfg_lp = dataclasses.replace(self.cfg, machine="laptop")
        r = Runner(StoreClient(self.store, default_machine="m5"), self.reg, {"fake": FakeBackend()},
                   machine="laptop", default_machine="m5", config=cfg_lp, state_dir=self.tmp,
                   clock=self.clock, hosts=FakeHosts())
        r.check_hosts()
        self.assertNotIn("agy", probed)
        self.assertEqual(sorted(probed), ["claude", "codex"])
        caps = r._capabilities()
        self.assertEqual(caps["workers"]["builder"]["cap"], 1)
        self.assertEqual(caps["workers"]["builder"]["agents"], ["codex", "claude"])


class PackStoreApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="roci-pack-store-")
        self.clock = FakeClock()
        self.store = Store.open(":memory:")
        self.reg = _make_registry()
        self.srv = ApiServer(self.store, self.reg, results_dir=os.path.join(self.tmp, "results"),
                             state_dir=self.tmp, port=0, machine="m5", clock=self.clock,
                             stop_poll_s=STOP_POLL_S).start()
        self.c = Client(self.srv.url)

    def tearDown(self):
        self.srv.stop()
        self.store.close()

    def test_put_manifest_get_cas_and_delete(self):
        r1 = self.c.pack_store_put("sample", "feat-a", "PRD.md", b"# Hello\n", mtime=1700000000.0, by="m5")
        self.assertEqual(r1["revision"], 1)
        self.assertFalse(r1["unchanged"])
        # Re-putting identical bytes does not bump revision
        r2 = self.c.pack_store_put("sample", "feat-a", "PRD.md", b"# Hello\n", mtime=1700000000.0, by="m5")
        self.assertEqual(r2["revision"], 1)
        self.assertTrue(r2["unchanged"])
        # CAS conflict check
        with self.assertRaises(ClientError) as cm:
            self.c.pack_store_put("sample", "feat-a", "PRD.md", b"# New\n", expected_sha256="wrong")
        self.assertEqual(cm.exception.status, 409)
        # Manifest + list + get preserve sha & mtime
        m = self.c.pack_store_manifest("sample", "feat-a")
        self.assertEqual(m["revision"], 1)
        self.assertIn("PRD.md", m["files"])
        ns = self.c.pack_store_list("sample")
        self.assertEqual([x["namespace"] for x in ns], ["feat-a"])
        data, meta = self.c.pack_store_get("sample", "feat-a", "PRD.md")
        self.assertEqual(data, b"# Hello\n")
        self.assertEqual(meta["sha256"], r1["sha256"])
        self.assertEqual(meta["mtime"], 1700000000.0)
        # Path traversal refused
        with self.assertRaises(ClientError) as cm2:
            self.c.pack_store_put("sample", "feat-a", "../escape.md", b"x")
        self.assertEqual(cm2.exception.status, 400)

    def test_on_demand_fallback_imports_missing_namespace(self):
        called = []
        def fake_fallback(ns, pstore, cfg):
            called.append(ns)
            if ns == "old-slug":
                pstore.import_files("sample", ns, [("INDEX.md", b"# Old\n", 1600000000.0)], by="m5:on-demand")
        self.reg.packs["sample"].raw["store"] = {"fallback": "unused"}
        self.reg.load_class = lambda ref, pack=None: fake_fallback
        m = self.c.pack_store_manifest("sample", "old-slug")
        self.assertIsNotNone(m)
        self.assertEqual(called, ["old-slug"])
        self.assertIn("INDEX.md", m["files"])
        # Second call hits store directly without calling fallback again
        self.c.pack_store_manifest("sample", "old-slug")
        self.assertEqual(called, ["old-slug"])


if __name__ == "__main__":
    unittest.main()
