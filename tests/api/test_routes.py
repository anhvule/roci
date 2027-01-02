import http.client
import json

from roci.api import ApiServer
from roci.api.app import ROUTES
from roci.cli.client import ClientError

from ._util import ServerCase


class EveryRoute(ServerCase):
    def test_every_route_once(self):
        hit = []
        real = self.srv.api.route

        def spy(method, path):
            name, params = real(method, path)
            hit.append(name)
            return name, params
        self.srv.api.route = spy
        c = self.c

        self.assertTrue(c.get("/v1/health")["ok"])
        g = self.drive_to_jobs()
        self.assertEqual(g, "G-1")
        now = c.get("/v1/now")
        self.assertEqual([j["id"] for j in now["jobs"]], ["J-1", "J-2"])
        self.assertEqual(len(c.get("/v1/goals")["goals"]), 3)
        self.assertEqual(c.get("/v1/goals/G-1")["goal"]["step"], "split")
        self.assertEqual(len(c.get("/v1/jobs", state="ready")["jobs"]), 2)
        self.assertEqual(c.get("/v1/jobs/J-1")["job"]["worker"], "sample-worker")
        self.assertEqual(c.get("/v1/questions", state="answered")["questions"][0]["option"], "yes")
        names = [w["name"] for w in c.get("/v1/workflows")["workflows"]]
        self.assertIn("sample-flow", names)
        workers = {w["name"]: w for w in c.get("/v1/workers")["workers"]}
        self.assertIn("ticket-worker", workers)
        for w in workers.values():
            self.assertTrue({"agents", "default_agent", "args", "cap", "live", "aliases"} <= set(w), w)
        agents = {a["name"]: a for a in c.get("/v1/agents")["agents"]}
        self.assertEqual(set(agents), {"claude", "codex", "agy"})   # the core pack's, always there
        self.assertEqual((agents["codex"]["prefix"], agents["codex"]["session"]), ("$", "lookup"))
        self.assertNotIn("path", agents["claude"])
        self.assertIsInstance(c.get("/v1/machines")["machines"], list)
        self.assertIn("accounts", c.get("/v1/quotas"))
        self.assertEqual(c.post("/v1/quotas/report", {"agent": "codex", "remaining_pct": 80.0})["quota"]["agent"], "codex")
        self.assertIn("records", c.get("/v1/routing/audit"))
        self.assertIn("refresh", c.post("/v1/quotas/refresh", {}))
        self.assertIn("by_agent", c.get("/v1/usage"))
        self.assertIn("candidates", c.get("/v1/routing/preview", worker="sample-worker"))
        c.pack_store_put("sample", "ns-1", "doc.md", b"hi")
        self.assertEqual([n["namespace"] for n in c.pack_store_list("sample")], ["ns-1"])
        self.assertIn("doc.md", c.pack_store_manifest("sample", "ns-1")["files"])
        self.assertEqual(c.pack_store_get("sample", "ns-1", "doc.md")[0], b"hi")
        self.assertTrue(c.request("DELETE", "/v1/packs/sample/store/ns-1/files/doc.md")["deleted"])

        lease = self.lease()
        tokens = {j["id"]: j["token"] for j in lease["jobs"]}
        self.assertEqual(sorted(tokens), ["J-1", "J-2"])
        self.assertEqual(lease["jobs"][0]["env"]["ROCI_URL"], self.srv.url)
        hb = c.post("/v1/runner/heartbeat", {"runner": "r1", "jobs": ["J-1", "J-2"]})
        self.assertEqual(hb["renewed"], ["J-1", "J-2"])
        self.start_job("J-1")
        self.start_job("J-2", "S-10")

        t1 = self.client(tokens["J-1"])
        t1.post("/v1/jobs/J-1/progress", {"text": "halfway"})
        t1.put_file("J-1", "notes/a.txt", b"hello")
        self.assertEqual(t1.get_file("J-1", "notes/a.txt"), b"hello")
        q = t1.post("/v1/jobs/J-1/ask", {"text": "Which way?", "tags": ["risk"],
                                         "options": [{"id": "A", "label": "left"}, {"id": "B", "label": "right"}]})
        self.assertEqual(q["question"], "Q-2")
        c.post("/v1/questions/Q-2/answer", {"text": "left please", "via": "cli"})
        t1.post("/v1/jobs/J-1/handoff", {"kind": "review", "inputs": {"pr": 1}, "note": "n"})
        d1 = t1.post("/v1/jobs/J-1/delegate", {"role": "review", "worker": "sample-worker", "inputs": {"mode": "QUICK"}})
        self.assertEqual(d1["parent_job"], "J-1")
        d2 = c.post("/v1/delegate", {"goal": "G-1", "role": "review", "worker": "sample-worker", "via": "cli"})
        self.assertEqual(d2["goal"], "G-1")
        c.post("/v1/jobs/J-2/message", {"text": "hurry", "via": "cli"})
        self.assertEqual(c.get("/v1/jobs/J-2")["inbox"][0]["text"], "Owner (via Roci): hurry")
        self.assertEqual(c.get("/v1/goals/G-1/screen")["goal"], "G-1")
        self.assertEqual(c.get("/v1/jobs/J-2/screen")["job"], "J-2")
        self.assertTrue(c.post("/v1/jobs/J-2/keys", {"keys": "enter", "via": "board"})["ok"])
        self.assertIn("messages", c.get("/v1/chat/recent"))
        t1.post("/v1/jobs/J-1/result", {"verdict": "ok", "summary": "a done"})
        c.post("/v1/jobs/J-2/cancel", {"via": "cli"})
        self.step()
        c.post("/v1/events", {"type": "job.cleaned", "job": "J-2", "source": "runner:test"})
        # J-2 is cleaned now; a lost/failed job is needed for retry
        with self.assertRaises(ClientError) as cm:
            c.post("/v1/jobs/J-2/retry", {"via": "cli"})
        self.assertEqual(cm.exception.status, 409)
        evs = c.get("/v1/events", goal="G-2", type="job.result,job.progress")["events"]
        self.assertEqual([e["type"] for e in evs], ["job.progress", "job.result"])
        self.assertEqual(evs[1]["actor"], "worker:sample-worker")

        self.store.append({"type": "effect.requested", "goal": "G-1", "source": "test",
                           "body": {"kind": "note.send", "payload": {"text": "x"}, "policy": "tap"}})
        self.store.append({"type": "effect.requested", "goal": "G-1", "source": "test",
                           "body": {"kind": "note.send", "payload": {"text": "y"}, "policy": "tap"}})
        c.post("/v1/effects/E-1/approve", {"via": "board"})
        c.post("/v1/effects/E-2/decline", {"via": "telegram"})
        self.assertEqual(self.store.get_effect("E-1")["state"], "pending")
        self.assertEqual(self.store.get_effect("E-2")["state"], "declined")

        c.post("/v1/admin/pause", {"scope": "sample", "via": "cli"})
        c.post("/v1/admin/resume", {"scope": "sample", "via": "cli"})
        c.post("/v1/goals/G-1/pause", {"via": "cli"})
        self.assertTrue(self.store.paused("G-1"))
        c.post("/v1/goals/G-1/resume", {"via": "cli"})
        self.assertFalse(self.store.paused("G-1"))
        r = c.post("/v1/goals/G-1/inputs", {"set": {"ai": "codex"}, "via": "cli"})
        self.assertEqual(r["inputs"]["agent"], "codex")         # `ai` is the old word for `agent`
        self.assertNotIn("ai", r["inputs"])
        self.assertEqual(c.post("/v1/goals/G-1/inputs", {"set": {"agent": "GPT"}, "via": "cli"})["inputs"]["agent"],
                         "codex")                               # an agent word becomes its name
        with self.assertRaises(ClientError) as ew:
            c.post("/v1/goals/G-1/words", {"words": "updated", "via": "cli"})
        self.assertEqual(ew.exception.status, 409)
        c.post("/v1/goals/G-1/park", {"via": "cli"})
        self.assertEqual(self.store.get_goal("G-1")["state"], "parked")
        r = c.post("/v1/goals/G-1/clean", {"via": "cli"})
        self.assertEqual(r["cancelled"], [d2["job"]])
        c.post("/v1/goals/G-1/stop", {"via": "cli"})
        self.assertEqual(self.store.get_goal("G-1")["state"], "dropped")
        self.assertEqual([j for j in c.get("/v1/now")["jobs"] if j["goal"] == "G-1"], [])
        self.assertEqual(c.post("/v1/goals/G-1/message", {"text": "hi", "via": "cli"})["plan"]["how"], "refuse")

        g2 = c.post("/v1/goals", {"kind": "sample", "title": "paused stop", "via": "cli"})["goal"]
        self.store.append({"type": "job.created", "goal": g2, "source": "core",
                           "body": {"step": "work", "kind": "work", "worker": "sample-worker", "attempt": 1}})
        c.post(f"/v1/goals/{g2}/pause", {"via": "board"})
        self.assertIn(g2, c.get("/v1/now")["paused"])
        c.post(f"/v1/goals/{g2}/stop", {"via": "board"})
        now = c.get("/v1/now")
        self.assertNotIn(g2, now["paused"])
        self.assertEqual([j for j in now["jobs"] if j["goal"] == g2], [])
        self.assertEqual(c.post("/v1/goals/G-1/open", {"via": "cli"})["plan"]["how"], "refuse")
        with self.assertRaises(ClientError) as no_window:
            c.post("/v1/goals/G-1/terminal", {"via": "board"})
        self.assertEqual(no_window.exception.status, 409)
        self.assertEqual(c.get("/v1/goals/G-1/session")["plan"]["text"], "G-1 is dropped; nothing to prompt.")

        rid = c.post("/v1/rules", {"text": "Say it short", "via": "cli"})["rule"]["id"]
        self.assertEqual([r["id"] for r in c.get("/v1/rules")["rules"]], [rid])
        c.request("DELETE", f"/v1/rules/{rid}", {"via": "cli"})
        self.assertIsNone(c.get("/v1/restart")["wanted"])
        self.assertEqual(c.post("/v1/restart", {"reason": "test"})["wanted"]["reasons"], ["test"])

        conn = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=5)
        conn.request("GET", "/v1/stream?after=0", headers={})
        resp = conn.getresponse()
        self.assertEqual(resp.getheader("Content-Type"), "text/event-stream")
        resp.fp.readline()
        resp.close()      # the stream never ends, so the response keeps the socket open
        conn.close()

        page = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=5)
        page.request("GET", "/")
        r = page.getresponse()
        self.assertEqual(r.status, 200)
        self.assertIn(b"Roci", r.read())
        page.close()

        all_handlers = {h for _, _, h in ROUTES}
        self.assertEqual(all_handlers - set(hit), set())


