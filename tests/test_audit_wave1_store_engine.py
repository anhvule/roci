"""Wave 1 audit tests: SQLite indexes, Store.goal_view snapshot locking, quota re-ingestion
dedupe, execution duration, estimated-row exclusion, tightened rate-limit detection, router
burn/unknown-quota ranking, engine held peer events / close_after / max_rounds / reroute,
and runtime loop/context fixes (100% generic core)."""

from __future__ import annotations

import logging
import os
import tempfile
import threading
import time
import unittest

from roci import ids
from roci.config import parse_config
from roci.engine import talk as engine_talk
from roci.engine.core import Core, apply, goal_created_event
from roci.engine.sim import Simulator
from roci.model import Event, RequestEffect, Step, Workflow
from roci.packs import Pack, Registry, load_packs, parse_worker
from roci.quota import CostEstimator, QuotaTracker, detect_rate_limit
from roci.router import QuotaRouter
from roci.runtime import restart
from roci.runtime.ctx import Ctx
from roci.runtime.effects import RECONCILE_MAX_AGE_S, RECONCILED_KV, EffectWorker
from roci.runtime.questions import QuestionRouter
from roci.store import Store

T0 = "2026-11-24T12:00:00Z"
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
CORE_PACK = os.path.join(os.path.dirname(TESTS_DIR), "packs", "core")
SAMPLE_PACK = os.path.join(TESTS_DIR, "fixtures", "pack_sample")


def _at(seconds: int, base: str = T0) -> str:
    return ids.add_seconds(base, seconds)


class StoreIndexesAndSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.store = Store.open(":memory:")

    def tearDown(self):
        self.store.close()

    def test_all_expected_sqlite_indexes_exist_with_columns(self):
        expected = {
            "events_job": ("events", ["job", "seq"]),
            "jobs_goal_state": ("jobs", ["goal", "state"]),
            "jobs_state": ("jobs", ["state"]),
            "questions_goal_state": ("questions", ["goal", "state"]),
            "questions_state": ("questions", ["state"]),
            "effects_goal_state": ("effects", ["goal", "state"]),
            "effects_state": ("effects", ["state"]),
            "timers_goal_fired": ("timers", ["goal", "fired"]),
            "sessions_job_closed": ("sessions", ["job", "closed"]),
            "inbox_job_sent": ("inbox", ["job", "sent"]),
            "goals_state": ("goals", ["state"]),
            "goals_parent": ("goals", ["parent"]),
            "tg_sent_ref_kind": ("tg_sent", ["ref", "kind"]),
            "tg_sent_msg_id": ("tg_sent", ["msg_id"]),
        }
        rows = self.store.conn.execute(
            "SELECT name, tbl_name FROM sqlite_master WHERE type = 'index'"
        ).fetchall()
        found = {name: tbl for name, tbl in rows}
        for idx_name, (tbl, cols) in expected.items():
            self.assertEqual(found.get(idx_name), tbl, f"missing index {idx_name} on {tbl}")
            info = self.store.conn.execute(f"PRAGMA index_info({idx_name})").fetchall()
            self.assertEqual([r[2] for r in sorted(info, key=lambda x: x[0])], cols, idx_name)

        # Verify query plans use the new indexes.
        plan_q = self.store.conn.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM questions WHERE state = 'open'"
        ).fetchall()
        self.assertTrue(any("questions_state" in str(r) for r in plan_q), plan_q)
        plan_e = self.store.conn.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM events WHERE job = 'J-1' ORDER BY seq"
        ).fetchall()
        self.assertTrue(any("events_job" in str(r) for r in plan_e), plan_e)

    def test_read_helper_does_not_open_write_tx_and_goal_view_holds_lock(self):
        gid = self.store.record(Event(
            "goal.created", {"kind": "thing", "pack": "sample", "workflow": "wf", "title": "t", "step": "build"},
            ts=T0,
        )).goal
        with self.store.read() as conn:
            self.assertEqual(self.store._depth, 0)
            self.assertFalse(conn.in_transaction)

        # Inject a pause inside goal_view's internal query while a writer tries to append a job.
        # Because goal_view holds self._lock for its entire execution, the writer MUST block until
        # goal_view completes, so the view never sees a torn half-updated state.
        entered = threading.Event()
        release = threading.Event()
        orig_list_jobs = self.store.list_jobs

        def slow_list_jobs(*args, **kwargs):
            entered.set()
            release.wait(timeout=2.0)
            return orig_list_jobs(*args, **kwargs)

        writer_done = threading.Event()

        def writer():
            entered.wait(timeout=2.0)
            self.store.record(Event("job.created", {"step": "build", "worker": "w"}, goal=gid, ts=_at(5)))
            writer_done.set()

        self.store.list_jobs = slow_list_jobs
        t = threading.Thread(target=writer, daemon=True)
        t.start()
        try:
            def release_later():
                entered.wait(timeout=2.0)
                time.sleep(0.05)
                # While goal_view is paused inside self.read(), writer must still be blocked on _lock.
                self.assertFalse(writer_done.is_set())
                release.set()

            rt = threading.Thread(target=release_later, daemon=True)
            rt.start()
            view = self.store.goal_view(gid)
            rt.join(timeout=2.0)
        finally:
            self.store.list_jobs = orig_list_jobs
        t.join(timeout=2.0)
        self.assertTrue(writer_done.is_set())
        self.assertEqual(view.jobs, [])
        self.assertEqual(len(self.store.list_jobs(goal=gid)), 1)


