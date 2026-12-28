"""`capacity` in `POST /v1/runner/lease`: the route checks all of it before any job is leased."""

import dataclasses

from roci.cli.client import ClientError

from ._util import ServerCase

FIRST, SECOND = "sample-worker", "second-worker"


class LeaseCapacityTests(ServerCase):
    def setUp(self):
        super().setUp()
        self.reg.workers[SECOND] = self.reg.defs[SECOND] = dataclasses.replace(self.reg.worker(FIRST), name=SECOND)
        self.drive_to_jobs()                                    # J-1 and J-2, for the first worker
        self.c.post("/v1/events", {"type": "job.created", "goal": "G-3", "source": "test",
                                   "body": {"step": "work", "worker": SECOND}})
        self.assertEqual(self.states(), {"J-1": "ready", "J-2": "ready", "J-3": "ready"})

    def states(self):
        return {j["id"]: j["state"] for j in self.store.list_jobs()}

    def ask(self, capacity, workers=(FIRST, SECOND), **kw):
        return self.lease(workers=workers, capacity=capacity, **kw)

    def refused(self, capacity, worker, **kw):
        with self.assertRaises(ClientError) as cm:
            self.ask(capacity, **kw)
        self.assertEqual((cm.exception.status, cm.exception.message), (400, f"capacity.{worker} must be a number"))

    def assertNothingLeased(self):
        self.assertEqual(self.store.events(type="job.leased"), [])
        self.assertEqual(list(self.store.kv_keys("api:token:")), [])
        self.assertEqual(set(self.states().values()), {"ready"})

    def test_a_bad_value_for_the_second_jobs_worker_leases_nothing(self):
        self.refused({FIRST: 2, SECOND: "x"}, SECOND)
        self.assertNothingLeased()
        self.assertEqual([j["id"] for j in self.ask({FIRST: 2, SECOND: 1})["jobs"]], ["J-1", "J-2", "J-3"])

    def test_what_is_not_a_number(self):
        for value in ("x", "", "1.5", None, [], [1], {}, float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value):
                self.refused({SECOND: value}, SECOND)
                self.assertNothingLeased()

    def test_a_bad_value_counts_for_a_worker_with_no_ready_job_too(self):
        for workers in ((FIRST, "idle"), (FIRST,)):
            with self.subTest(workers=workers):
                self.refused({FIRST: 1, "idle": "x"}, "idle", workers=workers)
                self.assertNothingLeased()

    def test_a_refused_request_renews_no_lease(self):
        [held] = self.ask({FIRST: 1}, workers=[FIRST])["jobs"]
        until, tokens = self.store.get_job(held["id"])["lease_until"], list(self.store.kv_keys("api:token:"))
        self.clock.advance(30)
        self.refused({FIRST: "x"}, FIRST, reclaim=[held["id"]])
        self.assertEqual(self.store.get_job(held["id"])["lease_until"], until)
        self.assertEqual(list(self.store.kv_keys("api:token:")), tokens)

    def test_what_was_good_stays_good(self):
        for value, leased in ((0, 0), (-1, 0), (False, 0), ("0", 0), (0.9, 0), (True, 1)):
            with self.subTest(value=value):
                self.assertEqual(len(self.ask({SECOND: value}, workers=[SECOND])["jobs"]), leased)

    def test_a_number_in_a_string_and_a_part_of_a_number(self):
        self.assertEqual([j["id"] for j in self.ask({FIRST: "1", SECOND: 1.9})["jobs"]], ["J-1", "J-3"])

    def test_no_capacity_means_the_workers_cap(self):
        self.assertEqual(len(self.ask(None)["jobs"]), 3)