class Errors(ServerCase):
    def raw(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r.status, (json.loads(data) if data else None)

    def test_error_shape(self):
        st, body = self.raw("GET", "/v1/nope")
        self.assertEqual(st, 404)
        self.assertEqual(set(body["error"]), {"kind", "message"})
        st, body = self.raw("DELETE", "/v1/goals")
        self.assertEqual((st, body["error"]["kind"]), (405, "method_not_allowed"))
        st, body = self.raw("POST", "/v1/goals", body=b"[1]")
        self.assertEqual((st, body["error"]["kind"]), (400, "bad_request"))
        st, body = self.raw("POST", "/v1/goals", body=b"{not json")
        self.assertEqual(st, 400)
        st, body = self.raw("GET", "/v1/goals/G-99")
        self.assertEqual((st, body["error"]["message"]), (404, "unknown goal G-99"))
        st, body = self.raw("POST", "/v1/goals", body=json.dumps({"kind": "nope", "title": "x"}).encode())
        self.assertEqual(st, 400)
        self.assertIn("no workflow handles goal kind 'nope'", body["error"]["message"])
        st, body = self.raw("POST", "/v1/say", body=json.dumps({"text": "hi", "via": "fax"}).encode())
        self.assertEqual(st, 400)

    def test_rejected_event_is_409(self):
        self.drive_to_jobs()
        with self.assertRaises(ClientError) as cm:
            self.c.post("/v1/events", {"type": "job.started", "job": "J-1", "body": {"session": "S-1"}})
        self.assertEqual(cm.exception.status, 409)
        self.assertIn("not leased", cm.exception.message)

    def test_effect_approval_only_from_tap_channels(self):
        self.drive_to_jobs()
        self.store.append({"type": "effect.requested", "goal": "G-1", "source": "test",
                           "body": {"kind": "note.send", "payload": {}, "policy": "tap"}})
        with self.assertRaises(ClientError) as cm:
            self.c.post("/v1/effects/E-1/approve", {"via": "cli"})
        self.assertEqual(cm.exception.status, 403)
        self.assertEqual(self.store.get_effect("E-1")["state"], "waiting_tap")

    def test_answer_checks(self):
        self.drive_to_jobs()
        with self.assertRaises(ClientError) as cm:
            self.c.post("/v1/questions/Q-1/answer", {"option": "yes", "via": "cli"})
        self.assertEqual(cm.exception.status, 409)

    def test_goal_stamped_owner(self):
        r = self.c.post("/v1/goals", {"kind": "ticket", "title": "T-1", "inputs": {"ticket": "T-1"},
                                      "links": {"ticket": "T-1"}, "via": "board", "actor": "worker:x"})
        ev = self.store.events(type="goal.created")[0]
        self.assertEqual((ev.actor, ev.source), ("owner", "board"))
        self.assertEqual(r["goal"], "G-1")
        self.assertEqual(self.store.get_goal("G-1")["space"], "roci-ticketpack")


class Binding(ServerCase):
    def test_binds_loopback_only(self):
        self.assertEqual(self.srv.host, "127.0.0.1")
        self.assertTrue(self.srv.url.startswith("http://127.0.0.1:"))
        for host in ("0.0.0.0", "::", "100.64.0.1", ""):
            with self.assertRaises(ValueError):
                ApiServer(self.store, self.reg, results_dir=self.results, host=host, port=0)
