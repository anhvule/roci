"""`[[idle_ask]]`: one "End <session>?" for an idle finished session; End closes, Keep waits (runtime/idle.py)."""

import unittest

from roci.engine.core import Core, goal_created_event
from roci.model import Event
from roci.packs import load_packs
from roci.runtime import idle as I

from ._util import CORE_PACK, Clock, store as new_store, tmpdir, write_pack

PACK = """
name = "desk"
version = "1"
space = "shared"

[[idle_ask]]
worker = "sess"
days = 10
end_kind = "end_sess"
"""
WORKER = 'name = "sess"\nbackend = "fake"\nlive = true\n'
FLOW = """
name = "work"
handles = ["work"]
start = "run"

[step.run]
type = "job"
worker = "sess"
on.ok = "end.done"
on.partial = "end.done"
on.failed = "end.done"
on.lost = "end.done"
"""
END = """
name = "end-sess"
handles = ["end_sess"]
start = "close"

[step.close]
type = "job"
worker = "sess"
mode = "cleanup"
inputs = { jobs = "{goal.inputs.jobs}" }
on.ok = "end.done"
on.partial = "end.done"
on.failed = "end.parked"
on.lost = "end.parked"
"""


def day(n, h=0):
    return f"2026-01-{1 + n:02d}T{h:02d}:00:00Z"


class IdleTest(unittest.TestCase):
    def setUp(self):
        root = write_pack(tmpdir(self) + "/desk", {"pack.toml": PACK, "workers/sess.toml": WORKER,
                                                   "workflows/work.toml": FLOW, "workflows/end.toml": END})
        self.reg = load_packs([CORE_PACK, root])
        self.store = new_store(self)
        self.clock = Clock(day(0))
        self.core = Core(self.store, self.reg)
        self.idle = I.IdleAsk(self.store, self.reg, clock=self.clock)
        g = self.store.record(goal_created_event(self.reg, "work", "spec the earn tab", ts=day(0))).goal
        self.core.step(day(0))
        [self.job] = self.store.list_jobs(goal=g)
        jid = self.job["id"]
        for t, b in (("job.leased", {"runner": "r", "until": day(0, 1)}),):
            self.ev(t, b, job=jid)
        s = self.ev("session.started", {"job": jid, "attempt": 1, "machine": "m", "backend": "fake",
                                        "terminal_name": "roci-g1-sess", "title": "J-1 spec the earn tab",
                                        "status": "starting", "turn": 0}, job=jid)
        self.sid = s.body["session"]
        self.ev("job.started", {"session": self.sid}, job=jid)
        self.ev("job.result", {"verdict": "ok", "summary": "done"}, job=jid)
        self.ev("session.status", {"session": self.sid, "status": "idle", "turn": 3}, job=jid)
        self.core.step(day(0))

    def ev(self, type_, body, **kw):
        return self.store.record(Event(type_, body, source="test", ts=self.clock(), **kw))

    def go(self, d):
        self.clock.now = day(d)
        n = self.idle.run(self.clock(), force=True)
        self.core.step(self.clock())
        return n

    def open_q(self):
        return [q for q in self.store.list_questions(state="open") if "idle" in (q.get("tags") or [])]

    def test_nothing_before_ten_days(self):
        self.assertEqual(self.go(9), 0)
        self.assertEqual(self.open_q(), [])

    def test_one_question_after_ten_days_and_never_twice(self):
        self.assertEqual(self.go(10), 1)
        [q] = self.open_q()
        self.assertEqual(q["text"], "End J-1 spec the earn tab?")
        self.assertEqual([o["id"] for o in q["options"]], ["end", "keep"])
        self.assertIsNone(q["job"])
        self.assertEqual(self.go(11), 0)
        self.assertEqual(len(self.open_q()), 1)

    def test_keep_asks_again_after_another_ten_days(self):
        self.go(10)
        [q] = self.open_q()
        self.ev("you.tapped", {"ref": q["id"], "option": "keep", "via": "telegram"}, actor="owner")
        self.assertEqual(self.go(11), 0)
        self.assertEqual(self.go(20), 0, "nine days after Keep")
        self.assertEqual(self.go(21), 1)
        self.assertEqual(len(self.store.list_goals(kind="end_sess")), 0)

    def test_end_starts_the_close_goal_with_the_job(self):
        self.go(10)
        [q] = self.open_q()
        self.ev("you.tapped", {"ref": q["id"], "option": "end", "via": "telegram"}, actor="owner")
        self.go(10)
        [g] = self.store.list_goals(kind="end_sess")
        self.assertEqual(g["inputs"], {"jobs": [self.job["id"]]})
        [cj] = self.store.list_jobs(goal=g["id"])
        self.assertEqual((cj["mode"], cj["worker"], cj["inputs"]), ("cleanup", "sess", {"jobs": [self.job["id"]]}))
        self.assertEqual(self.go(40), 0, "never asked again once ended")

    def test_activity_resets_the_clock_and_a_busy_or_closed_session_is_skipped(self):
        self.clock.now = day(5)
        self.ev("session.status", {"session": self.sid, "status": "working", "turn": 4}, job=self.job["id"])
        self.assertEqual(self.go(10), 0, "working")
        self.clock.now = day(6)
        self.ev("session.status", {"session": self.sid, "status": "idle", "turn": 5}, job=self.job["id"])
        self.assertEqual(self.go(15), 0, "idle since day 6")
        self.assertEqual(self.go(16), 1)

    def test_a_status_re_reported_with_the_same_turn_is_not_activity(self):
        for d in (3, 6, 9):
            self.clock.now = day(d)
            self.ev("session.status", {"session": self.sid, "status": "done", "turn": 3}, job=self.job["id"])
            self.clock.now = day(d, 1)
            self.ev("session.status", {"session": self.sid, "status": "idle", "turn": 3}, job=self.job["id"])
        self.assertEqual(self.go(10), 1, "idle since day 0: only the turn moving counts")

    def test_a_stale_end_closes_nothing_and_asks_again_later(self):
        self.go(10)
        [q] = self.open_q()
        self.clock.now = day(11)
        self.ev("session.status", {"session": self.sid, "status": "working", "turn": 4}, job=self.job["id"])
        self.ev("session.status", {"session": self.sid, "status": "idle", "turn": 5}, job=self.job["id"])
        self.ev("you.tapped", {"ref": q["id"], "option": "end", "via": "telegram"}, actor="owner")
        self.go(12)
        self.assertEqual(self.store.list_goals(kind="end_sess"), [], "used after the question: no close")
        self.assertEqual(self.go(20), 0)
        self.assertEqual(self.go(21), 1, "asked again after ten more idle days")

    def test_a_closed_session_gets_no_question(self):
        self.ev("session.closed", {"session": self.sid, "reason": "gone"}, job=self.job["id"])
        self.assertEqual(self.go(30), 0)

    def test_throttled_without_force(self):
        self.clock.now = day(10)
        self.assertEqual(self.idle.run(day(10)), 1)
        self.assertEqual(self.idle.run(day(10)), 0)

    def test_due_is_pure(self):
        self.assertTrue(I.due(day(10), day(0), None, 10))
        self.assertFalse(I.due(day(10), day(0), day(5), 10))
        self.assertFalse(I.due(day(10), "", None, 10))


if __name__ == "__main__":
    unittest.main()
