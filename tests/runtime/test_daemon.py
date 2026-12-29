"""The daemon: starts and stops cleanly with the sample pack, services, SIGTERM, the brief end to end."""

import contextlib
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import unittest

from roci import daemon as daemon_mod
from roci.daemon import Daemon, main
from roci.store import Store

from ._util import CORE, CORE_PACK, NEWS_PACK, SAMPLE, Clock, config, tmpdir


class Svc:
    def __init__(self, fail=False, required=False):
        self.events, self.fail, self.required = [], fail, required

    def start(self):
        self.events.append("start")
        if self.fail:
            raise RuntimeError("cannot start")

    def stop(self):
        self.events.append("stop")


class FakeTelegram:
    kind = "telegram.send"

    def __init__(self):
        self.sent = []

    def describe(self, payload, ctx):
        return {"target": "the owner", "draft": payload.get("text", "")}

    def send(self, payload, ctx):
        self.sent.append(payload)
        return {"msg_id": len(self.sent)}


def cfg_text(state, packs, live=()):
    lines = ['machine = "test"', f'state_dir = "{state}"', "[api]", "port = 0",
             "[packs]", "paths = [" + ", ".join(f'"{p}"' for p in packs) + "]",
             "[effects]", "live = [" + ", ".join(f'"{k}"' for k in live) + "]"]
    return "\n".join(lines) + "\n"


