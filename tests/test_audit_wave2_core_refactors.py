"""Wave 2 Core Perf & Resilience Refactors:
1. Ephemeral lease renewals (`Store.renew_lease` + `POST /v1/runner/heartbeat`).
2. Real token & cost parsing for interactive `hc` sessions (`hosts.read_session_usage` + `Runner` + `api`).
3. Multi-provider brain fallback in `TurnRunner` (`claude` -> read-only `codex exec --json`).
4. Actionable Daily Brief & Merge Radar (`packs/core/workers/brief.toml`).
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

_CORE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _CORE not in sys.path:
    sys.path.insert(0, _CORE)

from roci import ids
from roci.agents.check import ALLOWED, FIELDS, State, check
from roci.agents.turn import (
    TurnRunner,
    TurnSettings,
    build_codex_argv,
    fallback_eligible_error,
    parse_codex_cli,
    schema,
)
from roci.backends.headless import HeadlessResult
from roci.config import parse_config
from roci.model import Event
from roci.packs import load_packs
from roci.runner import hosts as H
from roci.runner.runner import Runner
from roci.store import Store

from tests.agents._util import Clock as AgentClock, T0 as AGENT_T0, cli_out
from tests.api._util import ServerCase
from tests.runner._util import FakeBackend, RunnerCase

CORE_PACK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "packs", "core")


# --- 1. Ephemeral lease renewals ----------------------------------------------------


class StoreRenewLeaseTest(unittest.TestCase):
    def setUp(self):
        self.store = Store.open(":memory:")
        g = self.store.record(Event("goal.created", {"kind": "task", "pack": "p", "workflow": "wf",
                                                     "title": "t", "step": "work"},
                                    ts="2026-01-01T00:00:00Z")).goal
        self.jid = self.store.record(Event("job.created", {"step": "work", "worker": "w", "mode": "run"},
                                           goal=g, ts="2026-01-01T00:00:01Z")).job

    def tearDown(self):
        self.store.close()

    def test_renew_lease_updates_in_place_without_appending_events(self):
        self.assertFalse(self.store.renew_lease(self.jid, "r1", "2026-01-01T00:05:00Z"),
                         "ready job cannot be renewed")
        self.store.record(Event("job.leased", {"runner": "r1", "machine": "m1", "until": "2026-01-01T00:01:30Z"},
                                job=self.jid, ts="2026-01-01T00:00:02Z"))
        before_events = len(self.store.events(type="job.leased"))
        before_total = self.store.last_seq()

        # Works in leased, running, and waiting states
        self.assertTrue(self.store.renew_lease(self.jid, "r1", "2026-01-01T00:03:00Z"))
        self.assertEqual(self.store.get_job(self.jid)["lease_until"], "2026-01-01T00:03:00Z")
        self.assertEqual(len(self.store.events(type="job.leased")), before_events)
        self.assertEqual(self.store.last_seq(), before_total)

        self.store.record(Event("job.started", {"session": "S-1"}, job=self.jid, ts="2026-01-01T00:00:03Z"))
        self.assertTrue(self.store.renew_lease(self.jid, "r1", "2026-01-01T00:04:00Z"))
        self.assertEqual(self.store.get_job(self.jid)["lease_until"], "2026-01-01T00:04:00Z")

        self.store.record(Event("job.waiting", {"on": "you", "ref": "Q-1"}, job=self.jid, ts="2026-01-01T00:00:04Z"))
        self.assertTrue(self.store.renew_lease(self.jid, "r1", "2026-01-01T00:05:00Z"))
        self.assertEqual(self.store.get_job(self.jid)["lease_until"], "2026-01-01T00:05:00Z")

        # Foreign runner rejected
        self.assertFalse(self.store.renew_lease(self.jid, "r2", "2026-01-01T00:09:00Z"))
        self.assertEqual(self.store.get_job(self.jid)["lease_until"], "2026-01-01T00:05:00Z")

        # Final state rejected
        self.store.record(Event("job.result", {"verdict": "ok", "summary": "done"},
                                job=self.jid, ts="2026-01-01T00:00:05Z"))
        self.assertFalse(self.store.renew_lease(self.jid, "r1", "2026-01-01T00:10:00Z"))
        self.assertEqual(len(self.store.events(type="job.leased")), before_events)

    def test_renew_lease_rejects_empty_or_unknown(self):
        self.assertFalse(self.store.renew_lease("J-999", "r1", "2026-01-01T00:05:00Z"))
        self.assertFalse(self.store.renew_lease("", "r1", "2026-01-01T00:05:00Z"))
        self.assertFalse(self.store.renew_lease(self.jid, "", "2026-01-01T00:05:00Z"))
        self.assertFalse(self.store.renew_lease(self.jid, "r1", ""))


class HeartbeatEphemeralLeaseApiTest(ServerCase):
    def test_heartbeat_renews_without_event_bloat_and_rebuild_stays_intact(self):
        self.drive_to_jobs()
        r1 = self.lease(runner="r1", capacity={"sample-worker": 1})
        self.assertEqual([j["id"] for j in r1["jobs"]], ["J-1"])
        r2 = self.lease(runner="r2")
        self.assertEqual([j["id"] for j in r2["jobs"]], ["J-2"])

        leased_events_initial = len(self.store.events(type="job.leased"))
        self.assertEqual(leased_events_initial, 2)
        seq_before = self.store.last_seq()

        # Simulate 10 consecutive heartbeats from r1 (J-1 owned by r1, J-2 owned by r2)
        for _ in range(10):
            self.clock.advance(30)
            hb = self.c.post("/v1/runner/heartbeat", {"runner": "r1", "jobs": ["J-1", "J-2", "J-999"]})
            self.assertEqual(hb["renewed"], ["J-1"])
            self.assertEqual([d["job"] for d in hb["dropped"]], ["J-2", "J-999"])

        self.assertEqual(self.store.get_job("J-1")["lease_until"], ids.add_seconds(self.clock(), 90))
        self.assertEqual(len(self.store.events(type="job.leased")), leased_events_initial,
                         "heartbeats must not append duplicate job.leased rows")
        self.assertEqual(self.store.last_seq(), seq_before,
                         "heartbeats must not advance the immutable event log")

        # Rebuild from events keeps initial ownership and state intact
        self.store.rebuild()
        j1 = self.store.get_job("J-1")
        self.assertEqual((j1["state"], j1["lease_owner"]), ("leased", "r1"))


# --- 2. Real token & cost parsing for interactive sessions --------------------------


class SessionUsageParserTest(unittest.TestCase):
    def test_claude_session_usage_dedupes_msg_ids_and_reads_cost(self):
        with tempfile.TemporaryDirectory() as d:
            cwd = "/tmp/my-repo"
            enc = "-tmp-my-repo"
            proj = os.path.join(d, enc)
            os.makedirs(proj)
            sid = "11111111-2222-3333-4444-555555555555"
            path = os.path.join(proj, f"{sid}.jsonl")
            rows = [
                # Duplicate content-block rows with the same message.id must count once
                {"type": "assistant", "costUSD": 0.12,
                 "message": {"id": "msg_1", "role": "assistant", "model": "claude-sonnet-4-6",
                             "usage": {"input_tokens": 100, "output_tokens": 50,
                                       "cache_read_input_tokens": 10000, "cache_creation_input_tokens": 200}}},
                {"type": "assistant", "costUSD": 0.12,
                 "message": {"id": "msg_1", "role": "assistant", "model": "claude-sonnet-4-6",
                             "usage": {"input_tokens": 100, "output_tokens": 50,
                                       "cache_read_input_tokens": 10000, "cache_creation_input_tokens": 200}}},
                # Second distinct turn
                {"type": "assistant", "costUSD": 0.18,
                 "message": {"id": "msg_2", "role": "assistant", "model": "claude-sonnet-4-6",
                             "usage": {"input_tokens": 200, "output_tokens": 150,
                                       "cache_read_input_tokens": 20000, "cache_creation_input_tokens": 0}}},
                # Malformed line should be ignored safely
                "not-valid-json{{{",
            ]
            with open(path, "w", encoding="utf-8") as f:
                for r in rows:
                    f.write((r if isinstance(r, str) else json.dumps(r)) + "\n")

            u = H.read_session_usage("claude", sid, cwd=cwd, claude_dir=d)
            self.assertIsNotNone(u)
            self.assertEqual(u["input_tokens"], 300)
            self.assertEqual(u["output_tokens"], 200)
            self.assertEqual(u["cache_read_input_tokens"], 30000)
            self.assertEqual(u["cache_creation_input_tokens"], 200)
            self.assertEqual(u["tokens"], 30700)
            self.assertEqual(u["turns"], 2)
            self.assertEqual(u["model"], "claude-sonnet-4-6")
            self.assertEqual(u["cost_usd"], 0.3)
            self.assertEqual(u["source"], "measured")

            # Fallback glob lookup works even when cwd is omitted
            u2 = H.read_session_usage("claude", sid, cwd=None, claude_dir=d)
            self.assertEqual(u2, u)

    def test_claude_session_usage_derives_cost_when_costusd_missing(self):
        with tempfile.TemporaryDirectory() as d:
            proj = os.path.join(d, "any")
            os.makedirs(proj)
            sid = "claude-no-cost"
            with open(os.path.join(proj, f"{sid}.jsonl"), "w", encoding="utf-8") as f:
                f.write(json.dumps({
                    "type": "assistant", "costUSD": None,
                    "message": {"id": "msg_a", "role": "assistant", "model": "claude-opus-5-5",
                                "usage": {"input_tokens": 1000, "output_tokens": 1000,
                                          "cache_read_input_tokens": 100000, "cache_creation_input_tokens": 0}},
                }) + "\n")
            u = H.read_session_usage("claude", sid, claude_dir=d)
            self.assertIsNotNone(u)
            self.assertGreater(u["cost_usd"], 0.0)
            self.assertEqual(u["tokens"], 102000)
            self.assertEqual(u["source"], "measured")

    def test_codex_session_usage_parses_cumulative_tokens_and_model(self):
        with tempfile.TemporaryDirectory() as d:
            day = os.path.join(d, "2026", "11", "30")
            os.makedirs(day)
            sid = "019ab-codex-session"
            path = os.path.join(day, f"rollout-2026-11-30-{sid}.jsonl")
            rows = [
                {"type": "turn_context", "payload": {"model": "gpt-6.2-sol"}},
                {"type": "event_msg", "payload": {"type": "token_count", "info": {
                    "total_token_usage": {"input_tokens": 100000, "cached_input_tokens": 80000,
                                          "cache_write_input_tokens": 0, "output_tokens": 500,
                                          "total_tokens": 100500}}}},
                {"type": "turn_context", "payload": {"model": "gpt-6.2-sol"}},
                {"type": "event_msg", "payload": {"type": "token_count", "info": {
                    "total_token_usage": {"input_tokens": 250000, "cached_input_tokens": 200000,
                                          "cache_write_input_tokens": 0, "output_tokens": 1500,
                                          "total_tokens": 251500}}}},
            ]
            with open(path, "w", encoding="utf-8") as f:
                for r in rows:
                    f.write(json.dumps(r) + "\n")

            u = H.read_session_usage("codex", sid, codex_dir=d)
            self.assertIsNotNone(u)
            self.assertEqual(u["input_tokens"], 250000)
            self.assertEqual(u["output_tokens"], 1500)
            self.assertEqual(u["cache_read_input_tokens"], 200000)
            self.assertEqual(u["tokens"], 251500)
            self.assertEqual(u["turns"], 2)
            self.assertEqual(u["model"], "gpt-6.2-sol")
            self.assertGreater(u["cost_usd"], 0.0)
            self.assertEqual(u["source"], "measured")

    def test_missing_or_unsafe_session_returns_none(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(H.read_session_usage("claude", "missing-id", claude_dir=d))
            self.assertIsNone(H.read_session_usage("codex", "../escape", codex_dir=d))
            self.assertIsNone(H.read_session_usage("unknown", "sid", claude_dir=d, codex_dir=d))
            self.assertIsNone(H.read_session_usage("claude", "", claude_dir=d))


class RunnerAndApiMeasuredUsageTest(ServerCase):
    def test_job_usage_event_upgrades_estimated_ledger_row_to_actual(self):
        self.drive_to_jobs()
        # Bind an agent onto J-1 so QuotaTracker tracks it in usage_ledger
        with self.store.tx() as c:
            c.execute("UPDATE jobs SET agent = ? WHERE id = ?", ("claude", "J-1"))
        lease = self.lease(runner="r1", capacity={"sample-worker": 1})
        j = lease["jobs"][0]
        jid, tok = j["id"], j["token"]
        self.start_job(jid)

        # Worker calls CLI `roci result` directly without usage dict -> initially estimated
        self.client(tok).post(f"/v1/jobs/{jid}/result", {"verdict": "ok", "summary": "done"})
        rows = self.store.list_usage()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source"], "estimated")

        # Runner sees finished job and emits measured `job.usage`
        measured = {"input_tokens": 5000, "output_tokens": 1200, "cache_read_input_tokens": 40000,
                    "tokens": 46200, "turns": 4, "model": "claude-sonnet-4-6", "cost_usd": 0.42,
                    "source": "measured"}
        self.c.post("/v1/events", {"type": "job.usage", "job": jid, "goal": j["goal"],
                                   "source": "runner:test", "key": f"{jid}:a1:usage",
                                   "body": {"usage": measured, "verdict": "ok"}})

        rows = self.store.list_usage()
        self.assertEqual(len(rows), 1, "actual row supersedes stale estimated row for the same job")
        self.assertEqual(rows[0]["source"], "actual")
        self.assertEqual(rows[0]["tokens"], 46200)
        self.assertEqual(rows[0]["input_tokens"], 5000)
        self.assertEqual(rows[0]["output_tokens"], 1200)
        self.assertEqual(rows[0]["turns"], 4)
        self.assertEqual(rows[0]["model"], "claude-sonnet-4-6")
        self.assertAlmostEqual(rows[0]["cost_usd"], 0.42, places=4)

        # window_usage now counts this job as measured (non-estimated)
        win = self.store.window_usage("default", rows[0]["agent"], "2025-01-01T00:00:00Z")
        self.assertEqual(win["jobs"], 1)
        self.assertEqual(win["tokens"], 46200)


class RunnerAttachesUsageTest(RunnerCase):
    def test_observe_attaches_measured_usage_to_job_result(self):
        usage_calls = []

        def fake_usage(agent, sid, cwd=None):
            usage_calls.append((agent, sid, cwd))
            return {"input_tokens": 1200, "output_tokens": 300, "cache_read_input_tokens": 5000,
                    "tokens": 6500, "turns": 3, "model": "claude-opus-5-5", "cost_usd": 0.25,
                    "source": "measured"}

        self.runner.usage_reader = fake_usage
        g, j, s = self.started()

        class ResultAdapter:
            def observe(self, job, session, ctx):
                return [{"type": "job.result", "body": {"verdict": "ok", "summary": "shipped"}}]

        self.runner.adapters[(self.runner._job_worker(self.store.get_job(j)).name, "claude")] = ResultAdapter()
        self.backend.set_status(self.term(s).name, "done", turn=2)
        self.tick(5)

        self.assertEqual(len(usage_calls), 1)
        ev = self.store.events(job=j, type="job.result")[-1]
        self.assertEqual(ev.body["usage"]["tokens"], 6500)
        self.assertEqual(ev.body["usage"]["source"], "measured")
        self.assertEqual(ev.body["usage"]["cost_usd"], 0.25)

    def test_tend_emits_job_usage_when_result_had_no_usage(self):
        def fake_usage(agent, sid, cwd=None):
            return {"input_tokens": 800, "output_tokens": 200, "tokens": 1000, "turns": 2,
                    "model": "claude-sonnet-4-6", "cost_usd": 0.05, "source": "measured"}

        self.runner.usage_reader = fake_usage
        g, j, s = self.started()
        # Simulate worker calling `roci result` directly (no usage field in result)
        self.record("job.result", {"verdict": "ok", "summary": "direct cli result"}, job=j)
        self.tick(5)

        usage_evs = self.store.events(job=j, type="job.usage")
        self.assertEqual(len(usage_evs), 1)
        self.assertEqual(usage_evs[0].body["usage"]["tokens"], 1000)
        self.assertEqual(usage_evs[0].body["usage"]["source"], "measured")

        # Subsequent tick does not emit a duplicate
        self.tick(5)
        self.assertEqual(len(self.store.events(job=j, type="job.usage")), 1)


# --- 3. Multi-provider brain fallback in TurnRunner ---------------------------------


class _ScriptedBackend:
    """Test double for HeadlessBackend recording every argv/input and returning scripted HeadlessResults."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls = []
        self.schema_paths_seen = []

    def run(self, argv, *, cwd=None, env=None, timeout=None, input=None):
        self.calls.append({"argv": list(argv), "cwd": cwd, "timeout": timeout, "input": input})
        if "--output-schema" in argv:
            sp = argv[argv.index("--output-schema") + 1]
            self.schema_paths_seen.append((sp, os.path.isfile(sp)))
        if not self.results:
            return HeadlessResult(0, cli_out({"actions": [{"type": "none"}]}), "", 5)
        nxt = self.results.pop(0)
        return nxt


