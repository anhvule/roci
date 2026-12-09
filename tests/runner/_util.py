import os
import shutil
import tempfile
import unittest

from roci import ids
from roci.backends.fake import FakeBackend
from roci.model import Event
from roci.packs import load_packs
from roci.runner.client import StoreClient
from roci.runner.runner import Runner
from roci.runner.session_ids import SessionIds
from roci.store import Store

HERE = os.path.dirname(os.path.abspath(__file__))
PACK = os.path.join(HERE, "fixtures", "pack_runner")
T0 = "2026-11-22T10:00:00Z"


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t = ids.add_seconds(self.t, seconds)
        return self.t


class RunnerCase(unittest.TestCase):
    machine = "m1"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="roci-runner-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.store = Store.open(":memory:")
        self.addCleanup(self.store.close)
        self.registry = load_packs([PACK])
        self.backend = FakeBackend(self.machine)
        self.client = StoreClient(self.store, mint=lambda j: f"tok-{j['id']}")
        self.clock = Clock()
        self.gone_dirs = set()
        self._mono = 0.0
        self.logs = []
        n = iter(range(1, 10_000))
        self.codex_db = os.path.join(self.tmp, "codex", "state_5.sqlite")
        self.agy_db = os.path.join(self.tmp, "gemini", "antigravity-cli", "conversation_summaries.db")
        self.runner = Runner(self.client, self.registry, {"fake": self.backend}, machine=self.machine,
                             state_dir=self.tmp, clock=self.clock,
                             new_uuid=lambda: f"00000000-0000-4000-8000-{next(n):012d}",
                             log=self.logs.append,
                             workdir_exists=lambda p: p not in self.gone_dirs and os.path.isdir(p),
                             spawn=lambda fn: fn(), sleep=self._nap, mono=lambda: self._mono,
                             session_ids=SessionIds(codex_db=self.codex_db, agy_db=self.agy_db))

    def _nap(self, seconds):
        self._mono += seconds

    # --- state helpers ---------------------------------------------------------------

    def record(self, type_, body=None, **kw):
        kw.setdefault("source", "test")
        kw.setdefault("ts", self.clock())
        return self.store.record(Event(type_, dict(body or {}), **kw))

    def goal(self, title="Fix the thing", kind="ticket", space="@own", inputs=None):
        return self.record("goal.created", {"kind": kind, "pack": "rtest", "workflow": "ticket-flow",
                                            "title": title, "inputs": inputs or {"ticket": "X-1"},
                                            "links": {}, "space": space, "step": "build"}).goal

    def job(self, goal, worker="agent", inputs=None, mode="run", step="build"):
        return self.record("job.created", {"step": step, "worker": worker, "mode": mode,
                                           "inputs": inputs if inputs is not None else {"ticket": "X-1"},
                                           "attempt": 1}, goal=goal).job

    def tick(self, seconds=0):
        if seconds:
            self.clock.advance(seconds)
        self.runner.tick()

    def started(self, worker="agent", **kw):
        """A goal with one job that the runner has leased and started."""
        g = self.goal(**kw)
        j = self.job(g, worker=worker)
        self.runner.start()
        s = self.store.session_for_job(j)
        self.assertIsNotNone(s, self.logs)
        return g, j, s

    def types(self, job=None):
        return [e.type for e in self.store.events(job=job)]

    def term(self, s):
        return self.backend.find(s["terminal_name"])
