"""Reset-aware routing: floors shrink with the share of the weekly window still to run, and an
agent whose spare quota would reset unused goes first (router.py, quota.reset_view)."""

from __future__ import annotations

import unittest

from roci.config import parse_config
from roci.quota import reset_view
from roci.router import QuotaRouter

NOW = "2026-11-24T03:00:00Z"
WEEK_S = 7 * 86400

POLICY = """
[routing]
enabled = true
auto_default = true
agent_priority = ["codex", "claude"]

[routing.reserve]
claude = { min_remaining_pct = 35.0 }
codex  = { min_remaining_pct = 5.0 }

[routing.min_headroom.w.build]
claude = 40.0
codex  = 10.0
"""


def weekly(remaining, left_s, label="Weekly", wm=10080, models=None):
    return {"label": label, "bucket": label, "remaining_pct": remaining, "used_pct": 100 - remaining,
            "window_minutes": wm, "resets_in_s": left_s, "resets_at": "2026-12-01T00:00:00Z",
            "models": list(models or []), "expired": False}


def q(*windows):
    return {"windows": list(windows), "source": "live_probe"}


MACHINES = [{"machine": "m1", "online": True, "priority": 0,
             "workers": {"w": {"free": 2, "agents": ["codex", "claude"]}}}]


def route(quotas, extra="", **kw):
    r = QuotaRouter(parse_config(POLICY + extra), home_machine="m1")
    return r.route("w", worker_agents=["codex", "claude"], machines=MACHINES, quotas=quotas, now=NOW, **kw)


class ResetView(unittest.TestCase):
    def test_spare_is_left_beyond_even_pace(self):
        rv = reset_view(q(weekly(30.0, 6 * 3600)))
        self.assertAlmostEqual(rv["left_frac"], 6 * 3600 / WEEK_S, places=3)
        self.assertEqual(rv["spare_pct"], round(30.0 - 100 * 6 * 3600 / WEEK_S, 1))

    def test_five_hour_bucket_is_ignored(self):
        self.assertIsNone(reset_view(q(weekly(30.0, 3600, label="5-hour", wm=300))))

    def test_tightest_long_window_binds(self):
        rv = reset_view(q(weekly(80.0, 3600), weekly(20.0, 5 * 86400, label="Weekly · Fable")))
        self.assertEqual(rv["label"], "Weekly · Fable")


class Routing(unittest.TestCase):
    def test_expiring_claude_beats_codex_priority(self):
        dec = route({("default", "codex"): q(weekly(60.0, 5 * 86400)),
                     ("default", "claude"): q(weekly(30.0, 6 * 3600))})
        self.assertEqual(dec.winner["agent"], "claude")
        self.assertEqual(dec.winner["tier"], "expiring")
        self.assertIn("before its reset", dec.reason)

    def test_without_reset_awareness_codex_wins_and_claude_is_held(self):
        dec = route({("default", "codex"): q(weekly(60.0, 5 * 86400)),
                     ("default", "claude"): q(weekly(30.0, 6 * 3600))},
                    extra="\n[routing.reset_aware]\nenabled = false\n")
        self.assertEqual(dec.winner["agent"], "codex")
        claude = next(c for c in dec.candidates if c.agent == "claude")
        self.assertFalse(claude.eligible)

    def test_far_from_reset_keeps_the_full_floors(self):
        dec = route({("default", "codex"): q(weekly(3.0, 5 * 86400)),
                     ("default", "claude"): q(weekly(33.0, 6 * 86400))})
        self.assertIsNone(dec.winner)       # 6 of 7 days left: headroom 40% only shrinks to 34.3%

    def test_floors_shrink_halfway_through_the_week(self):
        dec = route({("default", "codex"): q(weekly(3.0, 5 * 86400)),
                     ("default", "claude"): q(weekly(25.0, int(3.5 * 86400)))})
        self.assertEqual(dec.winner["agent"], "claude")
        claude = next(c for c in dec.candidates if c.agent == "claude")
        self.assertEqual(claude.min_headroom_pct, 20.0)
        self.assertEqual(claude.tier, "primary")    # resets in 3.5 days: not expiring yet

    def test_floor_pct_stops_the_shrink(self):
        dec = route({("default", "codex"): q(weekly(3.0, 5 * 86400)),
                     ("default", "claude"): q(weekly(4.0, 1800))})
        claude = next(c for c in dec.candidates if c.agent == "claude")
        self.assertEqual(claude.min_headroom_pct, 5.0)
        self.assertFalse(claude.eligible)

    def test_small_spare_is_not_promoted(self):
        dec = route({("default", "codex"): q(weekly(60.0, 5 * 86400)),
                     ("default", "claude"): q(weekly(12.0, 20 * 3600))})
        self.assertEqual(dec.winner["agent"], "codex")

    def test_soonest_reset_spends_first(self):
        dec = route({("default", "codex"): q(weekly(50.0, 10 * 3600)),
                     ("default", "claude"): q(weekly(50.0, 3 * 3600))})
        self.assertEqual(dec.winner["agent"], "claude")

    def test_pinned_agent_is_untouched(self):
        dec = route({("default", "codex"): q(weekly(60.0, 5 * 86400)),
                     ("default", "claude"): q(weekly(30.0, 6 * 3600))}, requested_agent="codex")
        self.assertEqual(dec.winner["agent"], "codex")
        self.assertEqual(dec.winner["tier"], "primary")


if __name__ == "__main__":
    unittest.main()
