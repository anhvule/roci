"""Keys never let a rejected or foreign event block a later write; two runners never share a lease."""

from roci.cli.client import ClientError

from ._util import ServerCase


class KeysAndLeases(ServerCase):
    def setUp(self):
        super().setUp()
        self.drive_to_jobs()

    def status_of(self, fn):
        with self.assertRaises(ClientError) as cm:
            fn()
        return cm.exception.status, cm.exception.message

    def test_second_runner_with_a_stale_view_gets_no_lease(self):
        stale = self.store.list_jobs(state="ready")
        first = self.lease(runner="rA")
        self.assertEqual(sorted(j["id"] for j in first["jobs"]), ["J-1", "J-2"])
        real = self.store.list_jobs

        def list_jobs(**kw):
            return stale if kw.get("state") == "ready" else real(**kw)

        self.store.list_jobs = list_jobs
        try:
            second = self.lease(runner="rB")
        finally:
            self.store.list_jobs = real
        self.assertEqual(second["jobs"], [])
        self.assertEqual({s["job"] for s in second["skipped"]}, {"J-1", "J-2"})
        self.assertEqual(self.store.get_job("J-1")["lease_owner"], "rA")

    def test_retry_refused_while_running_works_once_failed(self):
        tok = {j["id"]: j["token"] for j in self.lease()["jobs"]}
        self.start_job("J-1")
        st, msg = self.status_of(lambda: self.c.post("/v1/jobs/J-1/retry", {"via": "cli"}))
        self.assertEqual(st, 409)
        self.client(tok["J-1"]).post("/v1/jobs/J-1/result", {"verdict": "failed", "summary": "broke"})
        self.assertEqual(self.store.get_job("J-1")["state"], "failed")
        r = self.c.post("/v1/jobs/J-1/retry", {"via": "cli"})
        self.assertFalse(r["duplicate"])
        self.assertEqual(self.store.get_job("J-1")["attempt"], 2)
        st, _ = self.status_of(lambda: self.c.post("/v1/jobs/J-1/retry", {"via": "cli"}))
        self.assertEqual(st, 409)
        self.assertEqual(self.store.get_job("J-1")["attempt"], 2)

    def test_early_result_does_not_block_the_real_one(self):
        tok = {j["id"]: j["token"] for j in self.lease()["jobs"]}
        t1 = self.client(tok["J-1"])
        st, _ = self.status_of(lambda: t1.post("/v1/jobs/J-1/result", {"verdict": "ok", "summary": "x"}))
        self.assertEqual(st, 409)
        self.start_job("J-1")
        r = t1.post("/v1/jobs/J-1/result", {"verdict": "ok", "summary": "x"})
        self.assertFalse(r["duplicate"])
        self.assertEqual(self.store.get_job("J-1")["state"], "done")
        self.assertTrue(t1.post("/v1/jobs/J-1/result", {"verdict": "ok", "summary": "x"})["duplicate"])

    def test_session_key_is_scoped_to_its_job(self):
        tok = {j["id"]: j["token"] for j in self.lease()["jobs"]}
        self.start_job("J-1")
        self.start_job("J-2", "S-10")
        r = self.client(tok["J-1"]).post("/v1/events", {"type": "job.progress", "key": "J-2:result:1",
                                                        "body": {"text": "hi"}})
        self.assertEqual(r["event"]["key"], "J-1:J-2:result:1")
        own = self.client(tok["J-1"]).post("/v1/events", {"type": "job.progress", "key": "J-1:p:1",
                                                          "body": {"text": "hi"}})
        self.assertEqual(own["event"]["key"], "J-1:p:1")
        r2 = self.client(tok["J-2"]).post("/v1/jobs/J-2/result", {"verdict": "ok", "summary": "done"})
        self.assertFalse(r2["duplicate"])
        self.assertEqual(self.store.get_job("J-2")["state"], "done")
        q = self.client(tok["J-1"]).post("/v1/jobs/J-1/ask", {"text": "Which?", "key": "done:1",
                                                              "options": [{"id": "A", "label": "a"}]})
        self.assertEqual(q["event"]["key"], "J-1:done:1")
