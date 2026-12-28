"""A live API server on a free port with a temp database, the sample packs and a fake clock."""

import os
import shutil
import tempfile
import unittest

from roci import ids
from roci.api import ApiServer
from roci.cli.client import Client
from roci.engine import Core
from roci.packs import load_packs
from roci.store import Store

HERE = os.path.dirname(os.path.abspath(__file__))
TESTS = os.path.dirname(HERE)
SAMPLE = os.path.join(TESTS, "fixtures", "pack_sample")
TICKET = os.path.join(HERE, "fixtures", "pack_ticket")
T0 = "2026-01-01T00:00:00Z"
STOP_POLL_S = 0.01      # `ApiServer.stop()` waits for the serving thread's next look; an instance's is 0.2 s


class Clock:
    def __init__(self, now=T0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now = ids.add_seconds(self.now, seconds)


class ServerCase(unittest.TestCase):
    packs = (SAMPLE, TICKET)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="roci-api-test-")
        self.db = os.path.join(self.tmp, "roci.db")
        self.results = os.path.join(self.tmp, "results")
        self.store = Store.open(self.db)
        self.reg = load_packs(list(self.packs))
        self.clock = Clock()
        self.srv = ApiServer(self.store, self.reg, results_dir=self.results, port=0, clock=self.clock,
                             machine="test", stop_poll_s=STOP_POLL_S).start()
        self.core = Core(self.store, self.reg, strict=True)
        self.c = Client(self.srv.url)

    def tearDown(self):
        self.srv.stop()
        self.store.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def step(self):
        return self.core.step(self.clock())

    def client(self, token=None):
        return Client(self.srv.url, token=token)

    def drive_to_jobs(self):
        """Sample goal G-1 split into children G-2 (J-1) and G-3 (J-2), both ready."""
        r = self.c.post("/v1/goals", {"kind": "sample", "title": "Demo",
                                      "inputs": {"count": 3, "parts": ["a", "b", "c"]}, "via": "cli"})
        self.step()
        self.c.post("/v1/say", {"text": "go", "via": "cli", "reply_to": r["goal"]})
        self.step()
        self.c.post("/v1/questions/Q-1/answer", {"option": "yes", "via": "telegram"})
        self.step()
        return r["goal"]

    def lease(self, workers=("sample-worker",), runner="r1", **kw):
        return self.c.post("/v1/runner/lease", {"runner": runner, "machine": "test",
                                                "workers": list(workers), **kw})

    def start_job(self, job, session="S-9"):
        self.c.post("/v1/events", {"type": "job.started", "job": job, "body": {"session": session},
                                   "source": "runner:test"})
