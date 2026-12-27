"""Triggers: keys stop repeats, a failing trigger is counted and backs off without stopping others."""

import os
import unittest

from roci.runtime.ctx import Ctx
from roci.runtime.triggers import TriggerRunner, backoff_s, cursor_name, next_poll

from ._util import T0, Clock, registry, store, tmpdir, write_pack

PACK = """
name = "trig"
version = "1"

[[trigger]]
name = "repeat"
class = "adapters.trig.Repeat"
interval_s = 60
config = { prefix = "x" }

[[trigger]]
name = "boom"
class = "adapters.trig.Boom"
interval_s = 10

[[trigger]]
name = "nokey"
class = "adapters.trig.NoKey"
interval_s = 30

[[trigger]]
name = "missing"
class = "adapters.trig.Missing"
"""

ADAPTER = '''
class Repeat:
    def __init__(self, config):
        self.config = config
        self.calls = []

    def poll(self, cursor, ctx):
        self.calls.append(cursor)
        p = self.config["prefix"]
        return ([{"type": "linear.mention", "key": p + ":1", "body": {"ticket": "T-1", "text_excerpt": "hi"}},
                 {"type": "linear.mention", "key": p + ":2", "body": {"ticket": "T-2", "text_excerpt": "yo"}}],
                "c" + str(len(self.calls)))


class Boom:
    def poll(self, cursor, ctx):
        raise RuntimeError("upstream 502")


class NoKey:
    def poll(self, cursor, ctx):
        return ([{"type": "linear.mention", "key": "nk:1", "body": {}},
                 {"type": "linear.mention", "body": {}}], "next")
'''


class TriggerTest(unittest.TestCase):
    def setUp(self):
        root = write_pack(os.path.join(tmpdir(self), "trig"),
                          {"pack.toml": PACK, "adapters/trig.py": ADAPTER})
        self.reg = registry(root)
        self.store = store(self)
        self.clock = Clock(T0)
        self.ctx = Ctx(None, self.store, clock=self.clock)
        self.runner = TriggerRunner(self.store, self.reg, self.ctx, clock=self.clock)
        self.slots = {s.name: s for s in self.runner.slots}

    def mentions(self):
        return self.store.events(type="linear.mention")

    def test_same_events_twice_are_added_once(self):
        s = self.slots["repeat"]
        self.assertEqual(self.runner.poll(s, T0), 2)
        self.assertEqual(self.runner.poll(s, "2026-01-01T00:01:00Z"), 0)
        self.assertEqual(len(self.mentions()), 2)
        self.assertEqual({e.source for e in self.mentions()}, {"trigger:repeat"})
        row = self.store.cursor_get(cursor_name("trig", "repeat"))
        self.assertEqual(row["value"], "c2")
        self.assertEqual(s.instance.calls, [None, "c1"])     # the stored cursor goes back in
        self.assertEqual(row["fails"], 0)

    def test_a_failing_trigger_does_not_stop_the_others_and_shows_in_cursors(self):
        out = self.runner.run_due(T0)
        self.assertEqual(out[cursor_name("trig", "repeat")], 2)
        self.assertEqual(out[cursor_name("trig", "boom")], 0)
        boom = self.store.cursor_get(cursor_name("trig", "boom"))
        self.assertEqual(boom["fails"], 1)
        self.assertIn("upstream 502", boom["last_error"])
        self.assertIsNone(boom["value"])
        # the trigger that failed to load is visible too and is never polled
        missing = self.store.cursor_get(cursor_name("trig", "missing"))
        self.assertGreaterEqual(missing["fails"], 1)
        self.assertIn("Missing", missing["last_error"])
        self.assertNotIn(cursor_name("trig", "missing"), out)

    def test_backoff_after_failures(self):
        s = self.slots["boom"]
        self.runner.poll(s, T0)
        self.assertFalse(self.runner.due(s, "2026-01-01T00:00:19Z"))     # 10 s * 2^1
        self.assertTrue(self.runner.due(s, "2026-01-01T00:00:20Z"))
        self.runner.poll(s, "2026-01-01T00:00:20Z")
        self.assertFalse(self.runner.due(s, "2026-01-01T00:00:59Z"))     # 10 s * 2^2 = 40 s
        self.assertTrue(self.runner.due(s, "2026-01-01T00:01:00Z"))
        self.assertEqual(self.store.cursor_get(s.cursor)["fails"], 2)
        self.assertEqual(backoff_s(10, 30, 3600), 3600)
        self.assertEqual(backoff_s(10, 0, 3600), 10)

    def test_success_clears_fails(self):
        s = self.slots["repeat"]
        self.store.cursor_set(s.cursor, "c0", last_poll=T0, fails=3, last_error="old")
        self.runner.poll(s, "2026-01-01T01:00:00Z")
        row = self.store.cursor_get(s.cursor)
        self.assertEqual((row["fails"], row["last_error"]), (0, ""))

    def test_event_without_key_is_a_failure_and_the_cursor_stays(self):
        s = self.slots["nokey"]
        self.runner.poll(s, T0)
        row = self.store.cursor_get(s.cursor)
        self.assertEqual(row["fails"], 1)
        self.assertIsNone(row["value"])
        self.assertIn("without a type or key", row["last_error"])
        self.assertEqual(len(self.mentions()), 1)                       # the keyed one is in
        self.runner.poll(s, "2026-01-01T00:05:00Z")
        self.assertEqual(len(self.mentions()), 1)

    def test_next_poll_is_pure(self):
        self.assertEqual(next_poll(None, 60, T0, 3600), T0)
        self.assertEqual(next_poll({"last_poll": T0, "fails": 0}, 60, "x", 3600), "2026-01-01T00:01:00Z")

    def test_threads_start_and_stop(self):
        self.runner.start()
        self.runner.stop(timeout=5)
        for s in self.runner.slots:
            self.assertFalse(s.thread and s.thread.is_alive())

    def test_error_text_is_scrubbed(self):
        class Leaky:
            name = "leaky"

            def poll(self, cursor, ctx):
                raise RuntimeError("auth failed for " + ctx.secret("svc"))

        ctx = Ctx(None, self.store, clock=self.clock, secret_fn=lambda n: "s3cr3t-value-123")
        from roci.runtime.triggers import Slot
        slot = Slot(pack="trig", name="leaky", interval_s=60, config={}, instance=Leaky())
        TriggerRunner(self.store, self.reg, ctx, clock=self.clock, slots=[slot]).poll(slot, T0)
        err = self.store.cursor_get(slot.cursor)["last_error"]
        self.assertNotIn("s3cr3t-value-123", err)
        self.assertIn("[secret]", err)


if __name__ == "__main__":
    unittest.main()
