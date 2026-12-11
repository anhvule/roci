import unittest

from roci.config import parse_config
from roci.runner import build
from roci.runner.awake import Awake

from ._util import RunnerCase


class Proc:
    def __init__(self, args):
        self.args, self.code = args, None

    def poll(self):
        return self.code

    def terminate(self):
        self.code = -15

    def wait(self, timeout=None):
        return self.code


class AwakeCase(unittest.TestCase):
    def make(self, platform="darwin", fail=False):
        self.procs, self.logs = [], []

        def popen(args, **kw):
            if fail:
                raise FileNotFoundError("caffeinate")
            self.procs.append(Proc(args))
            return self.procs[-1]
        return Awake(log=self.logs.append, popen=popen, platform=platform, pid=42)

    def test_one_process_while_busy_and_none_when_idle(self):
        a = self.make()
        a.set(True)
        a.set(True)
        self.assertEqual([p.args for p in self.procs], [["caffeinate", "-i", "-w", "42"]])
        a.set(False)
        self.assertEqual(self.procs[0].code, -15)
        a.set(True)
        self.assertEqual(len(self.procs), 2)

    def test_a_dead_process_is_replaced(self):
        a = self.make()
        a.set(True)
        self.procs[0].code = 1
        a.set(True)
        self.assertEqual(len(self.procs), 2)

    def test_nothing_off_macos(self):
        self.make(platform="linux").set(True)
        self.assertEqual(self.procs, [])

    def test_missing_caffeinate_is_said_once(self):
        a = self.make(fail=True)
        a.set(True)
        a.set(True)
        self.assertEqual(len(self.logs), 1)

    def test_config_switch(self):
        for text, on in (("", True), ("[runner]\nkeep_awake = false\n", False)):
            cfg = parse_config('machine = "m1"\n' + text)
            cfg.runner["backends"] = ["headless"]
            self.assertEqual(build(cfg, client=object(), log=lambda m: None).awake is not None, on)


class Flag:
    busy = None

    def set(self, busy):
        self.busy = busy

    def stop(self):
        self.busy = False


class RunnerAwakeTest(RunnerCase):
    def setUp(self):
        super().setUp()
        self.flag = self.runner.awake = Flag()

    def test_awake_only_while_a_job_is_in_progress(self):
        self.tick()
        self.assertFalse(self.flag.busy)
        jid = self.job(self.goal())
        self.tick(1)
        self.assertTrue(self.flag.busy)
        for on, busy in (("ci", True), ("question", False)):
            self.record("job.waiting", {"on": on}, job=jid)
            self.tick(1)
            self.assertEqual(self.flag.busy, busy, on)
            self.record("job.resumed", {}, job=jid)
        self.record("job.result", {"verdict": "ok", "summary": "done"}, job=jid)
        self.tick(1)
        self.assertFalse(self.flag.busy)
