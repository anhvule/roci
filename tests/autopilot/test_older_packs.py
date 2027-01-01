"""Goals that the pack made before it read what Autopilot has added to its status since. Each store in `tests/fixtures` was written
by the home's pack `harness` as it was then, with example names, and is opened here by the built-in pack: what the old one could not
say is said now, and nothing is said twice. What a store of the newest pack of the home does is in `test_old_store.py`."""
import os
import sqlite3
import tempfile
import unittest

from .world import CORE, OPEN_END, PR, Q1, World, asks, blocked, request, ticket, unapproved


class OlderPacks(unittest.TestCase):
    def open(self, name, now, *tickets, **status):
        """The store `name` after a swap, at the time its last poll was, with Autopilot's status as it was then."""
        path = os.path.join(self.enterContext(tempfile.TemporaryDirectory()), "roci.db")
        conn = sqlite3.connect(path)
        with open(os.path.join(CORE, "tests", "fixtures", name), encoding="utf-8") as f:
            conn.executescript(f.read())
        conn.close()
        w = World(self, table="harness", db=path)
        w.now = now
        w.status(*tickets, **status)
        return w

    def goals(self, w):
        return [(g["id"], g["pack"], g["state"]) for g in w.store.list_goals()]

    def test_what_happened_and_the_command(self):
        """One goal has a card with a button, and the other was told "needs you" with nothing to tap."""
        w = self.open("db_of_the_pack_harness_before_0_7_109.sql", "2026-01-01T12:02:30Z",
                      blocked({**Q1, "means": "The run goes on."}, happened="is the copy right?"), unapproved(id="APP-8"))
        self.assertEqual(self.goals(w), [("G-1", "harness", "waiting_you"), ("G-2", "harness", "open")])
        card, = w.open()
        w.poll(3)
        self.assertEqual([(q["goal"], q["id"] == card["id"]) for q in w.open()], [("G-1", True), ("G-2", False)])
        self.assertEqual(w.open()[1]["options"][0]["label"], "I ran it, look again")
        w.tap(card)
        self.assertEqual(w.calls("answer"), [["answer", "APP-7", "--question", "aaa111", "--via", "roci"]])
        w.status(ticket("delivered", pr=PR), ticket("delivered", "APP-8", pr=PR))
        w.poll(2)
        self.assertEqual(self.goals(w), [("G-1", "harness", "done"), ("G-2", "harness", "done")])

    def test_a_question_without_a_button(self):
        """It was told as "still blocked", because that pack did not know the question."""
        w = self.open("db_of_the_pack_harness_before_blocking_question.sql", "2026-01-01T12:13:30Z", asks(OPEN_END))
        self.assertEqual((self.goals(w), w.open()), ([("G-1", "harness", "open")], []))
        w.poll(2)
        q, = w.open()
        self.assertEqual((q["goal"], q["options"]), ("G-1", []))
        self.assertIn(OPEN_END["text"], q["text"])
        w.write(q, "release/3.0")
        self.assertEqual([a[-1] for a in w.calls("answer")], ["--words=release/3.0"])

    def test_a_request_that_waits_for_a_loop(self):
        """Its ticket was reset and asked for again while no loop ran, and that pack said nothing of the loop."""
        w = self.open("db_of_the_pack_harness_before_waits_for_loop.sql", "2026-01-01T12:03:00Z",
                      requests=[request(waits_for_loop=True)], looping=False)
        self.assertEqual(self.goals(w), [("G-1", "harness", "open")])
        w.poll(3)
        self.assertEqual(w.titles(), ["APP-7 waits, and no Autopilot loop runs"])
        w.status(ticket("delivered", pr=PR), looping=True)
        w.poll(2)
        self.assertEqual((w.titles()[1:], self.goals(w)), (["APP-7 is delivered"], [("G-1", "harness", "done")]))
        self.assertEqual(w.calls("start"), [])              # it was never this pack that asked


if __name__ == "__main__":
    unittest.main()
