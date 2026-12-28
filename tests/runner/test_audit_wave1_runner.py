"""Wave-1 reliability regression tests for runner, recovery, sweep, and host probes."""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
import unittest
from dataclasses import replace

from roci import ids
from roci.backends.base import BackendError, SessionSpec
from roci.packs import load_packs
from roci.runner import hosts as H
from roci.runner import recovery
from roci.runner.client import ClientError
from roci.runner.runner import Runner
from roci.runner.session_ids import SessionIds
from roci.runner.sweep import LOST_GRACE_S, sweep

from ._util import PACK, RunnerCase

NAPPER = """
name = "napper"
backend = "fake"
host = "claude"
cap = 2
kickoff = "Build ticket {ticket}."
resume = "Continue ticket {ticket}."
live = true

[sleep]
after_min = 10
wake = "fresh"
while_waiting = ["parent"]
"""

ROTATOR = NAPPER.replace('name = "napper"', 'name = "rotator"') + "max_context_tokens = 140000\n"
WORDS = "Owner (via Roci): check CI please"
CLAUDE_ID = "0726e9b9-da90-4433-b276-899770f5976e"


class _SleepCase(RunnerCase):
    def _setup_pack(self, extra_workers: dict, *, context_reader=None):
        pack = os.path.join(self.tmp, f"pack_{len(os.listdir(self.tmp))}")
        shutil.copytree(PACK, pack)
        for name, body in extra_workers.items():
            with open(os.path.join(pack, "workers", f"{name}.toml"), "w") as f:
                f.write(body)
        self.registry = load_packs([pack])
        n = iter(range(1, 10_000))
        self.runner = Runner(
            self.client, self.registry, {"fake": self.backend}, machine=self.machine,
            state_dir=self.tmp, clock=self.clock,
            new_uuid=lambda: f"00000000-0000-4000-8000-{next(n):012d}",
            log=self.logs.append, workdir_exists=lambda p: True,
            spawn=lambda fn: fn(), sleep=self._nap, mono=lambda: self._mono,
            session_ids=SessionIds(codex_db=self.codex_db, agy_db=self.agy_db),
            context_reader=context_reader,
        )

    def slept(self, j, s):
        return self.record(
            "session.slept", {"session": s["id"], "job": j, "wake": "fresh", "after_min": 10},
            job=j, key=f"{s['id']}:slept:{len(self.store.events(type='session.woke'))}",
        )

    def queue(self, j, text=WORDS, sender="owner", key=None):
        return self.record(
            "session.input.queued", {"job": j, "text": text, "from": sender},
            job=j, key=key or f"q:{j}:{text}",
        )


