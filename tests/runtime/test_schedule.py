"""The cron matcher and the scheduler: midnight, week boundary, restart, catch-up."""

import unittest
from datetime import datetime, timedelta, timezone

from roci.runtime.schedule import CronError, Scheduler, firings, matches, parse_cron

from ._util import CORE_PACK, NEWS_PACK, SAMPLE, config, registry, store

UTC = timezone.utc
PLUS7 = timezone(timedelta(hours=7))


def at(s, tz=UTC):
    return datetime.fromisoformat(s).replace(tzinfo=tz)


def row(name, cron, **kw):
    return {"name": name, "cron": cron, "goal_kind": "brief", "pack": "core", "_cron": parse_cron(cron), **kw}


class CronTest(unittest.TestCase):
    def test_fields(self):
        c = parse_cron("*/15 8-10 * * 1-5")
        self.assertEqual(sorted(c.minutes), [0, 15, 30, 45])
        self.assertEqual(sorted(c.hours), [8, 9, 10])
        self.assertTrue(matches(c, at("2026-11-23T09:45")))      # Monday
        self.assertFalse(matches(c, at("2026-11-22T09:45")))     # Sunday
        self.assertFalse(matches(c, at("2026-11-23T11:00")))
        self.assertEqual(sorted(parse_cron("5/20 * * * *").minutes), [5, 25, 45])
        self.assertEqual(sorted(parse_cron("0 0 * * 0,7").weekdays), [0])

    def test_bad_cron(self):
        for bad in ("* * * *", "60 * * * *", "* 24 * * *", "* * 0 * *", "5-1 * * * *", "*/0 * * * *", "a * * * *"):
            with self.assertRaises(CronError, msg=bad):
                parse_cron(bad)

    def test_day_of_month_or_week(self):
        c = parse_cron("0 12 1 * 1")        # the 1st, or any Monday
        self.assertTrue(matches(c, at("2026-12-01T12:00")))     # Tuesday the 1st
        self.assertTrue(matches(c, at("2026-11-23T12:00")))     # a Monday
        self.assertFalse(matches(c, at("2026-11-24T12:00")))

    def test_across_midnight(self):
        late, early = row("late", "30 23 * * *"), row("early", "5 0 * * *")
        got = firings([late, early], "2026-11-22T23:29:00Z", "2026-11-22T23:30:00Z", UTC)
        self.assertEqual([(r["name"], m.isoformat()) for r, m in got], [("late", "2026-11-22T23:30:00+00:00")])
        got = firings([late, early], "2026-11-22T23:59:00Z", "2026-11-23T00:05:00Z", UTC)
        self.assertEqual([(r["name"], m.isoformat()) for r, m in got], [("early", "2026-11-23T00:05:00+00:00")])
        # local midnight differs from UTC midnight: 00:05 at +07:00 is 17:05 UTC the day before
        got = firings([early], "2026-11-22T17:04:00Z", "2026-11-22T17:05:00Z", PLUS7)
        self.assertEqual(len(got), 1)

    def test_week_boundary(self):
        sunday_midnight = row("sun", "0 0 * * 0")
        weekend = row("weekend", "0 9 * * 6,0")
        # Saturday 2026-11-21 23:58 -> Sunday 00:02: the Sunday job fires once
        got = firings([sunday_midnight], "2026-11-21T23:58:00Z", "2026-11-22T00:02:00Z", UTC)
        self.assertEqual([m.isoformat() for _, m in got], ["2026-11-22T00:00:00+00:00"])
        self.assertTrue(matches(weekend["_cron"], at("2026-11-21T09:00")))     # Saturday
        self.assertTrue(matches(weekend["_cron"], at("2026-11-22T09:00")))
        self.assertFalse(matches(weekend["_cron"], at("2026-11-23T09:00")))    # Monday
        self.assertFalse(matches(sunday_midnight["_cron"], at("2026-11-29T00:00") - timedelta(days=1)))

    def test_catchup_fires_only_the_latest_and_within_the_window(self):
        r = row("every10", "*/10 * * * *")
        got = firings([r], "2026-11-22T08:00:00Z", "2026-11-22T08:45:00Z", UTC)
        self.assertEqual([m.isoformat() for _, m in got], ["2026-11-22T08:40:00+00:00"])
        daily = row("daily", "30 8 * * *")
        self.assertEqual(firings([daily], "2026-11-22T07:00:00Z", "2026-11-22T10:00:00Z", UTC, 60), [])
        self.assertEqual(len(firings([daily], "2026-11-22T08:00:00Z", "2026-11-22T09:00:00Z", UTC, 60)), 1)

    def test_no_last_checked_counts_only_this_minute(self):
        daily = row("daily", "30 8 * * *")
        self.assertEqual(firings([daily], None, "2026-11-22T08:31:00Z", UTC), [])
        self.assertEqual(len(firings([daily], None, "2026-11-22T08:30:40Z", UTC)), 1)