class QuotaAuditTests(unittest.TestCase):
    def setUp(self):
        self.store = Store.open(":memory:")
        self.now = T0
        self.tracker = QuotaTracker(self.store, parse_config("""
[quotas.agents.codex]
window_hours = 24.0
window_usd_budget = 100.0
"""), clock=lambda: self.now)

    def tearDown(self):
        self.store.close()

    def _probe(self, probed_at: str, used: float, resets_at: str | None = None) -> dict:
        resets_at = resets_at or _at(86400)
        return {
            "agent": "codex",
            "source": "live_probe",
            "probed_at": probed_at,
            "remaining_pct": round(100.0 - used, 1),
            "used_pct": used,
            "resets_at": resets_at,
            "window_minutes": 10080,
            "windows": [{
                "bucket": "weekly",
                "label": "Weekly",
                "used_pct": used,
                "remaining_pct": round(100.0 - used, 1),
                "window_minutes": 10080,
                "resets_at": resets_at,
                "models": [],
                "source": "live_probe",
                "probed_at": probed_at,
            }],
        }

    def test_identical_probed_at_returns_early_without_evicting_learn_cache_or_writing(self):
        probe = self._probe(T0, 20.0)
        self.tracker.ingest_probe("m1", "codex", probe, T0)
        self.assertIn(("default", "codex"), self.tracker._learn_cache)
        sentinel = object()
        self.tracker._learn_cache[("default", "codex")] = (T0, ({}, {}, None))
        cache_entry_before = self.tracker._learn_cache[("default", "codex")]

        upserts = []
        readings = []
        orig_upsert = self.store.upsert_quota
        orig_reading = self.store.add_quota_reading

        def track_upsert(*a, **kw):
            upserts.append((a, kw))
            return orig_upsert(*a, **kw)

        def track_reading(*a, **kw):
            readings.append((a, kw))
            return orig_reading(*a, **kw)

        self.store.upsert_quota = track_upsert
        self.store.add_quota_reading = track_reading
        try:
            # 10s later, runner heartbeats with the exact same cached probe (same probed_at).
            eff = self.tracker.ingest_probe("m1", "codex", probe, _at(10))
        finally:
            self.store.upsert_quota = orig_upsert
            self.store.add_quota_reading = orig_reading
            _ = sentinel

        self.assertEqual(eff["remaining_pct"], 80.0)
        self.assertEqual(upserts, [], "identical cached probe must not run upsert_quota")
        self.assertEqual(readings, [], "identical cached probe must not re-record readings")
        self.assertIs(self.tracker._learn_cache[("default", "codex")], cache_entry_before)

    def test_record_job_completion_uses_actual_start_time_not_queue_created(self):
        gid = self.store.record(Event(
            "goal.created", {"kind": "thing", "pack": "sample", "workflow": "wf", "title": "t", "step": "build"},
            ts=T0,
        )).goal
        jid = self.store.record(Event(
            "job.created", {"step": "build", "worker": "builder", "agent": "codex"}, goal=gid, ts=T0,
        )).job
        # Job sits queued overnight for 8 hours before leasing and starting.
        start_ts = _at(8 * 3600)
        end_ts = _at(8 * 3600 + 600)
        self.store.record(Event("job.leased", {"runner": "m1", "until": _at(8 * 3600 + 90)}, job=jid, ts=start_ts))
        self.store.record(Event("job.started", {"session": "S-1"}, job=jid, ts=start_ts))

        job = self.store.get_job(jid)
        row = self.tracker.record_job_completion(
            job, [], {"usage": {"cost_usd": 3.5, "tokens": 500_000, "turns": 10}}, "ok", now=end_ts
        )
        self.assertEqual(row["duration_s"], 600.0)

        # Without a start event or session, falls back cleanly to job.created.
        jid2 = self.store.record(Event(
            "job.created", {"step": "build", "worker": "builder", "agent": "codex"}, goal=gid, ts=T0,
        )).job
        row2 = self.tracker.record_job_completion(
            self.store.get_job(jid2), [], {"usage": {"cost_usd": 1.0}}, "failed", now=_at(120)
        )
        self.assertEqual(row2["duration_s"], 120.0)

    def test_estimated_rows_excluded_from_estimator_and_window_usage(self):
        # Insert 250 newer `estimated` rows with bogus high costs so a naive LIMIT 200 would only see them.
        for i in range(250):
            self.store.record_usage({
                "ts": _at(1000 + i), "account": "default", "agent": "codex",
                "worker": "builder", "role": "build", "job": f"J-est-{i}",
                "cost_usd": 99.0, "tokens": 9_000_000, "duration_s": 5000.0, "source": "estimated",
            })
        est = CostEstimator(self.store, self.tracker.config)
        # With only `estimated` rows, estimator falls back to default rather than learning from guesses.
        fallback = est.estimate("builder", "build", "codex")
        self.assertEqual(fallback["source"], "default")
        self.assertEqual(fallback["samples"], 0)
        self.assertEqual(est.all_estimates(), [])

        # Rolling window usage also excludes `estimated` rows.
        wu = self.store.window_usage("default", "codex", _at(0))
        self.assertEqual(wu["jobs"], 0)
        self.assertEqual(wu["cost_usd"], 0.0)

        # Adding older actual rows IS picked up despite 250 newer estimated rows!
        for i, cost in enumerate((4.0, 5.0, 6.0)):
            self.store.record_usage({
                "ts": _at(10 + i), "account": "default", "agent": "codex",
                "worker": "builder", "role": "build", "job": f"J-act-{i}",
                "cost_usd": cost, "tokens": 400_000, "duration_s": 300.0, "source": "actual",
            })
        learned = est.estimate("builder", "build", "codex")
        self.assertEqual(learned["source"], "history")
        self.assertEqual(learned["samples"], 3)
        self.assertEqual(learned["median_cost_usd"], 5.0)
        wu2 = self.store.window_usage("default", "codex", _at(0))
        self.assertEqual(wu2["jobs"], 3)
        self.assertEqual(wu2["cost_usd"], 15.0)

    def test_detect_rate_limit_avoids_code_and_test_false_positives(self):
        false_positives = [
            "def test_rate_limit_middleware(): assert True",
            "Updated rate_limits parser in rollout reader",
            "Configured rate limit bucket at 100 req/min",
            "test_too_many_requests_backoff ... ok",
            "Added retry handling for HTTP 429 responses in client.py",
            "assert response.status == 429 # too many requests check",
            "quota_limit = 500",
            "usage_limit_seconds = 3600",
        ]
        for line in false_positives:
            self.assertIsNone(detect_rate_limit(line, T0), f"should not trigger on: {line!r}")

        true_positives = [
            "Error 429: Rate limit exceeded. Try again in 2h 15m.",
            "You hit your usage limit. Resets at 2026-11-24T17:30:00Z.",
            "Too many requests — quota exceeded.",
            "HTTP/1.1 429 Too Many Requests",
            "rate_limit_error: tokens per minute exceeded",
            "You have been rate limited. Please wait 15m.",
            "Error: RESOURCE_EXHAUSTED (try again in 10m)",
            "status 429: retry after 60s",
        ]
        for line in true_positives:
            self.assertIsNotNone(detect_rate_limit(line, T0), f"should trigger on: {line!r}")


