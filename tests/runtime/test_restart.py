"""Roci restarts itself only when nothing in flight would be lost (runtime/restart.py)."""

import json
import os
import shutil
import unittest

from roci.engine.core import goal_created_event
from roci.model import Event
from roci.runtime import restart
from roci.telegram.bot import ConsoleBot
from roci.telegram.service import TelegramService

from ._util import CORE_PACK, SAMPLE, Clock, config, registry, store, tmpdir

T0 = "2026-01-01T00:00:00Z"


class Run:
    def __init__(self):
        self.calls = []

    def __call__(self, argv, **kw):
        self.calls.append(argv)

        class R:
            returncode, stdout, stderr = 0, "", ""
        return R()


class World:
    def __init__(self, test, cfg_text="machine = \"m5\"\n"):
        self.reg = registry(CORE_PACK)
        self.store = store(test)
        self.clock = Clock(T0)
        self.run = Run()
        self.extra = []
        self.svc = restart.RestartService(self.store, self.reg, config(cfg_text), clock=self.clock,
                                          run=self.run, extra=lambda: self.extra)
        self.n = 0

    def ev(self, type_, body=None, **kw):
        self.n += 1
        return self.store.record(Event(type_, body or {}, source="test", actor="core",
                                       key=f"k{self.n}", ts=self.clock(), **kw))

    def job(self, worker, state, machine="m5"):
        g = self.store.record(goal_created_event(self.reg, "brief", "g", source="test",
                                                 key=f"g{self.n}", ts=self.clock())).goal
        self.n += 1
        e = self.store.record(Event("job.created", {"step": "x", "worker": worker, "machine": machine},
                                    source="test", actor="core", key=f"j{self.n}", ts=self.clock(), goal=g))
        j = e.job
        if state in ("leased", "running", "waiting"):
            self.ev("job.leased", {"runner": "r1", "until": "2026-01-01T01:00:00Z"}, job=j)
        if state in ("running", "waiting"):
            self.ev("job.started", {"session": "S-1"}, job=j)
        if state == "waiting":
            self.ev("job.waiting", {"on": {"kind": "question", "ref": "Q-1"}}, job=j)
        return j


class BlockersTest(unittest.TestCase):
    def test_hc_sessions_running_or_waiting_do_not_block(self):
        w = World(self)
        w.job("smoke", "running")
        w.job("smoke", "waiting")
        self.assertEqual(restart.blockers(w.store, w.reg, "m5"), [])

    def test_headless_jobs_and_starting_jobs_block(self):
        w = World(self)
        a = w.job("brief", "running")
        b = w.job("smoke", "leased")
        bl = restart.blockers(w.store, w.reg, "m5")
        self.assertEqual(len(bl), 2)
        self.assertIn(a, bl[0] + bl[1])
        self.assertIn(b, bl[0] + bl[1])
        self.assertTrue(any("headless" in x for x in bl))
        self.assertTrue(any("starting" in x for x in bl))

    def test_headless_job_on_another_machine_does_not_block(self):
        w = World(self)
        w.job("brief", "running", machine="macbook")
        self.assertEqual(restart.blockers(w.store, w.reg, "m5"), [])