class WakeAndSleepReliabilityTest(_SleepCase):
    def test_wake_from_sleep_preserves_input_when_backend_start_fails(self):
        self._setup_pack({"napper": NAPPER})
        g, j, s = self.started(worker="napper")
        self.backend.set_status(s["terminal_name"], "done", turn=2)
        self.record("job.waiting", {"on": "parent"}, job=j)
        self.tick(5)
        self.slept(j, s)
        self.tick(20)
        self.assertIsNotNone(self.store.get_session(s["id"])["closed"])

        msg = "Continue ticket X-1. — Roci: parent ready."
        q = self.queue(j, msg, sender="roci")
        self.backend.fail_next_start = BackendError("backend busy", "timeout")
        self.tick(2)

        # Start failed after the wake was stored: queued input is NOT marked sent or lost.
        self.assertIsNone(self.store.get_session(s["id"])["closed"])
        self.assertEqual(len(self.store.events(type="session.woke")), 1)
        self.assertEqual(self.store.events(type="session.input.sent"), [])
        self.assertEqual([i["seq"] for i in self.store.inbox(j)], [q.seq])

        # The next try, after its wait, succeeds: wakes cleanly and delivers the queued message once.
        self.tick(30)
        row = self.store.get_session(s["id"])
        self.assertIsNone(row["closed"])
        t = self.term(row)
        self.assertIsNotNone(t)
        self.assertEqual((t.first_message, t.sent), ("", []))
        self.backend.set_status(t.name, "idle")
        self.tick(2)
        self.assertEqual(t.sent, [msg])
        self.assertEqual(self.store.inbox(j), [])
        self.assertEqual(self.store.events(type="session.woke")[-1].body.get("reopen"), True)
        self.assertEqual(self.store.events(type="session.input.sent")[-1].body["input_seq"], q.seq)

    def test_wake_from_sleep_rolls_back_started_terminal_if_woke_rejected(self):
        self._setup_pack({"napper": NAPPER})
        g, j, s = self.started(worker="napper")
        self.backend.set_status(s["terminal_name"], "done", turn=2)
        self.record("job.waiting", {"on": "parent"}, job=j)
        self.tick(5)
        self.slept(j, s)
        self.tick(20)
        q = self.queue(j, "Continue ticket X-1. — Roci: parent ready.", sender="roci")

        real_emit = self.runner.emit

        def reject_woke(type_, body, **kw):
            if type_ == "session.woke":
                return {"type": type_, "body": {**body, "_rejected": "conflict"}}
            return real_emit(type_, body, **kw)

        self.runner.emit = reject_woke
        self.tick(2)
        self.assertIsNone(self.backend.find(s["terminal_name"]), "newly started terminal rolled back")
        self.assertEqual(self.store.events(type="session.input.sent"), [])
        self.assertEqual([i["seq"] for i in self.store.inbox(j)], [q.seq])

    def test_context_rotation_does_not_report_rotated_when_resume_fails(self):
        ctx = {"val": 160000}
        self._setup_pack({"rotator": ROTATOR}, context_reader=lambda h, sid, cwd: ctx["val"])
        g, j, s = self.started(worker="rotator")
        self.backend.set_status(s["terminal_name"], "done", turn=2)
        self.backend.fail_next_start = BackendError("start boom", "timeout")
        self.tick(5)

        progress = [e.body.get("text", "") for e in self.store.events(job=j, type="job.progress")]
        self.assertFalse(any("Rotated" in p for p in progress), progress)
        self.assertEqual(self.store.events(job=j, type="session.resumed"), [])

    def test_context_sleep_does_not_close_session_when_stop_fails_and_retries(self):
        ctx = {"val": 160000}
        self._setup_pack({"rotator": ROTATOR}, context_reader=lambda h, sid, cwd: ctx["val"])
        g, j, s = self.started(worker="rotator")
        self.record("job.waiting", {"on": "parent"}, job=j)
        self.backend.set_status(s["terminal_name"], "done", turn=2)

        real_stop = self.backend.stop

        def fail_stop(ref):
            raise BackendError("stop timed out", "timeout")

        self.backend.stop = fail_stop
        self.tick(5)
        self.assertEqual(len(self.store.events(type="session.slept")), 1, "stored before the stop")
        self.assertIsNone(self.store.get_session(s["id"])["closed"])
        self.assertIsNotNone(self.term(s))

        self.backend.stop = real_stop
        self.tick(5)
        self.assertEqual(len(self.store.events(type="session.slept")), 1)
        self.assertIsNotNone(self.store.get_session(s["id"])["closed"])
        self.assertIsNone(self.term(s))

    def test_tend_sleep_does_not_close_session_when_stop_fails_and_retries(self):
        self._setup_pack({"napper": NAPPER})
        g, j, s = self.started(worker="napper")
        self.record("job.result", {"verdict": "ok", "summary": "done"}, job=j, key=f"{j}:res:1")
        self.backend.set_status(s["terminal_name"], "done", turn=2)
        self.tick(5)
        self.slept(j, s)

        real_stop = self.backend.stop

        def fail_stop(ref):
            raise BackendError("stop refused", "timeout")

        self.backend.stop = fail_stop
        self.tick(20)
        self.assertIsNone(self.store.get_session(s["id"])["closed"], "stop failed: session stays open")
        self.assertIsNotNone(self.term(s))
        self.assertIn(s["id"], self.runner._slept_todo)

        self.backend.stop = real_stop
        self.tick(20)
        self.assertIsNotNone(self.store.get_session(s["id"])["closed"])
        self.assertIsNone(self.term(s))