class SchedulerTest(unittest.TestCase):
    def setUp(self):
        self.reg = registry(SAMPLE, CORE_PACK, NEWS_PACK)
        self.store = store(self)

    def sched(self):
        return Scheduler(self.store, self.reg, config(""), tz=UTC)

    def test_fires_the_core_brief_and_creates_its_goal(self):
        s = self.sched()
        self.assertEqual(s.check("2026-11-22T08:29:10Z"), [])
        created = s.check("2026-11-22T08:30:05Z")
        self.assertEqual(len(created), 1)
        g = self.store.get_goal(created[0])
        self.assertEqual((g["kind"], g["workflow"], g["pack"]), ("brief", "daily-brief", "core"))
        self.assertEqual(g["title"], "daily-brief 2026-11-22")
        self.assertEqual(g["inputs"]["fired_at"], "2026-11-22T08:30Z")
        fired = self.store.events(type="schedule.fired")
        self.assertEqual([e.key for e in fired], ["schedule:core:daily-brief:2026-11-22T08:30Z"])

    def test_a_restart_does_not_fire_the_same_minute_twice(self):
        self.sched().check("2026-11-22T08:30:05Z")
        self.assertEqual(self.sched().check("2026-11-22T08:30:40Z"), [])          # same kv, new process
        self.store.kv_set(Scheduler.CHECKED, None)                                # kv lost: keys still hold
        self.sched().check("2026-11-22T08:30:50Z")
        self.assertEqual(len(self.store.events(type="schedule.fired")), 1)
        self.assertEqual(len(self.store.list_goals(kind="brief")), 1)

    def test_fires_again_the_next_day(self):
        s = self.sched()
        s.check("2026-11-22T08:30:00Z")
        s.check("2026-11-22T23:59:00Z")
        s.check("2026-11-23T08:30:00Z")
        self.assertEqual(len(self.store.list_goals(kind="brief")), 2)

    def test_disabled_schedule_never_fires(self):
        s = self.sched()
        self.assertIn("morning-digest", [r["name"] for r in s.rows])
        self.assertNotIn("morning-digest", [r["name"] for r in s.active_rows()])
        s.check("2026-11-23T07:59:00Z")
        s.check("2026-11-23T08:00:00Z")      # a Monday
        self.assertEqual(self.store.list_goals(kind="digest"), [])

    def test_enabled_digest_gets_sources_from_pack_config(self):
        cfg = config('[pack.news-digest]\nmax_items = 3\n')
        s = Scheduler(self.store, self.reg, cfg, tz=UTC)
        for r in s.rows:
            if r["name"] == "morning-digest":
                r["enabled"] = True
        s.check("2026-11-23T07:59:00Z")
        [gid] = s.check("2026-11-23T08:00:00Z")
        inputs = self.store.get_goal(gid)["inputs"]
        self.assertEqual(inputs["max_items"], 3)
        self.assertTrue(inputs["sources"])

    def test_paused_pack_skips(self):
        self.store.append({"type": "core.paused", "body": {"scope": "core"}, "source": "test"})
        self.sched().check("2026-11-22T08:30:00Z")
        self.assertEqual(self.store.list_goals(kind="brief"), [])

    def test_firing_while_paused_is_skipped_and_not_caught_up_on_resume(self):
        s = self.sched()
        s.check("2026-11-22T08:29:00Z")
        self.store.append({"type": "core.paused", "body": {"scope": "core"}, "source": "test"})
        self.assertEqual(s.check("2026-11-22T08:30:00Z"), [])
        self.store.append({"type": "core.resumed", "body": {"scope": "core"}, "source": "test"})
        self.assertEqual(s.check("2026-11-22T08:31:00Z"), [])       # within catchup_min, still not fired
        self.assertEqual(self.sched().check("2026-11-22T08:45:00Z"), [])
        self.assertEqual(self.store.events(type="schedule.fired"), [])
        self.assertEqual(self.store.list_goals(kind="brief"), [])
        self.assertEqual(len(s.check("2026-11-23T08:30:00Z")), 1)    # the next matching minute fires

    def test_local_time_zone(self):
        s = Scheduler(self.store, self.reg, config(""), tz=PLUS7)
        s.check("2026-11-22T01:29:00Z")
        self.assertEqual(len(s.check("2026-11-22T01:30:00Z")), 1)       # 08:30 at +07:00

    def test_tz_from_config(self):
        s = Scheduler(self.store, self.reg, config('[schedule]\ntz = "UTC"\n'))
        self.assertEqual(s.tz.utcoffset(datetime(2026, 1, 1)), timedelta(0))

    def test_no_tz_follows_the_machine_zone(self):
        s = Scheduler(self.store, self.reg, config(""))
        self.assertIsNone(s.tz)
        self.assertEqual(len(s.check("2026-11-22T00:00:00Z")), 0)


