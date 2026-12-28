"""Wave 1 audit tests: Frontdoor V2, agent resilience, API controls, and Telegram quick controls."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from roci import ids
from roci.agents import frontdoor, intake
from roci.agents.check import ALLOWED, FIELDS, State, check_one
from roci.agents.service import FD_KV, RETRY_KV, SAID_KV, AgentService
from roci.agents.turn import TurnResult, schema
from roci.cli.client import ClientError
from roci.config import parse_config
from roci.engine.core import goal_created_event
from roci.model import Event
from roci.store import Store
from roci.telegram.bot import ConsoleBot
from roci.telegram.service import TelegramService

from tests.agents._util import World as AgentWorld
from tests.api._util import ServerCase
from tests.telegram._util import OWNER_ID, World as TgWorld, private, tap


def _wait_for(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


# --- 1. Frontdoor Schema & Full Control Vocabulary -------------------------------------------


class FrontdoorV2CheckTest(unittest.TestCase):
    def _state(self):
        return State(
            agent="frontdoor",
            intake_kinds={"task"},
            goals={
                "G-1": {"id": "G-1", "state": "open", "links": {"ticket": "T-42"}},
                "G-2": {"id": "G-2", "state": "parked", "links": {}},
                "G-3": {"id": "G-3", "state": "done", "links": {}},
            },
            jobs={
                "J-1": {"id": "J-1", "state": "running", "goal": "G-1", "worker": "w"},
                "J-2": {"id": "J-2", "state": "failed", "goal": "G-1", "worker": "w"},
                "J-3": {"id": "J-3", "state": "waiting", "goal": "G-2", "worker": "w"},
                "J-4": {"id": "J-4", "state": "failed", "goal": "G-3", "worker": "w"},
            },
            questions={
                "Q-1": {"id": "Q-1", "state": "open", "asked_of": "you", "allow_text": False,
                        "options": [{"id": "yes", "label": "Yes"}, {"id": "no", "label": "No"}]},
            },
        )

    def test_frontdoor_schema_exposes_option_and_new_actions(self):
        sch = schema(ALLOWED["frontdoor"], FIELDS["frontdoor"])
        props = sch["properties"]["actions"]["items"]["properties"]
        self.assertIn("option", props)
        for act in ("message_goal", "retry_job", "stop_goal", "pause_goal", "resume_goal", "reopen_goal"):
            self.assertIn(act, props["type"]["enum"])

    def test_new_control_actions_and_refusals(self):
        s = self._state()
        self.assertEqual(check_one("frontdoor", {"type": "message_goal", "goal": "G-2", "text": "try again"}, s)["type"],
                         "message_goal")
        self.assertEqual(check_one("frontdoor", {"type": "message_goal", "goal": "G-3", "text": "hi"}, s)["type"],
                         "note")
        self.assertEqual(check_one("frontdoor", {"type": "message_goal", "goal": "G-1", "text": "   "}, s)["type"],
                         "note")

        self.assertEqual(check_one("frontdoor", {"type": "retry_job", "job": "J-2"}, s)["type"], "retry_job")
        self.assertEqual(check_one("frontdoor", {"type": "retry_job", "job": "J-3"}, s)["type"], "retry_job")
        self.assertEqual(check_one("frontdoor", {"type": "retry_job", "job": "J-1"}, s)["type"], "note")
        self.assertEqual(check_one("frontdoor", {"type": "retry_job", "job": "J-4"}, s)["type"], "note")
        self.assertEqual(check_one("frontdoor", {"type": "retry_job", "job": "J-99"}, s)["type"], "note")

        self.assertEqual(check_one("frontdoor", {"type": "stop_goal", "goal": "G-1"}, s)["type"], "stop_goal")
        self.assertEqual(check_one("frontdoor", {"type": "stop_goal", "goal": "G-2"}, s)["type"], "stop_goal")
        self.assertEqual(check_one("frontdoor", {"type": "stop_goal", "goal": "G-3"}, s)["type"], "note")

        self.assertEqual(check_one("frontdoor", {"type": "pause_goal"}, s)["goal"], "all")
        self.assertEqual(check_one("frontdoor", {"type": "pause_goal", "goal": "G-1"}, s)["goal"], "G-1")
        self.assertEqual(check_one("frontdoor", {"type": "pause_goal", "goal": "G-3"}, s)["type"], "note")

        self.assertEqual(check_one("frontdoor", {"type": "resume_goal"}, s)["goal"], "all")
        self.assertEqual(check_one("frontdoor", {"type": "resume_goal", "goal": "G-2"}, s)["goal"], "G-2")
        self.assertEqual(check_one("frontdoor", {"type": "resume_goal", "goal": "G-99"}, s)["type"], "note")

        self.assertEqual(check_one("frontdoor", {"type": "reopen_goal", "goal": "G-2"}, s)["type"], "reopen_goal")
        self.assertEqual(check_one("frontdoor", {"type": "reopen_goal", "goal": "G-1"}, s)["type"], "note")
        self.assertEqual(check_one("frontdoor", {"type": "reopen_goal", "goal": "G-3"}, s)["type"], "note")


class FrontdoorV2EndToEndTest(unittest.TestCase):
    def setUp(self):
        self.w = AgentWorld(self)
        self.gid = self.w.store.record(goal_created_event(
            self.w.reg, "task", "demo", inputs={"topic": "login"}, links={"ticket": "T-42"},
            ts=self.w.clock(),
        )).goal
        self.w.step()
        self.jid = self.w.store.list_jobs(goal=self.gid)[0]["id"]
        self.w.run_job(self.jid)

    def _replies(self):
        return [e["payload"]["text"] for e in self.w.store.list_effects(kind="telegram.send")]

    def test_gather_includes_recent_chat_and_recent_goals(self):
        # Old goal outside 48h window -> excluded
        old_g = self.w.goal(title="Old finished")
        self.w.ev("goal.state", {"state": "done", "reason": "ok"}, goal=old_g)
        # Old message outside 2h window -> excluded
        self.w.say("ancient msg")
        # Advance 3 days so both are outside windows
        self.w.clock.now = ids.add_seconds(self.w.clock.now, 72 * 3600)

        # Recent done goal inside 48h window -> included
        recent_g = self.w.store.record(goal_created_event(
            self.w.reg, "task", "Recent finished", inputs={"topic": "x"},
            links={"pr": "https://example.org/pr/7"}, ts=self.w.clock(),
        )).goal
        self.w.step()
        self.w.ev("goal.state", {"state": "done", "reason": "ok"}, goal=recent_g)

        # Recent chat turn inside 2h window -> included
        self.w.claude.add({"actions": [{"type": "reply", "text": "It is building."}], "reason": "test"})
        self.w.say("status of login?")
        self.w.once()

        self.w.clock.now = ids.add_seconds(self.w.clock.now, 60)
        said_now = self.w.say("ok pause it")
        ctx, _ = frontdoor.gather(self.w.store, self.w.reg, said_now)

        self.assertIn("recent_chat", ctx)
        texts = [m["text"]["text"] for m in ctx["recent_chat"]]
        self.assertIn("status of login?", texts)
        self.assertIn("It is building.", texts)
        self.assertNotIn("ancient msg", texts)

        self.assertIn("recent_goals", ctx)
        rids = [g["id"] for g in ctx["recent_goals"]]
        self.assertIn(recent_g, rids)
        self.assertNotIn(old_g, rids)

    def test_send_to_job_direct_when_explicit_id_mentioned_else_confirm(self):
        # Explicit goal ID -> sends directly without confirm_ask
        self.w.claude.add({"actions": [{"type": "send_to_job", "job": self.jid}], "reason": "test"})
        self.w.say(f"tell {self.gid} to add unit tests")
        self.w.once()
        self.assertEqual(self.w.store.list_questions(state="open", asked_of="you"), [])
        self.assertEqual(len(self.w.store.inbox(self.jid)), 1)
        self.assertIn("add unit tests", self.w.store.inbox(self.jid)[0]["text"])

        # Explicit ticket ID -> sends directly
        self.w.claude.add({"actions": [{"type": "send_to_job", "job": self.jid}], "reason": "test"})
        self.w.say("for t-42 also check edge cases")
        self.w.once()
        self.assertEqual(len(self.w.store.inbox(self.jid)), 2)

        # Partial prefix collision (G-10 when goal is G-1) -> must NOT bypass confirmation
        self.w.claude.add({"actions": [{"type": "send_to_job", "job": self.jid}], "reason": "test"})
        self.w.say("note about G-10 here")
        self.w.once()
        qs = self.w.store.list_questions(state="open", asked_of="you")
        self.assertEqual(len(qs), 1)
        self.assertTrue(qs[0]["text"].startswith("Send to "))

    def test_frontdoor_control_actions_end_to_end(self):
        # pause_goal & resume_goal
        self.w.claude.add({"actions": [{"type": "pause_goal", "goal": self.gid, "reason": "hold"}], "reason": "t"})
        self.w.say(f"pause {self.gid}")
        self.w.once()
        self.assertIsNotNone(self.w.store.kv_get(f"fold:paused:{self.gid}"))

        self.w.claude.add({"actions": [{"type": "resume_goal", "goal": self.gid, "reason": "go"}], "reason": "t"})
        self.w.say(f"resume {self.gid}")
        self.w.once()
        self.assertIsNone(self.w.store.kv_get(f"fold:paused:{self.gid}"))

        # park goal then reopen_goal
        self.w.ev("goal.state", {"state": "parked", "reason": "stuck"}, goal=self.gid)
        self.w.claude.add({"actions": [{"type": "reopen_goal", "goal": self.gid, "reason": "owner asked"}], "reason": "t"})
        self.w.say(f"reopen {self.gid}")
        self.w.once()
        self.assertEqual(self.w.store.get_goal(self.gid)["state"], "open")

        # message_goal routes via talk plan
        self.w.claude.add({"actions": [{"type": "message_goal", "goal": self.gid, "text": "use v2"}], "reason": "t"})
        self.w.say(f"hey {self.gid} use v2")
        self.w.once()
        self.assertTrue(any("use v2" in i["text"] for i in self.w.store.inbox(self.jid)))

        # fail job then retry_job
        self.w.ev("job.result", {"verdict": "failed", "summary": "boom"}, job=self.jid)
        self.assertEqual(self.w.store.get_job(self.jid)["state"], "failed")
        self.w.claude.add({"actions": [{"type": "retry_job", "job": self.jid, "reason": "retry"}], "reason": "t"})
        self.w.say(f"retry {self.jid}")
        self.w.once()
        self.assertEqual(self.w.store.get_job(self.jid)["state"], "ready")
        self.assertEqual(self.w.store.get_job(self.jid)["attempt"], 2)

        # stop_goal drops goal
        self.w.claude.add({"actions": [{"type": "stop_goal", "goal": self.gid, "reason": "cancel"}], "reason": "t"})
        self.w.say(f"stop {self.gid}")
        self.w.once()
        self.assertEqual(self.w.store.get_goal(self.gid)["state"], "dropped")

    def test_rejected_goal_inputs_sends_rejection_not_fake_success(self):
        # Create a second goal whose job is still ready at gather(), then starts before record()
        gid2 = self.w.goal(title="Queued one")
        jid2 = self.w.store.list_jobs(goal=gid2)[0]["id"]
        orig_run = self.w.turns.run

        def race_run(*args, **kwargs):
            # Simulate job starting mid-frontdoor-turn so goal.inputs is rejected by fold
            self.w.run_job(jid2)
            return orig_run(*args, **kwargs)

        self.w.turns.run = race_run
        self.w.claude.add({"actions": [{"type": "set_inputs", "goal": gid2, "set": {"agent": "codex"}}],
                           "reason": "switch"})
        self.w.say(f"switch {gid2} to codex")
        self.w.once()
        replies = self._replies()
        self.assertTrue(any("Not done:" in r for r in replies), replies)
        self.assertFalse(any("It applies to the next job" in r for r in replies), replies)


# --- 2. Frontdoor Threading, Transient Deferral & Resilience ---------------------------------


class AgentServiceResilienceTest(unittest.TestCase):
    def test_intake_resolve_reply_to_uses_read_lock_not_write_tx(self):
        st = Store.open(":memory:")
        self.addCleanup(st.close)
        with st.tx() as c:
            rid = c.execute(
                "INSERT INTO tg_sent(ts, msg_id, ref, kind, buttons, tapped) VALUES(?,?,?,?,?,?)",
                ("2026-01-01T00:00:00Z", 42, "G-7", "started", "[]", None),
            ).lastrowid

        def no_tx():
            raise AssertionError("resolve_reply_to must not open a write transaction")

        st.tx = no_tx
        self.assertEqual(intake.resolve_reply_to(st, f"tg:{rid}"), "G-7")

    def test_route_said_does_not_advance_cursor_on_unhandled_error(self):
        w = AgentWorld(self)
        w.store.kv_set(SAID_KV, 0)
        ev1 = w.say("first message")
        ev2 = w.say("second message")
        orig = w.svc.handle_said
        calls = []

        def flaky(ev, now, enqueue=None):
            calls.append(ev.seq)
            if len(calls) == 1:
                raise RuntimeError("transient db blip")
            return orig(ev, now, enqueue=enqueue)

        w.svc.handle_said = flaky
        w.svc.log.disabled = True
        self.addCleanup(setattr, w.svc.log, "disabled", False)

        # First call fails on ev1 -> cursor must stay at 0, ev2 must not be skipped
        handled = w.svc.route_said(w.clock(), enqueue=lambda x: None)
        self.assertEqual(handled, 0)
        self.assertEqual(int(w.store.kv_get(SAID_KV) or 0), 0)

        # Second call succeeds on both ev1 and ev2
        queued = []
        handled2 = w.svc.route_said(w.clock(), enqueue=queued.append)
        self.assertEqual(handled2, 2)
        self.assertEqual(int(w.store.kv_get(SAID_KV)), ev2.seq)
        self.assertEqual([seq for seq, _ in queued], [ev1.seq, ev2.seq])

    def test_frontdoor_defers_transient_error_and_retries_after_backoff(self):
        w = AgentWorld(self)
        w.store.kv_set(SAID_KV, 0)
        said = w.say("hello there")
        results = [
            TurnResult(out=None, error="request timed out", cost_usd=0.0),
            TurnResult(out={"actions": [{"type": "reply", "text": "Back online!"}]}, cost_usd=0.01),
        ]

        def fake_run(*args, **kwargs):
            return results.pop(0)

        w.turns.run = fake_run
        w.svc.run_once(w.clock())
        # Deferred: FD_KV kept, RETRY_KV set, no error reply sent yet
        self.assertIsNotNone(w.store.kv_get(FD_KV + str(said.seq)))
        self.assertIsNotNone(w.store.kv_get(RETRY_KV + f"said:{said.seq}"))
        self.assertEqual(w.store.list_effects(kind="telegram.send"), [])

        # Before backoff expires -> still deferred
        w.clock.now = ids.add_seconds(w.clock.now, 30)
        w.svc.run_once(w.clock())
        self.assertEqual(w.store.list_effects(kind="telegram.send"), [])

        # After backoff expires (60s) -> retried and succeeds
        w.clock.now = ids.add_seconds(w.clock.now, 40)
        w.svc.run_once(w.clock())
        self.assertIsNone(w.store.kv_get(FD_KV + str(said.seq)))
        self.assertIsNone(w.store.kv_get(RETRY_KV + f"said:{said.seq}"))
        replies = [e["payload"]["text"] for e in w.store.list_effects(kind="telegram.send")]
        self.assertEqual(replies, ["Back online!"])

    def test_manager_permanent_failure_emits_problem_notice(self):
        w = AgentWorld(self)
        gid = w.goal(title="Build widget")
        jid = w.store.list_jobs(goal=gid)[0]["id"]
        w.run_job(jid)
        w.ev("job.result", {"verdict": "failed", "summary": "tests failed"}, job=jid)
        w.step()
        w.turns.run = lambda *a, **kw: TurnResult(out=None, error="invalid json schema", cost_usd=0.02)
        w.svc.agent_turns(w.clock())
        effs = w.store.list_effects(kind="telegram.send", goal=gid)
        self.assertTrue(any((e.get("payload") or {}).get("kind") == "problem" for e in effs), effs)

    def test_slow_manager_turn_does_not_block_frontdoor_thread(self):
        w = AgentWorld(self)
        gid = w.goal(title="Slow goal")
        jid = w.store.list_jobs(goal=gid)[0]["id"]
        w.run_job(jid)
        w.ev("job.result", {"verdict": "failed", "summary": "failed"}, job=jid)
        w.step()

        manager_started = threading.Event()
        release_manager = threading.Event()
        fd_done = threading.Event()

        def fake_run(agent, *args, **kwargs):
            if agent == "manager":
                manager_started.set()
                release_manager.wait(timeout=5.0)
                return TurnResult(out={"actions": [{"type": "note", "text": "done"}]}, cost_usd=0.01)
            fd_done.set()
            return TurnResult(out={"actions": [{"type": "reply", "text": "Fast reply!"}]}, cost_usd=0.01)

        w.turns.run = fake_run
        svc = AgentService(w.store, w.reg, w.config, turns=w.turns, clock=w.clock, interval_s=0.02)
        svc.start()
        self.addCleanup(lambda: (release_manager.set(), svc.stop()))

        self.assertTrue(manager_started.wait(timeout=3.0), "manager turn should start")
        # While manager is blocked, send an interactive owner message
        w.say("quick question")
        self.assertTrue(fd_done.wait(timeout=3.0), "frontdoor must not be blocked by slow manager turn")
        self.assertTrue(_wait_for(lambda: any(
            (e.get("payload") or {}).get("text") == "Fast reply!"
            for e in w.store.list_effects(kind="telegram.send")
        )))
        release_manager.set()


# --- 3. API Fixes & New Control Endpoints ----------------------------------------------------


class ApiWave1Test(ServerCase):
    def test_500_logs_full_traceback_without_leaking_to_client(self):
        orig = self.srv.api.r_health

        def boom(req):
            raise RuntimeError("secret internal failure")

        self.srv.api.r_health = boom
        self.addCleanup(setattr, self.srv.api, "r_health", orig)

        with self.assertLogs("roci.api", level=logging.ERROR) as cm:
            with self.assertRaises(ClientError) as err:
                self.c.get("/v1/health")
        self.assertEqual(err.exception.status, 500)
        self.assertNotIn("secret internal failure", str(err.exception))
        joined = "\n".join(cm.output)
        self.assertIn("Traceback", joined)
        self.assertIn("secret internal failure", joined)

    def test_goal_resume_checks_goal_specific_pause_not_global_all(self):
        g = self.c.post("/v1/goals", {"kind": "sample", "title": "resume check", "via": "cli"})["goal"]
        self.c.post("/v1/admin/pause", {"via": "cli"})
        self.assertTrue(self.store.paused(g))
        # Goal itself is neither paused nor parked -> must return 409, not emit bogus core.resumed{scope: g}
        before = len(self.store.events(type="core.resumed"))
        with self.assertRaises(ClientError) as err:
            self.c.post(f"/v1/goals/{g}/resume", {"via": "cli"})
        self.assertEqual(err.exception.status, 409)
        self.assertEqual(len(self.store.events(type="core.resumed")), before)

        # Pause goal specifically -> resume succeeds
        self.c.post(f"/v1/goals/{g}/pause", {"via": "cli"})
        res = self.c.post(f"/v1/goals/{g}/resume", {"via": "cli"})
        self.assertEqual(res["events"][0]["body"]["scope"], g)

    def test_heartbeat_renewal_does_not_call_notify(self):
        self.drive_to_jobs()
        lease = self.lease()
        jid = lease["jobs"][0]["id"]
        calls = []
        orig_on_append = self.srv.api.on_append
        self.srv.api.on_append = lambda: calls.append(1)
        self.addCleanup(setattr, self.srv.api, "on_append", orig_on_append)

        hb = self.c.post("/v1/runner/heartbeat", {"runner": "r1", "jobs": [jid]})
        self.assertEqual(hb["renewed"], [jid])
        self.assertEqual(calls, [], "routine heartbeat renewal must not trigger Core.step via notify()")

    def test_chat_recent_returns_owner_and_roci_messages_with_status(self):
        g = self.c.post("/v1/goals", {"kind": "sample", "title": "chat goal", "via": "cli"})["goal"]
        said = self.c.post("/v1/say", {"text": "how is it going?", "reply_to": g, "via": "board"})
        self.store.kv_set(f"agents:fd:{said['seq']}", "{}")
        self.store.record(Event("effect.requested", {
            "effect": "E-1", "kind": "telegram.send", "policy": "auto",
            "payload": {"kind": "reply", "text": "All good.", "reply_to": said["seq"]},
        }, source="core", actor="core", goal=g))

        res = self.c.get("/v1/chat/recent", limit="10")
        msgs = res["messages"]
        self.assertEqual(len(msgs), 2)
        self.assertEqual((msgs[0]["role"], msgs[0]["status"], msgs[0]["goal"]), ("owner", "pending", g))
        self.assertEqual((msgs[1]["role"], msgs[1]["text"]), ("roci", "All good."))

    def test_screen_endpoints_hc_and_fallback_and_scrub(self):
        self.drive_to_jobs()
        jid = self.lease()["jobs"][0]["id"]
        job_goal = self.store.get_job(jid)["goal"]
        self.start_job(jid, "S-1")
        self.store.record(Event("session.started", {
            "session": "S-1", "job": jid, "attempt": 1, "machine": "test",
            "backend": "hc", "terminal_name": "t1", "terminal_address": "t1", "status": "working",
        }, source="runner:test", actor="core", job=jid, ts=self.clock()))

        # Fallback when hc read fails
        with patch.object(self.srv.api, "_read_hc_screen", return_value=None):
            res = self.c.get(f"/v1/goals/{job_goal}/screen")
            self.assertEqual(res["source"], "fallback")
            self.assertIn(jid, res["screen"])

        # Live hc read tail + scrubbing
        raw = "\n".join([f"line {i}" for i in range(100)] + ["token ghp_" + "A1b2" * 10])
        with patch.object(self.srv.api, "_read_hc_screen", return_value=raw):
            res = self.c.get(f"/v1/jobs/{jid}/screen", lines="10")
            self.assertEqual(res["source"], "hc")
            self.assertLessEqual(len(res["screen"].splitlines()), 10)
            self.assertNotIn("ghp_A1b2", res["screen"])

    def test_job_keys_allowlist_hc_and_queue_fallback(self):
        self.drive_to_jobs()
        jid = self.lease()["jobs"][0]["id"]
        self.start_job(jid, "S-1")
        self.store.record(Event("session.started", {
            "session": "S-1", "job": jid, "attempt": 1, "machine": "test",
            "backend": "hc", "terminal_name": "t1", "terminal_address": "t1", "status": "blocked",
        }, source="runner:test", actor="core", job=jid, ts=self.clock()))

        # Reject non-allowlisted keys
        with self.assertRaises(ClientError) as err:
            self.c.post(f"/v1/jobs/{jid}/keys", {"keys": "rm -rf /", "via": "board"})
        self.assertEqual(err.exception.status, 400)

        # Direct hc keys when available
        sent_calls = []
        with patch.object(self.srv.api, "_send_hc_keys", side_effect=lambda t, k: (sent_calls.append((t, k)), True)[1]):
            res = self.c.post(f"/v1/jobs/{jid}/keys", {"keys": "ctrl-c", "via": "board"})
            self.assertEqual((res["ok"], res["sent"], res["queued"]), (True, "ctrl-c", False))
            self.assertEqual(sent_calls[0][1], ["ctrl+c"])

        # Queue fallback when hc keys fails
        with patch.object(self.srv.api, "_send_hc_keys", return_value=False):
            res = self.c.post(f"/v1/jobs/{jid}/keys", {"keys": "y", "via": "board"})
            self.assertEqual((res["ok"], res["sent"], res["queued"]), (True, "y", True))
            self.assertEqual([e.body["keys"] for e in self.store.events(type="session.keys.queued")], ["y"])
            self.assertEqual(self.store.inbox(jid), [], "a key press is no text to type")


# --- 4. Telegram Commands, Inline Buttons, Forwards & Photos ---------------------------------


class TelegramWave1Test(unittest.TestCase):
    def test_telegram_rows_uses_read_lock_not_write_tx(self):
        w = TgWorld(self)
        gid = w.goal()
        w.svc.sync()

        def no_tx():
            raise AssertionError("_rows must not open a write transaction")

        w.store.tx = no_tx
        row = w.svc.find(gid, "started")
        self.assertIsNotNone(row)

    def test_new_slash_commands(self):
        w = TgWorld(self)
        local_m = w.svc.config.machine
        gid = w.goal(title="Fix checkout")
        w.record("job.created", {"step": "work", "worker": "sample-worker", "mode": "run",
                                 "inputs": {}, "attempt": 1}, goal=gid)
        jid = w.store.list_jobs(goal=gid)[0]["id"]
        w.record("job.leased", {"runner": "r1", "machine": local_m, "until": "2026-01-01T13:00:00Z"}, job=jid)
        w.record("job.started", {"session": "S-1"}, job=jid)
        w.record("session.started", {"session": "S-1", "job": jid, "attempt": 1, "machine": local_m,
                                     "backend": "hc", "terminal_name": "t1", "terminal_address": "t1",
                                     "status": "working"}, job=jid)

        # /screen with scrubbed <pre>
        with patch.object(w.svc, "_read_hc_screen", return_value="hello\nghp_" + "A1b2" * 10):
            w.svc.handle_update(private(1, f"/screen {jid}"))
        last = w.bot.sent[-1]
        self.assertIn("<pre>", last["html"])
        self.assertIn("hello", last["text"])
        self.assertNotIn("ghp_A1b2", last["text"])

        # /cancel cancels single job without dropping goal
        w.svc.handle_update(private(2, f"/cancel {jid}"))
        self.assertEqual(w.store.get_job(jid)["state"], "cancelled")
        self.assertEqual(w.store.get_goal(gid)["state"], "open")

        # Create a failed job and /retry it via goal id
        w.record("job.created", {"step": "work", "worker": "sample-worker", "mode": "run",
                                 "inputs": {}, "attempt": 1}, goal=gid)
        jid2 = w.store.list_jobs(goal=gid)[-1]["id"]
        w.record("job.leased", {"runner": "r1", "until": "2026-01-01T13:00:00Z"}, job=jid2)
        w.record("job.started", {"session": "S-2"}, job=jid2)
        w.record("job.result", {"verdict": "failed", "summary": "err"}, job=jid2)
        w.svc.handle_update(private(3, f"/retry {gid}"))
        self.assertEqual(w.store.get_job(jid2)["state"], "ready")
        self.assertEqual(w.store.get_job(jid2)["attempt"], 2)

        # /quotas & /machines
        w.store.kv_set("api:machine:m1", w.clock())
        w.store.kv_set("api:caps:m1", json.dumps({
            "ts": w.clock(),
            "workers": {"builder": {"cap": 2, "busy": 1, "free": 1}},
        }))
        w.svc.handle_update(private(4, "/quotas"))
        self.assertTrue(w.bot.sent[-1]["text"])
        w.svc.handle_update(private(5, "/machines"))
        self.assertIn("m1: online", w.bot.sent[-1]["text"])
        self.assertIn("builder 1/2 free", w.bot.sent[-1]["text"])

    def test_forwarded_messages_preserve_metadata_and_do_not_run_commands(self):
        w = TgWorld(self)
        gid = w.goal()
        u = private(10, f"/stop {gid}", forward_origin={
            "type": "user", "sender_user": {"first_name": "Sam", "username": "samdev"},
        })
        w.svc.handle_update(u)
        # Must NOT have stopped the goal via forwarded slash text
        self.assertEqual(w.store.get_goal(gid)["state"], "open")
        said = w.store.events(type="you.said")[-1]
        self.assertTrue(said.body["forwarded"])
        self.assertEqual(said.body["forwarded_from"], "Sam (@samdev)")
        self.assertIn("[Forwarded from Sam (@samdev)]", said.body["text"])

    def test_general_photo_downloads_and_attaches_photo_path_to_you_said(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = parse_config(f'machine = "m1"\nstate_dir = "{tmp}"\n[telegram]\nuser_id = {OWNER_ID}\n')
            st = Store.open(":memory:")
            self.addCleanup(st.close)
            bot = ConsoleBot(user_id=OWNER_ID)
            bot.download_photo = lambda fid: b"\xff\xd8\xffJPEGDATA"
            svc = TelegramService(st, cfg, bot=bot)
            u = {
                "update_id": 20,
                "message": {
                    "message_id": 200,
                    "from": {"id": OWNER_ID},
                    "chat": {"id": OWNER_ID, "type": "private"},
                    "caption": "look at this screenshot",
                    "photo": [{"file_id": "f-small", "width": 100, "height": 100},
                              {"file_id": "f-big", "width": 800, "height": 600}],
                },
            }
            svc.handle_update(u)
            said = st.events(type="you.said")[-1]
            expected_path = os.path.join(os.path.realpath(tmp), "telegram-photos", "200.jpg")
            self.assertEqual(said.body["photo_path"], expected_path)
            self.assertTrue(os.path.isfile(expected_path))
            self.assertIn("look at this screenshot", said.body["text"])
            self.assertIn(expected_path, said.body["text"])

    def test_parked_goal_problem_buttons_and_taps(self):
        w = TgWorld(self)
        gid = w.goal(title="Flaky task")
        w.record("job.created", {"step": "work", "worker": "sample-worker", "mode": "run",
                                 "inputs": {}, "attempt": 1}, goal=gid)
        jid = w.store.list_jobs(goal=gid)[0]["id"]
        w.record("job.leased", {"runner": "r1", "until": "2026-01-01T13:00:00Z"}, job=jid)
        w.record("job.started", {"session": "S-1"}, job=jid)
        w.record("job.result", {"verdict": "failed", "summary": "boom"}, job=jid)
        w.record("goal.state", {"state": "parked", "reason": "failed twice"}, goal=gid, actor="core")
        w.svc.sync()

        row = w.svc.find(gid, "problem")
        self.assertIsNotNone(row)
        self.assertEqual([b["option"] for b in row["buttons"]], ["retry", "resume", "stop"])

        # Tap Retry (index 0) -> retries failed job and reopens goal
        w.svc.handle_update(tap(30, f"t:{row['id']}:0", row["msg_id"]))
        self.assertEqual(w.store.get_job(jid)["state"], "ready")
        self.assertEqual(w.store.get_goal(gid)["state"], "open")

    def test_blocked_question_offers_quick_key_buttons_and_sends_key(self):
        w = TgWorld(self)
        local_m = w.svc.config.machine
        gid = w.goal(title="Blocked task")
        w.record("job.created", {"step": "work", "worker": "sample-worker", "mode": "run",
                                 "inputs": {}, "attempt": 1}, goal=gid)
        jid = w.store.list_jobs(goal=gid)[0]["id"]
        w.record("job.leased", {"runner": "r1", "machine": local_m, "until": "2026-01-01T13:00:00Z"}, job=jid)
        w.record("job.started", {"session": "S-1"}, job=jid)
        w.record("session.started", {"session": "S-1", "job": jid, "attempt": 1, "machine": local_m,
                                     "backend": "hc", "terminal_name": "t1", "terminal_address": "t1",
                                     "status": "blocked"}, job=jid)
        qid = w.record("question.asked", {
            "text": "t1 is blocked. Its screen:\nProceed? [y/N]",
            "tags": ["approval", "blocked"],
            "allow_text": False,
            "options": [{"id": "done", "label": "I handled it in the terminal"}],
        }, goal=gid, job=jid).question
        w.record("question.routed", {"to": "you"}, question=qid)
        w.svc.sync()

        row = w.svc.find(qid, "question")
        opts = [b["option"] for b in row["buttons"]]
        self.assertEqual(opts, ["done", "key:y", "key:enter", "key:esc", "key:ctrl-c"])

        # Tap "Send y" (index 1) -> sends keys via hc without closing the question card
        calls = []
        with patch.object(w.svc, "_send_hc_keys", side_effect=lambda t, k: (calls.append((t, k)), True)[1]), \
                patch.object(w.svc, "_read_hc_screen", return_value="Proceed? [y/N]\n"):
            w.svc.handle_update(tap(40, f"t:{row['id']}:1", row["msg_id"]))
        self.assertEqual(calls, [("t1", ["y", "enter"])])
        self.assertIn("Sent y", w.bot.answers[-1]["text"])
        self.assertEqual(w.store.get_question(qid)["state"], "open")

        # Tapping "I handled it" (index 0) still answers the question cleanly
        w.svc.handle_update(tap(41, f"t:{row['id']}:0", row["msg_id"]))
        self.assertEqual(w.store.get_question(qid)["state"], "answered")


if __name__ == "__main__":
    unittest.main()