def _codex_jsonl(actions, *, cost_usd=0.02):
    return "\n".join([
        json.dumps({"type": "thread.started", "thread_id": "t-1"}),
        json.dumps({"type": "turn.started"}),
        json.dumps({"type": "item.completed", "item": {
            "id": "item_1", "type": "agent_message", "text": json.dumps({"actions": actions}),
        }}),
        json.dumps({"type": "turn.completed", "usage": {"input_tokens": 500, "output_tokens": 100},
                    "cost_usd": cost_usd}),
    ])


class TurnFallbackTest(unittest.TestCase):
    def test_parse_codex_cli_variants(self):
        out = _codex_jsonl([{"type": "reply", "text": "hi"}], cost_usd=0.03)
        so, cost, err = parse_codex_cli(out)
        self.assertEqual((so, cost, err), ({"actions": [{"type": "reply", "text": "hi"}]}, 0.03, ""))

        fenced = json.dumps({"type": "item.completed", "item": {
            "type": "agent_message", "text": '```json\n{"actions": [{"type": "none"}]}\n```',
        }})
        self.assertEqual(parse_codex_cli(fenced)[0], {"actions": [{"type": "none"}]})

        failed = json.dumps({"type": "turn.failed", "error": {"message": "upstream broke"}})
        self.assertIn("upstream broke", parse_codex_cli(failed)[2])
        self.assertIn("not JSON", parse_codex_cli("plain text")[2])
        no_acts = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": '{"foo": "bar"}'}})
        self.assertIn("no actions list", parse_codex_cli(no_acts)[2])

    def test_fallback_eligible_error_classification(self):
        self.assertTrue(fallback_eligible_error("exit 1: HTTP 429 Too Many Requests: rate limit exceeded"))
        self.assertTrue(fallback_eligible_error("exit 1: Not logged in. Please run claude auth login"))
        self.assertTrue(fallback_eligible_error("claude: No such file or directory"))
        self.assertTrue(fallback_eligible_error("exit 1: status 401 unauthorized"))
        self.assertFalse(fallback_eligible_error("CLI error: error_max_budget_usd: over budget"))
        self.assertFalse(fallback_eligible_error("CLI error: error_max_turns: too many turns"))
        self.assertFalse(fallback_eligible_error("the CLI output is not JSON"))

    def test_codex_fallback_triggers_on_rate_limit_auth_and_missing_cli(self):
        errors = [
            HeadlessResult(1, "", "HTTP 429 Too Many Requests: rate limit exceeded", 12),
            HeadlessResult(1, "", "Not logged in; run claude auth login", 8),
            HeadlessResult(None, "", "", 1, error="claude: No such file or directory"),
        ]
        for primary_err in errors:
            store = Store.open(":memory:")
            cfg = parse_config(
                'state_dir = "/tmp/roci-test"\n'
                '[agents]\n'
                'model = "m-1"\n'
                'fallback_provider = "codex"\n'
                'fallback_model = "gpt-fallback"\n'
            )
            codex_reply = HeadlessResult(0, _codex_jsonl([{"type": "reply", "text": "handled via fallback"}]), "", 25)
            backend = _ScriptedBackend(primary_err, codex_reply)
            tr = TurnRunner(store, cfg, backend=backend, clock=AgentClock(AGENT_T0))
            sc = schema(ALLOWED["frontdoor"], FIELDS["frontdoor"])

            res = tr.run("frontdoor", "SYS_PROMPT", "USER_PROMPT", sc, ref="said:99")
            self.assertTrue(res.ok, primary_err)
            self.assertEqual(res.provider, "codex")
            self.assertEqual(res.attempts, 2)
            self.assertEqual(len(backend.calls), 2)

            # Verify Codex call flags: strictly read-only, ephemeral, json, schema file, stdin prompt
            c_argv = backend.calls[1]["argv"]
            self.assertEqual(c_argv[:2], ["codex", "exec"])
            self.assertIn("--sandbox", c_argv)
            self.assertEqual(c_argv[c_argv.index("--sandbox") + 1], "read-only")
            self.assertIn("--ephemeral", c_argv)
            self.assertIn("--skip-git-repo-check", c_argv)
            self.assertIn("--json", c_argv)
            self.assertEqual(c_argv[c_argv.index("--model") + 1], "gpt-fallback")
            self.assertEqual(c_argv[-1], "-")
            self.assertIn("SYS_PROMPT", backend.calls[1]["input"])
            self.assertIn("USER_PROMPT", backend.calls[1]["input"])
            self.assertNotIn("USER_PROMPT", c_argv)

            # Schema file existed during invocation and was cleaned up afterwards
            self.assertEqual(len(backend.schema_paths_seen), 1)
            sp, existed_during = backend.schema_paths_seen[0]
            self.assertTrue(existed_during)
            self.assertFalse(os.path.exists(sp))

            # Output passes normal frontdoor `check()` validation
            acts = check("frontdoor", res.out, State(agent="frontdoor"))
            self.assertEqual(len(acts), 1)
            self.assertEqual((acts[0]["type"], acts[0]["text"]), ("reply", "handled via fallback"))

            # Events record primary failure + fallback success cleanly
            evs = store.events(type="agent.turn")
            self.assertEqual(len(evs), 2)
            self.assertIn("error", evs[0].body)
            self.assertEqual(evs[1].body["provider"], "codex")
            self.assertTrue(evs[1].body["fallback"])
            self.assertEqual(evs[1].body["model"], "gpt-fallback")
            store.close()

    def test_no_fallback_when_unconfigured_or_mcp_required_or_budget_error(self):
        # 1) Unconfigured: retries Claude only, never calls Codex
        store = Store.open(":memory:")
        cfg = parse_config('state_dir = "/tmp/roci-test"\n[agents]\nmodel = "m-1"\n')
        err_r = HeadlessResult(1, "", "HTTP 429 Too Many Requests: rate limit exceeded", 10)
        backend = _ScriptedBackend(err_r, err_r)
        tr = TurnRunner(store, cfg, backend=backend, clock=AgentClock(AGENT_T0))
        res = tr.run("manager", "SYS", "PROMPT", schema(["none"]), ref="k1")
        self.assertFalse(res.ok)
        self.assertEqual([c["argv"][0] for c in backend.calls], ["claude", "claude"])
        store.close()

        # 2) MCP tools required (`strict_mcp = false` / `mcp__*`): skips Codex fallback
        store = Store.open(":memory:")
        cfg = parse_config(
            'state_dir = "/tmp/roci-test"\n'
            '[agents]\nmodel = "m-1"\nfallback_agents = ["codex"]\n'
            '[agents.frontdoor]\nstrict_mcp = false\nallowed_tools = ["mcp__ext__read"]\n'
        )
        backend = _ScriptedBackend(err_r, err_r)
        tr = TurnRunner(store, cfg, backend=backend, clock=AgentClock(AGENT_T0))
        res = tr.run("frontdoor", "SYS", "PROMPT", schema(["none"]), ref="k2")
        self.assertFalse(res.ok)
        self.assertEqual([c["argv"][0] for c in backend.calls], ["claude", "claude"])
        store.close()

        # 3) Budget stop error does NOT trigger fallback even when configured
        store = Store.open(":memory:")
        cfg = parse_config(
            'state_dir = "/tmp/roci-test"\n'
            '[agents]\nmodel = "m-1"\nfallback_provider = "codex"\n'
        )
        budget_r = HeadlessResult(0, json.dumps({
            "type": "result", "subtype": "error_max_budget_usd", "is_error": True, "total_cost_usd": 1.5,
        }), "", 10)
        backend = _ScriptedBackend(budget_r)
        tr = TurnRunner(store, cfg, backend=backend, clock=AgentClock(AGENT_T0))
        res = tr.run("manager", "SYS", "PROMPT", schema(["none"]), ref="k3")
        self.assertFalse(res.ok)
        self.assertEqual([c["argv"][0] for c in backend.calls], ["claude"])
        store.close()

    def test_build_codex_argv_shape(self):
        s = TurnSettings(codex_bin="codex", fallback_model="o3")
        argv = build_codex_argv(s, "/tmp/schema.json")
        self.assertEqual(argv, ["codex", "exec", "--sandbox", "read-only", "--ephemeral",
                                "--skip-git-repo-check", "--json", "--model", "o3",
                                "--output-schema", "/tmp/schema.json", "-"])


