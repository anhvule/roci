"""Unit & integration tests for Quota Tracking, Reactive Cooldown Capture, Historical Cost
Estimation, Quota-Aware Auto-Router, Per-Role Args, `roci delegate` Cross-Provider Delegation,
and Audit Telemetry (100% generic — no install-specific names)."""

from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import unittest

from roci import ids
from roci.api import ApiServer
from roci.api.app import Api, Request
from roci.backends.headless import HeadlessBackend
from roci.cli.client import Client
from roci.cli.main import main as cli_main
from roci.config import parse_config
from roci.engine.core import Core
from roci.model import Event, Step, Workflow
from roci.packs import Pack, Registry, parse_worker, registry_without
from roci.quota import CostEstimator, detect_rate_limit, format_countdown, job_role
from roci.runner.client import StoreClient
from roci.runner.hosts import parse_claude_auth, parse_codex_rate_limits, read_codex_quota
from roci.runner.runner import Runner
from roci.store import Store

from ._util import STOP_POLL_S


class FakeClock:
    def __init__(self, ts="2026-11-23T12:00:00Z"):
        self.ts = ts

    def __call__(self):
        return self.ts

    def advance(self, seconds: int):
        self.ts = ids.add_seconds(self.ts, seconds)


def _make_registry():
    builder = parse_worker({
        "name": "app-builder",
        "backend": "fake",
        "agents": ["codex", "claude", "agy"],
        "cap": 2,
        "live": True,
        "kickoff": "{prefix}build {ticket}",
        "cleanup": "{prefix}clean {ticket}",
        "args": {
            "codex": ["-c", "model=gpt-build", "-c", "model_reasoning_effort=high"],
            "claude": ["--model", "claude-build", "--effort", "medium"],
            "agy": ["--model", "agy-high"],
        },
        "role_args": {
            "review": {
                "codex": ["-c", "model=gpt-build", "-c", "model_reasoning_effort=medium"],
                "claude": ["--model", "claude-build", "--effort", "low"],
                "agy": ["--model", "agy-medium", "--effort", "medium"],
            },
        },
    }, "app-builder.toml", "sample")
    reviewer = parse_worker({
        "name": "delegate-review",
        "backend": "fake",
        "agents": ["codex", "agy", "claude"],
        "delegates": ["review", "fresh-eyes", "design", "plan-critique"],
        "cap": 3,
        "live": True,
        "kickoff": "review {mode}",
        "args": {
            "codex": ["-c", "model=gpt-rev"],
            "agy": ["--model", "agy-medium", "--effort", "medium"],
            "claude": ["--model", "claude-rev"],
        },
        "role_args": {
            "fresh-eyes": {
                "agy": ["--model", "agy-light", "--effort", "low"],
            },
        },
    }, "delegate-review.toml", "sample")
    wf = Workflow(
        name="build", pack="sample", handles=["ticket"], start="build",
        steps={
            "build": Step(id="build", type="job", worker="app-builder", mode="run",
                          inputs={"ticket": "{goal.inputs.ticket}"}, on={"ok": "clean"}),
            "clean": Step(id="clean", type="job", worker="@same", mode="cleanup",
                          inputs={"ticket": "{goal.inputs.ticket}"}, on={"ok": "end.done"}),
        },
    )
    p = Pack(name="sample", version="0.1.0", path="/tmp",
             workflows={"build": wf}, workers={"app-builder": builder, "delegate-review": reviewer},
             raw={"name": "sample"})
    return Registry([p])


POLICY_TOML = """
machine = "host-a"
state_dir = "{state_dir}"

[machines.host-b]
url = "http://127.0.0.1:7624"
priority = 10

[routing]
enabled = true
auto_default = true
agent_priority = ["codex", "agy", "claude"]

[routing.reserve]
claude = {{ min_remaining_pct = 35.0, allow_fallback = true, fallback_min_remaining_pct = 20.0 }}
codex  = {{ min_remaining_pct = 5.0 }}
agy    = {{ min_remaining_pct = 10.0 }}

[routing.min_headroom.app-builder.build]
agy    = 40.0
codex  = 15.0
claude = 40.0

[routing.min_headroom.app-builder.review]
agy    = 15.0
codex  = 10.0
claude = 35.0

[routing.min_headroom.delegate-review.review]
agy    = 10.0
codex  = 5.0
claude = 30.0

[quotas]
warn_remaining_pct = 20.0
critical_remaining_pct = 10.0

[quotas.accounts]
claude = "acct-main"
codex  = "acct-main"
agy    = "acct-main"

[quotas.agents.claude]
window_hours = 5.0
window_usd_budget = 60.0
warn_remaining_pct = 35.0

[quotas.agents.codex]
window_hours = 168.0
window_usd_budget = 200.0

[quotas.agents.agy]
window_hours = 24.0
window_usd_budget = 50.0

[delegation.workers]
review = "delegate-review"
fresh-eyes = "delegate-review"
"""


