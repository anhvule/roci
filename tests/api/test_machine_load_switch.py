"""Second-machine round (2026-11-25): load-aware `auto` placement, offline machines skipped, the
machine on/off switch ("off until back" turns on by itself after a reconnect), a worker's own
`machine = "auto"` default, and status checks compared across machines without exposing values."""

from __future__ import annotations

import dataclasses
import unittest

from roci.engine.core import Core
from roci import ids

from . import test_machines_and_store as _base

CAPS = lambda busy, cap: {"workers": {"builder": {"cap": cap, "busy": busy, "free": cap - busy,  # noqa: E731
                                                  "agents": ["codex", "claude"], "blocked": {}}}}


class MachineLoadSwitchTests(unittest.TestCase):
    setUp = _base.MachineCapabilityTests.setUp
    tearDown = _base.MachineCapabilityTests.tearDown
    _create_auto_job = _base.MachineCapabilityTests._create_auto_job

    def beat(self, machine, caps):
        self.c.post("/v1/runner/heartbeat", {"runner": machine, "machine": machine, "jobs": [], "capabilities": caps})

    def lease(self, machine, caps):
        return self.c.post("/v1/runner/lease", {"runner": machine, "machine": machine, "workers": ["builder"],
                                                 "capacity": {"builder": caps["workers"]["builder"]["free"]},
                                                 "reclaim": [], "agents": {"builder": ["codex", "claude"]},
                                                 "capabilities": caps})

    def later(self, s):
        self.clock.ts = ids.add_seconds(self.clock.ts, s)

    def test_second_build_goes_to_the_idle_machine(self):
        self.beat("m5", CAPS(1, 2))
        self.beat("laptop", CAPS(0, 1))
        _, j = self._create_auto_job("T-1")
        r = self.lease("m5", CAPS(1, 2))
        self.assertEqual(r["jobs"], [])
        self.assertIn("laptop", r["skipped"][0]["reason"])
        r = self.lease("laptop", CAPS(0, 1))
        self.assertEqual([x["id"] for x in r["jobs"]], [j])

    def test_equal_load_stays_on_the_preferred_machine(self):
        self.beat("m5", CAPS(0, 2))
        self.beat("laptop", CAPS(0, 1))
        _, j = self._create_auto_job("T-1")
        self.assertEqual(self.lease("laptop", CAPS(0, 1))["jobs"], [])
        self.assertEqual([x["id"] for x in self.lease("m5", CAPS(0, 2))["jobs"]], [j])

    def test_offline_machine_is_skipped(self):
        self.beat("laptop", CAPS(0, 1))
        self.later(300)                      # the laptop's lid is closed: no check-in since
        self.beat("m5", CAPS(1, 2))
        _, j = self._create_auto_job("T-1")
        self.assertEqual([x["id"] for x in self.lease("m5", CAPS(1, 2))["jobs"]], [j])

    def test_off_machine_takes_no_new_job_and_until_back_turns_on_after_a_reconnect(self):
        self.beat("m5", CAPS(2, 2))
        self.beat("laptop", CAPS(0, 1))
        self.c.post("/v1/admin/pause", {"scope": "laptop", "until_back": True, "via": "board"})
        self._create_auto_job("T-1")
        r = self.lease("laptop", CAPS(0, 1))
        self.assertEqual(r["jobs"], [])
        m = next(x for x in self.c.get("/v1/machines")["machines"] if x["machine"] == "laptop")
        self.assertTrue(m["turned_off"] and m["until_back"] and m["paused"])
        self.later(30)
        self.beat("laptop", CAPS(0, 1))       # still here: stays off
        self.assertTrue(self.store.paused("laptop"))
        self.later(600)                       # away, then back
        self.beat("laptop", CAPS(0, 1))
        self.assertFalse(self.store.paused("laptop"))
        self.assertEqual(len(self.lease("laptop", CAPS(0, 1))["jobs"]), 1)

    def test_plain_off_stays_off_after_a_reconnect(self):
        self.beat("laptop", CAPS(0, 1))
        self.c.post("/v1/admin/pause", {"scope": "laptop", "via": "board"})
        self.later(600)
        self.beat("laptop", CAPS(0, 1))
        self.assertTrue(self.store.paused("laptop"))
        self.c.post("/v1/admin/resume", {"scope": "laptop", "via": "board"})
        self.assertFalse(self.store.paused("laptop"))

    def test_status_checks_compare_without_showing_values(self):
        def st(fp_key, head):
            return {"schema": 1, "ts": self.clock.ts, "checks": [
                {"group": "secret", "name": "api .dev.vars · API_KEY", "state": "ok", "value": "set", "compare": fp_key},
                {"group": "repo", "name": "repo-a", "state": "ok", "value": head, "compare": head},
                {"group": "tool", "name": "node", "state": "ok", "value": "v24"},
            ]}
        self.beat("m5", {**CAPS(0, 2), "status": st("aaaaaaaaaaaa", "main@1")})
        self.beat("laptop", {**CAPS(0, 1), "status": st("bbbbbbbbbbbb", "main@1")})
        ms = {m["machine"]: m for m in self.c.get("/v1/machines")["machines"]}
        for m in ms.values():
            checks = {c["name"]: c for c in m["status"]["checks"]}
            self.assertFalse(any("compare" in c for c in checks.values()))
            self.assertIs(checks["api .dev.vars · API_KEY"]["match"], False)
            self.assertIs(checks["repo-a"]["match"], True)
            self.assertIsNone(checks["node"]["match"])
            self.assertFalse(m["status"]["stale"])
        self.assertNotIn("aaaaaaaaaaaa", str(self.c.get("/v1/health")))
        self.later(1000)
        self.beat("m5", CAPS(0, 2))
        lp = next(m for m in self.c.get("/v1/machines")["machines"] if m["machine"] == "laptop")
        self.assertTrue(lp["status"]["stale"])

    def test_worker_default_machine_auto_places_a_goal_with_no_machine(self):
        w = self.reg.workers["builder"]
        self.reg.workers["builder"] = dataclasses.replace(w, raw={**(w.raw or {}), "machine": "auto"})
        g = self.c.post("/v1/goals", {"kind": "ticket", "title": "T-9", "inputs": {"ticket": "T-9", "agent": "codex"},
                                      "via": "cli"})["goal"]
        Core(self.store, self.reg).step(self.clock())
        self.assertEqual(self.store.list_jobs(goal=g)[0]["machine"], "auto")


if __name__ == "__main__":
    unittest.main()