# --- 4. Actionable Daily Brief & Merge Radar ----------------------------------------


class ActionableBriefWorkerTest(unittest.TestCase):
    def test_brief_worker_covers_five_actionable_sections_and_safety_bounds(self):
        reg = load_packs([CORE_PACK])
        w = reg.worker("brief")
        self.assertIsNotNone(w)
        self.assertEqual(w.backend, "headless")
        self.assertEqual(w.cap, 1)
        self.assertTrue(w.live)

        # Allowed tools remain tightly scoped read-only + roci result
        [allowed_arg] = [a for a in w.args if a.startswith("--allowedTools=")]
        allowed = set(allowed_arg.split("=", 1)[1].split(","))
        self.assertEqual(allowed, {
            "Bash(roci now:*)", "Bash(roci goals:*)", "Bash(roci goal:*)",
            "Bash(roci why:*)", "Bash(roci result:*)",
        })

        ko = w.kickoff
        for expected in (
            "Needs your tap or decision now",
            "Ready to merge / aging (>24h)",
            "Finished & handled without you",
            "Blocked / stalled / failed",
            "Suggested upkeep",
            "600 characters",
            "Oldest first",
            "nothing to report",
            "Decided without you",
            "Waits on you",
        ):
            self.assertIn(expected, ko)


if __name__ == "__main__":
    unittest.main()
