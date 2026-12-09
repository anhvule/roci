"""Owner from config, goal clean, token event limits, file upload safety, result answer/source."""

import http.client
import json
import os
import threading

from roci.api import Request, serve
from roci.cli.client import Client, ClientError
from roci.config import parse_config

from ._util import ServerCase


class Owner(ServerCase):
    def test_defaults_name_no_one(self):
        self.drive_to_jobs()
        self.c.post("/v1/jobs/J-1/message", {"text": "hi", "via": "cli"})
        self.assertEqual(self.store.inbox("J-1")[0]["text"], "Owner (via Roci): hi")
        self.assertEqual(self.store.events(type="goal.created")[0].actor, "owner")

    def test_owner_comes_from_the_config(self):
        cfg = parse_config(f'state_dir = "{self.tmp}/other"\n[api]\nport = 0\n'
                           '[owner]\nactor = "lead"\nname = "Lead"\n')
        srv = serve(self.store, self.reg, cfg, clock=self.clock)
        try:
            c = Client(srv.url)
            c.post("/v1/goals", {"kind": "sample", "title": "Demo",
                                 "inputs": {"count": 1, "parts": ["a"]}, "via": "cli"})
            self.assertEqual(self.store.events(type="goal.created")[0].actor, "lead")
            r = c.post("/v1/goals/G-1/park", {"via": "cli"})
            self.assertEqual(r["event"]["body"]["reason"], "park by lead via cli")
        finally:
            srv.stop()


class Clean(ServerCase):
    def test_clean_cancels_active_jobs(self):
        self.drive_to_jobs()
        tok = {j["id"]: j["token"] for j in self.lease()["jobs"]}
        self.start_job("J-1")
        r = self.c.post("/v1/goals/G-2/clean", {"via": "cli"})
        self.assertEqual(r["cancelled"], ["J-1"])
        self.assertIsInstance(r["open_sessions"], list)
        self.assertEqual(self.store.get_job("J-1")["state"], "cancelled")
        self.assertEqual(self.store.get_job("J-2")["state"], "leased")
        ev = self.store.events(type="job.cancelled")[0]
        self.assertEqual((ev.actor, ev.source, ev.job), ("owner", "cli", "J-1"))
        self.assertEqual(self.c.post("/v1/goals/G-2/clean", {"via": "cli"})["cancelled"], [])
        with self.assertRaises(ClientError) as cm:
            self.client(tok["J-2"]).post("/v1/goals/G-3/clean", {"via": "cli"})
        self.assertEqual(cm.exception.status, 403)
        self.assertEqual(self.store.get_job("J-2")["state"], "leased")
        with self.assertRaises(ClientError) as cm:
            self.c.post("/v1/goals/G-99/clean", {"via": "cli"})
        self.assertEqual(cm.exception.status, 404)

    def test_clean_on_a_finished_goal_cleans_its_finished_jobs(self):
        self.drive_to_jobs()
        self.lease()
        self.start_job("J-1")
        self.c.post("/v1/goals/G-2/clean", {"via": "cli"})
        self.c.post("/v1/goals/G-2/stop", {"via": "cli"})
        r = self.c.post("/v1/goals/G-2/clean", {"via": "cli"})
        self.assertEqual((r["cancelled"], r["cleaned"]), ([], ["J-1"]))
        self.assertEqual(self.store.get_job("J-1")["state"], "cleaned")


class TokenEvents(ServerCase):
    def test_token_cannot_append_result_or_question_through_events(self):
        self.drive_to_jobs()
        tok = {j["id"]: j["token"] for j in self.lease()["jobs"]}
        self.start_job("J-1")
        t1 = self.client(tok["J-1"])
        for type_, body in (("job.result", {"verdict": "great"}),
                            ("job.result", {"verdict": "ok", "summary": "x"}),
                            ("question.asked", {"options": [{"id": "A"}] * 9})):
            with self.assertRaises(ClientError) as cm:
                t1.post("/v1/events", {"type": type_, "job": "J-1", "body": body})
            self.assertEqual(cm.exception.status, 403, type_)
        self.assertEqual(self.store.get_job("J-1")["state"], "running")
        self.assertEqual(self.store.list_questions(job="J-1"), [])
        t1.post("/v1/events", {"type": "job.progress", "job": "J-1", "body": {"text": "ok"}})
        self.assertEqual(self.store.get_job("J-1")["progress"], "ok")


