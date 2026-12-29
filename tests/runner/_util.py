"""What the runner's tests share: a world with a store, a fake backend and a `Runner`, and the words and event
names they use. The cases for words typed into sessions are in `_words.py`, those for sleeping sessions in
`_sleep.py`. A test module imports from these three and never from another test module."""

import contextlib
import os
import shutil
import tempfile
import unittest

from roci import ids
from roci.backends.fake import FakeBackend
from roci.model import Event
from roci.packs import load_packs
from roci.runner.client import StoreClient
from roci.runner.native import NativeAdapter
from roci.runner.runner import Runner
from roci.runner.session_ids import SessionIds
from roci.store import Store

HERE = os.path.dirname(os.path.abspath(__file__))
PACK = os.path.join(HERE, "fixtures", "pack_runner")
T0 = "2026-11-22T10:00:00Z"

WORDS, SECOND = "Owner (via Roci): check CI please", "Owner (via Roci): and rebase"
CLAUDE_ID = "0726e9b9-da90-4433-b276-899770f5976e"
QUEUED, SENT, TYPED = "session.input.queued", "session.input.sent", "session.input.typed"
UNSURE, UNCONFIRMED = "session.input.unsure", "session.input.unconfirmed"

# A card that the job's own dialog shows too.
OPTS = [{"id": "A", "label": "v1"}, {"id": "B", "label": "v2"}]
KEY = "J:ask:ask-api.json:d1"


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t = ids.add_seconds(self.t, seconds)
        return self.t


class Stopped(BaseException):
    """The runner's process ends here: nothing in the runner catches it."""


class Cards(NativeAdapter):
    cards: list = []

    def dialogs(self, job, session, ctx):
        return [dict(c) for c in self.cards]


def question_card(pick=None):
    return {"ask": "ask-api.json", "kind": "question", "since": T0, "key": KEY,
            "options": [{"id": "A", "write": False}, {"id": "B", "write": False}], "pick": pick}


def result_card(pick=None):
    return {"ask": "ask-result.json", "kind": "result", "since": T0, "key": None,
            "options": [{"id": "create", "write": True}, {"id": "hold", "write": False}], "pick": pick}


class Worlds(unittest.TestCase):
    """For tests that loop over cases: `with self.case(how=how):` instead of `self.subTest`."""

    def __init__(self, *args):
        super().__init__(*args)
        self._world_over = False
        self._bare = {*vars(self), "_bare"}

    @contextlib.contextmanager
    def case(self, /, *msg, **params):
        """A `subTest` in a world of its own. The first case has the one `setUp` made for the test, each later
        one a new one. When the case ends, also by a failure, its cleanups run (a `tearDown` does not) and all
        it set on `self` goes, so that no later case can use what is closed."""
        with self.subTest(*msg, **params):
            try:
                if self._world_over:
                    self.setUp()
                yield
            finally:
                self.doCleanups()
                for name in set(vars(self)) - self._bare:
                    delattr(self, name)
                self._world_over = True


class RunnerCase(Worlds):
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