class QuotaProbeAndRateLimitTests(unittest.TestCase):
    def test_detect_rate_limit_parses_relative_iso_and_fallback(self):
        now = "2026-11-23T12:00:00Z"
        r1 = detect_rate_limit("Error 429: Rate limit exceeded. Try again in 2h 15m.", now)
        self.assertIsNotNone(r1)
        self.assertEqual(r1["cooldown_s"], 2 * 3600 + 15 * 60)
        self.assertEqual(r1["cooldown_until"], "2026-11-23T14:15:00Z")
        self.assertTrue(r1["parsed_reset"])

        r2 = detect_rate_limit("You hit your usage limit. Resets at 2026-11-23T17:30:00Z.", now)
        self.assertEqual(r2["cooldown_until"], "2026-11-23T17:30:00Z")
        self.assertTrue(r2["parsed_reset"])

        r3 = detect_rate_limit("Too many requests — quota exceeded.", now, default_cooldown_s=900)
        self.assertEqual(r3["cooldown_s"], 900)
        self.assertFalse(r3["parsed_reset"])

        self.assertIsNone(detect_rate_limit("Build succeeded cleanly with 0 warnings.", now))
        self.assertEqual(format_countdown(8100), "2h 15m")

    def test_codex_rollout_quota_probe_and_reset_window(self):
        now = "2026-11-23T12:00:00Z"
        future_epoch = int(ids.parse_ts("2026-11-24T12:00:00Z").timestamp())
        past_epoch = int(ids.parse_ts("2026-11-22T12:00:00Z").timestamp())

        q = parse_codex_rate_limits({
            "plan_type": "pro",
            "primary": {"used_percent": 30.0, "window_minutes": 10080, "resets_at": future_epoch},
            "secondary": {"used_percent": 75.0, "window_minutes": 300, "resets_at": future_epoch},
        }, now)
        self.assertEqual(q["remaining_pct"], 25.0)   # picks tighter window
        self.assertEqual(q["plan"], "pro")

        # a snapshot from before its window reset is dropped, never shown as the window now
        q_reset = parse_codex_rate_limits({
            "primary": {"used_percent": 95.0, "window_minutes": 300, "resets_at": past_epoch},
        }, now)
        self.assertIsNone(q_reset)
        q_mixed = parse_codex_rate_limits({
            "primary": {"used_percent": 95.0, "window_minutes": 300, "resets_at": past_epoch},
            "secondary": {"used_percent": 8.0, "window_minutes": 10080, "resets_at": future_epoch},
        }, now)
        self.assertEqual([w["label"] for w in q_mixed["windows"]], ["Weekly"])
        self.assertEqual(q_mixed["remaining_pct"], 92.0)

        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "rollout-1.jsonl")
            with open(p, "w", encoding="utf-8") as f:
                f.write(json.dumps({"payload": {"rate_limits": {
                    "plan_type": "pro",
                    "primary": {"used_percent": 40.0, "window_minutes": 10080, "resets_at": future_epoch},
                }}}) + "\n")
            got = read_codex_quota(d, now)
            self.assertEqual(got["remaining_pct"], 60.0)
            self.assertEqual(got["source"], "codex_session_log")

    def test_claude_auth_parser_extracts_non_secret_metadata(self):
        info = parse_claude_auth(0, json.dumps({
            "loggedIn": True, "planTier": "max_20x", "subscriptionType": "max",
            "loginExpiresAt": "2026-11-26T00:00:00Z",
        }))
        self.assertTrue(info["logged_in"])
        self.assertEqual(info["plan"], "max_20x")

    def test_per_role_args_and_config_override(self):
        reg = _make_registry()
        # Default build args preserved
        self.assertEqual(reg.worker("app-builder", agent="agy").args, ["--model", "agy-high"])
        # Review role args applied independently
        self.assertEqual(reg.worker("app-builder", agent="agy", role="review").args,
                         ["--model", "agy-medium", "--effort", "medium"])
        self.assertEqual(reg.worker("delegate-review", agent="agy", role="fresh-eyes").args,
                         ["--model", "agy-light", "--effort", "low"])
        self.assertEqual(job_role({"inputs": {"role": "review"}}), "review")
        self.assertEqual(job_role({"inputs": {"mode": "review"}}), "review")
        self.assertEqual(job_role({"kind": "build"}), "build")


class QuotaAutoRouterAndDelegationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="roci-qrd-")
        self.clock = FakeClock()
        self.store = Store.open(":memory:")
        self.reg = _make_registry()
        self.cfg = parse_config(POLICY_TOML.format(state_dir=self.tmp))
        self.srv = ApiServer(self.store, self.reg, results_dir=os.path.join(self.tmp, "results"),
                             state_dir=self.tmp, port=0, machine="host-a", clock=self.clock,
                             machines=["host-a", "host-b"], config=self.cfg,
                             stop_poll_s=STOP_POLL_S).start()
        self.c = Client(self.srv.url)
        self._advertise_hosts()

    def tearDown(self):
        self.srv.stop()
        self.store.close()

    def test_disabled_agent_is_excluded_from_saved_telemetry(self):
        for agent in ("codex", "agy"):
            self._set_quota(agent, 5)
            self.store.record_usage({"ts": self.clock(), "agent": agent, "worker": "app-builder",
                                     "machine": "host-a", "cost_usd": 3, "tokens": 25})
            self.store.record_routing_audit({"selected_agent": agent, "candidates": [{"agent": "agy"}]})
        self.store.record_routing_audit({"requested_agent": "auto", "reason": "waiting for a free slot"})
        cfg = parse_config(POLICY_TOML.format(state_dir=self.tmp) + '\n[packs]\nagents_off = ["agy"]\n')
        registry = registry_without(_make_registry().packs.values(), ["agy"])
        api = Api(self.store, registry, results_dir=os.path.join(self.tmp, "results"),
                  config=cfg, machine="host-a", clock=self.clock)

        def get(path, **query):
            return api.handle(Request("GET", f"/v1/{path}", query=query)).data

        workers = get("workers")["workers"]
        self.assertTrue(workers)
        for worker in workers:
            self.assertNotIn("agy", worker["agents"])
        for path, method in (("quotas", "GET"), ("quotas/refresh", "POST")):
            quota = api.handle(Request(method, f"/v1/{path}")).data
            self.assertEqual({a["agent"] for a in quota["accounts"]}, {"claude", "codex"})
            self.assertEqual(quota["agents_off"], ["agy"])
            self.assertEqual({a["agent"] for a in quota["alerts"]}, {"codex"})
            self.assertEqual({a["agent"] for a in quota["estimates"]}, {"codex"})
        machine = next(m for m in get("machines")["machines"] if m["machine"] == "host-a")
        for field in ("agents", "accounts", "quotas"):
            self.assertNotIn("agy", machine[field])
        self.assertEqual(machine["workers"]["app-builder"]["agents"], ["codex", "claude"])

        usage = get("usage")
        self.assertEqual(usage["total"]["cost_usd_30d"], 3)
        self.assertEqual(usage["total"]["tokens_30d"], 25)
        for field in ("by_agent", "by_worker", "estimates", "jobs"):
            self.assertEqual([row["agent"] for row in usage[field]], ["codex"])
        self.assertEqual(get("usage", agent="agy")["jobs"], [])
        self.assertEqual(len(self.store.list_usage(agent="agy")), 1)
        self.assertEqual(len(get("routing/audit")["records"]), 3)
        audit = get("routing/audit", active="1")
        self.assertEqual(audit["summary"]["by_agent"], {"codex": 1})
        self.assertEqual(audit["summary"]["blocked"], 1)
        self.assertTrue(all(not row["candidates"] for row in audit["records"]))

    def _advertise_hosts(self, *, a_free=2, b_free=1, a_agents=None, b_agents=None, quotas=None):
        a_agents = a_agents if a_agents is not None else ["codex", "claude", "agy"]
        b_agents = b_agents if b_agents is not None else ["codex", "claude", "agy"]
        self.c.post("/v1/runner/heartbeat", {
            "runner": "host-a", "machine": "host-a", "jobs": [],
            "capabilities": {
                "priority": 0,
                "workers": {
                    "app-builder": {"cap": 2, "busy": 2 - a_free, "free": a_free, "agents": a_agents, "blocked": {}},
                    "delegate-review": {"cap": 3, "busy": 0, "free": 3, "agents": a_agents, "blocked": {}},
                },
                "agents": {a: {"logged_in": True} for a in a_agents},
                "quotas": quotas or {},
            },
        })
        self.c.post("/v1/runner/heartbeat", {
            "runner": "host-b", "machine": "host-b", "jobs": [],
            "capabilities": {
                "priority": 10,
                "workers": {
                    "app-builder": {"cap": 1, "busy": 1 - b_free, "free": b_free, "agents": b_agents, "blocked": {}},
                    "delegate-review": {"cap": 2, "busy": 0, "free": 2, "agents": b_agents, "blocked": {}},
                },
                "agents": {a: {"logged_in": True} for a in b_agents},
            },
        })

    def _create_goal_and_step(self, ticket="T-1", **extra):
        g = self.c.post("/v1/goals", {"kind": "ticket", "title": ticket,
                                      "inputs": {"ticket": ticket, **extra}, "via": "cli"})["goal"]
        Core(self.store, self.reg, auto_agent_default=True).step(self.clock())
        return g, self.store.list_jobs(goal=g)[0]["id"]

    def _set_quota(self, agent: str, remaining_pct: float, *, resets_at: str | None = None):
        body = {"agent": agent, "account": "acct-main", "remaining_pct": remaining_pct,
                "used_pct": 100.0 - remaining_pct, "source": "probe"}
        if resets_at:
            body["resets_at"] = resets_at
        self.c.post("/v1/quotas/report", body)

    def test_codex_first_then_agy_then_claude_reserve_and_explicit_pin_wins(self):
        self._set_quota("codex", 60.0)
        self._set_quota("agy", 70.0)
        self._set_quota("claude", 80.0)

        # 1) Unpinned auto-default chooses Codex first even though AGY/Claude have higher %
        g1, j1 = self._create_goal_and_step("T-1")
        self.assertEqual(self.store.get_job(j1)["agent"], "auto")
        lease1 = self.c.post("/v1/runner/lease", {
            "runner": "host-a", "machine": "host-a", "workers": ["app-builder"],
            "capacity": {"app-builder": 2}, "reclaim": [],
        })
        self.assertEqual(lease1["jobs"][0]["id"], j1)
        self.assertEqual(lease1["jobs"][0]["agent"], "codex")

        # 2) Codex drops below min_headroom (15%) -> routes to AGY (70% >= 40%), preserving Claude!
        self._set_quota("codex", 10.0)
        g2, j2 = self._create_goal_and_step("T-2")
        lease2 = self.c.post("/v1/runner/lease", {
            "runner": "host-a", "machine": "host-a", "workers": ["app-builder"],
            "capacity": {"app-builder": 2}, "reclaim": [],
        })
        self.assertEqual(lease2["jobs"][0]["id"], j2)
        self.assertEqual(lease2["jobs"][0]["agent"], "agy")

        # 3) Codex drops to 5% (< 10% review), AGY drops to 25% (< 40% build min_headroom), Claude is at 30%
        #    (inside 35% reserve, below 40% build min_headroom) -> heavy build waits; light review on AGY (25% >= 15%) STILL qualifies!
        self._set_quota("codex", 5.0)
        self._set_quota("agy", 25.0)
        self._set_quota("claude", 30.0)
        prev_build = self.c.get("/v1/routing/preview", worker="app-builder", role="build", agent="auto", machine="host-a")
        self.assertIsNone(prev_build["winner"])
        prev_review = self.c.get("/v1/routing/preview", worker="app-builder", role="review", agent="auto", machine="host-a")
        self.assertIsNotNone(prev_review["winner"])
        self.assertEqual(prev_review["winner"]["agent"], "agy")

        # 4) Explicit `--agent claude` ALWAYS wins even inside Claude's reserve buffer (unless logged out / cooldown)!
        prev_pin = self.c.get("/v1/routing/preview", worker="app-builder", role="build", agent="claude", machine="host-a")
        self.assertIsNotNone(prev_pin["winner"])
        self.assertEqual(prev_pin["winner"]["agent"], "claude")
        self.assertIn("explicit agent claude", prev_pin["reason"])

    def test_reactive_cooldown_stops_routing_alerts_once_and_recovers_after_reset(self):
        self._set_quota("codex", 80.0)
        self._set_quota("agy", 80.0)
        self._set_quota("claude", 80.0)

        # Report reactive rate-limit on codex for 30 minutes
        cu = ids.add_seconds(self.clock(), 1800)
        self.c.post("/v1/quotas/report", {
            "agent": "codex", "account": "acct-main", "rate_limited": True,
            "cooldown_until": cu, "reason": "HTTP 429 rate limit exceeded",
        })
        # Second identical report must NOT emit a duplicate alert!
        self.c.post("/v1/quotas/report", {
            "agent": "codex", "account": "acct-main", "rate_limited": True,
            "cooldown_until": cu, "reason": "HTTP 429 rate limit exceeded",
        })
        alerts = [e for e in self.store.events(type="quota.alert") if e.body.get("agent") == "codex"]
        self.assertEqual(len(alerts), 1)
        tg_effs = [e for e in self.store.list_effects(kind="telegram.send") if "codex" in (e.get("payload") or {}).get("text", "")]
        self.assertEqual(len(tg_effs), 1)

        # Preview skips codex (in cooldown) and picks agy
        prev = self.c.get("/v1/routing/preview", worker="app-builder", role="build", agent="auto", machine="host-a")
        self.assertEqual(prev["winner"]["agent"], "agy")
        cd_cand = next(c for c in prev["candidates"] if c["agent"] == "codex")
        self.assertFalse(cd_cand["eligible"])
        self.assertIn("cooldown", cd_cand["reject_reason"])

        # Advance clock past cooldown -> codex is eligible and wins again!
        self.clock.advance(1900)
        self._advertise_hosts()
        prev2 = self.c.get("/v1/routing/preview", worker="app-builder", role="build", agent="auto", machine="host-a")
        self.assertEqual(prev2["winner"]["agent"], "codex")

    def test_historical_cost_estimator_and_post_run_audit_actuals(self):
        # Seed historical usage: build ~$12, review ~$1.4
        for i, c_usd in enumerate((10.0, 12.0, 14.0), 1):
            self.store.record_usage({
                "ts": self.clock(), "account": "acct-main", "agent": "agy",
                "worker": "app-builder", "role": "build", "job": f"seed:b:{i}",
                "tokens": 3_000_000, "duration_s": 1000.0, "cost_usd": c_usd, "source": "seed",
            })
        for i, c_usd in enumerate((1.2, 1.4, 1.6), 1):
            self.store.record_usage({
                "ts": self.clock(), "account": "acct-main", "agent": "agy",
                "worker": "app-builder", "role": "review", "job": f"seed:r:{i}",
                "tokens": 400_000, "duration_s": 150.0, "cost_usd": c_usd, "source": "seed",
            })
        est = CostEstimator(self.store, self.cfg)
        eb = est.estimate("app-builder", "build", "agy")
        er = est.estimate("app-builder", "review", "agy")
        self.assertEqual(eb["median_cost_usd"], 12.0)
        self.assertEqual(eb["est_pct"], 24.0)      # $12 / $50 budget = 24%
        self.assertEqual(er["median_cost_usd"], 1.4)
        self.assertEqual(er["est_pct"], 2.8)       # $1.4 / $50 budget = 2.8%

        # Seed rows must NOT count toward live rolling window spend
        qsnap = self.c.get("/v1/quotas")
        agy_q = next(a for a in qsnap["accounts"] if a["agent"] == "agy")
        self.assertEqual(agy_q["rolling_window"]["jobs"], 0)
        self.assertEqual(agy_q["rolling_window"]["cost_usd"], 0.0)

        # Lease and finish a real job with actual usage -> updates audit + rolling ledger!
        self._set_quota("codex", 90.0)
        g, jid = self._create_goal_and_step("T-ACT")
        lease = self.c.post("/v1/runner/lease", {
            "runner": "host-a", "machine": "host-a", "workers": ["app-builder"],
            "capacity": {"app-builder": 2}, "reclaim": [],
        })
        tok = lease["jobs"][0]["token"]
        self.store.record(Event("job.started", {"session": None}, source="runner:host-a", job=jid, ts=self.clock()))
        self.clock.advance(420)
        Client(self.srv.url, token=tok).post(f"/v1/jobs/{jid}/result", {
            "verdict": "ok", "summary": "done",
            "usage": {"cost_usd": 4.5, "tokens": 900_000, "turns": 14, "model": "gpt-build"},
        })
        audit = self.c.get("/v1/routing/audit", job=jid)
        self.assertEqual(len(audit["records"]), 1)
        rec = audit["records"][0]
        self.assertEqual(rec["selected_agent"], "codex")
        self.assertEqual(rec["outcome"], "ok")
        self.assertEqual(rec["actual_cost_usd"], 4.5)
        self.assertEqual(rec["actual_tokens"], 900_000)
        self.assertEqual(rec["actual_turns"], 14)
        self.assertEqual(rec["actual_duration_s"], 420.0)

        # Rolling window now reflects the real job
        qsnap2 = self.c.get("/v1/quotas")
        cdx = next(a for a in qsnap2["accounts"] if a["agent"] == "codex")
        self.assertEqual(cdx["rolling_window"]["jobs"], 1)
        self.assertEqual(cdx["rolling_window"]["cost_usd"], 4.5)

    def test_delegate_cross_provider_exclude_self_and_cli_wait(self):
        self._set_quota("codex", 90.0)
        self._set_quota("agy", 85.0)
        self._set_quota("claude", 90.0)

        # Parent build job runs on Codex
        g, parent_jid = self._create_goal_and_step("T-DEL")
        lease = self.c.post("/v1/runner/lease", {
            "runner": "host-a", "machine": "host-a", "workers": ["app-builder"],
            "capacity": {"app-builder": 2}, "reclaim": [],
        })
        parent_tok = lease["jobs"][0]["token"]
        self.assertEqual(lease["jobs"][0]["agent"], "codex")
        self.store.record(Event("job.started", {"session": None}, source="runner:host-a", job=parent_jid, ts=self.clock()))

        # Background thread leases & completes the delegated child job once created!
        seen_child = {}

        def complete_delegate():
            import time
            for _ in range(80):
                l = self.c.post("/v1/runner/lease", {
                    "runner": "host-a", "machine": "host-a", "workers": ["delegate-review"],
                    "capacity": {"delegate-review": 3}, "reclaim": [],
                })
                if l["jobs"]:
                    cj = l["jobs"][0]
                    seen_child.update(cj)
                    self.store.record(Event("job.started", {"session": None}, source="runner:host-a",
                                            job=cj["id"], ts=self.clock()))
                    ct = Client(self.srv.url, token=cj["token"])
                    ct.post(f"/v1/jobs/{cj['id']}/progress", {"text": "reading diff"})
                    ct.put_file(cj["id"], "review-round1.md", b"# Review\nVERDICT: CLEAN\n")
                    ct.post(f"/v1/jobs/{cj['id']}/result", {
                        "verdict": "ok", "summary": "VERDICT: CLEAN — no blocking issues.",
                        "outputs": [{"name": "report", "file": "review-round1.md"}],
                    })
                    return
                time.sleep(0.05)

        t = threading.Thread(target=complete_delegate, daemon=True)
        t.start()

        out, err = io.StringIO(), io.StringIO()
        env = {"ROCI_URL": self.srv.url, "ROCI_JOB": parent_jid, "ROCI_TOKEN": parent_tok}
        rc = cli_main([
            "delegate", "review",
            "--run-dir", self.tmp, "--range", "origin/main...HEAD",
            "--mode", "FULL", "--exclude-agent", "self", "--agent", "auto",
            "--poll-s", "0.05", "--timeout", "10", "--json",
        ], env=env, out=out, err=err)
        t.join(timeout=5)
        self.assertEqual(rc, 0, err.getvalue())
        res = json.loads(out.getvalue())
        # Parent was codex + --exclude-agent self -> routed cross-provider to AGY!
        self.assertEqual(res["agent"], "agy")
        self.assertEqual(res["parent_job"], parent_jid)
        self.assertEqual(res["parent_worker"], "app-builder")
        self.assertEqual(res["verdict"], "ok")
        self.assertEqual(res["worker"], "delegate-review")
        self.assertIn("CLEAN", res["summary"])
        # parent_worker auto-propagated onto the delegated child job inputs and job.delegated event
        self.assertEqual(seen_child["inputs"]["parent_worker"], "app-builder")
        self.assertEqual(seen_child["inputs"]["parent_job"], parent_jid)
        self.assertEqual(seen_child["inputs"]["parent_agent"], "codex")
        deleg_evs = [e for e in self.store.events(type="job.delegated", job=parent_jid)]
        self.assertEqual(len(deleg_evs), 1)
        self.assertEqual(deleg_evs[0].body["parent_worker"], "app-builder")
        # Linked in parent job detail & goal jobs without disrupting parent workflow step
        pdetail = self.c.get(f"/v1/jobs/{parent_jid}")
        self.assertEqual([d["id"] for d in pdetail["delegates"]], [res["job"]])
        self.assertEqual(self.store.get_goal(g)["step"], "build")
        # Parent job token can read the delegated child job's uploaded report file!
        pt = Client(self.srv.url, token=parent_tok)
        self.assertIn(b"VERDICT: CLEAN", pt.get_file(res["job"], "review-round1.md"))

        # CLI `roci quotas` and `roci routing-audit --export` work end-to-end
        qout, qerr = io.StringIO(), io.StringIO()
        self.assertEqual(cli_main(["quotas"], env={"ROCI_URL": self.srv.url}, out=qout, err=qerr), 0)
        self.assertIn("codex", qout.getvalue())
        self.assertIn("agy", qout.getvalue())

        export_path = os.path.join(self.tmp, "audit.jsonl")
        aout, aerr = io.StringIO(), io.StringIO()
        self.assertEqual(cli_main(["routing-audit", "--export", export_path],
                                  env={"ROCI_URL": self.srv.url}, out=aout, err=aerr), 0)
        with open(export_path, encoding="utf-8") as f:
            lines = [json.loads(ln) for ln in f if ln.strip()]
        self.assertGreaterEqual(len(lines), 2)
        self.assertTrue(any(r["job"] == res["job"] and r["selected_agent"] == "agy" for r in lines))

    def test_delegate_standalone_harness_flag_and_goal_worker_fallback(self):
        g, _ = self._create_goal_and_step("T-STD")
        # 1) Standalone CLI with explicit --harness / --source-worker stamps inputs.harness & preserves goal's parent_worker
        out1, err1 = io.StringIO(), io.StringIO()
        rc1 = cli_main([
            "delegate", "review", "--goal", g, "--harness", "custom-harness",
            "--mode", "FINAL", "--no-wait", "--json",
        ], env={"ROCI_URL": self.srv.url}, out=out1, err=err1)
        self.assertEqual(rc1, 0, err1.getvalue())
        d1 = json.loads(out1.getvalue())
        j1 = self.store.get_job(d1["job"])
        self.assertEqual(j1["inputs"]["harness"], "custom-harness")
        self.assertEqual(j1["inputs"]["parent_worker"], "app-builder")
        self.assertEqual(j1["inputs"]["mode"], "FINAL")

        # 2) Standalone CLI with --source-worker alias also works
        out2, err2 = io.StringIO(), io.StringIO()
        rc2 = cli_main([
            "delegate", "design", "--goal", g, "--source-worker", "other-worker",
            "--surface", "home-card", "--no-wait", "--json",
        ], env={"ROCI_URL": self.srv.url}, out=out2, err=err2)
        self.assertEqual(rc2, 0, err2.getvalue())
        d2 = json.loads(out2.getvalue())
        j2 = self.store.get_job(d2["job"])
        self.assertEqual(j2["inputs"]["harness"], "other-worker")
        self.assertEqual(j2["inputs"]["surface"], "home-card")
        # Goal's source worker still ignores earlier delegate-review jobs
        self.assertEqual(j2["inputs"]["parent_worker"], "app-builder")

    def test_runner_adapter_session_cwd_and_extra_args_reach_headless_process(self):
        calls = []

        def fake_popen(argv, **kw):
            calls.append({"argv": list(argv), "cwd": kw.get("cwd")})
            return _FakeProc(0, "ok", "")

        wt_dir = os.path.join(self.tmp, "wt")
        main_dir = os.path.join(self.tmp, "main")
        os.makedirs(wt_dir, exist_ok=True)
        os.makedirs(main_dir, exist_ok=True)

        class _DirAdapter:
            def __init__(self, worker=None):
                self.worker = worker

            def kickoff(self, job, worker=None):
                return "review prompt"

            def session_cwd(self, job, worker=None):
                return wt_dir

            def extra_args(self, job, worker=None, agent=None):
                return ["--add-dir", main_dir]

            def observe(self, job, session, ctx):
                return []

        hb = HeadlessBackend(machine="host-a", popen=fake_popen)
        st = Store.open(":memory:")
        self.addCleanup(st.close)
        reg = _make_registry()
        from dataclasses import replace
        reg.defs["delegate-review"] = replace(reg.defs["delegate-review"], backend="headless")
        reg.workers["delegate-review"] = replace(reg.workers["delegate-review"], backend="headless")
        reg._bound = {}
        r = Runner(StoreClient(st, default_machine="host-a"), reg, {"headless": hb},
                   machine="host-a", config=self.cfg, state_dir=self.tmp, clock=self.clock)
        r.adapters["delegate-review"] = _DirAdapter(reg.worker("delegate-review"))
        g = st.record(Event("goal.created", {"kind": "ticket", "pack": "sample", "workflow": "build",
                                             "title": "t", "step": "build"}, ts=self.clock())).goal
        j = st.record(Event("job.created", {"step": "delegate:review", "kind": "review",
                                            "worker": "delegate-review", "mode": "delegate",
                                            "agent": "agy", "inputs": {"mode": "FULL"}},
                            goal=g, ts=self.clock())).job
        r.start(self.clock())
        for _ in range(30):
            s = st.list_sessions(job=j)
            if s:
                jb = hb._jobs.get(s[0]["terminal_name"])
                if jb and jb.thread:
                    jb.thread.join(timeout=2)
                    break
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["cwd"], wt_dir)
        self.assertIn("--add-dir", calls[0]["argv"])
        idx = calls[0]["argv"].index("--add-dir")
        self.assertEqual(calls[0]["argv"][idx + 1], main_dir)

    def test_runner_reactive_rate_limit_capture_on_headless_failure(self):
        hb = HeadlessBackend(machine="host-a", popen=lambda *a, **kw: _FakeProc(
            1, "", "Error 429: Rate limit reached. Resets in 45 minutes."))
        st = Store.open(":memory:")
        self.addCleanup(st.close)
        reg = _make_registry()
        reg.workers["delegate-review"] = reg.worker("delegate-review")
        from dataclasses import replace
        reg.defs["delegate-review"] = replace(reg.defs["delegate-review"], backend="headless")
        reg.workers["delegate-review"] = replace(reg.workers["delegate-review"], backend="headless")
        reg._bound = {}
        r = Runner(StoreClient(st, default_machine="host-a"), reg, {"headless": hb},
                   machine="host-a", config=self.cfg, state_dir=self.tmp, clock=self.clock)
        g = st.record(Event("goal.created", {"kind": "ticket", "pack": "sample", "workflow": "build",
                                             "title": "t", "step": "build"}, ts=self.clock())).goal
        j = st.record(Event("job.created", {"step": "delegate:review", "kind": "review",
                                            "worker": "delegate-review", "mode": "delegate",
                                            "agent": "agy", "inputs": {"mode": "FULL"}},
                            goal=g, ts=self.clock())).job
        r.start(self.clock())
        # Wait for fake headless process thread to finish
        for _ in range(30):
            s = st.list_sessions(job=j)
            if s:
                ref_name = s[0]["terminal_name"]
                jb = hb._jobs.get(ref_name)
                if jb and jb.thread:
                    jb.thread.join(timeout=2)
                    break
        r.tick(ids.add_seconds(self.clock(), 5))
        rls = st.events(type="quota.rate_limited")
        self.assertEqual(len(rls), 1)
        self.assertEqual(rls[0].body["agent"], "agy")
        self.assertIn("429", rls[0].body["reason"])


class _FakeProc:
    def __init__(self, rc, out, err):
        self.returncode = rc
        self._out, self._err = out, err

    def communicate(self, timeout=None):
        return self._out, self._err

    def poll(self):
        return self.returncode

    def terminate(self):
        pass

    def kill(self):
        pass


if __name__ == "__main__":
    unittest.main()
