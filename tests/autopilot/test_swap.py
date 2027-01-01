"""A home swaps its own pack `harness` for the built-in pack, by the steps in `packs/autopilot/NOTES.md`. The store was written by
that pack with goals in flight. What the home alone needs is in a small pack of its own, `tests/fixtures/pack_home_builds`."""
import json
import os
import sqlite3
import tempfile
import unittest

from roci.cli import doctor
from roci.config import parse_config

from .bugs import BUG, BUG_PACK, JIRA_PACK, LIVE, SHOP, gate
from .world import CORE, PACK, PR, Q1, RELEASE, World, asks, blocked, ticket, unapproved

FIXTURES = os.path.join(CORE, "tests", "fixtures")
STORE, SMALL = os.path.join(FIXTURES, "db_of_the_pack_harness_in_flight.sql"), os.path.join(FIXTURES, "pack_home_builds")
TABLES = ("goals", "jobs", "questions", "effects")
OLD_SHOP = SHOP.replace("[pack.autopilot.", "[pack.harness.")          # the tables of the home's config stay under the old name
# what Autopilot said at the last poll of the old pack
WORKS, CHOOSES, COMMAND, BUG_RUNS, PICKED = (ticket("running", "APP-20"), {**asks(RELEASE), "id": "APP-21"}, unapproved(id="APP-22"),
                                             ticket("running"), {**blocked(Q1), "id": "APP-23"})


def rows(store):
    out = {}
    for table in TABLES:
        cur = store.conn.execute(f"SELECT * FROM {table} ORDER BY id")
        out[table] = [dict(zip([d[0] for d in cur.description], r)) for r in cur.fetchall()]
    return out


class Swap(unittest.TestCase):
    def setUp(self):
        path = os.path.join(self.enterContext(tempfile.TemporaryDirectory()), "roci.db")
        conn = sqlite3.connect(path)
        with open(STORE, encoding="utf-8") as f:
            conn.executescript(f.read())
        conn.close()
        self.w = World(self, live=LIVE, table="harness", config=OLD_SHOP + BUG, packs=[BUG_PACK, JIRA_PACK, SMALL], db=path)
        self.w.now = "2026-01-01T12:03:00Z"
        self.w.status(WORKS, CHOOSES, COMMAND, BUG_RUNS, PICKED)
        self.before = rows(self.w.store)
        self.goal = {json.loads(g["inputs"]).get("ticket") or json.loads(g["facts"]).get("ticket"): g["id"] for g in self.before["goals"]
                     if g["pack"] == "harness"}

    def test_every_goal_and_question_is_as_before(self):
        w = self.w
        self.assertEqual({t: w.goal(g) for t, g in self.goal.items()}, {
            "APP-20": ("open", "following"), "APP-21": ("waiting_you", "following"), "APP-22": ("waiting_you", "following"),
            "APP-7": ("open", "following"), "APP-23": ("waiting_you", "following")})
        self.assertEqual([w.store.get_goal(self.goal[t])["kind"] for t in ("APP-20", "APP-7", "APP-23")],
                         ["harness-build", "autopilot-investigate", "autopilot-ticket"])
        w.store.rebuild()
        w.settle()
        self.assertEqual(rows(w.store), self.before)
        w.poll(3)
        self.assertEqual((rows(w.store), w.sent), (self.before, []))

    def test_taps_and_changes_go_through(self):
        w = self.w
        w.poll()
        card = {q["goal"]: q for q in w.open()}
        w.tap(card[self.goal["APP-21"]], option="2")
        w.tap(card[self.goal["APP-23"]])
        self.assertEqual(w.calls("answer"), [["answer", "APP-21", "--question", "eee555", "--via", "roci", "--choice", "2"],
                                             ["answer", "APP-23", "--question", "aaa111", "--via", "roci"]])
        w.tap(card[self.goal["APP-22"]])
        self.assertIn("Still so when Roci looked just now", w.open()[-1]["text"])
        w.status(*[ticket("delivered", t, pr=PR) for t in ("APP-20", "APP-21", "APP-22", "APP-23")], gate())
        w.poll(3)
        self.assertEqual(w.goal(self.goal["APP-7"]), ("open", "report"))
        for t in ("APP-20", "APP-21", "APP-22", "APP-23"):
            self.assertEqual((t, w.goal(self.goal[t])[0]), (t, "done"))
        self.assertEqual(len(w.store.list_goals()), len(self.before["goals"]))       # nobody got a second goal
        self.assertEqual((w.open(), w.calls("start")), ([], []))

    def test_the_homes_own_workflow_still_asks_autopilot(self):
        """And the worker of the project that the home builds itself is the small pack's."""
        from roci.engine.core import goal_created_event
        w, made = self.w, {}
        for repo, t in (("my-app", "APP-30"), ("site", "12")):
            made[repo] = w.store.record(goal_created_event(w.registry, "harness-build", t, inputs={"ticket": t, "repo": repo}, source="test",
                                                           actor="you", ts=w.now)).goal
            w.settle()
        self.assertEqual((w.goal(made["my-app"]), w.calls("start")), (("open", "following"), [["start", "APP-30"]]))
        self.assertEqual([j["worker"] for j in w.store.list_jobs(goal=made["site"])], ["build-site"])


class TheConfigOfTheHome(unittest.TestCase):
    """The old pack held the path to Autopilot in its own `pack.toml`. That file is no longer read, so the config has to say it."""

    def line(self, path):
        cfg = parse_config(f'state_dir = "/nowhere"\n[packs]\npaths = {[os.path.join(CORE, "packs", "core"), JIRA_PACK, BUG_PACK, PACK, SMALL]!r}\n'
                           + (f'[pack.harness]\nautopilot = "{path}"\n' if path else "") + OLD_SHOP + BUG)

        class Nobody:
            url = "http://127.0.0.1:1"

            def get(self, path):
                raise RuntimeError("no core runs")
        got = doctor.run_doctor(cfg, client=Nobody(), run=lambda argv, timeout=60: (127, ""))
        line, = [x for x in got.lines if "pack autopilot" in x]
        return line

    def test_it_stays_under_the_old_name_with_the_path_in_it(self):
        self.assertTrue(self.line(__file__).startswith("ok"))

    def test_without_the_path_the_doctor_says_what_to_set(self):
        line = self.line("")
        self.assertTrue(line.startswith("FAIL"), line)
        self.assertIn("set `autopilot = ", line)


if __name__ == "__main__":
    unittest.main()
