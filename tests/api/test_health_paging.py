"""§ 15: /v1/health cursors, /v1/events order=desc and before, /v1/goals and /v1/questions since."""

import unittest

from roci.cli.client import ClientError

from ._util import T0, ServerCase


class HealthAndPaging(ServerCase):
    def test_health_lists_cursors_without_value(self):
        self.store.cursor_set("linear", "secret-cursor-value", last_poll=T0, fails=2, last_error="timeout")
        cur = self.c.get("/v1/health")["cursors"]
        self.assertEqual(cur, [{"name": "linear", "last_poll": T0, "fails": 2, "last_error": "timeout"}])

    def test_events_newest_first_and_before(self):
        self.drive_to_jobs()
        asc = [e["seq"] for e in self.c.get("/v1/events")["events"]]
        self.assertGreaterEqual(len(asc), 3)
        desc = [e["seq"] for e in self.c.get("/v1/events", order="desc", limit=2)["events"]]
        self.assertEqual(desc, asc[::-1][:2])
        page = [e["seq"] for e in self.c.get("/v1/events", order="desc", before=desc[-1])["events"]]
        self.assertEqual(page, [s for s in asc[::-1] if s < desc[-1]])
        goal = [e["seq"] for e in self.c.get("/v1/events", goal="G-1", order="desc", before=asc[-1])["events"]]
        self.assertTrue(goal and goal == sorted(goal, reverse=True) and max(goal) < asc[-1])
        with self.assertRaises(ClientError):
            self.c.get("/v1/events", order="sideways")

    def test_goals_and_questions_since(self):
        self.c.post("/v1/goals", {"kind": "sample", "title": "Old", "via": "cli"})
        self.clock.advance(60)
        later = self.clock()
        self.c.post("/v1/goals", {"kind": "sample", "title": "New", "via": "cli"})
        goals = self.c.get("/v1/goals", since=later)["goals"]
        self.assertEqual([g["title"] for g in goals], ["New"])
        self.assertEqual(len(self.c.get("/v1/goals")["goals"]), 2)
        self.assertEqual(self.c.get("/v1/questions", since="2999-01-01T00:00:00Z")["questions"], [])


if __name__ == "__main__":
    unittest.main()