class DstTest(unittest.TestCase):
    def setUp(self):
        try:
            from zoneinfo import ZoneInfo
            self.tz = ZoneInfo("Europe/Berlin")
        except Exception:
            self.skipTest("no tz database")

    def test_daily_cron_keeps_wall_time_across_dst(self):
        r = [row("brief", "30 8 * * *")]
        # 08:30 Berlin is 07:30Z in winter (+01:00) and 06:30Z in summer (+02:00).
        self.assertEqual(len(firings(r, "2026-01-10T07:29Z", "2026-01-10T07:30:00Z", self.tz)), 1)
        self.assertEqual(len(firings(r, "2026-07-10T06:29Z", "2026-07-10T06:30:00Z", self.tz)), 1)
        self.assertEqual(firings(r, "2026-07-10T07:29Z", "2026-07-10T07:30:00Z", self.tz), [])

    def test_repeated_hour_fires_once(self):
        # 2026-10-25: Berlin goes from 03:00 +02:00 back to 02:00 +01:00, so 02:30 happens at
        # 00:30Z and again at 01:30Z.
        r = [row("night", "30 2 * * *")]
        self.assertEqual(len(firings(r, "2026-10-25T00:29Z", "2026-10-25T00:30:00Z", self.tz)), 1)
        self.assertEqual(firings(r, "2026-10-25T01:29Z", "2026-10-25T01:30:00Z", self.tz), [])


    def fired_minutes(self, r, start, minutes):
        out, last = [], None
        t = datetime.fromisoformat(start.replace("Z", "+00:00"))
        for _ in range(minutes):
            now = t.strftime("%Y-%m-%dT%H:%M:%SZ")
            out += [(x["name"], m.strftime("%H:%M")) for x, m in firings(r, last, now, self.tz)]
            last, t = now, t + timedelta(minutes=1)
        return out

    def test_skipped_hour_fires_at_the_first_minute_after_the_gap(self):
        # 2026-03-29: Berlin jumps from 02:00 +01:00 to 03:00 +02:00 at 01:00Z; 02:30 never happens.
        r = [row("night", "30 2 * * *"), row("three", "0 3 * * *"), row("brief", "30 8 * * *")]
        self.assertEqual(self.fired_minutes(r, "2026-03-29T00:00:00Z", 180),
                         [("night", "01:00"), ("three", "01:00")])
        self.assertEqual(self.fired_minutes([r[0]], "2026-03-30T00:00:00Z", 120), [("night", "00:30")])


if __name__ == "__main__":
    unittest.main()