class RestartRecoveryTest(RunnerCase):
    def test_restart_on_turn_zero_at_rest_does_not_spuriously_nudge(self):
        g, j, s = self.started()
        self.backend.set_status(s["terminal_name"], "done", turn=0)
        self.tick(5)
        self.assertEqual(self.term(s).sent, [])
        # Simulate runner restart while turn is still 0 at rest.
        self.runner.mem.clear()
        self.tick(5)
        self.assertEqual(self.term(s).sent, [], "turn-0 at-rest session must not be nudged on restart")
        # Once the agent actually finishes a turn (turn=1), idle nudge works normally.
        self.backend.set_status(s["terminal_name"], "done", turn=1)
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["Continue ticket X-1."])

    def test_restart_seeds_open_idle_question_and_withdraws_when_working_again(self):
        def missing(**kw):
            raise ClientError("POST /v1/runner/manager: 404 no route", 404)

        self.client.request_manager = missing
        g, j, s = self.started()
        self.backend.set_status(s["terminal_name"], "idle", turn=1)
        self.tick(5)
        self.backend.set_status(s["terminal_name"], "idle", turn=2)
        self.tick(5)
        self.tick(recovery.IDLE_GRACE_S)
        qs = self.store.list_questions(job=j)
        self.assertEqual(len(qs), 1)
        q = qs[0]
        self.assertEqual(q["state"], "open")
        self.assertEqual(self.store.get_job(j)["state"], "waiting")

        # Simulate runner restart while the recovery question is open.
        self.runner.mem.clear()
        self.tick(5)
        self.assertEqual(len(self.store.list_questions(job=j)), 1)
        self.assertIn("idle without a result", self.runner.mem[(j, 1)].managed)

        # Agent resumes working: stale idle question is withdrawn and job resumes running.
        self.backend.set_status(s["terminal_name"], "working", turn=2)
        self.tick(5)
        self.assertEqual(self.store.get_question(q["id"])["state"], "withdrawn")
        self.assertEqual(self.store.get_job(j)["state"], "running")


class TalkErrorRecoveryTest(RunnerCase):
    def _talk_job(self, text=WORDS):
        g = self.goal()
        body = {
            "step": "talk", "kind": "talk", "mode": "talk", "worker": "agent", "agent": "claude",
            "inputs": {"ticket": "X-1", "resume": {"agent": "claude", "id": CLAUDE_ID, "cwd": self.tmp},
                       "reason": "message"},
            "attempt": 1,
        }
        j = self.record("job.created", body, goal=g).job
        if text is not None:
            self.record("session.input.queued", {"job": j, "text": text, "from": "owner"},
                        job=j, key=f"q:{j}:{text}")
        return g, j

    def test_talk_recovers_from_transient_error_within_grace(self):
        g, j = self._talk_job()
        self.runner.start()
        s = self.store.session_for_job(j)
        self.backend.set_status(s["terminal_name"], "error", turn=0)
        self.tick(10)
        self.tick(30)
        self.assertEqual(self.store.get_job(j)["state"], "running")
        self.backend.set_status(s["terminal_name"], "idle", turn=0)
        self.tick(5)
        self.assertEqual(self.term(s).sent, [WORDS])
        self.backend.set_status(s["terminal_name"], "done", turn=1)
        self.tick(5)
        self.assertEqual(self.store.get_job(j)["state"], "done")

    def test_talk_ends_cleanly_after_sustained_error(self):
        g, j = self._talk_job()
        self.runner.start()
        s = self.store.session_for_job(j)
        self.backend.set_status(s["terminal_name"], "error", turn=0)
        self.tick(5)
        self.tick(recovery.TALK_ERROR_WAIT_S)
        job = self.store.get_job(j)
        self.assertEqual(job["state"], "lost")
        self.assertNotIn(j, self.runner.held)
        self.assertEqual(self.term(s).sent, [])
        self.assertIn("error", job["progress"])

    def test_talk_ends_immediately_when_terminal_exits_with_error(self):
        g, j = self._talk_job()
        self.runner.start()
        real_info = self.backend.info
        self.backend.info = lambda ref: (
            replace(real_info(ref), alive=False, agent=False, status="error")
            if real_info(ref).labels.get("roci.job") == j else real_info(ref)
        )
        self.tick(5)
        job = self.store.get_job(j)
        self.assertEqual(job["state"], "lost")
        self.assertNotIn(j, self.runner.held)
        self.assertIn("exited with error", job["progress"])