class RouterAuditTests(unittest.TestCase):
    def setUp(self):
        self.machines = [{
            "machine": "m1", "online": True, "priority": 0,
            "workers": {"builder": {"cap": 2, "busy": 0, "free": 2, "agents": ["codex", "agy"], "blocked": {}}},
        }]

    def test_est_pct_burn_check_runs_even_without_min_headroom(self):
        class StubEst:
            def estimate(self, worker, role, agent):
                return {"est_cost_usd": 12.0, "est_pct": 12.0}

        # Config with NO min_headroom set at all.
        cfg = parse_config('[routing]\nenabled = true\nagent_priority = ["codex", "agy"]\n')
        router = QuotaRouter(cfg, home_machine="m1")
        quotas = {
            ("default", "codex"): {"remaining_pct": 5.0, "source": "live_probe"},
            ("default", "agy"): {"remaining_pct": 40.0, "source": "live_probe"},
        }
        dec = router.route("builder", worker_agents=["codex", "agy"], machines=self.machines,
                           quotas=quotas, estimator=StubEst(), now=T0)
        self.assertEqual(dec.winner["agent"], "agy")
        codex_ev = next(c for c in dec.candidates if c.agent == "codex")
        self.assertFalse(codex_ev.eligible)
        self.assertIn("estimated burn", codex_ev.reject_reason)

    def test_unknown_quota_ranks_below_known_healthy_agent(self):
        # codex has higher agent_priority than agy, but codex's quota is unknown/expired (None)
        # while agy has known healthy 35% remaining. Known healthy agy must win!
        cfg = parse_config('[routing]\nenabled = true\nagent_priority = ["codex", "agy"]\n')
        router = QuotaRouter(cfg, home_machine="m1")
        quotas = {
            ("default", "codex"): {"remaining_pct": None, "source": "expired"},
            ("default", "agy"): {"remaining_pct": 35.0, "source": "live_probe"},
        }
        dec = router.route("builder", worker_agents=["codex", "agy"], machines=self.machines,
                           quotas=quotas, now=T0)
        self.assertEqual(dec.winner["agent"], "agy")
        codex_ev = next(c for c in dec.candidates if c.agent == "codex")
        self.assertTrue(codex_ev.eligible)
        self.assertEqual(codex_ev.tier, "unknown")

        # When NO known-healthy agent is available, the unknown-quota agent is still selected.
        dec_only_unknown = router.route(
            "builder", worker_agents=["codex"], machines=self.machines,
            quotas={("default", "codex"): {"remaining_pct": None, "source": "expired"}}, now=T0,
        )
        self.assertEqual(dec_only_unknown.winner["agent"], "codex")
        self.assertEqual(dec_only_unknown.winner["tier"], "unknown")


