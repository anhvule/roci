"""Plan-size learning (per-job burn from window readings), pace verdicts and the pace-aware
status, alert text and router estimate (quota.py)."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest

from roci import ids
from roci.config import parse_config
from roci.quota import (QuotaTracker, alert_text, burn_table, measure_job_burns, window_pace,
                        window_status)
from roci.router import QuotaRouter
from roci.store import Store

NOW = "2026-11-24T03:00:00Z"
WEEK_RESET = "2026-11-24T11:00:00Z"        # 8h left of a 7-day window


def at(hours):
    return ids.add_seconds(NOW, hours * 3600)


def reading(ts, used, bucket="seven_day", resets=WEEK_RESET, wm=10080):
    return {"bucket": bucket, "ts": ts, "used_pct": used, "resets_at": resets, "window_minutes": wm}


def job(end, dur_h, worker="ios-north", role="build", cost=8.0, jid=None):
    return {"ts": end, "duration_s": dur_h * 3600, "worker": worker, "role": role, "cost_usd": cost,
            "job": jid or f"J-{end}-{worker}"}


def live_window(used, left_s, wm=10080, resets=WEEK_RESET, bucket="seven_day", label="Weekly"):
    return {"bucket": bucket, "label": label, "used_pct": used, "remaining_pct": round(100 - used, 1),
            "window_minutes": wm, "resets_at": resets, "resets_in_s": left_s, "resets_in": "x"}


class Burns(unittest.TestCase):
    def test_a_lone_job_takes_the_whole_rise(self):
        rs = [reading(at(-2), 50), reading(at(-0.9), 54)]
        out = measure_job_burns([job(at(-1), 1)], rs)
        self.assertEqual(out, [{"worker": "ios-north", "role": "build", "bucket": "seven_day", "pct": 4.0}])

    def test_overlapping_jobs_share_the_rise_by_cost(self):
        rs = [reading(at(-2.1), 50), reading(at(-0.9), 56)]
        a = job(at(-1), 1, cost=6.0, jid="A")
        b = job(at(-1), 1, worker="review", role="review", cost=2.0, jid="B")
        out = {s["worker"]: s["pct"] for s in measure_job_burns([a, b], rs)}
        self.assertAlmostEqual(out["ios-north"], 4.5, places=2)
        self.assertAlmostEqual(out["review"], 1.5, places=2)

    def test_no_reading_near_the_job_or_a_reset_between_gives_nothing(self):
        far = [reading(at(-5), 50), reading(at(-0.9), 54)]
        self.assertEqual(measure_job_burns([job(at(-1), 1)], far), [])
        reset = [reading(at(-2), 90, resets=at(-1.5)), reading(at(-0.9), 3)]
        self.assertEqual(measure_job_burns([job(at(-1), 1)], reset), [])

    def test_a_cell_needs_three_jobs_and_keeps_the_median(self):
        s = [{"worker": "w", "role": "build", "bucket": "b", "pct": p} for p in (2.0, 9.0)]
        self.assertEqual(burn_table(s), {})
        s.append({"worker": "w", "role": "build", "bucket": "b", "pct": 3.0})
        t = burn_table(s)
        self.assertEqual(t["w|build"]["b"], {"pct": 3.0, "n": 3})
        self.assertEqual(t["*|build"]["b"]["pct"], 3.0)


class Pace(unittest.TestCase):
    def test_35_left_with_8h_to_reset_is_ok(self):
        w = live_window(65, 8 * 3600)
        w["pace_verdict"] = window_pace(w, [], NOW)
        self.assertFalse(w["pace_verdict"]["runs_out"])
        self.assertEqual(window_status(w, 35.0, 10.0), "ok")

    def test_a_recent_burst_counts_over_the_window_average(self):
        # 5-hour window, 2h gone, 40% used — but 30 of it in the last 30 minutes
        series = [(at(-0.5), 10.0, at(3))]
        w = live_window(40, 3 * 3600, wm=300, resets=at(3), bucket="five_hour", label="5-hour")
        p = window_pace(w, series, NOW)
        self.assertAlmostEqual(p["rate_pct_h"], 60.0, places=1)
        self.assertTrue(p["runs_out"])
        w["pace_verdict"] = p
        self.assertEqual(window_status(w, 20.0, 10.0), "critical")     # 1h of runway

    def test_a_run_out_days_away_is_a_note_not_a_warning(self):
        w = live_window(12, int(6.4 * 86400))          # codex early in its week: runs out in ~4d
        w["pace_verdict"] = window_pace(w, [], NOW)
        self.assertTrue(w["pace_verdict"]["runs_out"])
        self.assertEqual(window_status(w, 20.0, 10.0), "ok")
        self.assertEqual(window_status(w, 20.0, 10.0, warn_runout_s=5 * 86400), "warn")

    def test_too_early_in_the_window_falls_back_to_thresholds(self):
        w = live_window(85, 10080 * 60 - 1800)
        self.assertIsNone(window_pace(w, [], NOW))
        w["pace_verdict"] = None
        self.assertEqual(window_status(w, 20.0, 10.0), "warn")

    def test_less_than_one_job_left_is_critical_even_on_pace(self):
        w = live_window(97, 8 * 3600)
        w["pace_verdict"] = window_pace(w, [], NOW)
        w["jobs_left"] = 0.4
        self.assertEqual(window_status(w, 20.0, 10.0), "critical")


class Tracker(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = Store.open(os.path.join(self.tmp, "roci.db"))
        self.t = QuotaTracker(self.store, None, clock=lambda: NOW)

    def tearDown(self):
        self.store.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def probe(self, ts, used):
        return {"agent": "claude", "source": "live_probe", "probed_at": ts, "plan": "max",
                "windows": [{"bucket": "seven_day", "label": "Weekly", "used_pct": used,
                             "remaining_pct": 100 - used, "window_minutes": 10080, "resets_at": WEEK_RESET,
                             "models": [], "source": "live_probe", "probed_at": ts}]}

    def seed(self, final_used=65.0):
        # three ios-north builds of 1h, each lifting the weekly window by 5%
        used = final_used - 15.0
        for i, end in enumerate((-10, -7, -4)):
            self.t.ingest_probe("m1", "claude", self.probe(at(end - 1.1), used), at(end - 1.1))
            used += 5.0
            self.t.ingest_probe("m1", "claude", self.probe(at(end + 0.1), used), at(end + 0.1))
            self.store.record_usage({"ts": at(end), "account": "default", "agent": "claude", "worker": "ios-north",
                                     "role": "build", "job": f"J-{i}", "duration_s": 3600, "cost_usd": 8.6,
                                     "source": "estimated"})
        return self.t.ingest_probe("m1", "claude", self.probe(NOW, final_used), NOW)

    def test_learns_jobs_left_and_stays_quiet_when_it_lasts(self):
        eff = self.seed(65.0)
        w = eff["windows"][0]
        self.assertEqual(w["job_pct"], 5.0)
        self.assertEqual(w["jobs_left"], 7.0)
        self.assertEqual(eff["ref_job"], {"worker": "ios-north", "role": "build"})
        self.assertEqual(eff["status"], "ok")
        self.assertEqual(self.store.events(type="quota.alert"), [])

    def test_alert_names_plan_jobs_left_and_runway(self):
        eff = self.seed(96.0)
        self.assertEqual(eff["status"], "critical")
        text = alert_text(eff)
        self.assertIn("claude max · Weekly has 4% left (≈ 1 ios-north builds).", text)
        self.assertIn("Resets in", text)

    def test_warn_alerts_can_be_disabled_without_changing_quota_status(self):
        self.t.config = parse_config("[quotas]\nwarn_alerts = false\n")
        probe = {"source": "live_probe", "remaining_pct": 15.0}
        self.assertEqual(self.t.ingest_probe("m1", "codex", probe)["status"], "warn")
        self.assertEqual(self.store.events(type="quota.alert"), [])
        self.assertEqual(self.store.list_effects(kind="telegram.send"), [])

        self.assertEqual(self.t.ingest_probe("m1", "codex", dict(probe, remaining_pct=5.0))["status"], "critical")
        self.t.record_rate_limit("default", "codex", cooldown_until=at(1), reason="rate limit")
        levels = [e.body["level"] for e in self.store.events(type="quota.alert")]
        self.assertEqual(levels, ["critical", "cooldown"])

    def test_router_uses_the_learned_burn(self):
        self.seed(65.0)
        quotas = {(x["account"], x["agent"]): x for x in self.t.all_effective(NOW)}
        machines = [{"machine": "m1", "online": True, "priority": 0,
                     "workers": {"ios-north": {"free": 1, "agents": ["claude"]}}}]
        dec = QuotaRouter(None, home_machine="m1").route("ios-north", worker_agents=["claude"], machines=machines,
                                                         quotas=quotas, now=NOW)
        self.assertEqual(dec.candidates[0].est_pct, 5.0)


if __name__ == "__main__":
    unittest.main()