class DaemonTest(unittest.TestCase):
    def make(self, packs=(SAMPLE,), live=(), **kw):
        state = tmpdir(self)
        cfg = config(cfg_text(state, packs, live))
        d = Daemon(cfg, service_modules=(), factories=[], **kw)
        self.addCleanup(d.store.close)
        return d

    def test_starts_and_stops_cleanly_with_the_sample_pack(self):
        d = self.make()
        svc = Svc()
        d.register(svc)
        before = {t.name for t in threading.enumerate()}
        d.start()
        try:
            self.assertTrue(d.loop.alive)
            [ev] = d.store.events(type="core.started")
            self.assertEqual(ev.body["machine"], "test")
            self.assertEqual(svc.events, ["start"])
        finally:
            d.stop()
        self.assertEqual(svc.events, ["start", "stop"])
        self.assertFalse(d.loop.alive)
        left = {t.name for t in threading.enumerate()} - before
        self.assertFalse({n for n in left if n.startswith("roci-")})

    def test_child_logger_records_are_scrubbed(self):
        import io
        import logging
        buf = io.StringIO()
        log = logging.getLogger(f"roci-scrub-test-{id(self)}")
        log.propagate = False
        log.setLevel(logging.INFO)
        handler = logging.StreamHandler(buf)
        log.addHandler(handler)
        self.addCleanup(log.removeHandler, handler)
        d = self.make(log=log)
        secret = "tok-" + "9" * 20
        d.scrubber.add(secret)
        log.info("direct %s", secret)
        log.getChild("effects").info("child %s", secret)
        try:
            raise RuntimeError(f"https://api.example/bot{secret}/send")
        except RuntimeError:
            log.getChild("telegram").exception("send failed")
        d.store.close()
        out = buf.getvalue()
        self.assertNotIn(secret, out)
        self.assertEqual(out.count("[secret]"), 3)

    def test_a_failing_service_does_not_stop_the_daemon_unless_required(self):
        d = self.make()
        bad, good = Svc(fail=True), Svc()
        d.register(bad)
        d.register(good)
        d.start()
        d.stop()
        self.assertEqual(good.events, ["start", "stop"])
        self.assertEqual(bad.events, ["start"])
        d2 = self.make()
        d2.register(Svc(fail=True, required=True))
        with self.assertRaises(RuntimeError):
            d2.start()
        self.assertFalse(d2.loop.alive)

    def test_service_modules_and_factories(self):
        made = []

        def factory(d):
            made.append(d)
            return Svc()

        state = tmpdir(self)
        cfg = config(cfg_text(state, (SAMPLE,)))
        d = Daemon(cfg, service_modules=("roci.not_there_yet", "json"), factories=[factory])
        d.start()
        d.stop()
        self.assertEqual(made, [d])
        self.assertEqual(len(d.services), 1)          # json has no create_service; the other is absent

    def test_module_level_register(self):
        made = []
        daemon_mod.register(lambda d: made.append(d))
        self.addCleanup(daemon_mod._factories.clear)
        state = tmpdir(self)
        d = Daemon(config(cfg_text(state, (SAMPLE,))), service_modules=())
        d.start()
        d.stop()
        self.assertEqual(made, [d])

    def test_disabled_service_module(self):
        state = tmpdir(self)
        cfg = config(cfg_text(state, (SAMPLE,)) + '[services]\ndisabled = ["json"]\n')
        d = Daemon(cfg, service_modules=("json",), factories=[])
        self.addCleanup(d.store.close)
        self.assertEqual(d._service_modules, [])

    def test_main_runs_until_the_stop_event(self):
        state = tmpdir(self)
        path = os.path.join(state, "roci.toml")
        with open(path, "w") as f:
            f.write(cfg_text(state, (SAMPLE,)))
        stop = threading.Event()
        out = {}
        t = threading.Thread(target=lambda: out.setdefault("rc", main(["--config", path, "--no-services"],
                                                                        stop_event=stop)))
        t.start()
        db = os.path.join(state, "roci.db")
        deadline = time.time() + 10
        while time.time() < deadline and not os.path.exists(db):
            time.sleep(0.05)
        time.sleep(0.3)
        stop.set()
        t.join(10)
        self.assertEqual(out.get("rc"), 0)
        with Store.open(db) as st:
            self.assertEqual(len(st.events(type="core.started")), 1)

    def test_api_service_when_installed(self):
        try:
            import roci.api  # noqa: F401 — only checks that it is there
        except ModuleNotFoundError:
            self.skipTest("roci.api (T2) is not there yet")
        import json
        import urllib.request
        state = tmpdir(self)
        d = Daemon(config(cfg_text(state, (SAMPLE,))), service_modules=("roci.api",), factories=[])
        d.start()
        try:
            [svc] = d.services
            url = svc.server.url
            self.assertTrue(url.startswith("http://127.0.0.1:"))
            with urllib.request.urlopen(url + "/v1/health", timeout=5) as r:
                self.assertEqual(r.status, 200)
                json.loads(r.read())
        finally:
            d.stop()

    def test_bad_config_exits_2(self):
        self.assertEqual(main(["--config", "/nonexistent/roci.toml"]), 2)

    def test_brief_end_to_end_in_process(self):
        """schedule fires -> brief job -> result -> telegram.send (live, fake) -> goal done;
        an empty brief sends nothing."""
        clock = Clock("2026-11-22T08:29:00Z")
        d = self.make(packs=(SAMPLE, CORE_PACK, NEWS_PACK), live=("telegram.send",), clock=clock)
        tg = FakeTelegram()
        d.effects.register_effect("telegram.send", tg)
        d.scheduler.tz = __import__("datetime").timezone.utc
        d.loop.run_once()
        clock.now = "2026-11-22T08:30:00Z"
        d.loop.run_once()
        [g] = d.store.list_goals(kind="brief")
        [job] = d.store.list_jobs(goal=g["id"])
        self.assertEqual(job["worker"], "brief")
        for t, b in (("job.leased", {"runner": "r", "until": "2026-11-22T08:32:00Z"}),
                     ("job.started", {"session": "S-1"}),
                     ("job.result", {"verdict": "ok", "summary": "Finished: demo."})):
            d.store.append({"type": t, "job": job["id"], "body": b, "source": "runner:test", "ts": clock.now})
        d.loop.run_once()
        d.effects.process()
        d.loop.run_once()
        self.assertEqual(tg.sent, [{"kind": "brief", "text": "Finished: demo.", "goal": g["id"]}])
        self.assertEqual(d.store.get_goal(g["id"])["state"], "done")

        clock.now = "2026-11-23T08:30:00Z"
        d.loop.run_once()
        g2 = [x for x in d.store.list_goals(kind="brief") if x["id"] != g["id"]][0]
        [job2] = d.store.list_jobs(goal=g2["id"])
        for t, b in (("job.leased", {"runner": "r", "until": "2026-11-23T08:32:00Z"}),
                     ("job.started", {"session": "S-2"}),
                     ("job.result", {"verdict": "partial", "summary": "nothing to report"})):
            d.store.append({"type": t, "job": job2["id"], "body": b, "source": "runner:test", "ts": clock.now})
        d.loop.run_once()
        d.effects.process()
        self.assertEqual(len(tg.sent), 1)
        self.assertEqual(d.store.get_goal(g2["id"])["state"], "done")
        self.assertEqual(d.store.list_effects(goal=g2["id"]), [])

        clock.now = "2026-11-24T08:30:00Z"
        d.loop.run_once()
        [g3] = [x for x in d.store.list_goals(kind="brief") if x["id"] not in (g["id"], g2["id"])]
        [job3] = d.store.list_jobs(goal=g3["id"])
        for t, b in (("job.leased", {"runner": "r", "until": "2026-11-24T08:32:00Z"}),
                     ("job.started", {"session": "S-3"}),
                     ("job.result", {"verdict": "ok", "summary": "  "})):
            d.store.append({"type": t, "job": job3["id"], "body": b, "source": "runner:test", "ts": clock.now})
        d.loop.run_once()
        d.effects.process()
        self.assertEqual(len(tg.sent), 1)
        self.assertEqual(d.store.get_goal(g3["id"])["state"], "done")
        self.assertEqual(d.store.list_effects(goal=g3["id"]), [])
        d.store.close()

    def test_store_gets_the_configured_owner_actor(self):
        self.assertEqual(self.make().store.owner_actor, "owner")
        state = tmpdir(self)
        cfg = config(cfg_text(state, (SAMPLE,)) + '[owner]\nactor = "pat"\nname = "Pat"\n')
        d = Daemon(cfg, service_modules=(), factories=[])
        self.assertEqual(d.store.owner_actor, "pat")
        d.store.close()