class _SlowBody:
    """A request body that hands over its first half, then waits for `go` before the rest."""

    def __init__(self, data: bytes, go: threading.Event, halfway: threading.Event):
        self.data, self.go, self.halfway, self.pos = data, go, halfway, 0

    def read(self, n):
        if self.pos >= len(self.data) // 2 and not self.go.is_set():
            self.halfway.set()
            self.go.wait(5)
        end = min(self.pos + n, len(self.data) // 2 if not self.go.is_set() else len(self.data))
        chunk = self.data[self.pos:end]
        self.pos = end
        return chunk


class Files(ServerCase):
    def setUp(self):
        super().setUp()
        self.drive_to_jobs()
        self.tok = {j["id"]: j["token"] for j in self.lease()["jobs"]}

    def put(self, name, body=b"x"):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=5)
        conn.request("PUT", f"/v1/jobs/J-1/files/{name}", body=body,
                     headers={"Authorization": "Bearer " + self.tok["J-1"]})
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r.status, json.loads(data) if data else None

    def test_two_uploads_of_one_name_do_not_share_a_temp_file(self):
        api = self.srv.api
        slow_data = b"A" * 200
        go, halfway = threading.Event(), threading.Event()
        out = {}

        def slow():
            out["slow"] = api.handle(Request("PUT", "/v1/jobs/J-1/files/r.txt",
                                             headers={"authorization": "Bearer " + self.tok["J-1"]},
                                             rfile=_SlowBody(slow_data, go, halfway),
                                             length=len(slow_data)))

        t = threading.Thread(target=slow)
        t.start()
        self.assertTrue(halfway.wait(5))
        fast = api.handle(Request("PUT", "/v1/jobs/J-1/files/r.txt",
                                  headers={"authorization": "Bearer " + self.tok["J-1"]},
                                  body=b"B" * 10, length=10))
        go.set()
        t.join(5)
        self.assertEqual((fast.status, out["slow"].status), (201, 201))
        with open(os.path.join(self.results, "J-1", "r.txt"), "rb") as f:
            self.assertEqual(f.read(), slow_data)
        self.assertEqual(os.listdir(os.path.join(self.results, "J-1")), ["r.txt"])

    def test_old_fixed_part_name_is_not_used(self):
        os.makedirs(os.path.join(self.results, "J-1", "x.txt.part"))
        st, body = self.put("x.txt", b"hello")
        self.assertEqual((st, body["size"]), (201, 5))

    def test_file_folder_clashes_are_409_with_a_json_body(self):
        self.assertEqual(self.put("a")[0], 201)
        st, body = self.put("a/b")
        self.assertEqual((st, body["error"]["kind"]), (409, "conflict"))
        self.assertIn("cannot store a/b", body["error"]["message"])
        self.assertEqual(self.put("d/e")[0], 201)
        st, body = self.put("d")
        self.assertEqual((st, body["error"]["kind"]), (409, "conflict"))
        self.assertIn("is a folder", body["error"]["message"])
        self.assertEqual(sorted(os.listdir(os.path.join(self.results, "J-1"))), ["a", "d"])


class ResultAnswer(ServerCase):
    def test_answer_and_source_must_be_text(self):
        self.drive_to_jobs()
        tok = {j["id"]: j["token"] for j in self.lease()["jobs"]}
        self.start_job("J-1")
        t1 = self.client(tok["J-1"])
        for bad in ({"answer": 5}, {"answer": ""}, {"answer": "x", "source": ["doc"]}, {"source": "  "}):
            with self.assertRaises(ClientError) as cm:
                t1.post("/v1/jobs/J-1/result", {"verdict": "ok", "summary": "s", **bad})
            self.assertEqual(cm.exception.status, 400, bad)
            self.assertIn("must be non-empty text", cm.exception.message)
        t1.post("/v1/jobs/J-1/result", {"verdict": "ok", "summary": "s", "answer": "use v2",
                                        "source": "docs/api.md"})
        r = self.store.get_job("J-1")["result"]
        self.assertEqual((r["answer"], r["source"]), ("use v2", "docs/api.md"))