class SweepZombieTest(RunnerCase):
    def test_sweep_stops_orphan_terminal_when_job_not_found(self):
        self.backend.start(SessionSpec(
            name="g99-agent-j999", cwd=self.tmp, argv=["claude"],
            labels={"roci": "1", "roci.job": "J-999", "roci.goal": "G-99"},
        ))
        self.backend.start(SessionSpec(
            name="roci-core", cwd=self.tmp, argv=["x"],
            labels={"roci": "1", "roci.role": "system"},
        ))
        self.backend.start(SessionSpec(name="user-shell", cwd=self.tmp, argv=["zsh"], labels={}))

        removed = sweep(self.client, {"fake": self.backend}, machine=self.machine,
                        emit=self.runner.emit, log=self.logs.append, now=self.clock())
        self.assertEqual(removed, ["g99-agent-j999"])
        names = sorted(t.name for t in self.backend.terminals.values())
        self.assertEqual(names, ["roci-core", "user-shell"])

    def test_sweep_never_kills_terminal_on_client_network_error(self):
        g, j, s = self.started()
        real_get_job = self.client.get_job
        self.client.get_job = lambda jid: (_ for _ in ()).throw(ClientError("connection refused"))
        try:
            removed = sweep(self.client, {"fake": self.backend}, machine=self.machine,
                            emit=self.runner.emit, log=self.logs.append, now=self.clock())
        finally:
            self.client.get_job = real_get_job
        self.assertEqual(removed, [])
        self.assertIsNotNone(self.term(s))

    def test_sweep_stops_stale_lost_terminal_after_grace_and_keeps_done_and_waiting(self):
        g1, j_lost, s_lost = self.started()
        g2 = self.goal(title="done goal")
        j_done = self.job(g2)
        self.tick(5)
        s_done = self.store.session_for_job(j_done)
        self.record("job.result", {"verdict": "ok", "summary": "done"}, job=j_done)
        self.tick(5)
        g3 = self.goal(title="waiting goal")
        j_wait = self.job(g3)
        self.tick(5)
        s_wait = self.store.session_for_job(j_wait)
        self.record("job.waiting", {"on": "you"}, job=j_wait)
        self.record("job.lost", {"reason": "lease expired"}, job=j_lost)
        self.tick(5)

        # Within grace period: lost terminal is not swept yet.
        self.tick(60)
        self.assertIsNotNone(self.term(s_lost))
        self.assertIsNotNone(self.term(s_done))
        self.assertIsNotNone(self.term(s_wait))

        # Past grace period: lost terminal is swept; done and waiting stay intact.
        self.tick(LOST_GRACE_S)
        self.assertIsNone(self.term(s_lost), "stale lost terminal swept after grace")
        self.assertIsNotNone(self.store.get_session(s_lost["id"])["closed"])
        self.assertIsNotNone(self.term(s_done), "done job terminal stays open")
        self.assertIsNotNone(self.term(s_wait), "waiting job terminal stays open")

    def test_sweep_removes_superseded_closed_attempt_and_other_machine_takeover(self):
        g, j, s1 = self.started()
        # Simulate attempt 1 closed in store while its terminal leaked, and attempt 2 running.
        self.record("session.closed", {"session": s1["id"], "reason": "retry"}, job=j)
        self.record("job.lost", {"reason": "lease"}, job=j)
        self.record("job.retry", {"attempt": 2}, job=j)
        self.record("job.leased", {"runner": "m2", "machine": "m2", "until": ids.add_seconds(self.clock(), 90)}, job=j)
        ev2 = self.record("session.started", {
            "job": j, "attempt": 2, "machine": "m2", "backend": "fake",
            "terminal_name": "g1-agent-j1-a2", "terminal_address": "t-m2",
            "labels": s1["labels"], "status": "working", "turn": 0,
        }, job=j)
        self.record("job.started", {"session": ev2.body["session"]}, job=j)

        removed = sweep(self.client, {"fake": self.backend}, machine=self.machine,
                        emit=self.runner.emit, log=self.logs.append, now=self.clock())
        self.assertEqual(removed, [s1["terminal_name"]])
        self.assertIsNone(self.backend.find(s1["terminal_name"]))

        # Same attempt taken over on another machine while a local terminal still exists.
        g2, j2, s2 = self.started()
        ev_remote = self.record("session.started", {
            "job": j2, "attempt": 1, "machine": "m2", "backend": "fake",
            "terminal_name": "g2-agent-j2-remote", "terminal_address": "t-remote",
            "labels": s2["labels"], "status": "working", "turn": 0,
        }, job=j2)
        self.record("session.closed", {"session": s2["id"], "reason": "moved"}, job=j2)
        self.assertIsNotNone(ev_remote.body["session"])
        removed2 = sweep(self.client, {"fake": self.backend}, machine=self.machine,
                         emit=self.runner.emit, log=self.logs.append, now=self.clock())
        self.assertEqual(removed2, [s2["terminal_name"]])


