import http.client
import json
import os
import unittest

from roci.api import files
from roci.cli.client import ClientError

from ._util import ServerCase


class Tokens(ServerCase):
    def setUp(self):
        super().setUp()
        self.drive_to_jobs()
        lease = self.lease()
        self.tok = {j["id"]: j["token"] for j in lease["jobs"]}
        self.start_job("J-1")
        self.start_job("J-2", "S-10")

    def status_of(self, fn):
        with self.assertRaises(ClientError) as cm:
            fn()
        return cm.exception.status, cm.exception.message

    def test_token_for_j1_cannot_post_result_for_j2(self):
        t1 = self.client(self.tok["J-1"])
        st, msg = self.status_of(lambda: t1.post("/v1/jobs/J-2/result", {"verdict": "ok", "summary": "x"}))
        self.assertEqual(st, 403)
        self.assertIn("J-1", msg)
        self.assertEqual(self.store.get_job("J-2")["state"], "running")
        t1.post("/v1/jobs/J-1/result", {"verdict": "ok", "summary": "mine"})
        self.assertEqual(self.store.get_job("J-1")["state"], "done")

    def test_token_cannot_answer_a_question(self):
        t1 = self.client(self.tok["J-1"])
        t1.post("/v1/jobs/J-1/ask", {"text": "Pick one", "options": [{"id": "A", "label": "a"}]})
        st, msg = self.status_of(lambda: t1.post("/v1/questions/Q-2/answer", {"option": "A", "via": "cli"}))
        self.assertEqual((st, msg), (403, "a job token cannot answer a question"))
        st, _ = self.status_of(lambda: t1.post("/v1/events", {"type": "question.answered", "question": "Q-2",
                                                             "body": {"answer": "A", "by": "me"}}))
        self.assertEqual(st, 403)
        self.assertEqual(self.store.get_question("Q-2")["state"], "open")

    def test_token_cannot_speak_for_the_owner(self):
        t1 = self.client(self.tok["J-1"])
        for path, body in (("/v1/say", {"text": "hi", "via": "cli"}),
                           ("/v1/goals", {"kind": "ticket", "title": "x"}),
                           ("/v1/jobs/J-1/message", {"text": "x"}),
                           ("/v1/admin/pause", {}),
                           ("/v1/effects/E-1/approve", {"via": "board"})):
            st, _ = self.status_of(lambda: t1.post(path, body))
            self.assertEqual(st, 403, path)

    def test_no_or_bad_token_is_401(self):
        st, _ = self.status_of(lambda: self.c.post("/v1/jobs/J-1/progress", {"text": "x"}))
        self.assertEqual(st, 401)
        st, _ = self.status_of(lambda: self.client("nope").post("/v1/jobs/J-1/progress", {"text": "x"}))
        self.assertEqual(st, 401)

    def test_actor_comes_from_the_token(self):
        t1 = self.client(self.tok["J-1"])
        r = t1.post("/v1/events", {"type": "job.progress", "job": "J-1", "actor": "owner",
                                   "source": "telegram", "body": {"text": "x"}})
        self.assertEqual((r["event"]["actor"], r["event"]["source"]), ("worker:sample-worker", "runner:test"))
        r = t1.post("/v1/jobs/J-1/progress", {"text": "y", "actor": "owner"})
        self.assertEqual(r["event"]["actor"], "worker:sample-worker")
        st, _ = self.status_of(lambda: t1.post("/v1/events", {"type": "job.progress", "job": "J-2",
                                                             "body": {"text": "x"}}))
        self.assertEqual(st, 403)

    def test_result_is_keyed_per_attempt(self):
        t1 = self.client(self.tok["J-1"])
        r1 = t1.post("/v1/jobs/J-1/result", {"verdict": "failed", "summary": "broke"})
        r2 = t1.post("/v1/jobs/J-1/result", {"verdict": "ok", "summary": "again"})
        self.assertEqual((r1["duplicate"], r2["duplicate"]), (False, True))
        self.assertEqual(r2["event"]["key"], "J-1:result:1")
        st, _ = self.status_of(lambda: t1.post("/v1/jobs/J-1/result", {"verdict": "great"}))
        self.assertEqual(st, 400)

    def test_retry_needs_a_new_token(self):
        t1 = self.client(self.tok["J-1"])
        t1.post("/v1/jobs/J-1/result", {"verdict": "failed", "summary": "broke"})
        self.c.post("/v1/jobs/J-1/retry", {"via": "cli"})
        self.assertEqual(self.store.get_job("J-1")["attempt"], 2)
        st, msg = self.status_of(lambda: t1.post("/v1/jobs/J-1/progress", {"text": "late"}))
        self.assertEqual(st, 403)
        self.assertIn("attempt 1", msg)

    def test_token_hash_only_in_store(self):
        raw = json.dumps(self.store.dump_projections()) + "".join(
            str(self.store.kv_get(k)) + k for k in self.store.kv_keys("api:"))
        for t in self.tok.values():
            self.assertNotIn(t, raw)


