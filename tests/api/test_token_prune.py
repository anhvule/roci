"""Token records: the sweep deletes those no write will ever accept again, and only those."""

import json
import logging
import os

from roci.api import ApiServer, tokens
from roci.cli.client import Client, ClientError
from roci.config import parse_config
from roci.daemon import Daemon
from roci.model import JOB_STATES
from roci.store import Store

from ._util import STOP_POLL_S, ServerCase

WRITES = {
    "result": lambda c: c.post("/v1/jobs/J-1/result", {"verdict": "ok", "summary": "late"}),
    "progress": lambda c: c.post("/v1/jobs/J-1/progress", {"text": "late"}),
    "ask": lambda c: c.post("/v1/jobs/J-1/ask", {"text": "Late?", "options": [{"id": "A", "label": "a"}]}),
    "handoff": lambda c: c.post("/v1/jobs/J-1/handoff", {"kind": "sample"}),
    "delegate": lambda c: c.post("/v1/jobs/J-1/delegate",
                                 {"worker": "sample-worker", "prompt": "x", "role": "review"}),
    "file": lambda c: c.put_file("J-1", "late.txt", b"x"),
    "event": lambda c: c.post("/v1/events", {"type": "job.progress", "job": "J-1", "body": {"text": "late"}}),
}
REFUSED = {w: (403, "forbidden") for w in WRITES}
UNKNOWN = {w: (401, "unauthorized") for w in WRITES}
OPEN = {"result": "duplicate", "progress": (409, "conflict"), "ask": "ok", "handoff": "ok",
        "delegate": "ok", "file": "ok", "event": (409, "conflict")}


