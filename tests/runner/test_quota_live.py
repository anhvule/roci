"""Live multi-window quota probes (hosts.py), window expiry and pace (quota.py), model-aware
routing (router.py) and `POST /v1/quotas/refresh`. Every CLI answer here is a canned fixture."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest

from roci import ids
from roci.api import ApiServer
from roci.cli.client import Client
from roci.quota import QuotaTracker, applicable_remaining, applicable_windows, window_view
from roci.router import QuotaRouter
from roci.runner import hosts as H
from roci.store import Store

NOW = "2026-11-23T16:00:00Z"


def epoch(ts):
    return int(ids.parse_ts(ts).timestamp())


CODEX_OUT = {"id": 2, "result": {
    "accountId": "not-kept",
    "rateLimits": {"limitId": "codex", "primary": {"usedPercent": 8, "windowDurationMins": 10080,
                                                   "resetsAt": epoch("2026-11-30T14:11:59Z")}},
    "rateLimitsByLimitId": {
        "codex": {"limitId": "codex", "planType": "pro", "rateLimitReachedType": None,
                  "primary": {"usedPercent": 8, "windowDurationMins": 10080, "resetsAt": epoch("2026-11-30T14:11:59Z")},
                  "secondary": {"usedPercent": 40, "windowDurationMins": 300, "resetsAt": epoch("2026-11-23T15:00:00Z")}},
        "spark": {"limitId": "spark", "limitName": "Spark", "normalModelSlug": "gpt-spark",
                  "primary": {"usedPercent": 70, "windowDurationMins": 300, "resetsAt": epoch("2026-11-23T18:00:00Z")}}},
    "rateLimitResetCredits": {"availableCount": 1}}}

CLAUDE_OUT = {"type": "control_response", "response": {"subtype": "success", "request_id": "roci-usage", "response": {
    "subscription_type": "max", "rate_limits_available": True, "rate_limits": {
        "five_hour": None,
        "seven_day": {"utilization": 63, "resets_at": "2026-11-24T10:59:59.029257+00:00"},
        "limits": [{"kind": "weekly_all", "percent": 63, "resets_at": "2026-11-24T10:59:59+00:00"},
                   {"kind": "weekly_scoped", "percent": 0, "resets_at": "2026-11-24T11:00:00+00:00",
                    "scope": {"model": {"display_name": "Fable"}}, "is_active": False}],
        "model_scoped": [{"display_name": "Fable", "utilization": 0, "resets_at": "2026-11-24T11:00:00+00:00"}]}}}}

AGY_OUT = {"status": "SUCCESS", "num_turns": 0, "command": {"name": "usage", "data": {"groups": [
    {"name": "Gemini Models", "description": "Models within this group: Gemini 4 Neon, Gemini 3.8 Flash",
     "buckets": [{"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.45, "reset_time": "2026-11-29T15:36:08Z"},
                 {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.36, "reset_time": "2026-11-23T17:40:00Z"}]},
    {"name": "Claude and GPT models", "description": "Models within this group: Claude Opus 5.5, GPT-OSS 120B",
     "buckets": [{"id": "3p-5h", "window": "5h", "remaining_fraction": 1, "reset_time": "2026-11-23T21:00:00Z"}]},
    {"name": "Gemini 4 Argon", "description": "Argon quota is separate.",
     "buckets": [{"id": "gemini-argon-weekly", "window": "weekly", "remaining_fraction": 1, "reset_time": "2026-11-30T16:00:00Z"}]}]}}}


class LiveParsers(unittest.TestCase):
    def test_codex_live_keeps_every_limit_and_drops_a_reset_window(self):
        q = H.parse_codex_live(CODEX_OUT["result"], NOW)
        self.assertEqual(q["source"], "live_probe")
        labels = [w["label"] for w in q["windows"]]
        # the 5-hour secondary reset at 15:00 (before now): its 40% is pre-reset, so it is gone
        self.assertEqual(labels, ["Weekly", "Spark · 5-hour"])
        self.assertEqual(q["remaining_pct"], 92.0)        # the summary skips the model-scoped Spark limit
        self.assertEqual(q["windows"][1]["models"], ["gpt-spark"])
        self.assertEqual(q["reset_credits"], 1)
        self.assertNotIn("not-kept", json.dumps(q))

    def test_claude_get_usage_weekly_and_model_scoped(self):
        q = H.parse_live("claude", 0, json.dumps(CLAUDE_OUT) + "\n", NOW)
        self.assertEqual([(w["label"], w["remaining_pct"]) for w in q["windows"]],
                         [("Weekly", 37.0), ("Weekly · Fable", 100.0)])
        self.assertEqual(q["windows"][1]["models"], ["Fable"])
        self.assertFalse(q["windows"][1]["active"])
        self.assertEqual(q["windows"][0]["resets_at"], "2026-11-24T10:59:59Z")
        self.assertEqual(q["remaining_pct"], 37.0)
        self.assertEqual(q["plan"], "max")

    def test_agy_usage_groups_become_scoped_windows(self):
        q = H.parse_live("agy", 0, json.dumps(AGY_OUT), NOW)
        got = {w["label"]: w["remaining_pct"] for w in q["windows"]}
        self.assertEqual(got, {"Gemini · Weekly": 45.0, "Gemini · 5-hour": 36.0, "Claude & GPT · 5-hour": 100.0,
                               "Gemini 4 Argon · Weekly": 100.0})
        self.assertIn("Gemini 4 Neon", q["windows"][0]["models"])
        self.assertEqual(q["remaining_pct"], 36.0)        # every window is scoped: the tightest

    def test_quota_hide_drops_named_windows(self):
        def run(argv, **kw):
            class P:
                returncode, stdout, stderr = 0, json.dumps(AGY_OUT), ""
            return P()
        p = H.HostProbe(run=run, quota_hide={"agy": ["Claude & GPT"]})
        q = p.quota("agy", NOW)
        labels = [w["label"] for w in q["windows"]]
        self.assertEqual(len(labels), 3)
        self.assertFalse(any(x.startswith("Claude & GPT") for x in labels))
        self.assertEqual(q["remaining_pct"], 36.0)
        self.assertIsNone(H.hide_windows(q, ["Gemini"]))
        self.assertIs(H.hide_windows(q, None), q)

    def test_unusable_answers_give_none(self):
        self.assertIsNone(H.parse_live("codex", None, "", NOW))
        self.assertIsNone(H.parse_live("claude", 0, "not json", NOW))
        self.assertIsNone(H.parse_claude_usage({"rate_limits_available": False}, NOW))
        self.assertIsNone(H.parse_agy_usage({"status": "SUCCESS"}, NOW))

    def test_probe_runs_the_cli_throttles_and_falls_back(self):
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            out = json.dumps(AGY_OUT) if argv[3] == "agy" else ""

            class P:
                returncode, stdout, stderr = 0, out, ""
            return P()
        p = H.HostProbe(prefix=["hc", "exec", "--"], run=run, codex_sessions="/nonexistent", quota_every_s=300)
        q = p.quota("agy", NOW)
        self.assertEqual(calls[0][:4], ["hc", "exec", "--", "agy"])
        self.assertEqual(len(q["windows"]), 4)
        p.quota("agy", ids.add_seconds(NOW, 60))
        self.assertEqual(len(calls), 1)                   # throttled
        p.quota("agy", ids.add_seconds(NOW, 60), force=True)
        self.assertEqual(len(calls), 2)                   # a refresh forces it
        # claude's CLI is asked through the stdio driver, with no model turn; no answer -> unavailable
        cq = p.quota("claude", NOW, force=True)
        argv = [a for a in calls if "claude" in a and "--input-format" in a][0]
        self.assertIn("get_usage", " ".join(argv))
        self.assertEqual(cq["source"], "unavailable")
        self.assertIsNone(cq["remaining_pct"])


class Windows(unittest.TestCase):
    def test_window_view_pace_and_expiry(self):
        w = {"bucket": "b", "label": "Weekly", "used_pct": 63, "remaining_pct": 37, "window_minutes": 10080,
             "resets_at": ids.add_seconds(NOW, 18 * 3600), "probed_at": NOW, "source": "live_probe"}
        v = window_view(w, NOW)
        self.assertAlmostEqual(v["elapsed_pct"], 89.3, delta=0.1)
        self.assertEqual(v["pace"], "under")
        self.assertEqual(v["resets_in"], "18h")
        later = ids.add_seconds(NOW, 19 * 3600)
        e = window_view(w, later)
        self.assertTrue(e["expired"])
        self.assertIsNone(e["remaining_pct"])
        self.assertTrue(window_view(w, ids.add_seconds(NOW, 3600))["stale"])

    def test_applicable_windows_by_model(self):
        wins = [{"label": "Weekly", "remaining_pct": 37, "models": []},
                {"label": "Weekly · Fable", "remaining_pct": 5, "models": ["Fable"]}]
        self.assertEqual(applicable_remaining({"windows": wins}, "claude-fable-5-2"), 5)
        self.assertEqual(applicable_remaining({"windows": wins}, "claude-opus-5-5"), 37)
        self.assertEqual(applicable_remaining({"windows": wins}), 37)
        groups = [{"label": "Gemini · 5-hour", "remaining_pct": 20, "models": ["Gemini 4 Neon"]},
                  {"label": "Claude & GPT · 5-hour", "remaining_pct": 90, "models": ["Claude Opus 5.5"]}]
        self.assertEqual(applicable_remaining({"windows": groups}, "claude-opus-5-5-high"), 90)
        self.assertEqual(applicable_remaining({"windows": groups}, "gemini-4-neon-high"), 20)
        self.assertEqual(applicable_remaining({"windows": groups}), 20)   # no model: the safe choice
        self.assertEqual(applicable_windows([{"label": "x", "remaining_pct": None, "expired": True}]), [])


class Tracker(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = Store.open(os.path.join(self.tmp, "roci.db"))
        self.clock = [NOW]
        self.t = QuotaTracker(self.store, None, clock=lambda: self.clock[0])

    def tearDown(self):
        self.store.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_expired_reading_is_never_shown_and_older_probe_never_wins(self):
        q = H.parse_live("claude", 0, json.dumps(CLAUDE_OUT), NOW)
        eff = self.t.ingest_probe("m1", "claude", q, NOW)
        self.assertEqual(eff["remaining_pct"], 37.0)
        self.assertEqual(len(eff["windows"]), 2)
        self.assertEqual(eff["source"], "live_probe")
        # an older cached probe (taken before) does not replace the newer reading
        old = H.parse_live("claude", 0, json.dumps(CLAUDE_OUT).replace('"utilization": 63', '"utilization": 10'),
                           ids.add_seconds(NOW, -600))
        eff = self.t.ingest_probe("m1", "claude", old, NOW)
        self.assertEqual(eff["remaining_pct"], 37.0)
        # past the reset: no number, source says why (never the pre-reset 37%)
        self.clock[0] = "2026-11-24T12:00:00Z"
        eff = self.t.effective_quota("default", "claude")
        self.assertIsNone(eff["remaining_pct"])
        self.assertEqual(eff["source"], "expired")
        self.assertTrue(all(w["expired"] for w in eff["windows"]))
        self.assertIsNone(applicable_remaining(eff))

    def test_router_uses_the_window_that_binds_the_worker_model(self):
        q = H.parse_live("claude", 0, json.dumps(CLAUDE_OUT).replace('"percent": 0', '"percent": 98'), NOW)
        self.t.ingest_probe("m1", "claude", q, NOW)
        self.t.ingest_probe("m1", "codex", H.parse_codex_live(CODEX_OUT["result"], NOW), NOW)
        quotas = {(x["account"], x["agent"]): x for x in self.t.all_effective(NOW)}
        machines = [{"machine": "m1", "online": True, "priority": 0,
                     "workers": {"w": {"free": 1, "agents": ["claude", "codex"]}}}]
        r = QuotaRouter(None, home_machine="m1")
        fable = r.route("w", worker_agents=["claude", "codex"], machines=machines, quotas=quotas, now=NOW,
                        worker_models={"claude": "claude-fable-5-2"})
        c = next(x for x in fable.candidates if x.agent == "claude")
        self.assertEqual(c.remaining_pct, 2.0)
        opus = r.route("w", worker_agents=["claude", "codex"], machines=machines, quotas=quotas, now=NOW,
                       worker_models={"claude": "claude-opus-5-5"})
        self.assertEqual(next(x for x in opus.candidates if x.agent == "claude").remaining_pct, 37.0)


class FakeProbe:
    def __init__(self):
        self.calls = []

    def quota(self, host, now=None, force=False):
        self.calls.append((host, force))
        return H.parse_live("agy", 0, json.dumps(AGY_OUT), now) if host == "agy" else None


class RefreshRoute(unittest.TestCase):
    def setUp(self):
        from roci.packs import load_packs
        self.tmp = tempfile.mkdtemp()
        self.store = Store.open(os.path.join(self.tmp, "roci.db"))
        sample = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures", "pack_sample")
        self.reg = load_packs([sample])
        self.probe = FakeProbe()
        self.srv = ApiServer(self.store, self.reg, results_dir=os.path.join(self.tmp, "r"), port=0, machine="home",
                             clock=lambda: NOW, quota_probe=self.probe, stop_poll_s=0.01).start()
        self.c = Client(self.srv.url)

    def tearDown(self):
        self.srv.stop()
        self.store.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_refresh_probes_home_inline_and_asks_other_runners(self):
        self.store.kv_set("api:caps:far", json.dumps({"machine": "far", "ts": NOW}))
        r = self.c.post("/v1/quotas/refresh", {})
        f = r["refresh"]
        hosts = {h for h, _ in self.probe.calls}
        self.assertTrue(hosts and all(force for _, force in self.probe.calls))
        if "agy" in hosts:
            self.assertIn("agy", f["probed"])
            agy = next(a for a in r["accounts"] if a["agent"] == "agy")
            self.assertEqual(len(agy["windows"]), 4)
        self.assertEqual(f["pending"], ["far"])
        self.assertEqual(self.store.kv_get("quota:refresh:far"), NOW)
        self.assertIsNone(self.store.kv_get("quota:refresh:home"))
        hb = self.c.post("/v1/runner/heartbeat", {"runner": "far", "machine": "far", "jobs": []})
        self.assertEqual(hb["quota_refresh"], NOW)


if __name__ == "__main__":
    unittest.main()


class RunnerRefresh(unittest.TestCase):
    def test_heartbeat_ask_forces_a_probe_and_reports_at_once(self):
        from roci.packs import load_packs
        from roci.runner.runner import Runner
        sample = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures", "pack_sample")
        reg = load_packs([sample])
        for w in reg.workers.values():
            w.live, w.agents = True, ["agy"]

        class Client_:
            def __init__(self):
                self.beats = []

            def heartbeat(self, **kw):
                self.beats.append(kw.get("capabilities", {}).get("quotas", {}))
                return {"quota_refresh": NOW}

        class Probe(FakeProbe):
            def login(self, host):
                return True

            def missing_model(self, *a):
                return None
        cl, pr = Client_(), Probe()
        backends = {w.backend: object() for w in reg.workers.values()}
        r = Runner(cl, reg, backends, machine="m1", hosts=pr, clock=lambda: NOW)
        r._heartbeat()
        self.assertIn(("agy", True), pr.calls)
        self.assertEqual(len(cl.beats), 2)              # the ask, then the report with fresh windows
        self.assertEqual(len(cl.beats[1]["agy"]["windows"]), 4)
        r._heartbeat(force=True)
        self.assertEqual(sum(1 for c in pr.calls if c[1]), 1)   # the same ask is not handled twice