class TickPerfAndAsyncPreflightTest(RunnerCase):
    def test_tick_calls_list_info_once_across_finished_inputs_and_sweep(self):
        g, j, s = self.started()
        self.record("job.result", {"verdict": "ok", "summary": "done"}, job=j, key=f"{j}:res:1")
        self.tick(5)

        calls = []
        real_list_info = self.backend.list_info

        def spy_list_info(labels):
            calls.append(dict(labels))
            return real_list_info(labels)

        self.backend.list_info = spy_list_info
        self.tick(5)
        self.assertEqual(len(calls), 1, f"expected 1 list_info per tick, got {len(calls)}")

    def test_async_preflight_does_not_block_tick_and_applies_result_safely(self):
        gate = threading.Event()
        gate.set()
        in_bg = threading.Event()

        class SlowHosts:
            def __init__(self):
                self.logged = {"claude": True, "codex": True}
                self.quotas = 0

            def login(self, host):
                if not gate.is_set():
                    in_bg.set()
                    gate.wait(2.0)
                return self.logged.get(host)

            def missing_model(self, check, model):
                return False

            def quota(self, host, now=None, force=False):
                self.quotas += 1
                return {"agent": host, "source": "live_probe", "remaining_pct": 80.0,
                        "probed_at": now or ids.utc_now(), "windows": []}

        hosts = SlowHosts()
        r = Runner(
            self.client, self.registry, {"fake": self.backend}, machine=self.machine,
            state_dir=self.tmp, clock=self.clock, log=self.logs.append,
            workdir_exists=lambda p: True, spawn=lambda fn: fn(),
            hosts=hosts, async_preflight=True,
        )
        r.start()
        r.wait_preflight(timeout=2.0)
        self.assertIn("claude", r._agent_quotas)

        # Block the next periodic preflight; tick() must return immediately without waiting.
        hosts.logged["codex"] = False
        gate.clear()
        self.clock.advance(31)
        t0 = time.monotonic()
        r.tick()
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.5, f"periodic preflight blocked tick for {elapsed:.2f}s")
        self.assertTrue(in_bg.wait(1.0), "background preflight thread should have started")

        # Release background thread and drain results safely on main thread.
        gate.set()
        r.wait_preflight(timeout=2.0)
        paused = [e for e in self.store.events(type="core.paused")
                  if e.body.get("scope") == f"runner:{self.machine}:codex"]
        self.assertEqual(len(paused), 1)
        self.assertIn(f"runner:{self.machine}:codex", r.host_down)

    def test_host_probe_cached_quota_and_async_refresh(self):
        now = "2026-11-23T16:00:00Z"
        done = threading.Event()
        calls = []

        agy_out = {
            "status": "SUCCESS",
            "command": {"name": "usage", "data": {"groups": [{
                "name": "Gemini Models",
                "description": "Models within this group: Gemini 4 Neon",
                "buckets": [{"id": "g-5h", "window": "5h", "remaining_fraction": 0.75,
                             "reset_time": "2026-11-23T20:00:00Z"}],
            }]}},
        }

        def run(argv, **kw):
            calls.append(argv)

            class P:
                returncode, stdout, stderr = 0, json.dumps(agy_out), ""
            return P()

        probe = H.HostProbe(run=run, quota_every_s=300)
        self.assertIsNone(probe.cached_quota("agy", now))
        started = probe.refresh_live_async("agy", now, on_done=lambda h, q: done.set())
        self.assertTrue(started)
        self.assertTrue(done.wait(2.0))
        cached = probe.cached_quota("agy", now)
        self.assertIsNotNone(cached)
        self.assertEqual(cached["remaining_pct"], 75.0)
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