class TokenPrune(ServerCase):
    def setUp(self):
        super().setUp()
        self.drive_to_jobs()
        self.tok = {j["id"]: j["token"] for j in self.lease()["jobs"]}
        self.start_job("J-1")
        self.start_job("J-2", "S-10")

    def event(self, type_, body=None):
        self.c.post("/v1/events", {"type": type_, "job": "J-1", "body": body or {}, "source": "runner:test"})

    def finish(self, state):
        """Take J-1 from running to `state` ("retried": failed, then ready as attempt 2)."""
        if state in ("done", "cleaned", "failed", "retried"):
            verdict = "ok" if state in ("done", "cleaned") else "failed"
            self.client(self.tok["J-1"]).post("/v1/jobs/J-1/result", {"verdict": verdict, "summary": "s"})
        if state in ("lost", "cancelled", "cleaned"):
            self.event("job." + state, {"reason": "test"})
        if state == "retried":
            self.c.post("/v1/jobs/J-1/retry", {"via": "cli"})
        self.assertEqual(self.store.get_job("J-1")["state"], "ready" if state == "retried" else state)

    def records(self, job="J-1"):
        recs = [json.loads(self.store.kv_get(k)) for k in self.store.kv_keys(tokens.PREFIX)]
        return [r["attempt"] for r in recs if r["job"] == job]

    def late(self, writes=WRITES):
        """`{write: (status, kind) | "ok" | "duplicate"}` for J-1's first token."""
        out, c = {}, self.client(self.tok["J-1"])
        for name in writes:
            try:
                out[name] = "duplicate" if WRITES[name](c).get("duplicate") else "ok"
            except ClientError as e:
                out[name] = (e.status, e.kind)
        return out

    def test_records_go_when_every_write_is_refused(self):
        for state in ("cancelled", "cleaned", "retried"):
            with self.subTest(state):
                self.tearDown()
                self.setUp()
                self.lease(reclaim=["J-1"])         # a reclaim mints a second token: both must go
                self.assertEqual(self.records(), [1, 1])
                self.finish(state)
                self.assertEqual(self.late(), REFUSED)
                self.assertEqual(tokens.prune(self.store), 2)
                self.assertEqual(self.records(), [])
                self.assertEqual(self.late(), UNKNOWN)
                self.assertEqual(self.records("J-2"), [1], "another job's record stays")

    def test_a_removed_token_reads_files_like_a_request_with_no_token(self):
        self.client(self.tok["J-2"]).put_file("J-2", "a.txt", b"x")
        self.finish("cancelled")
        with self.assertRaises(ClientError) as cm:
            self.client(self.tok["J-1"]).get_file("J-2", "a.txt")
        self.assertEqual((cm.exception.status, cm.exception.kind), (403, "forbidden"))
        tokens.prune(self.store)
        self.assertEqual(self.client(self.tok["J-1"]).get_file("J-2", "a.txt"), b"x")
        self.assertEqual(self.c.get_file("J-2", "a.txt"), b"x")

    def test_a_job_whose_session_may_still_write_keeps_its_records(self):
        for state in ("done", "failed", "lost"):
            with self.subTest(state):
                self.tearDown()
                self.setUp()
                self.finish(state)
                self.assertEqual(tokens.prune(self.store), 0)
                self.assertEqual(self.records(), [1])
                want = {**OPEN, "result": (409, "conflict")} if state == "lost" else OPEN
                self.assertEqual(self.late(), want)

    def test_active_tokens_work_after_the_prune_and_a_restart(self):
        self.finish("retried")
        [j1] = [j for j in self.lease()["jobs"] if j["id"] == "J-1"]
        self.assertEqual(sorted(self.records()), [1, 2])
        self.assertEqual(tokens.prune(self.store), 1)
        self.assertEqual(self.records(), [2], "only the older attempt's record goes")
        self.srv.stop()
        self.store.close()
        self.store = Store.open(self.db)
        self.srv = ApiServer(self.store, self.reg, results_dir=self.results, port=0, clock=self.clock,
                             machine="test", stop_poll_s=STOP_POLL_S).start()
        self.assertEqual(tokens.prune(self.store), 0)
        for job, tok in (("J-1", j1["token"]), ("J-2", self.tok["J-2"])):
            Client(self.srv.url, token=tok).post(f"/v1/jobs/{job}/progress", {"text": "still here"})
            self.assertEqual(self.store.get_job(job)["progress"], "still here")

    def test_no_state_but_cancelled_and_cleaned_is_pruned(self):
        rec = {"job": "J-1", "attempt": 1}
        got = [s for s in JOB_STATES if tokens.refusal(rec, {"id": "J-1", "state": s, "attempt": 1})]
        self.assertEqual(got, ["cancelled", "cleaned"])

    def test_unreadable_and_orphan_records_are_left_alone(self):
        for k, v in (("bad", "{"), ("list", "[]"), ("nojob", "{}"),
                     ("orphan", '{"job": "J-99", "attempt": 1}')):
            self.store.kv_set(tokens.PREFIX + k, v)
        self.store.kv_set("api:tokens-of-something-else", '{"job": "J-1", "attempt": 1}')
        self.finish("cancelled")
        self.assertEqual(tokens.prune(self.store), 1)
        self.assertEqual(len(self.store.kv_keys("api:token")), 6)       # J-2's and the five above

    def test_the_sweep_runs_at_start_and_then_every_ten_minutes(self):
        sweep = tokens.Sweep(self.store)
        self.assertEqual(sweep.run(self.clock()), 0)
        self.finish("cancelled")
        self.clock.advance(sweep.EVERY_S - 1)
        self.assertEqual(sweep.run(self.clock()), 0)
        self.assertEqual(self.records(), [1])
        self.clock.advance(1)
        self.assertEqual(sweep.run(self.clock()), 1)
        self.assertEqual(self.records(), [])

    def test_a_starting_core_sweeps_the_records_an_older_core_left(self):
        """The file on disk holds what the older core wrote: a record per lease, none removed."""
        self.finish("cancelled")
        self.srv.stop()
        self.store.close()
        cfg = parse_config(f'machine = "test"\nstate_dir = "{self.tmp}"\n[api]\nport = 0\n'
                           f"[packs]\npaths = {json.dumps(list(self.packs))}\n")
        self.assertEqual(os.path.realpath(cfg.db_path), os.path.realpath(self.db))
        log = logging.getLogger("roci.test_token_prune")
        d = Daemon(cfg, service_modules=(), factories=[], clock=self.clock, log=log)
        self.store = d.store                        # tearDown closes it
        self.assertEqual((self.records(), self.records("J-2")), ([1], [1]))
        d.loop.run_once()
        self.assertEqual((self.records(), self.records("J-2")), ([], [1]))