class EngineAuditTests(unittest.TestCase):
    def _peer_registry(self):
        def waits(view):
            return list((view.inputs or {}).get("waits_on") or [])

        def gate(view, event, now):
            seen = [p["id"] for p in view.peers if (p.get("facts") or {}).get("ready")]
            if waits(view) and len(seen) == len(waits(view)):
                return [{"type": "Advance", "key": view.key("goto"), "goal": view.id, "to": "go",
                         "reason": f"peers ready: {','.join(seen)}"}]
            return []

        from types import SimpleNamespace
        wf = Workflow(
            name="peerflow", pack="sample", handles=["thing"], start="hold", peers="waits",
            steps={
                "hold": Step(id="hold", type="wait", for_=["goal.step", "goal.fact"], do="gate"),
                "go": Step(id="go", type="job", worker="w", on={"ok": "end.done", "partial": "end.done",
                                                                "failed": "end.dropped", "lost": "manager"}),
            },
        )
        w = parse_worker({"name": "w", "backend": "fake", "live": True}, "w.toml", "sample")
        pack = Pack(name="sample", version="1", path="/tmp", workflows={"peerflow": wf},
                    workers={"w": w}, hooks=SimpleNamespace(waits=waits, gate=gate))
        return Registry([pack])

    def test_paused_and_parked_goals_preserve_and_redeliver_peer_events(self):
        reg = self._peer_registry()
        # 1) Paused goal receives peer event -> held -> re-delivered on core.resumed
        sim = Simulator(reg)
        self.addCleanup(sim.store.close)
        a = sim.start_goal("peerflow", title="a", links={"item": "ITEM-1"}, inputs={})
        b = sim.start_goal("peerflow", title="b", links={"item": "ITEM-2"}, inputs={"waits_on": ["ITEM-1"]})
        sim.feed({"type": "core.paused", "body": {"scope": b}})
        sim.feed({"type": "goal.fact", "goal": a, "body": {"name": "ready", "value": True}})
        self.assertEqual(sim.goal(b)["step"], "hold")
        self.assertIsNotNone(sim.store.kv_get(Core.HELD_PEER + b))
        sim.feed({"type": "core.resumed", "body": {"scope": b}})
        self.assertEqual(sim.goal(b)["step"], "go")
        self.assertIsNone(sim.store.kv_get(Core.HELD_PEER + b))

        # 2) Parked goal receives peer event -> held -> re-delivered on reopen
        sim2 = Simulator(reg)
        self.addCleanup(sim2.store.close)
        a2 = sim2.start_goal("peerflow", title="a2", links={"item": "ITEM-10"}, inputs={})
        b2 = sim2.start_goal("peerflow", title="b2", links={"item": "ITEM-20"}, inputs={"waits_on": ["ITEM-10"]})
        sim2.feed({"type": "goal.state", "goal": b2, "body": {"state": "parked", "reason": "hold"}})
        sim2.feed({"type": "goal.fact", "goal": a2, "body": {"name": "ready", "value": True}})
        self.assertEqual(sim2.goal(b2)["step"], "hold")
        sim2.feed({"type": "goal.state", "goal": b2, "body": {"state": "open", "reason": "go"}})
        self.assertEqual(sim2.goal(b2)["step"], "go")
        self.assertIsNone(sim2.store.kv_get(Core.HELD_PEER + b2))

    def test_close_after_ignores_rejected_goal_step_events(self):
        wf = Workflow(
            name="closable", pack="sample", handles=["thing"], start="work", close_after=["work"],
            steps={
                "work": Step(id="work", type="job", worker="w",
                             on={"ok": "end.done", "partial": "end.done", "failed": "end.dropped", "lost": "manager"}),
            },
        )
        w = parse_worker({"name": "w", "backend": "fake", "live": True}, "w.toml", "sample")
        reg = Registry([Pack(name="sample", version="1", path="/tmp", workflows={"closable": wf}, workers={"w": w})])
        st = Store.open(":memory:")
        self.addCleanup(st.close)
        core = Core(st, reg)
        gid = st.record(goal_created_event(reg, "thing", "demo", ts=T0)).goal
        core.step(T0)
        [j] = st.list_jobs(goal=gid)
        st.record(Event("job.leased", {"runner": "r", "until": _at(90)}, job=j["id"], ts=T0))
        st.record(Event("job.started", {"session": "S-1"}, job=j["id"], ts=T0))
        st.record(Event("job.result", {"verdict": "ok", "summary": "done"}, job=j["id"], ts=_at(10)))
        # Advance to end.done + inject a rejected goal.step after it before _close_after runs.
        st.record(Event("goal.step", {"from": "work", "to": "end.done", "reason": "ok"}, goal=gid, ts=_at(11)))
        rej = st.record(Event("goal.step", {"from": "bogus", "to": ""}, goal=gid, ts=_at(12)))
        self.assertTrue(rej.rejected)
        st.record(Event("goal.state", {"state": "done", "reason": "ok"}, goal=gid, ts=_at(13)))
        core._close_after(gid, wf, "done", _at(14))
        self.assertEqual(st.get_job(j["id"])["state"], "cleaned")

    def test_max_rounds_logs_warning(self):
        wf = Workflow(
            name="loop", pack="sample", handles=["thing"], start="a",
            steps={
                "a": Step(id="a", type="wait", after=(0, "b", "0m -> b")),
                "b": Step(id="b", type="wait", after=(0, "a", "0m -> a")),
            },
        )
        reg = Registry([Pack(name="sample", version="1", path="/tmp", workflows={"loop": wf})])
        st = Store.open(":memory:")
        self.addCleanup(st.close)
        st.record(goal_created_event(reg, "thing", "loop", ts=T0))
        core = Core(st, reg, max_rounds=3)
        with self.assertLogs("roci.engine.core", level=logging.WARNING) as cm:
            core.step(T0)
        self.assertTrue(any("max_rounds=3" in m for m in cm.output), cm.output)

    def test_reroute_passes_auto_agent_default(self):
        from types import SimpleNamespace
        wf = Workflow(
            name="routed", pack="sample", handles=["thing"], start="build",
            steps={
                "build": Step(id="build", type="job", worker="@route",
                              on={"ok": "end.done", "partial": "end.done", "failed": "manager", "lost": "manager"}),
            },
        )
        w1 = parse_worker({"name": "w1", "backend": "fake", "agents": ["codex", "claude"], "live": True}, "w1.toml", "sample")
        w2 = parse_worker({"name": "w2", "backend": "fake", "agents": ["codex", "claude"], "live": True}, "w2.toml", "sample")
        hooks = SimpleNamespace(route=lambda view: "w2" if (view.inputs or {}).get("stacked") else "w1")
        reg = Registry([Pack(name="sample", version="1", path="/tmp", workflows={"routed": wf},
                             workers={"w1": w1, "w2": w2}, hooks=hooks)])
        st = Store.open(":memory:")
        self.addCleanup(st.close)
        core = Core(st, reg, auto_agent_default=True)
        gid = st.record(goal_created_event(reg, "thing", "r", inputs={"stacked": False}, ts=T0)).goal
        core.step(T0)
        [j] = st.list_jobs(goal=gid)
        self.assertEqual((j["worker"], j["agent"]), ("w1", "auto"))

        # Change stacked input so route selects w2 -> reroute must preserve auto_agent_default ("auto")!
        ev = st.record(Event("goal.inputs", {"set": {"stacked": True}}, goal=gid, actor="owner", ts=_at(5)))
        self.assertIsNone(ev.rejected)
        core.step(_at(5))
        j2 = st.get_job(j["id"])
        self.assertEqual((j2["worker"], j2["agent"]), ("w2", "auto"))


