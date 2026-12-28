"""The lease rules (`roci.api.leasing.JobLeaser`) called directly: no server and no `Api`."""

import threading
import unittest
from unittest import mock

from roci import ids
from roci.api.leasing import JobLeaser
from roci.config import Config
from roci.model import Event
from roci.packs import load_packs
from roci.quota import QuotaTracker
from roci.router import QuotaRouter
from roci.store import Store

from ._util import SAMPLE, T0

WORKER = "sample-worker"        # cap = 2


class WatchedLock:
    """A lock that sets `contended` when somebody has to wait for it."""

    def __init__(self, contended):
        self.lock, self.contended = threading.Lock(), contended

    def __enter__(self):
        if not self.lock.acquire(blocking=False):
            self.contended.set()
            self.lock.acquire()

    def __exit__(self, *exc):
        self.lock.release()


class JobLeaserTests(unittest.TestCase):
    def setUp(self):
        self.store = Store.open(":memory:")
        self.addCleanup(self.store.close)
        self.config = None
        reg = load_packs([SAMPLE])
        self.leaser = JobLeaser(
            self.store, reg, QuotaTracker(self.store, None, clock=lambda: T0),
            QuotaRouter(None, home_machine="test"), machine="test", base_url="http://core", lease_s=90,
            config=lambda: self.config, all_machines=lambda now: [], machine_priority=lambda m, caps=None: 0,
            load_caps=lambda m: {}, worker_models=lambda w, role: {}, job_view=reg.job_view)

    def ev(self, type_, body, **refs):
        ev = self.store.record(Event(type_, body, source="test", actor="core", ts=T0, **refs))
        self.assertIsNone(ev.rejected)
        return ev

    def goal(self):
        return self.ev("goal.created", {"kind": "sample", "pack": "sample", "workflow": "sample-task",
                                        "step": "work", "title": "Demo"}).goal

    def job(self, goal=None):
        return self.ev("job.created", {"step": "work", "worker": WORKER}, goal=goal or self.goal()).job

    def lease(self, runner="r1", **kw):
        args = {"machine": "test", "workers": [WORKER], "capacity": {}, "reclaim": [], "agents": {},
                "talk": False, "caps": None, "now": T0, **kw}
        return self.leaser.lease(runner=runner, **args)

    def test_a_job_is_leased_with_what_the_runner_needs(self):
        jid = self.job()
        out = self.lease()
        self.assertEqual(sorted(out), ["jobs", "lease_s", "reclaimed", "refused", "skipped"])
        [j] = out["jobs"]
        until = ids.add_seconds(T0, 90)
        self.assertEqual((j["id"], j["state"], j["lease_owner"], j["until"]), (jid, "leased", "r1", until))
        self.assertEqual(j["env"], {"ROCI_JOB": jid, "ROCI_TOKEN": j["token"], "ROCI_URL": "http://core"})
        self.assertEqual(j["worker_def"]["name"], WORKER)
        [ev] = self.store.events(type="job.leased")
        self.assertEqual((ev.job, ev.source, ev.body),
                         (jid, "runner:test", {"runner": "r1", "machine": "test", "until": until}))

    def test_the_cap_holds_over_two_runners(self):
        a, b, c = self.job(), self.job(), self.job()
        self.assertEqual([j["id"] for j in self.lease("r1")["jobs"]], [a, b])
        out = self.lease("r2")
        self.assertEqual((out["jobs"], out["skipped"]), ([], [{"job": c, "reason": "worker at capacity"}]))

    def test_a_second_runner_waits_for_the_pass_of_the_first(self):
        a, b = self.job(), self.job()
        list_jobs, in_pass, go_on, passes, got = self.store.list_jobs, threading.Event(), threading.Event(), [], {}
        second_is_there = threading.Event()     # it waits for the lock, or it read the ready jobs too

        def paused_list_jobs(**kw):
            rows = list_jobs(**kw)
            if kw.get("state") == "ready":
                passes.append(1)
                if len(passes) == 1:
                    in_pass.set()
                    go_on.wait(10)
                else:
                    second_is_there.set()
            return rows

        def ask(runner):
            got[runner] = [j["id"] for j in self.lease(runner, capacity={WORKER: 1})["jobs"]]

        with mock.patch.object(self.store, "list_jobs", paused_list_jobs), \
                mock.patch.object(self.leaser, "_lease_lock", WatchedLock(second_is_there)):
            first, second = (threading.Thread(target=ask, args=(r,)) for r in ("r1", "r2"))
            first.start()
            self.assertTrue(in_pass.wait(10))
            second.start()
            there = second_is_there.wait(10)
            seen = len(passes)
            go_on.set()
            first.join(10)
            second.join(10)
        self.assertTrue(there, "the second runner neither waited nor read the ready jobs")
        self.assertEqual(seen, 1, "the second runner read the ready jobs during the first one's pass")
        self.assertEqual(got, {"r1": [a], "r2": [b]})

    def test_reclaim_renews_only_the_runners_own_jobs(self):
        a = self.job()
        self.lease("r1")
        later = ids.add_seconds(T0, 60)
        out = self.lease("r1", reclaim=[a], now=later)
        self.assertEqual((out["reclaimed"], [j["reclaimed"] for j in out["jobs"]]), ([a], [True]))
        self.assertEqual(self.store.get_job(a)["lease_until"], ids.add_seconds(later, 90))
        out = self.lease("r2", reclaim=[a])
        self.assertEqual(out["refused"], [{"job": a, "state": "leased", "reason": "not leased by this runner"}])
        self.assertEqual((out["jobs"], self.store.get_job(a)["lease_owner"]), ([], "r1"))

    def test_a_pause_leases_nothing(self):
        gid = self.goal()
        jid = self.job(gid)
        for scope, skipped in (("test", None), (gid, jid)):
            with self.subTest(scope=scope):
                self.ev("core.paused", {"scope": scope})
                out = self.lease()
                self.assertEqual((out["jobs"], out["skipped"]), ([], [{"job": skipped, "reason": "paused"}]))
                self.ev("core.resumed", {"scope": scope})
        self.assertEqual([j["id"] for j in self.lease()["jobs"]], [jid])

    def test_a_config_set_later_counts_from_the_next_lease(self):
        a, b = self.job(), self.job()
        self.config = Config(machine="test", runner={"workers": {WORKER: {"max_active": 1}}})
        out = self.lease()
        self.assertEqual([j["id"] for j in out["jobs"]], [a])
        self.assertEqual(out["skipped"], [{"job": b, "reason": "worker at max_active (1)"}])
