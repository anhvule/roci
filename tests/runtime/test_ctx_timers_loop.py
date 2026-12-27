"""ctx (§ 8), the timer helpers and the core loop."""

import io
import logging
import threading
import time
import unittest
import urllib.error

from roci.engine.core import Core, goal_created_event
from roci.runtime import timers
from roci.runtime.ctx import Ctx, Scrubber, pack_config
from roci.runtime.loop import CoreLoop

from ._util import CORE_PACK, NEWS_PACK, SAMPLE, T0, Clock, config, registry, store


class FakeResp(io.BytesIO):
    status = 200
    headers = {"Content-Type": "application/json"}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class CtxTest(unittest.TestCase):
    def test_secret_is_scrubbed_from_logs(self):
        buf = io.StringIO()
        log = logging.getLogger("roci.test.ctx")
        h = logging.StreamHandler(buf)
        log.addHandler(h)
        self.addCleanup(log.removeHandler, h)
        ctx = Ctx(None, None, logger=log, secret_fn=lambda name: "tok-abcdef-123456")
        self.assertEqual(ctx.secret("svc"), "tok-abcdef-123456")
        ctx.log.warning("calling with %s", "tok-abcdef-123456")
        self.assertIn("[secret]", buf.getvalue())
        self.assertNotIn("tok-abcdef-123456", buf.getvalue())

    def test_scrubber_catches_token_shapes(self):
        s = Scrubber()
        for raw in ("123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsawQ",
                    "ghp_" + "a" * 36, "xoxb-1234567890-abcdefghij",
                    "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----",
                    "Bearer abcdefghijklmnopqrstuvwxyz"):
            self.assertNotIn(raw, s(f"x {raw} y"), raw)

    def test_run_takes_a_list_only(self):
        calls = []

        def runner(argv, **kw):
            calls.append((argv, kw))
            return type("P", (), {"returncode": 0, "stdout": "ok\n", "stderr": ""})()

        ctx = Ctx(None, None, runner=runner)
        r = ctx.run(["echo", "hi"])
        self.assertTrue(r.ok)
        self.assertEqual(calls[0][0], ["echo", "hi"])
        self.assertNotIn("shell", calls[0][1])
        for bad in ("echo hi", [], ["echo", 1]):
            with self.assertRaises(ValueError):
                ctx.run(bad)

    def test_http_json_and_error_status(self):
        seen = []

        def opener(req, timeout):
            seen.append((req.get_method(), req.full_url, req.data, dict(req.header_items())))
            if "fail" in req.full_url:
                raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, io.BytesIO(b'{"error":1}'))
            return FakeResp(b'{"a": 1}')

        ctx = Ctx(None, None, opener=opener)
        r = ctx.http("post", "https://example.org/x", json={"q": 1})
        self.assertEqual((r.status, r.json()), (200, {"a": 1}))
        self.assertEqual(seen[0][0], "POST")
        self.assertEqual(seen[0][2], b'{"q": 1}')
        r = ctx.http("GET", "https://example.org/fail")
        self.assertEqual((r.status, r.ok, r.json()), (404, False, {"error": 1}))
        with self.assertRaises(ValueError):
            ctx.http("GET", "file:///etc/hosts")

    def test_state_is_read_only(self):
        st = store(self)
        ctx = Ctx(None, st)
        self.assertEqual(ctx.state.list_goals(), [])
        for name in ("append", "record", "kv_set", "cursor_set", "conn", "tx"):
            with self.assertRaises(AttributeError):
                getattr(ctx.state, name)

    def test_now_and_pack_config(self):
        reg = registry(NEWS_PACK)
        cfg = config('[pack.news-digest]\nmax_items = 2\n')
        ctx = Ctx(cfg, None, clock=Clock("2026-02-02T00:00:00Z")).child("trigger:x", reg.pack("news-digest"))
        self.assertEqual(ctx.now, "2026-02-02T00:00:00Z")
        self.assertEqual(ctx.pack_config["max_items"], 2)
        self.assertTrue(ctx.pack_config["sources"])
        self.assertEqual(pack_config(None, None), {})


class TimersTest(unittest.TestCase):
    def test_fire_due_and_next(self):
        st = store(self)
        reg = registry(SAMPLE)
        core = Core(st, reg)
        st.record(goal_created_event(reg, "sample", "demo", inputs={"count": 1, "parts": ["a"]}, ts=T0))
        core.step(T0)                                       # the wait step sets a 1 h timer
        self.assertEqual(timers.seconds_until_next(st, T0), 3600)
        self.assertEqual(timers.fire_due(st, "2026-01-01T00:59:59Z"), 0)
        self.assertEqual(timers.fire_due(st, "2026-01-01T01:00:00Z"), 1)
        self.assertEqual(timers.fire_due(st, "2026-01-01T01:00:00Z"), 0)
        self.assertIsNone(timers.seconds_until_next(st, T0))
        self.assertEqual(timers.next_due([{"due": "2026-01-02T00:00:00Z"}, {"due": "2026-01-01T05:00:00Z"},
                                          {"due": "2026-01-01T01:00:00Z", "fired": True}]),
                         "2026-01-01T05:00:00Z")


