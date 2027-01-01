"""A home had this pack before, as its own pack `harness`. `db_of_the_pack_harness.sql` is a store that pack wrote, projections
included, with an effect of every kind, an event of every kind of the trigger, and a goal of each `autopilot-*` kind but the fix.
With the built-in pack in its place the goals and questions are the same, and what is open goes on."""
import json
import os
import sqlite3
import tempfile
import unittest

from roci.engine.core import goal_created_event

from .bugs import BUG_PACK
from .world import CORE, LIVE, PR, World, blocked, ticket, unapproved

OLD = os.path.join(CORE, "tests", "fixtures", "db_of_the_pack_harness.sql")
TABLES = ("goals", "jobs", "questions", "effects")
Q = {"mark": "aaa002", "verb": "clear", "label": "Clear the wait"}


def rows(conn, table):
    cur = conn.execute(f"SELECT * FROM {table} ORDER BY id")
    return [dict(zip([d[0] for d in cur.description], r)) for r in cur.fetchall()]


def status(tid, row):
    """`row`, for another ticket: its id is in the words of Autopilot too."""
    return {**json.loads(json.dumps(row).replace("APP-7", tid)), "id": tid}


ASKS = status("APP-2", blocked(Q))
COMMAND = {**status("APP-3", unapproved()), "repo": "my-app"}
FAILED = status("APP-4", ticket("failed", detail="APP-4 stopped: disk full"))


class OldStore(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(self.enterContext(tempfile.TemporaryDirectory()), "roci.db")
        conn = sqlite3.connect(self.path)
        with open(OLD, encoding="utf-8") as f:
            conn.executescript(f.read())
        self.before = {t: rows(conn, t) for t in TABLES}
        self.types = {r[0] for r in conn.execute("SELECT DISTINCT type FROM events")}
        conn.close()
        self.w = World(self, live=LIVE.replace("]", ', "autopilot.gate"]'), table="harness", db=self.path)
        self.w.now = "2026-01-01T12:10:00Z"
        self.w.status(ASKS, COMMAND, FAILED)

    def now(self):
        return {t: rows(self.w.store.conn, t) for t in TABLES}

    def test_it_holds_every_kept_kind(self):
        self.assertLessEqual({"autopilot.start", "autopilot.answer", "autopilot.look", "autopilot.investigate", "autopilot.gate"},
                             {e["kind"] for e in self.before["effects"]})
        self.assertLessEqual({"autopilot.ticket", "autopilot.unfollowed", "autopilot.abandoned", "autopilot.note"}, self.types)
        self.assertLessEqual({"autopilot-ticket", "autopilot-note", "autopilot-stop", "autopilot-investigate"},
                             {g["kind"] for g in self.before["goals"]})
        self.assertEqual({g["pack"] for g in self.before["goals"]} - {"bug"}, {"harness"})

    def test_it_is_read_and_rebuilt_to_the_same_goals_and_questions(self):
        self.assertEqual(self.now(), self.before)
        self.w.store.rebuild()
        self.assertEqual(self.now(), self.before)
        self.w.settle()
        self.assertEqual(self.now(), self.before)

    def test_a_poll_tells_nothing_again(self):
        """The new pack has a trigger of its own name, which goes on where the old one was."""
        n = self.w.store.last_seq()
        self.w.poll(5)
        self.assertEqual((self.w.sent, self.w.store.last_seq()), ([], n))
        self.assertEqual(self.now(), self.before)

    def test_a_tap_and_the_next_changes_go_through(self):
        self.w.poll()
        asks, command = self.w.open()
        self.w.tap(asks)
        self.assertEqual(self.w.calls("answer"), [["answer", "APP-2", "--question", "aaa002", "--via", "roci"]])
        self.w.tap(command)
        command, = self.w.open()
        self.assertIn("Still so when Roci looked just now", command["text"])
        n = len(self.w.sent)
        self.w.status(status("APP-2", ticket("delivered", pr=PR)), COMMAND, FAILED)
        self.w.poll(3)
        self.assertEqual(self.w.titles()[n:], ["APP-2 is delivered"])
        self.w.status(status("APP-3", ticket("delivered", pr=PR)), FAILED)
        self.w.poll(3)
        self.assertEqual(self.w.open(), [])
        self.assertEqual([self.w.goal(q["goal"])[0] for q in (asks, command)], ["done", "done"])
        self.assertEqual(len(self.w.store.list_goals()), len(self.before["goals"]))

    def test_a_goal_it_parked_goes_on_when_it_is_resumed(self):
        parked, = [g["id"] for g in self.before["goals"] if g["state"] == "parked"]
        self.w.resume(parked)
        self.w.status(ASKS, COMMAND, status("APP-4", ticket("running")))
        self.w.poll(2)
        self.assertEqual(self.w.goal(parked), ("open", "following"))
        self.assertEqual(self.w.calls("start"), [])         # Autopilot had picked it up by itself

    def test_a_fix_finds_the_investigation_the_old_pack_made(self):
        """The investigation keeps the name of the pack that made it. "Fix it" comes after the swap."""
        old, = [g for g in self.before["goals"] if g["kind"] == "autopilot-investigate"]
        self.w.packs.append(BUG_PACK)           # the goal above both is one of that pack
        self.w.restart()
        self.w.status(ASKS, COMMAND, FAILED, ticket("blocked", detail="APP-7 needs you: diagnosis", gate="waiting", gate_mark="ddd444",
                                                    result="/run/task/APP-7/result.json"))
        fix = self.w.store.record(goal_created_event(self.w.registry, "autopilot-fix", "Checkout closes the app", parent=old["parent"],
                                                     inputs={"repo": "my-app"}, source="test", ts=self.w.now)).goal
        self.w.settle()
        self.assertEqual(self.w.calls("answer")[0][1:8], ["APP-7", "--question", "ddd444", "--via", "roci", "--gate", "go"])
        self.assertEqual(self.w.goal(fix), ("open", "following"))

    def test_a_pause_of_the_old_name_still_holds(self):
        self.w.pause("harness")
        n = len(self.w.calls())
        self.w.poll(3)
        self.assertEqual(len(self.w.calls()), n)
        self.w.pause("harness", False)
        self.w.poll()
        self.assertEqual(len(self.w.calls()), n + 1)

    def test_an_open_build_of_the_old_workflow_is_followed(self):
        """`harness-build` stays in the home. Its goal at Autopilot is told how its ticket goes, and nobody else's."""
        conn = self.w.store.conn
        conn.execute("UPDATE goals SET state = 'open', step = 'following' WHERE kind = 'harness-build'")
        slot, = self.w.triggers.slots
        found = type(slot.instance)._goals(self.w.ctx.child("t", self.w.registry.pack("autopilot")))
        self.assertEqual([g["kind"] for g in found["APP-1"]], ["harness-build"])
        conn.execute("UPDATE goals SET step = 'run' WHERE kind = 'harness-build'")
        self.assertNotIn("APP-1", type(slot.instance)._goals(self.w.ctx.child("t", self.w.registry.pack("autopilot"))))
        conn.rollback()