class RuntimeLoopsAndQuestionContextTests(unittest.TestCase):
    def test_questions_pending_only_queries_open_and_still_cleans_up_answered_answer_goals(self):
        tmp = tempfile.mkdtemp(prefix="roci-w1-q-")
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        os.makedirs(os.path.join(tmp, "workers"), exist_ok=True)
        os.makedirs(os.path.join(tmp, "workflows"), exist_ok=True)
        with open(os.path.join(tmp, "pack.toml"), "w", encoding="utf-8") as f:
            f.write('name = "qpack"\nversion = "1"\nanswerer = "helper"\nspace_by_input = "topic"\n')
        with open(os.path.join(tmp, "workers", "w.toml"), "w", encoding="utf-8") as f:
            f.write('name = "w"\nbackend = "fake"\nlive = true\n')
        with open(os.path.join(tmp, "workers", "helper.toml"), "w", encoding="utf-8") as f:
            f.write('name = "helper"\nbackend = "fake"\nlive = true\n')
        with open(os.path.join(tmp, "workflows", "qflow.toml"), "w", encoding="utf-8") as f:
            f.write(
                'name = "qflow"\nhandles = ["q"]\nstart = "build"\n'
                '[step.build]\ntype = "job"\nworker = "w"\n'
                'on.ok = "end.done"\non.partial = "end.done"\non.failed = "manager"\non.lost = "manager"\n'
            )
        reg = load_packs([CORE_PACK, tmp])
        st = Store.open(":memory:")
        self.addCleanup(st.close)
        core = Core(st, reg)
        router = QuestionRouter(st, reg, parse_config(""), clock=lambda: T0)

        gid = st.record(goal_created_event(
            reg, "q", "demo",
            inputs={"topic": "alpha-proj", "spec_path": "/specs/alpha.md", "agent": "codex", "machine": "box-1"},
            links={"doc": "https://example.invalid/doc/1"},
            ts=T0,
        )).goal
        core.step(T0)
        [job] = st.list_jobs(goal=gid)
        qid = st.record(Event("question.asked", {"text": "Which timeout?", "tags": []},
                              goal=gid, job=job["id"], ts=T0)).question
        router.run(T0)
        core.step(T0)

        # Verify parent context + links forwarded generically without leaking execution keys.
        children = st.list_goals(parent=gid)
        self.assertEqual(len(children), 1)
        child = children[0]
        self.assertEqual(child["kind"], "answer")
        self.assertEqual(child["inputs"]["topic"], "alpha-proj")
        self.assertEqual(child["inputs"]["spec_path"], "/specs/alpha.md")
        self.assertEqual(child["inputs"]["parent_inputs"]["agent"], "codex")
        self.assertNotIn("agent", child["inputs"])
        self.assertNotIn("machine", child["inputs"])
        self.assertEqual(child["links"], {"doc": "https://example.invalid/doc/1"})
        self.assertEqual(child["space"], "roci-s-alpha-proj")

        # Now answer the question while the answer goal is still open.
        st.record(Event("question.answered", {"answer": "30s", "by": "you", "source": "telegram"},
                        question=qid, actor="you", ts=_at(5)))

        # Spy on list_questions to guarantee pending() NEVER does a full table scan (state=None).
        calls = []
        orig_lq = st.list_questions

        def spy_lq(*args, **kwargs):
            calls.append((args, kwargs))
            return orig_lq(*args, **kwargs)

        st.list_questions = spy_lq
        try:
            pend = router.pending()
        finally:
            st.list_questions = orig_lq

        self.assertTrue(all(kw.get("state") == "open" for _, kw in calls), calls)
        self.assertEqual([q["id"] for q in pend], [qid])
        router.run(_at(10))
        core.step(_at(10))
        self.assertEqual(st.get_goal(child["id"])["state"], "dropped")

    def test_effects_describe_missing_id_and_reconcile_cutoff(self):
        reg = load_packs([SAMPLE_PACK])
        st = Store.open(":memory:")
        self.addCleanup(st.close)
        cfg = parse_config('[effects]\nlive = ["note.send"]\n')
        now_box = [T0]

        class ReconcileFake:
            def __init__(self):
                self.reconcile_calls = []

            def send(self, payload, ctx):
                raise RuntimeError("boom")

            def reconcile(self, payload, ctx):
                self.reconcile_calls.append(ctx.effect["id"])
                return payload.get("receipt")

        fake = ReconcileFake()
        worker = EffectWorker(st, reg, cfg, Ctx(cfg, st, clock=lambda: now_box[0]), clock=lambda: now_box[0])
        worker.register_effect("note.send", fake)

        # Missing effect id must not raise AttributeError.
        self.assertEqual(worker.describe("E-99999"), {})

        gid = st.record(goal_created_event(reg, "sample", "demo", inputs={"count": 1, "parts": ["a"]}, ts=T0)).goal
        # 1) Old permanently failed effect (> 24h old) must be skipped by reconcile loop.
        old_ts = _at(-(RECONCILE_MAX_AGE_S + 3600))
        apply(st, [RequestEffect(key="k-old", goal=gid, kind="note.send", payload={"receipt": {"id": "old"}})], old_ts, reg)
        e_old = st.effect_by_key("k-old")
        st.record(Event("you.tapped", {"ref": e_old["id"], "option": "send", "via": "telegram"}, source="telegram", ts=old_ts))
        st.record(Event("effect.failed", {"effect": e_old["id"], "error": "net", "attempt": 4, "retryable": False},
                        source="effect:note.send", ts=old_ts))

        # 2) Recent failed effect marked reconciled in kv must be skipped.
        rec_ts = _at(-600)
        apply(st, [RequestEffect(key="k-kv", goal=gid, kind="note.send", payload={"receipt": {"id": "kv"}})], rec_ts, reg)
        e_kv = st.effect_by_key("k-kv")
        st.record(Event("you.tapped", {"ref": e_kv["id"], "option": "send", "via": "telegram"}, source="telegram", ts=rec_ts))
        st.record(Event("effect.failed", {"effect": e_kv["id"], "error": "net", "attempt": 4, "retryable": False},
                        source="effect:note.send", ts=rec_ts))
        st.kv_set(RECONCILED_KV + e_kv["id"], rec_ts)

        # 3) Recent failed effect NOT marked in kv IS reconciled once.
        apply(st, [RequestEffect(key="k-fresh", goal=gid, kind="note.send", payload={"receipt": {"id": "fresh"}})], rec_ts, reg)
        e_fresh = st.effect_by_key("k-fresh")
        st.record(Event("you.tapped", {"ref": e_fresh["id"], "option": "send", "via": "telegram"}, source="telegram", ts=rec_ts))
        st.record(Event("effect.failed", {"effect": e_fresh["id"], "error": "net", "attempt": 4, "retryable": False},
                        source="effect:note.send", ts=rec_ts))

        out = worker.process(T0)
        self.assertEqual(out, [(e_fresh["id"], "reconciled")])
        self.assertEqual(fake.reconcile_calls, [e_fresh["id"]])
        self.assertEqual(st.get_effect(e_fresh["id"])["state"], "sent")
        self.assertIsNotNone(st.kv_get(RECONCILED_KV + e_fresh["id"]))

    def test_restart_check_skips_redundant_state_kv_writes_when_unchanged(self):
        reg = load_packs([CORE_PACK])
        st = Store.open(":memory:")
        self.addCleanup(st.close)
        clock = [T0]
        extra = []
        svc = restart.RestartService(st, reg, parse_config('machine = "m1"\n'),
                                     clock=lambda: clock[0], extra=lambda: extra)
        writes = []
        orig_kv_set = st.kv_set

        def spy_kv_set(key, val):
            writes.append((key, val))
            return orig_kv_set(key, val)

        st.kv_set = spy_kv_set
        try:
            self.assertEqual(svc.check(T0), "idle")
            self.assertEqual(svc.check(_at(5)), "idle")
            self.assertEqual(svc.check(_at(10)), "idle")
            self.assertEqual(len([k for k, _ in writes if k == restart.STATE_KV]), 1)

            # When blockers change, STATE_KV is written again once.
            extra.append("turn running")
            self.assertEqual(svc.check(_at(15)), "idle")
            self.assertEqual(svc.check(_at(20)), "idle")
            self.assertEqual(len([k for k, _ in writes if k == restart.STATE_KV]), 2)
        finally:
            st.kv_set = orig_kv_set

    def test_talk_keep_queries_active_and_parked_states_only(self):
        reg = load_packs([SAMPLE_PACK])
        st = Store.open(":memory:")
        self.addCleanup(st.close)
        calls = []
        orig_lg = st.list_goals

        def spy_lg(*args, **kwargs):
            calls.append((args, kwargs))
            return orig_lg(*args, **kwargs)

        st.list_goals = spy_lg
        try:
            engine_talk.keep(st, reg, T0)
        finally:
            st.list_goals = orig_lg

        self.assertEqual(len(calls), 1)
        state_arg = calls[0][1].get("state")
        self.assertIsNotNone(state_arg)
        self.assertEqual(set(state_arg), {"open", "waiting_you", "parked"})


if __name__ == "__main__":
    unittest.main()