class LoopTest(unittest.TestCase):
    def setUp(self):
        self.st = store(self)
        self.reg = registry(SAMPLE, CORE_PACK)
        self.core = Core(self.st, self.reg)
        self.clock = Clock(T0)
        self.calls = []
        self.loop = CoreLoop(self.st, self.core, clock=self.clock, interval_s=30, poll_s=0.01,
                             after_step=[self.calls.append])

    def test_tick_at_most_once_a_minute(self):
        self.loop.run_once("2026-01-01T00:00:00Z")
        self.loop.run_once("2026-01-01T00:00:30Z")
        self.loop.run_once("2026-01-01T00:01:05Z")
        self.assertEqual(len(self.st.events(type="tick")), 2)
        self.assertEqual(len(self.calls), 3)

    def test_step_applies_new_goal_and_timer_fires(self):
        self.st.record(goal_created_event(self.reg, "sample", "demo", inputs={"count": 1, "parts": ["a"]}, ts=T0))
        self.assertTrue(self.loop.pending())
        self.loop.run_once(T0)
        self.assertFalse(self.loop.pending())
        self.assertEqual(self.loop.wait_s(T0), 30)
        self.assertEqual(self.loop.wait_s("2026-01-01T00:59:50Z"), 10)      # wakes for the timer
        self.loop.run_once("2026-01-01T01:00:00Z")
        self.assertEqual(self.st.get_goal("G-1")["state"], "parked")

    def test_after_step_events_are_folded_in_the_same_round(self):
        def add_goal(now):
            if not self.st.list_goals():
                self.st.record(goal_created_event(self.reg, "brief", "b", ts=now))

        loop = CoreLoop(self.st, self.core, clock=self.clock, after_step=[add_goal])
        loop.run_once(T0)
        self.assertEqual(len(self.st.list_jobs(goal="G-1")), 1)

    def test_a_broken_callback_does_not_stop_the_loop(self):
        def broken(now):
            raise RuntimeError("nope")

        loop = CoreLoop(self.st, self.core, clock=self.clock, after_step=[broken, self.calls.append])
        loop.run_once(T0)
        self.assertEqual(len(self.calls), 1)
        self.assertIn("nope", loop.last_error)

    def test_sleep_clock_jump_defers_lease_expiry_until_wake_grace_ends(self):
        from roci.model import Event
        fake_mono = [100.0]
        loop = CoreLoop(self.st, self.core, clock=self.clock, interval_s=30, poll_s=0.01,
                        wake_grace_s=180, sleep_jump_s=90, mono=lambda: fake_mono[0])
        gid = self.st.record(goal_created_event(self.reg, "brief", "b", ts=T0)).goal
        loop.run_once(T0)
        jid = self.st.list_jobs(goal=gid)[0]["id"]
        self.st.record(Event("job.leased", {"runner": "r1", "machine": "m1", "until": "2026-01-01T00:01:30Z"},
                             source="runner:m1", job=jid, ts=T0))
        self.st.record(Event("job.started", {"session": None}, source="runner:m1", job=jid, ts=T0))
        # Simulate 30 min host sleep: wall clock jumps 1800s while monotonic time pauses (+5s).
        fake_mono[0] = 105.0
        loop.run_once("2026-01-01T00:30:00Z")
        self.assertEqual(self.st.get_job(jid)["state"], "running", "lease expiry deferred during wake grace")
        # Still inside the 180s wake grace window: still running.
        fake_mono[0] = 225.0
        loop.run_once("2026-01-01T00:32:00Z")
        self.assertEqual(self.st.get_job(jid)["state"], "running")
        # Once wake grace passes without a heartbeat, the dead lease is reaped.
        fake_mono[0] = 290.0
        loop.run_once("2026-01-01T00:33:05Z")
        self.assertTrue(any(e.job == jid for e in self.st.events(type="job.lost")))

    def test_thread_wakes_on_new_events_and_stops(self):
        self.clock.now = T0
        self.loop.start()
        try:
            self.assertTrue(self.loop.alive)
            self.st.record(goal_created_event(self.reg, "brief", "b", ts=T0))
            deadline = time.time() + 5
            while time.time() < deadline and not self.st.list_jobs():
                time.sleep(0.02)
            self.assertEqual(len(self.st.list_jobs()), 1)
        finally:
            self.loop.stop(timeout=5)
        self.assertFalse(self.loop.alive)
        self.assertNotIn("roci-core-loop", [t.name for t in threading.enumerate()])


if __name__ == "__main__":
    unittest.main()