class ServiceTest(unittest.TestCase):
    def test_nothing_asked_nothing_happens(self):
        w = World(self)
        self.assertEqual(w.svc.check(), "idle")
        self.assertEqual(w.run.calls, [])

    def test_restarts_after_two_safe_checks_and_clears_the_wish(self):
        w = World(self)
        restart.want(w.store, goal="G-7", reason="fix", now=T0)
        restart.want(w.store, goal="G-8", reason="fix 2", now=T0)
        self.assertEqual(w.svc.check(), "waiting")
        self.assertEqual(w.svc.check(), "restarting")
        self.assertIsNone(restart.wanted(w.store))
        started = json.loads(w.store.kv_get(restart.STARTED_KV))
        self.assertEqual(started["goals"], ["G-7", "G-8"])
        run = w.run.calls[-1]
        self.assertEqual(run[:2], ["hc", "run"])
        self.assertIn("roci-restart", run)
        self.assertIn("ROCI_MACHINE=m5", run)
        self.assertTrue(run[-1].endswith(os.path.join("bin", "restart.sh")))

    def test_waits_while_something_would_be_lost(self):
        w = World(self)
        w.job("brief", "running")
        restart.want(w.store, goal="G-7", now=T0)
        for _ in range(3):
            self.assertEqual(w.svc.check(), "waiting")
        self.assertEqual(w.run.calls, [])
        self.assertFalse(restart.status(w.store)["safe"])

    def test_a_service_turn_blocks(self):
        w = World(self)
        w.extra = ["agent turn x is running"]
        restart.want(w.store, now=T0)
        w.svc.check()
        self.assertEqual(w.svc.check(), "waiting")
        self.assertEqual(restart.status(w.store)["blockers"], ["agent turn x is running"])

    def test_tells_once_when_it_waits_long(self):
        w = World(self)
        w.job("brief", "running")
        restart.want(w.store, goal="G-7", now=T0)
        w.clock.now = "2026-01-01T00:20:00Z"
        w.svc.check()
        w.svc.check()
        notes = [g for g in w.store.list_goals() if g.get("kind") == "notify"]
        self.assertEqual(len(notes), 1)
        self.assertIn("still waits", w.store.events(type="goal.created", goal=notes[0]["id"])[0].body["inputs"]["text"])

    def test_auto_off_waits_for_now(self):
        w = World(self, "machine = \"m5\"\n[restart]\nauto = false\n")
        restart.want(w.store, now=T0)
        self.assertEqual(w.svc.check(), "off")
        wish = restart.wanted(w.store)
        wish["now"] = True
        w.store.kv_set(restart.WANTED_KV, json.dumps(wish))
        w.svc.check()
        self.assertEqual(w.svc.check(), "restarting")

    def test_after_start_tells_once(self):
        w = World(self)
        w.store.kv_set(restart.STARTED_KV, json.dumps({"at": T0, "goals": ["G-7"]}))
        w.svc.after_start()
        w.svc.after_start()
        notes = [g for g in w.store.list_goals() if g.get("kind") == "notify"]
        self.assertEqual(len(notes), 1)
        self.assertIsNone(w.store.kv_get(restart.STARTED_KV))

    def test_after_start_skips_notify_for_plain_restart_without_goals(self):
        w = World(self)
        w.store.kv_set(restart.STARTED_KV, json.dumps({"at": T0, "goals": []}))
        w.svc.after_start()
        notes = [g for g in w.store.list_goals() if g.get("kind") == "notify"]
        self.assertEqual(notes, [])
        self.assertIsNone(w.store.kv_get(restart.STARTED_KV))

    def test_effect_records_the_wish(self):
        w = World(self)
        r = restart.RestartEffect(w.store).send({"goal": "G-3", "reason": "x"}, None)
        self.assertEqual(r["goals"], ["G-3"])
        self.assertEqual(restart.wanted(w.store)["goals"], ["G-3"])


class TelegramGoalCommandTest(unittest.TestCase):
    def setUp(self):
        d = tmpdir(self)
        self.pack = os.path.join(d, "sample")
        shutil.copytree(SAMPLE, self.pack, ignore=shutil.ignore_patterns("__pycache__"))
        p = os.path.join(self.pack, "pack.toml")
        with open(p, encoding="utf-8") as f:
            text = f.read()
        text = text.replace('describe = "Split a sample goal into parts" }',
                            'describe = "Split a sample goal into parts", command = "fix-it", menu = "Queue a fix" }')
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        self.reg = registry(self.pack)
        self.store = store(self)
        self.bot = ConsoleBot()
        self.svc = TelegramService(self.store, config("[telegram]\nuser_id = 4242\n"), bot=self.bot,
                                   registry=self.reg, clock=Clock(T0))

    def test_command_starts_a_goal_with_his_words(self):
        self.svc.on_command({"msg_id": 5}, "fix_it", "the board shows raw JSON")
        goals = self.store.list_goals()
        self.assertEqual(len(goals), 1)
        self.assertEqual(goals[0]["kind"], "sample")
        self.assertIn("Queued G-1", self.bot.sent[-1]["text"])
        self.svc.on_command({"msg_id": 6}, "fix-it", "second")
        self.assertIn("1 ahead", self.bot.sent[-1]["text"])

    def test_command_without_words_is_usage(self):
        self.svc.on_command({"msg_id": 5}, "fix-it", "")
        self.assertEqual(self.store.list_goals(), [])
        self.assertIn("Usage: /fix-it", self.bot.sent[-1]["text"])

    def test_help_lists_it(self):
        self.assertIn("/fix-it <words> — Queue a fix", self.svc.help_text)


if __name__ == "__main__":
    unittest.main()


class NoHcTest(unittest.TestCase):
    """Without hc the service restarts through restart.sh in its own process session."""

    def world(self, check_code):
        w = World(self)
        calls, spawned = [], []

        def run(argv, **kw):
            if argv[0] == "hc":
                raise FileNotFoundError("hc")
            calls.append(argv)

            class R:
                returncode, stdout, stderr = check_code, "", "no tmux pane"
            return R()
        w.svc._run = run
        w.svc._popen = lambda argv, **kw: spawned.append((argv, kw))
        restart.want(w.store, now=T0)
        w.svc.check(T0)
        w.svc.check(T0)
        return w, calls, spawned

    def test_runs_restart_sh_detached(self):
        w, calls, spawned = self.world(0)
        self.assertEqual(calls[0][-1], "--check")
        argv, kw = spawned[0]
        self.assertTrue(argv[-1].endswith(os.path.join("bin", "restart.sh")))
        self.assertTrue(kw["start_new_session"])
        self.assertIsNotNone(w.store.kv_get(restart.STARTED_KV))

    def test_no_panes_means_no_restart(self):
        w, _, spawned = self.world(1)
        self.assertEqual(spawned, [])
        self.assertIsNone(w.store.kv_get(restart.STARTED_KV))