class SigtermTest(unittest.TestCase):
    def test_daemon_module_stops_on_sigterm(self):
        self.run_until_sigterm([sys.executable, "-m", "roci.daemon", "--no-services"])

    def test_roci_serve_stops_on_sigterm(self):
        roci = os.path.join(CORE, "bin", "roci")
        if not os.path.exists(roci):
            self.skipTest("bin/roci (T2) is not there yet")
        self.run_until_sigterm([sys.executable, roci, "serve"])

    def run_until_sigterm(self, argv):
        state = tmpdir(self)
        path = os.path.join(state, "roci.toml")
        with open(path, "w") as f:      # only the API may start: no live Telegram or agent in a test
            f.write(cfg_text(state, (SAMPLE,)) + '[services]\ndisabled = ["roci.telegram.service", "roci.agents"]\n')
        env = {k: v for k, v in os.environ.items() if not k.startswith("ROCI_")}
        env.update(PYTHONPATH=CORE, ROCI_CONFIG=path)
        p = subprocess.Popen(argv, cwd=CORE, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                             stdin=subprocess.DEVNULL)
        try:
            db = os.path.join(state, "roci.db")
            deadline = time.time() + 15
            started = False
            while time.time() < deadline and not started:
                time.sleep(0.1)
                if os.path.exists(db):
                    try:
                        # the file exists before its tables do, so the query may raise: close it then too
                        with contextlib.closing(sqlite3.connect(db)) as c:
                            started = c.execute("SELECT count(*) FROM events WHERE type='core.started'").fetchone()[0] == 1
                    except sqlite3.Error:
                        pass
            self.assertTrue(started, "core.started was not written")
            p.send_signal(signal.SIGTERM)
            rc = p.wait(15)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait(5)
            err = p.stderr.read().decode()
            p.stderr.close()
        self.assertEqual(rc, 0, err)
        self.assertIn("rocid stopped", err)


# Run in a child process: `main()` as `roci serve` calls it, with SIGTERM raised at one exact moment.
AT_THE_LOCK = """
import signal, sys, threading
from roci.daemon import main
wait, sent = threading.Condition.wait, []
def wait_after_the_signal(self, timeout=None):      # the caller, Event.wait, holds the event's lock
    if timeout is not None and not sent and threading.current_thread() is threading.main_thread():
        sent.append(1)
        signal.raise_signal(signal.SIGTERM)
    return wait(self, timeout)
threading.Condition.wait = wait_after_the_signal
sys.exit(main(["--no-services"]))
"""
IN_A_LOG_WRITE = """
import io, os, signal, sys
from roci.daemon import main
class Raw(io.RawIOBase):
    sent = False
    def writable(self):
        return True
    def write(self, b):                             # the caller, the buffer of stderr, is in use
        if b"started on" in bytes(b) and not self.sent:
            self.sent = True
            signal.raise_signal(signal.SIGTERM)
        return os.write(2, b)
sys.stderr = io.TextIOWrapper(io.BufferedWriter(Raw()), line_buffering=True)
sys.exit(main(["--no-services"]))
"""


class SigtermMomentTest(unittest.TestCase):
    """Python runs a signal handler in the main thread, between any two steps of what it does."""

    def stops(self, code):
        state = tmpdir(self)
        path = os.path.join(state, "roci.toml")
        with open(path, "w") as f:
            f.write(cfg_text(state, (SAMPLE,)))
        env = {k: v for k, v in os.environ.items() if not k.startswith("ROCI_")}
        env.update(PYTHONPATH=CORE, ROCI_CONFIG=path)
        try:
            p = subprocess.run([sys.executable, "-c", code], cwd=CORE, env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=15)
        except subprocess.TimeoutExpired as e:
            self.fail("still running 15 s after SIGTERM:\n" + (e.stderr or b"").decode())
        err = p.stderr.decode()
        self.assertEqual(p.returncode, 0, err)
        self.assertEqual(err.count("signal 15: stopping"), 1, err)
        self.assertIn("rocid stopped", err)
        self.assertNotIn("Logging error", err)

    def test_while_the_main_thread_holds_the_lock_of_the_stop_event(self):
        self.stops(AT_THE_LOCK)

    def test_while_the_main_thread_writes_a_log_line(self):
        self.stops(IN_A_LOG_WRITE)


if __name__ == "__main__":
    unittest.main()