class Lease(ServerCase):
    def test_not_live_worker_is_skipped_with_progress(self):
        self.c.post("/v1/goals", {"kind": "ticket", "title": "T-1", "inputs": {"ticket": "T-1"}})
        self.step()
        r = self.lease(workers=["ticket-worker"])
        self.assertEqual(r["jobs"], [])
        self.assertEqual(r["skipped"], [{"job": "J-1", "reason": "worker not live"}])
        self.assertEqual(self.store.get_job("J-1")["state"], "ready")
        self.assertEqual(self.store.get_job("J-1")["progress"], "worker not live")
        self.lease(workers=["ticket-worker"])
        self.assertEqual(len(self.store.events(type="job.progress")), 1)

    def test_cap_capacity_reclaim_heartbeat(self):
        self.drive_to_jobs()
        r = self.lease(capacity={"sample-worker": 1})
        self.assertEqual([j["id"] for j in r["jobs"]], ["J-1"])
        r = self.lease(runner="r2")
        self.assertEqual([j["id"] for j in r["jobs"]], ["J-2"])
        r = self.lease(runner="r3")
        self.assertEqual(r["jobs"], [])
        r = self.lease(reclaim=["J-1", "J-2"])
        self.assertEqual(r["reclaimed"], ["J-1"])
        self.assertEqual([(j["id"], j["reclaimed"], j["state"]) for j in r["jobs"]], [("J-1", True, "leased")])
        self.assertEqual(r["jobs"][0]["worker_def"]["name"], "sample-worker")
        self.assertEqual(r["jobs"][0]["goal_info"]["id"], "G-2")
        self.assertEqual(r["refused"][0]["job"], "J-2")
        self.clock.advance(60)
        hb = self.c.post("/v1/runner/heartbeat", {"runner": "r1", "jobs": ["J-1", "J-2"]})
        self.assertEqual(hb["renewed"], ["J-1"])
        self.assertEqual(hb["dropped"][0]["job"], "J-2")
        self.assertEqual(self.store.get_job("J-1")["lease_until"], "2026-01-01T00:02:30Z")
        self.assertIsNotNone(self.store.kv_get("fold:runner:test"))

    def test_paused_leases_nothing(self):
        self.drive_to_jobs()
        self.c.post("/v1/admin/pause", {"via": "cli"})
        self.assertEqual(self.lease()["jobs"], [])
        self.c.post("/v1/admin/resume", {"via": "cli"})
        self.c.post("/v1/admin/pause", {"scope": "sample-worker", "via": "cli"})
        self.assertEqual(self.lease()["jobs"], [])
        self.c.post("/v1/admin/resume", {"scope": "sample-worker", "via": "cli"})
        self.assertEqual(len(self.lease()["jobs"]), 2)


class FileNames(unittest.TestCase):
    def test_refused(self):
        for bad in ("", "..", "../x", "a/../b", "/etc/passwd", "/", "a//b", "./a", "a/.", "a\\b",
                    "a\x00b", "~/x", "C:/x", "x" * 300):
            with self.assertRaises(files.BadName, msg=repr(bad)):
                files.safe_name(bad)

    def test_allowed(self):
        for ok in ("PRD.md", "logs/run.txt", "a..b", ".hidden"):
            self.assertEqual(files.safe_name(ok), ok)

    def test_job_file_stays_inside(self):
        p = files.job_file("/tmp/roci-results", "J-1", "a/b.txt")
        self.assertTrue(p.endswith(os.path.join("J-1", "a", "b.txt")))


class FileRoutes(ServerCase):
    def setUp(self):
        super().setUp()
        self.drive_to_jobs()
        self.tok = {j["id"]: j["token"] for j in self.lease()["jobs"]}

    def put(self, path, body=b"x", token=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=5)
        h = {"Authorization": "Bearer " + (token or self.tok["J-1"])}
        h.update(headers or {})
        conn.request("PUT", path, body=body, headers=h)
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r.status, json.loads(data) if data else None

    def test_dot_dot_and_absolute_refused(self):
        for path in ("/v1/jobs/J-1/files/..%2Fsecret", "/v1/jobs/J-1/files/../secret",
                     "/v1/jobs/J-1/files/a/../../b", "/v1/jobs/J-1/files//etc/passwd",
                     "/v1/jobs/J-1/files/%2Fetc%2Fpasswd", "/v1/jobs/J-1/files/%2e%2e"):
            st, body = self.put(path)
            self.assertEqual(st, 400, path)
            self.assertEqual(body["error"]["kind"], "bad_request")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "secret")))
        self.assertFalse(os.path.exists(os.path.join(self.results, "secret")))

    def test_put_get_roundtrip_and_ownership(self):
        st, body = self.put("/v1/jobs/J-1/files/out/report.md", b"# hi")
        self.assertEqual((st, body["name"], body["size"]), (201, "out/report.md", 4))
        with open(os.path.join(self.results, "J-1", "out", "report.md"), "rb") as f:
            self.assertEqual(f.read(), b"# hi")
        self.assertEqual(self.c.get_file("J-1", "out/report.md"), b"# hi")
        st, _ = self.put("/v1/jobs/J-2/files/x.txt", b"x", token=self.tok["J-1"])
        self.assertEqual(st, 403)
        with self.assertRaises(ClientError) as cm:
            self.client(self.tok["J-2"]).get_file("J-1", "out/report.md")
        self.assertEqual(cm.exception.status, 403)
        with self.assertRaises(ClientError) as cm:
            self.c.get_file("J-1", "missing.txt")
        self.assertEqual(cm.exception.status, 404)

    def test_size_limit(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=5)
        conn.putrequest("PUT", "/v1/jobs/J-1/files/big.bin")
        conn.putheader("Authorization", "Bearer " + self.tok["J-1"])
        conn.putheader("Content-Length", str(files.MAX_BYTES + 1))
        conn.endheaders()
        r = conn.getresponse()
        self.assertEqual(r.status, 413)
        r.read()
        conn.close()
        self.assertFalse(os.path.exists(os.path.join(self.results, "J-1", "big.bin")))
