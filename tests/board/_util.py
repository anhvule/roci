"""A live API server with the sample pack and a scripted scene the board views read."""

import os
import shutil
import socket
import tempfile
import threading
import unittest

from roci.api import ApiServer
from roci.cli.client import Client
from roci.engine import Core
from roci.packs import load_packs
from roci.store import Store

HERE = os.path.dirname(os.path.abspath(__file__))
TESTS = os.path.dirname(HERE)
SAMPLE = os.path.join(TESTS, "fixtures", "pack_sample")
OWNER = "tester"


class CoreServer(ApiServer):
    """An API server whose `stop()` looks like the core's process exiting: the connections
    clients keep open are closed too. `ApiServer.stop()` alone closes only the listening socket,
    and its handler threads go on answering a browser's kept-open connections."""

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self._accepted = []
        accept = self.httpd.get_request

        def get_request():
            conn, addr = accept()
            self._accepted.append(conn)
            return conn, addr

        self.httpd.get_request = get_request

    def stop(self) -> None:
        super().stop()          # nothing is accepted after this
        for conn in self._accepted:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass            # already closed


class BoardCase(unittest.TestCase):
    packs = (SAMPLE,)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="roci-board-test-")
        self.store = Store.open(os.path.join(self.tmp, "roci.db"), OWNER)
        self.reg = load_packs(list(self.packs))
        self.core = Core(self.store, self.reg, strict=True)
        self.step_lock = threading.Lock()
        self.step_errors = []
        self.srv = self.start_server()
        self.c = Client(self.srv.url)

    def start_server(self, port=0):
        return CoreServer(self.store, self.reg, results_dir=os.path.join(self.tmp, "results"), port=port,
                          machine="test", owner_actor=OWNER, owner_name="Tester",
                          on_append=self.step).start()

    def tearDown(self):
        try:
            self.srv.stop()
        except Exception:
            pass
        self.store.close()
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.assertEqual(self.step_errors, [], "the core raised during the test")

    def step(self):
        """Runs after every event the API appends (`on_append`) and after direct appends."""
        with self.step_lock:
            try:
                self.core.step(_now())
            except Exception as e:      # the API swallows on_append errors; keep them for the test
                self.step_errors.append(repr(e))
                raise

    def append(self, type_, body, **kw):
        ev = self.store.record({"type": type_, "source": kw.pop("source", "test"), "body": body, **kw})
        self.assertFalse(ev.rejected, f"{type_} rejected: {ev.rejected}")
        self.step()
        return ev

    def scene(self) -> dict:
        """G-1 split into parts (one done, one running after a manager answer, one blocked),
        a goal waiting on the owner's answer, a goal waiting for an event, an effect waiting for
        a tap, a dry-run effect and a manager decision."""
        c = self.c
        g1 = c.post("/v1/goals", {"kind": "sample", "title": "Demo split", "via": "cli",
                                  "inputs": {"count": 3, "parts": ["a", "b", "c"]},
                                  "links": {"ticket": "TCK-1", "pr": "https://example.invalid/pr/1"}})["goal"]
        c.post("/v1/say", {"text": "go", "via": "cli", "reply_to": g1})
        q1 = self.store.list_questions(goal=g1)[0]["id"]
        c.post(f"/v1/questions/{q1}/answer", {"option": "yes", "via": "telegram"})
        lease = c.post("/v1/runner/lease", {"runner": "r1", "machine": "test", "workers": ["sample-worker"]})
        jobs = {j["id"]: j for j in lease["jobs"]}
        self.assertEqual(len(jobs), 2, lease)
        j_done, j_run = sorted(jobs)
        for jid in (j_done, j_run):
            self.append("session.started", {"job": jid, "attempt": 1, "machine": "test", "backend": "fake",
                                            "terminal_name": f"g-sample-{jid.lower()}", "status": "working"},
                        job=jid, source="runner:test")
            sid = self.store.session_for_job(jid)["id"]
            self.append("job.started", {"session": sid}, job=jid, source="runner:test")
        done = Client(self.srv.url, token=jobs[j_done]["token"])
        done.post(f"/v1/jobs/{j_done}/progress", {"text": "halfway"})
        done.post(f"/v1/jobs/{j_done}/result", {"verdict": "ok", "summary": "Part done.",
                                                "outputs": [{"name": "notes", "url": "https://example.invalid/n"}]})
        run = Client(self.srv.url, token=jobs[j_run]["token"])
        q2 = run.post(f"/v1/jobs/{j_run}/ask", {"text": "Which format?", "tags": ["risk"], "blocking": True,
                                                "options": [{"id": "A", "label": "Plain"}, {"id": "B", "label": "Rich"}]})["question"]
        g_run = self.store.get_job(j_run)["goal"]
        self.append("question.routed", {"to": "manager", "note": "no settled answer"}, question=q2)
        self.append("question.answered", {"answer": "Plain", "option": "A", "by": "agent:manager",
                                          "source": "the pack's style notes"},
                    question=q2, actor="agent:manager", source="core")
        self.append("manager.decided", {"reason": "Plain text matches the earlier parts.",
                                        "actions": [{"type": "answer_question", "question": q2}]},
                    goal=g_run, actor="agent:manager", source="core")
        run.post("/v1/events", {"type": "job.resumed", "body": {}})
        run.post(f"/v1/jobs/{j_run}/progress", {"text": "writing part b"})
        g_ask = c.post("/v1/goals", {"kind": "sample", "title": "Needs an answer", "via": "cli",
                                     "inputs": {"count": 1, "parts": ["x"]}})["goal"]
        c.post("/v1/say", {"text": "go", "via": "cli", "reply_to": g_ask})
        q3 = self.store.list_questions(goal=g_ask)[0]["id"]
        g_wait = c.post("/v1/goals", {"kind": "sample", "title": "Waits for a word", "via": "cli",
                                      "inputs": {"count": 1, "parts": ["y"]}})["goal"]
        e_tap = self.append("effect.requested", {"kind": "note.send", "payload": {"text": "hello"}, "policy": "tap",
                                                 "describe": {"target": "the notes channel", "draft": "Hello there"}},
                            goal=g_run, key="board-test:tap").body["effect"]
        e_dry = self.append("effect.requested", {"kind": "note.send", "payload": {"text": "fyi"}, "policy": "auto",
                                                 "describe": {"target": "the notes channel", "draft": "FYI"}},
                            goal=g1, key="board-test:auto").body["effect"]
        self.append("effect.sent", {"effect": e_dry, "result": {}, "dry_run": True}, source="effect:note.send")
        return {"g1": g1, "j_done": j_done, "j_run": j_run, "g_done": self.store.get_job(j_done)["goal"],
                "g_run": g_run, "q2": q2, "g_ask": g_ask, "q3": q3, "g_wait": g_wait,
                "e_tap": e_tap, "e_dry": e_dry}


def _now():
    from roci import ids
    return ids.utc_now()


def expected_transitions(wf: dict) -> set:
    """(from, label, to) for every transition the workflow defines, from `GET /v1/workflows`."""
    out = set()
    for step in wf["steps"]:
        for label, to in (step.get("on") or {}).items():
            out.add((step["id"], label, to))
        if step.get("after"):
            dur, to = (x.strip() for x in step["after"].split("->", 1))
            out.add((step["id"], "after " + dur, to))
    return out
