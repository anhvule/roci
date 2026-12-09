"""Goal rows carry their workflow's `announce` text (the board shows it on the goal card)."""

import unittest

from ._util import ServerCase


class AnnounceTest(ServerCase):
    def test_goal_rows_carry_the_announce_text(self):
        self.reg.workflow("sample-flow").announce = "Waits for {goal.links.pr}; Stop only takes it off the board."
        r = self.c.post("/v1/goals", {"kind": "sample", "title": "Adopted", "via": "cli",
                                      "inputs": {"count": 1, "parts": ["a"]},
                                      "links": {"pr": "https://git.example/o/r/pull/3"}})
        self.step()
        want = "Waits for https://git.example/o/r/pull/3; Stop only takes it off the board."
        self.assertEqual(self.c.get(f"/v1/goals/{r['goal']}")["goal"]["announce"], want)
        listed = {g["id"]: g for g in self.c.get("/v1/goals")["goals"]}
        self.assertEqual(listed[r["goal"]]["announce"], want)
        now = {g["id"]: g for g in self.c.get("/v1/now")["goals"]}
        self.assertEqual(now[r["goal"]]["announce"], want)
        wf = next(w for w in self.c.get("/v1/workflows")["workflows"] if w["name"] == "sample-flow")
        self.assertEqual(wf["announce"], self.reg.workflow("sample-flow").announce)
        self.assertTrue(wf["manager"])

    def test_a_finished_goal_shows_no_announce(self):
        self.reg.workflow("sample-flow").announce = "Waits for the merge."
        r = self.c.post("/v1/goals", {"kind": "sample", "title": "Adopted", "via": "cli",
                                      "inputs": {"count": 1, "parts": ["a"]}})
        self.c.post(f"/v1/goals/{r['goal']}/stop", {"via": "cli"})
        self.assertNotIn("announce", self.c.get(f"/v1/goals/{r['goal']}")["goal"])

    def test_no_text_no_field(self):
        r = self.c.post("/v1/goals", {"kind": "sample", "title": "Plain", "via": "cli",
                                      "inputs": {"count": 1, "parts": ["a"]}})
        self.assertNotIn("announce", self.c.get(f"/v1/goals/{r['goal']}")["goal"])


if __name__ == "__main__":
    unittest.main()
