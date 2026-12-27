import os
import sqlite3
import tempfile
import unittest

from roci.model import Event
from roci.store import Store

from ._util import T0, ev, make_goal, make_job, new_store


class AppendTest(unittest.TestCase):
    def setUp(self):
        self.s = new_store(self)

    def test_same_key_twice_stores_one_event_and_returns_same_seq(self):
        a = self.s.append(ev("schedule.fired", {"name": "brief"}, key="sched:brief:1"))
        b = self.s.append(ev("schedule.fired", {"name": "other"}, key="sched:brief:1"))
        self.assertEqual(a, b)
        self.assertEqual(len(self.s.events()), 1)
        self.assertEqual(self.s.get_event(a).body, {"name": "brief"})

    def test_key_dedupe_does_not_fold_again(self):
        g = make_goal(self.s)
        e = ev("job.created", {"step": "build", "worker": "w"}, goal=g, key="G-1:build:job:1")
        j1 = self.s.record(e).job
        j2 = self.s.record(e).job
        self.assertEqual(j1, j2)
        self.assertEqual(len(self.s.list_jobs()), 1)

    def test_ids_come_from_counters(self):
        g1 = make_goal(self.s)
        g2 = make_goal(self.s)
        self.assertEqual((g1, g2), ("G-1", "G-2"))
        self.assertEqual(make_job(self.s, g1), "J-1")
        e = self.s.record(ev("effect.requested", {"kind": "x", "policy": "auto"}, goal=g1))
        self.assertEqual(e.body["effect"], "E-1")
        t = self.s.record(ev("timer.set", {"due": T0, "kind": "k", "ref": "r"}, goal=g1))
        self.assertEqual(t.body["timer"], "T-1")
        s = self.s.record(ev("session.started", {"job": "J-1"}))
        self.assertEqual(s.body["session"], "S-1")
        q = self.s.record(ev("question.asked", {"text": "why?"}, goal=g1))
        self.assertEqual(q.question, "Q-1")

    def test_explicit_id_bumps_counter(self):
        self.s.record(ev("goal.created", {"kind": "k", "workflow": "wf"}, goal="G-7"))
        self.assertEqual(make_goal(self.s), "G-8")

    def test_ts_is_filled_when_missing(self):
        e = self.s.record(Event("schedule.fired", {"name": "x"}, source="test"))
        self.assertRegex(e.ts, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_tick_is_stored_once_per_minute(self):
        a = self.s.append(Event("tick", ts="2026-01-01T00:00:05Z"))
        b = self.s.append(Event("tick", ts="2026-01-01T00:00:55Z"))
        c = self.s.append(Event("tick", ts="2026-01-01T00:01:01Z"))
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)

    def test_refs_fill_goal_and_job(self):
        g = make_goal(self.s)
        j = make_job(self.s, g)
        e = self.s.record(ev("job.progress", {"text": "hi"}, job=j))
        self.assertEqual(e.goal, g)
        q = self.s.record(ev("question.asked", {"text": "which?", "options": [{"id": "A", "label": "a"}]},
                             goal=g, job=j)).question
        t = self.s.record(ev("you.tapped", {"ref": q, "option": "A", "via": "telegram"}))
        self.assertEqual((t.question, t.goal, t.job), (q, g, j))
        said = self.s.record(ev("you.said", {"text": "hey", "via": "cli", "reply_to": g}))
        self.assertEqual(said.goal, g)

    def test_events_filters(self):
        g = make_goal(self.s)
        make_job(self.s, g)
        self.s.append(ev("schedule.fired", {"name": "x"}))
        self.assertEqual([e.type for e in self.s.events(goal=g)], ["goal.created", "job.created"])
        self.assertEqual(len(self.s.events(type=["schedule.fired", "job.created"])), 2)
        self.assertEqual(len(self.s.events(after=1, limit=1)), 1)
        self.assertEqual(self.s.last_seq(), 3)

    def test_file_store_is_wal_and_backup_copies(self):
        with tempfile.TemporaryDirectory() as d:
            s = Store.open(os.path.join(d, "sub", "roci.db"))
            (mode,) = s.conn.execute("PRAGMA journal_mode").fetchone()
            self.assertEqual(mode, "wal")
            make_goal(s)
            out = s.backup(os.path.join(d, "backups", "b.db"))
            s.close()
            c = sqlite3.connect(out)
            self.assertEqual(c.execute("SELECT count(*) FROM goals").fetchone()[0], 1)
            c.close()

    def test_failed_fold_rolls_back_nothing_else(self):
        g = make_goal(self.s)
        e = self.s.record(ev("job.started", {"session": "S-1"}, job="J-99", goal=g))
        self.assertIn("unknown job", e.rejected)
        self.assertIn("_rejected", self.s.get_event(e.seq).body)

    def test_kv_and_cursors(self):
        self.s.kv_set("a", 1)
        self.assertEqual(self.s.kv_get("a"), "1")
        self.s.kv_set("a", None)
        self.assertIsNone(self.s.kv_get("a"))
        with self.assertRaises(ValueError):
            self.s.kv_set("fold:x", 1)
        self.s.cursor_set("linear", "c1", last_poll=T0)
        self.s.cursor_set("linear", fails=2, last_error="boom")
        c = self.s.cursor_get("linear")
        self.assertEqual((c["value"], c["fails"], c["last_error"], c["last_poll"]), ("c1", 2, "boom", T0))


if __name__ == "__main__":
    unittest.main()
