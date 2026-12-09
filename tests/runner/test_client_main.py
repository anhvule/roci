import contextlib
import io
import json
import os
import shutil
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from roci.engine.templates import TemplateError
from roci.model import Event
from roci.runner import build, main
from roci.runner.client import ApiClient, StoreClient
from roci.runner.native import REPORT, NativeAdapter
from roci.packs import load_packs

from ._util import PACK, RunnerCase


class _Api(BaseHTTPRequestHandler):
    seen: list = []
    answers: dict = {}

    def _reply(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n)) if n else None
        type(self).seen.append((self.command, self.path, body))
        code, resp = type(self).answers.get((self.command, self.path.split("?")[0]), (200, {}))
        data = json.dumps(resp).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = _reply

    def log_message(self, *a):
        pass


class ApiClientTest(unittest.TestCase):
    def setUp(self):
        _Api.seen = []
        _Api.answers = {}
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), _Api)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.c = ApiClient(f"http://127.0.0.1:{self.srv.server_address[1]}")

    def test_routes(self):
        _Api.answers[("POST", "/v1/runner/lease")] = (200, {"jobs": [{"id": "J-1", "state": "leased",
                                                                       "token": "t"}]})
        _Api.answers[("GET", "/v1/jobs/J-1")] = (200, {"job": {"id": "J-1", "state": "running"},
                                                       "sessions": [{"id": "S-1", "closed": None}],
                                                       "inbox": [{"seq": 4, "text": "hi", "sent": 0}],
                                                       "questions": [{"id": "Q-1", "state": "answered"},
                                                                     {"id": "Q-2", "state": "open"}]})
        _Api.answers[("POST", "/v1/events")] = (200, {"event": {"seq": 9, "body": {"session": "S-2"}}})
        jobs = self.c.lease(runner="m5", machine="m5", workers=["w"], capacity={"w": 1}, reclaim=[],
                            now="x")
        self.assertEqual(jobs[0]["token"], "t")
        self.assertEqual(_Api.seen[-1], ("POST", "/v1/runner/lease", {"runner": "m5", "machine": "m5",
                                                                       "workers": ["w"],
                                                                       "capacity": {"w": 1}, "reclaim": []}))
        self.assertEqual(self.c.get_job("J-1")["state"], "running")
        self.assertEqual([s["id"] for s in self.c.sessions("J-1")], ["S-1"])
        self.assertEqual(self.c.inbox("J-1")[0]["seq"], 4)
        self.assertEqual([q["id"] for q in self.c.questions("J-1", state="answered")], ["Q-1"])
        _Api.answers[("GET", "/v1/questions")] = (200, {"questions": [{"id": "Q-3", "state": "open"}]})
        self.assertEqual([q["id"] for q in self.c.questions(goal="G-1")], ["Q-3"])
        self.assertEqual(_Api.seen[-1][1], "/v1/questions?goal=G-1")
        self.assertEqual(self.c.append({"type": "x"})["body"]["session"], "S-2")
        self.c.heartbeat(runner="m5", machine="m5", jobs=["J-1"], now="x")
        self.assertEqual(_Api.seen[-1][1], "/v1/runner/heartbeat")
        self.c.request_manager(goal="G-1", job="J-1", reason="r", key="k", now="x")
        self.assertEqual(_Api.seen[-1], ("POST", "/v1/runner/manager",
                                         {"goal": "G-1", "job": "J-1", "reason": "r", "key": "k"}))
        self.c.events(goal="G-1", type="session.resumed")
        self.assertEqual(_Api.seen[-1][1], "/v1/events?goal=G-1&type=session.resumed")

    def test_refused_event_comes_back_rejected(self):
        _Api.answers[("POST", "/v1/events")] = (409, {"error": {"kind": "conflict", "message": "closed"}})
        ev = self.c.append({"type": "session.closed", "body": {"session": "S-1"}})
        self.assertIn("409", ev["body"]["_rejected"])

    def test_dialog_history_can_read_past_the_first_event_page(self):
        pages = [{"events": [{"seq": i} for i in range(1, 201)]},
                 {"events": [{"seq": 201, "type": "question.asked"}]}]
        queries = []

        def request(method, path, *, query):
            queries.append(dict(query))
            return pages[len(queries) - 1]

        with patch.object(self.c, "_req", side_effect=request):
            events = self.c.events(goal="G-1", all_pages=True)
        self.assertEqual([q.get("after") for q in queries], [None, 200])
        self.assertEqual(events[-1], {"seq": 201, "type": "question.asked"})

    def test_missing_job_is_none(self):
        _Api.answers[("GET", "/v1/jobs/J-9")] = (404, {"error": {"kind": "not_found"}})
        self.assertIsNone(self.c.get_job("J-9"))


class NativeAdapterTest(RunnerCase):
    def test_texts(self):
        w = self.registry.worker("agent")
        a = NativeAdapter(w)
        job = {"id": "J-1", "goal": "G-1", "inputs": {"ticket": "X-9"}}
        self.assertEqual(a.kickoff(job, w), f"Build ticket X-9.\n\n{REPORT}")
        self.assertEqual(a.resume_text(job), "Continue ticket X-9.")
        self.assertEqual(a.cleanup_text(job), "Clean up ticket X-9.")
        self.assertEqual(a.observe(job, {}, None), [])
        for word in ("roci result", "roci ask", "roci handoff"):
            self.assertIn(word, REPORT)
        with self.assertRaises(TemplateError):
            a.kickoff({"id": "J-1", "inputs": {}}, w)


class MainTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="roci-main-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.cfg_path = os.path.join(self.tmp, "roci.toml")
        with open(self.cfg_path, "w") as f:
            f.write(f'machine = "m1"\nstate_dir = "{self.tmp}/state"\n'
                    f'[packs]\npaths = ["{PACK}"]\n[runner]\nbackends = ["fake"]\ntick_s = 1\n')

    def test_build_from_config(self):
        from roci.config import load_config
        from roci.store import Store
        store = Store.open(":memory:")
        self.addCleanup(store.close)
        r = build(load_config(self.cfg_path), client=StoreClient(store))
        self.assertEqual(r.machine, "m1")
        self.assertEqual(list(r.backends), ["fake"])
        self.assertEqual(r.api_url, "http://127.0.0.1:7624")
        r.start()
        self.assertEqual(store.events(type="runner.online")[0].body["machine"], "m1")

    def test_bad_config_exits_2(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(main(["--config", os.path.join(self.tmp, "missing.toml")]), 2)
        self.assertIn("missing.toml", err.getvalue())


class CrashBetweenStartsTest(RunnerCase):
    def test_session_recorded_but_job_not_started_is_finished_not_restarted(self):
        g = self.goal()
        j = self.job(g)
        self.record("job.leased", {"runner": "m1", "until": "2026-11-22T10:01:30Z"}, job=j)
        self.record("session.started", {"job": j, "attempt": 1, "machine": "m1", "backend": "fake",
                                        "terminal_name": "g1-agent-j1", "terminal_address": "t1",
                                        "status": "starting"}, job=j)
        self.runner.start()
        self.assertEqual(self.store.get_job(j)["state"], "running")
        self.assertEqual(len(self.store.list_sessions(job=j)), 1)


if __name__ == "__main__":
    unittest.main()
