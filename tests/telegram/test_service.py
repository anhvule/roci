"""The service: whitelist drops, taps, typed text, commands, state -> messages, quiet hours."""

import json
import unittest

from roci import ids
from roci.engine.core import apply
from roci.model import CreateGoal
from roci.telegram.service import in_quiet, make_bot, parse_command
from roci.telegram.bot import ConsoleBot, TelegramError
from roci.telegram import render as R

from ._util import head, OTHER_ID, OWNER_ID, TOKEN_LIKE, Clock, World, config, private, tap


def keyboard_datas(msg):
    return [b.get("data") for row in msg["rows"] for b in row if b.get("data")]


class DropTest(unittest.TestCase):
    def test_other_user_and_group_chat_produce_no_event_and_no_reply(self):
        w = World(self)
        before = w.store.last_seq()
        updates = [private(1, "/stop G-1", from_id=OTHER_ID), private(2, "hello", from_id=OTHER_ID),
                   private(3, "hello", chat_type="group", chat_id=-5),
                   private(4, "/now", chat_type="supergroup", chat_id=-6),
                   tap(5, "t:1:0", 10, from_id=OTHER_ID), tap(6, "t:1:0", 10, chat_type="group")]
        for u in updates:
            self.assertIsNone(w.feed(u))
        self.assertEqual(w.store.last_seq(), before)
        self.assertEqual((w.bot.sent, w.bot.edits, w.bot.answers), ([], [], []))
        self.assertEqual(w.svc.dropped, 6)
        self.assertEqual(w.store.kv_get("telegram:dropped"), "6")

    def test_no_user_id_drops_everything(self):
        w = World(self, cfg=config(user_id=None))
        self.assertIsNone(w.feed(private(1, "hi")))
        self.assertEqual(w.store.events(type="you.said"), [])

    def test_owner_edit_is_not_a_drop(self):
        w = World(self)
        u = private(9, "edited")
        u["edited_message"] = u.pop("message")
        before = w.store.last_seq()
        self.assertEqual(w.feed(u)["type"], "edit")
        self.assertEqual((w.svc.dropped, w.store.kv_get("telegram:dropped")), (0, None))
        self.assertEqual((w.store.last_seq(), w.bot.sent), (before, []))

    def test_poll_once_moves_the_offset(self):
        w = World(self)
        w.bot.feed(private(7, "hello"))
        w.bot.feed(private(8, "x", from_id=OTHER_ID))
        self.assertEqual(w.svc.poll_once(0), 2)
        self.assertEqual(w.store.cursor_get("telegram:updates")["value"], "9")
        self.assertEqual(len(w.store.events(type="you.said")), 1)


class QuestionTapTest(unittest.TestCase):
    def setUp(self):
        self.w = World(self)
        self.gid = self.w.goal()
        self.qid = self.w.ask(self.gid)
        self.w.svc.sync()
        [self.msg] = [m for m in self.w.bot.sent if head(m["text"]).startswith("Question")]
        self.row = self.w.svc.row_by_msg(self.msg["msg_id"])

    def test_question_message_has_a_button_per_option(self):
        self.assertEqual(self.row["ref"], self.qid)
        self.assertEqual(self.row["kind"], "question")
        self.assertEqual(keyboard_datas(self.msg), [f"t:{self.row['id']}:0", f"t:{self.row['id']}:1"])
        self.assertFalse(self.msg["quiet"])           # 12:00 UTC is outside quiet hours

    def test_tap_appends_you_tapped_and_second_tap_changes_nothing(self):
        w = self.w
        w.feed(tap(20, f"t:{self.row['id']}:1", self.msg["msg_id"]))
        [ev] = w.store.events(type="you.tapped")
        self.assertEqual((ev.body["ref"], ev.body["option"], ev.body["via"]), (self.qid, "B", "telegram"))
        self.assertEqual(ev.actor, "owner")
        self.assertEqual(ev.source, "telegram")
        q = w.store.get_question(self.qid)
        self.assertEqual((q["state"], q["option"]), ("answered", "B"))
        edit = w.bot.edits[-1]
        self.assertEqual(edit["msg_id"], self.msg["msg_id"])
        self.assertIn("Chosen: B. Right", edit["text"])
        self.assertEqual(edit["rows"], [])
        seq, n_edits = w.store.last_seq(), len(w.bot.edits)

        w.feed(tap(21, f"t:{self.row['id']}:0", self.msg["msg_id"]))
        self.assertEqual(w.store.last_seq(), seq)
        self.assertEqual(len(w.store.events(type="you.tapped")), 1)
        self.assertEqual(w.store.get_question(self.qid)["option"], "B")
        self.assertEqual(len(w.bot.edits), n_edits)
        self.assertIn("Already chosen: B: Right", w.bot.answers[-1]["text"])
        w.svc.sync()
        self.assertEqual(len(w.bot.edits), n_edits)    # the sync sees no change either

    def test_a_question_answered_elsewhere_edits_the_message(self):
        w = self.w
        w.record("you.tapped", {"ref": self.qid, "option": "A", "via": "board"}, actor="owner")
        w.svc.sync()
        self.assertIn("Chosen: A. Left", w.bot.edits[-1]["text"])
        self.assertEqual(w.bot.edits[-1]["rows"], [])
        w.feed(tap(22, f"t:{self.row['id']}:1", self.msg["msg_id"]))
        self.assertTrue(w.store.events(type="you.tapped")[-1].rejected)
        self.assertIn("Not done", w.bot.answers[-1]["text"])
        self.assertEqual(w.store.get_question(self.qid)["option"], "A")

    def test_terminal_answer_removes_the_telegram_buttons(self):
        self.w.record("you.tapped", {"ref": self.qid, "option": "B", "via": "terminal"},
                      actor="owner", source="runner:m1")
        self.w.svc.sync()
        self.assertIn("Chosen: B. Right", self.w.bot.edits[-1]["text"])
        self.assertEqual(self.w.bot.edits[-1]["rows"], [])

    def test_bad_or_stale_buttons(self):
        w = self.w
        w.feed(tap(23, "t:9999:0", self.msg["msg_id"]))
        w.feed(tap(24, f"t:{self.row['id']}:7", self.msg["msg_id"]))
        w.feed(tap(25, f"t:{self.row['id']}:0", 1))           # data from another message
        w.feed(tap(26, "garbage", self.msg["msg_id"]))
        self.assertEqual(w.store.events(type="you.tapped"), [])
        self.assertEqual(len(w.bot.answers), 4)

    def test_reply_to_the_question_says_with_its_ref(self):
        self.w.feed(private(30, "go left but carefully", reply_to=self.msg["msg_id"]))
        [ev] = self.w.store.events(type="you.said")
        self.assertEqual(ev.body, {"text": "go left but carefully", "via": "telegram", "reply_to": self.qid})
        self.assertEqual(ev.question, self.qid)
        self.w.feed(private(30, "go left but carefully", reply_to=self.msg["msg_id"]))   # repeated update
        self.assertEqual(len(self.w.store.events(type="you.said")), 1)


class QuestionAgentTest(unittest.TestCase):
    def test_saved_question_edits_tracked_card_with_routed_agent(self):
        w = World(self)
        gid = w.goal()
        jid = w.record("job.created", {"worker": "sample-worker", "agent": "auto"}, goal=gid).job
        w.record("job.leased", {"runner": "r", "until": "2026-01-01T13:00:00Z", "agent": "codex"}, job=jid)
        w.record("job.started", {"session": "S-1"}, job=jid)
        qid = w.record("question.asked", {
            "text": "Sign in to the design tool in this terminal", "tags": ["product"],
            "options": [{"id": "continue", "label": "Continue"}],
        }, job=jid).question
        w.record("question.routed", {"to": "you"}, question=qid)

        legacy = R.render_question(w.store.get_question(qid), w.store.get_goal(gid), w.svc.fmt)
        row = w.svc.row(w.svc.post(qid, "question", legacy))
        w.svc.sync()
        self.assertEqual(len(w.bot.edits), 1)
        edit = w.bot.edits[0]
        self.assertEqual(edit["msg_id"], row["msg_id"])
        self.assertIn("Asked by Codex", edit["text"])
        self.assertIn("Sign in to the design tool", edit["text"])
        self.assertEqual(keyboard_datas(edit), [f"t:{row['id']}:0"])
        self.assertNotIn("agent_title", w.store.get_question(qid))

    def test_child_goal_question_includes_parent_title_without_mutating_row(self):
        w = World(self)
        parent_gid = w.goal(title="Ship wallet redesign")
        apply(w.store, [CreateGoal(key="k:child", kind="sample", title="ABC-7", parent=parent_gid,
                                   inputs={"count": 1, "parts": ["a"]})], w.clock(), w.reg)
        child_gid = w.store.list_goals(parent=parent_gid)[0]["id"]
        w.record("goal.fact", {"name": "ticket", "value": {"ticket": "ABC-7", "title": "Fix balance parsing"}},
                 goal=child_gid, actor="core")
        qid = w.ask(child_gid)
        w.svc.sync()
        [msg] = [m for m in w.bot.sent if head(m["text"]).startswith("Question")]
        self.assertIn("ABC-7 — Fix balance parsing", msg["text"])
        self.assertIn("Part of: Ship wallet redesign", msg["text"])
        stored = w.store.get_question(qid)
        self.assertNotIn("parent_title", stored)
        self.assertNotIn("parent_id", stored)


class ApprovalTest(unittest.TestCase):
    def test_long_draft_goes_out_in_three_parts_and_one_carries_buttons(self):
        w = World(self, describe=lambda e: {"target": "#general", "draft": "d" * 9000})
        gid = w.goal(actor="core", source="core")
        eid = w.effect(gid)
        w.svc.sync()
        parts = [m for m in w.bot.sent if "Full text" in m["text"]]
        self.assertEqual(len(parts), 3)
        self.assertEqual([bool(keyboard_datas(m)) for m in parts], [False, False, True], "where the reading ends")
        self.assertTrue(all(len(m["text"]) <= 4000 for m in parts))
        self.assertEqual(parts[1]["reply_to"], parts[0]["msg_id"])
        row = w.svc.find(eid, "approval")
        self.assertEqual(row["msg_id"], parts[0]["msg_id"])
        w.feed(private(40, "shorter please", reply_to=parts[2]["msg_id"]))
        self.assertEqual(w.store.events(type="you.said")[-1].body["reply_to"], eid)

        w.feed(tap(41, f"t:{row['id']}:0", parts[2]["msg_id"]))
        self.assertEqual(w.store.get_effect(eid)["state"], "pending")
        self.assertIn("Chosen: Send", w.bot.edits[-1]["text"])
        self.assertEqual(w.bot.edits[-1]["msg_id"], parts[0]["msg_id"])
        self.assertEqual(w.bot.edits[-1]["rows"], [])
        self.assertEqual(w.bot.key_edits[-1], {"msg_id": parts[2]["msg_id"], "rows": []})

    def test_skip_declines(self):
        w = World(self)
        gid = w.goal(actor="core", source="core")
        eid = w.effect(gid, draft="short")
        w.svc.sync()
        row = w.svc.find(eid, "approval")
        w.feed(tap(42, f"t:{row['id']}:1", row["msg_id"]))
        self.assertEqual(w.store.get_effect(eid)["state"], "declined")
        self.assertIn("Skipped", w.bot.edits[-1]["text"])


class StateMessagesTest(unittest.TestCase):
    def test_started_with_stop_then_result(self):
        w = World(self)
        gid = w.goal(title="Build it")
        w.goal(title="scheduled", actor="core", source="trigger:schedule")
        w.svc.sync()
        [m] = [m for m in w.bot.sent if head(m["text"]).startswith("Started")]
        self.assertEqual(m["text"].split("\n")[:2], [f"\U0001F680 Started {gid}", "Build it"])
        self.assertTrue(m["quiet"])
        row = w.svc.find(gid, "started")
        w.feed(tap(50, f"t:{row['id']}:0", m["msg_id"]))
        self.assertEqual(w.store.get_goal(gid)["state"], "dropped")
        self.assertTrue(head(w.bot.edits[-1]["text"]).startswith(f"Stopped {gid}"))
        self.assertEqual(w.bot.edits[-1]["rows"], [])

    def test_front_door_create_goal_gets_started(self):
        w = World(self)
        inputs = {"count": 2, "parts": ["a"]}
        apply(w.store, [CreateGoal(key="said:5:goal:1", kind="sample", title="Front door goal", inputs=inputs,
                                   words="build it"),
                        CreateGoal(key="sched:1", kind="sample", title="nightly", inputs=inputs)],
              w.clock(), w.reg)
        w.svc.sync()
        started = [m for m in w.bot.sent if head(m["text"]).startswith("Started")]
        self.assertEqual(len(started), 1)
        gid = w.store.list_goals()[0]["id"]
        self.assertEqual(head(started[0]["text"]).split("\n")[:2], [f"Started {gid}", "Front door goal"])
        self.assertTrue(keyboard_datas(started[0]))

    def test_done_goal_gets_a_result(self):
        w = World(self)
        gid = w.goal(title="Build it")
        w.svc.sync()
        w.record("goal.state", {"state": "done", "reason": "finished"}, goal=gid, actor="core")
        w.svc.sync()
        self.assertTrue(any(head(m["text"]).startswith(f"Result {gid}") for m in w.bot.sent))
        self.assertTrue(head(w.bot.edits[-1]["text"]).startswith(f"Done {gid}") or
                        any(head(e["text"]).startswith(f"Done {gid}") for e in w.bot.edits))

    def test_confirmed_delivery_refreshes_the_saved_result_and_approval(self):
        w = World(self)
        gid = w.goal()
        eid = w.effect(gid, draft="Reply draft")
        kind = w.store.get_effect(eid)["kind"]
        w.svc.sync()
        w.record("you.tapped", {"ref": eid, "option": "approve", "via": "board"}, goal=gid, actor="owner")
        w.record("effect.failed", {"effect": eid, "attempt": 1, "error": "missing receipt"})
        w.record("goal.state", {"state": "done", "reason": "finished"}, goal=gid)
        w.svc.sync()
        result = w.svc.find(gid, "result")
        approval = w.svc.find(eid, "approval")
        self.assertIn("Failed", next(m["text"] for m in w.bot.sent if m["msg_id"] == result["msg_id"]))
        url = "https://example.org/receipt"
        e = w.record("effect.reconciled", {"effect": eid, "result": {"permalink": url}},
                     goal=gid, source=f"effect:{kind}")
        self.assertFalse(e.rejected)
        n = len(w.bot.sent)
        w.svc.sync()
        self.assertEqual(len(w.bot.sent), n)
        edits = {m["msg_id"]: m["text"] for m in w.bot.edits}
        for row in (result, approval):
            self.assertIn("Sent", edits[row["msg_id"]])
            self.assertIn(url, edits[row["msg_id"]])
            self.assertNotIn("Failed", edits[row["msg_id"]])

    def test_refresh_syncs_stored_buttons_after_broken_approval_heals(self):
        import json
        state = {"broken": True}
        def describe(effect):
            if state["broken"]:
                return {"target": "linear.create", "draft": "", "broken": "ticket 1 needs team"}
            return {"target": "Linear: 1 ticket", "draft": "Fix thing"}
        w = World(self)
        w.svc._describe = describe
        w.svc.BROKEN_GRACE_S = 0
        gid = w.goal()
        eid = w.effect(gid)
        w.svc.sync()
        row = w.svc.find(eid, "approval")
        self.assertIsNotNone(row)
        self.assertEqual([b["option"] for b in row["buttons"]], ["skip"])

        # Once the description heals, refresh edits the message AND updates tg_sent.buttons
        # so tapping button 0 ("Send") records "send" rather than the stale "skip".
        state["broken"] = False
        w.svc.sync()
        healed = w.svc.find(eid, "approval")
        self.assertEqual([b["option"] for b in healed["buttons"]], ["send", "skip"])
        # Even if tg_sent.buttons drifted behind an already-updated digest, refresh repairs it.
        with w.store.tx() as c:
            c.execute("UPDATE tg_sent SET buttons = ? WHERE id = ?",
                      (json.dumps([{"label": "Skip", "option": "skip"}]), healed["id"]))
        self.assertTrue(w.svc.refresh(w.svc.find(eid, "approval")))
        self.assertEqual([b["option"] for b in w.svc.find(eid, "approval")["buttons"]], ["send", "skip"])
        w.svc.on_tap({"callback_id": "cb-1", "data": f"t:{healed['id']}:0", "msg_id": healed["msg_id"]})
        taps = [ev.body for ev in w.store.events(type="you.tapped", goal=gid)]
        self.assertEqual(taps[-1]["option"], "send")

    def test_broken_approval_waits_for_grace_and_running_self_fix_before_paging(self):
        from roci.model import Event
        now = ["2026-01-01T12:00:00Z"]
        state = {"broken": True}
        def describe(effect):
            if state["broken"]:
                return {"target": "linear.create", "draft": "", "broken": "missing team"}
            return {"target": "Linear: 1 ticket", "draft": "Healed"}
        w = World(self)
        w.clock = lambda: now[0]
        w.svc.clock = lambda: now[0]
        w.svc._describe = describe
        gid = w.goal()
        eid = w.store.record(Event("effect.requested", {"kind": "note.send", "payload": {}, "policy": "tap"},
                                   goal=gid, ts=now[0], source="core")).body["effect"]
        # Within grace window: no broken Telegram page yet.
        w.svc.sync()
        self.assertIsNone(w.svc.find(eid, "approval"))
        # Auto-fix starts; past grace window, still held while auto-fix runs.
        fix = w.store.record(Event("goal.created", {
            "kind": "fix", "workflow": "sample", "pack": "sample", "title": "Self-fix",
            "inputs": {"stuck": gid}, "links": {"subject": f"self-fix:{gid}"}, "step": "run",
        }, ts="2026-01-01T12:00:15Z", source="core")).goal
        now[0] = "2026-01-01T12:05:00Z"
        w.svc.sync()
        self.assertIsNone(w.svc.find(eid, "approval"))
        # If the auto-fix ends without clearing the error, Telegram pages immediately.
        w.record("goal.state", {"state": "done", "reason": "ended"}, goal=fix)
        w.svc.sync()
        row = w.svc.find(eid, "approval")
        self.assertIsNotNone(row)
        msg = next(m["text"] for m in w.bot.sent if m["msg_id"] == row["msg_id"])
        self.assertIn(fix, msg)
        self.assertIn("ended without clearing", msg)

    def test_pr_ready_and_problem_and_runner_pause(self):
        w = World(self)
        gid = w.goal(actor="core", source="core")
        w.record("job.created", {"step": "wait_go", "worker": "sample-worker", "mode": "run", "inputs": {},
                                 "attempt": 1}, goal=gid)
        jid = w.store.list_jobs(goal=gid)[0]["id"]
        for t, b in (("job.leased", {"runner": "r", "until": "2026-01-01T13:00:00Z"}),
                     ("job.started", {"session": "S-1"}),
                     ("job.result", {"verdict": "ok", "summary": "opened",
                                     "outputs": [{"name": "PR", "url": "https://git.example/o/r/pull/9"}]})):
            w.record(t, b, job=jid)
        w.record("goal.state", {"state": "parked", "reason": "engine error: boom"}, goal=gid, actor="core")
        w.record("core.paused", {"scope": "runner:m1", "reason": "x",
                                 "text": "Runner m1 paused: not logged in"}, actor="core")
        w.svc.sync()
        texts = [m["text"] for m in w.bot.sent]
        pr = next(m for m in w.bot.sent if head(m["text"]).startswith("PR ready"))
        self.assertEqual(pr["rows"], [[{"text": "Open PR", "url": "https://git.example/o/r/pull/9"}]])
        self.assertTrue(any(head(t).startswith("Parked " + gid) and "engine error: boom" in t for t in texts))
        self.assertTrue(any(head(t).startswith("Problem\nRunner m1 paused") for t in texts))
        n = len(w.bot.sent)
        w.svc.sync()
        self.assertEqual(len(w.bot.sent), n)            # one message per ref
        w.record("goal.state", {"state": "open", "reason": "reopened"}, goal=gid, actor="owner")
        w.record("core.resumed", {"scope": "runner:m1"}, actor="core")
        w.svc.sync()
        edited = [e["text"] for e in w.bot.edits]
        self.assertTrue(any("Now open." in t for t in edited))
        self.assertTrue(any("Resumed." in t for t in edited))

    def test_pr_ready_dedupes_per_goal_and_skips_merged(self):
        w = World(self)
        gid = w.goal(actor="core", source="core")
        w.record("job.created", {"step": "build", "worker": "sample-worker", "mode": "run", "inputs": {},
                                 "attempt": 1}, goal=gid)
        j1 = w.store.list_jobs(goal=gid)[0]["id"]
        w.record("job.leased", {"runner": "r", "until": "2026-01-01T13:00:00Z"}, job=j1)
        w.record("job.started", {"session": "S-1"}, job=j1)
        w.record("job.result", {"verdict": "ok", "summary": "first draft",
                                "outputs": [{"name": "PR", "url": "https://git.example/o/r/pull/9"}]}, job=j1)
        w.svc.sync()
        pr_msgs = [m for m in w.bot.sent if head(m["text"]).startswith("PR ready")]
        self.assertEqual(len(pr_msgs), 1)

        # Follow-up talk job on the same goal edits the existing PR ready card instead of posting a second
        w.record("job.created", {"step": "talk", "worker": "sample-worker", "mode": "talk", "inputs": {},
                                 "attempt": 1}, goal=gid)
        j2 = [j["id"] for j in w.store.list_jobs(goal=gid) if j["id"] != j1][0]
        w.record("job.leased", {"runner": "r", "until": "2026-01-01T13:00:00Z"}, job=j2)
        w.record("job.started", {"session": "S-2"}, job=j2)
        w.record("job.result", {"verdict": "ok", "summary": "addressed CR feedback",
                                "outputs": [{"name": "PR", "url": "https://git.example/o/r/pull/9"}]}, job=j2)
        w.svc.sync()
        pr_msgs = [m for m in w.bot.sent if head(m["text"]).startswith("PR ready")]
        self.assertEqual(len(pr_msgs), 1, "no duplicate PR ready message on follow-up job")
        self.assertTrue(any("addressed CR feedback" in e["text"] for e in w.bot.edits))
        self.assertEqual(w.svc.find(j2, "pr_ready")["msg_id"], pr_msgs[0]["msg_id"])

        # A goal whose PR is already merged sends no pr_ready message at all
        gid2 = w.goal(actor="core", source="core")
        w.record("goal.fact", {"name": "pr", "value": {"state": "merged", "url": "https://git.example/o/r/pull/10"}}, goal=gid2)
        w.record("job.created", {"step": "run", "worker": "sample-worker", "mode": "run", "inputs": {},
                                 "attempt": 1}, goal=gid2)
        j3 = w.store.list_jobs(goal=gid2)[0]["id"]
        w.record("job.leased", {"runner": "r", "until": "2026-01-01T13:00:00Z"}, job=j3)
        w.record("job.started", {"session": "S-3"}, job=j3)
        w.record("job.result", {"verdict": "ok", "summary": "merged already",
                                "outputs": [{"name": "PR", "url": "https://git.example/o/r/pull/10"}]}, job=j3)
        w.svc.sync()
        self.assertIsNone(w.svc.find(j3, "pr_ready"))

    def test_restart_does_not_resend(self):
        w = World(self)
        gid = w.goal()
        w.ask(gid)
        w.svc.sync()
        n = len(w.bot.sent)
        from roci.telegram.service import TelegramService
        again = TelegramService(w.store, config(), bot=w.bot, clock=w.clock)
        again.sync()
        self.assertEqual(len(w.bot.sent), n)

    def test_a_bad_event_is_skipped_and_later_items_still_go_out(self):
        w = World(self)
        gid = w.goal(title="Build it")
        real = w.svc._on_event

        def boom(ev):
            if ev.type == "goal.created":
                raise AttributeError("bad row")
            return real(ev)
        w.svc._on_event = boom
        w.svc.log.disabled = True
        self.addCleanup(setattr, w.svc.log, "disabled", False)
        qid = w.ask(gid)
        w.svc.sync()
        self.assertEqual(int(w.store.kv_get("telegram:cursor")), w.store.last_seq())
        self.assertIsNotNone(w.svc.find(qid, "question"))
        self.assertIsNone(w.svc.find(gid, "started"))
        n = len(w.bot.sent)
        w.svc.sync()
        self.assertEqual(len(w.bot.sent), n)

    def test_failed_send_leaves_no_row_and_retries_later(self):
        class Flaky(ConsoleBot):
            fail = 1

            def send(self, *a, **kw):
                if self.fail:
                    self.fail -= 1
                    raise TelegramError("network error", retryable=True)
                return super().send(*a, **kw)
        w = World(self)
        w.svc.bot = w.bot = Flaky()
        gid = w.goal(actor="core", source="core")
        qid = w.ask(gid)
        w.svc.sync()
        self.assertIsNone(w.svc.find(qid, "question"))
        self.assertEqual(w.svc._rows("SELECT * FROM tg_sent"), [])
        w.clock.now = "2026-01-01T12:01:00Z"
        w.svc.sync()
        self.assertIsNotNone(w.svc.find(qid, "question"))


class CommandTest(unittest.TestCase):
    def test_commands(self):
        w = World(self)
        gid = w.goal(title="Build it")
        w.feed(private(60, "/now"))
        self.assertIn("Active goals (1)", w.bot.sent[-1]["text"])
        self.assertEqual(w.bot.sent[-1]["reply_to"], 160)
        w.feed(private(61, "/goals@roci_bot"))
        self.assertIn("Build it", w.bot.sent[-1]["text"])
        w.feed(private(62, "/pause"))
        self.assertTrue(w.store.paused())
        self.assertEqual(w.bot.sent[-1]["text"], "Paused all.")
        w.feed(private(63, "/resume"))
        self.assertFalse(w.store.paused())
        w.feed(private(64, f"/pause {gid}"))
        self.assertTrue(w.store.paused(gid))
        w.feed(private(65, f"/resume {gid}"))
        self.assertFalse(w.store.paused(gid))
        w.feed(private(66, "/stop"))
        self.assertIn("Usage", w.bot.sent[-1]["text"])
        w.feed(private(67, "/stop G-99"))
        self.assertIn("No goal", w.bot.sent[-1]["text"])
        w.feed(private(68, f"/stop {gid.lower()}"))
        self.assertEqual(w.store.get_goal(gid)["state"], "dropped")
        w.feed(private(69, f"/stop {gid}"))
        self.assertIn("already dropped", w.bot.sent[-1]["text"])
        w.feed(private(70, "/help"))
        self.assertIn("/pause [scope]", w.bot.sent[-1]["text"])
        w.feed(private(71, "/frobnicate"))
        self.assertIn("Unknown command", w.bot.sent[-1]["text"])
        self.assertEqual(w.store.events(type="you.said"), [])          # commands never reach the front door
        for ev in w.store.events(type=["core.paused", "core.resumed", "goal.state"]):
            self.assertEqual((ev.actor, ev.source), ("owner", "telegram"))

    def test_resume_reopens_a_parked_goal(self):
        w = World(self)
        gid = w.goal()
        w.record("goal.state", {"state": "parked", "reason": "x"}, goal=gid, actor="owner")
        w.feed(private(72, f"/resume {gid}"))
        self.assertEqual(w.store.get_goal(gid)["state"], "open")

    def test_parse_command(self):
        self.assertEqual(parse_command("/pause@roci_bot dev"), ("pause", "dev"))
        self.assertEqual(parse_command(" /NOW "), ("now", ""))
        self.assertIsNone(parse_command("hello /now"))
        self.assertIsNone(parse_command("/"))

    def test_plain_text_is_you_said(self):
        w = World(self)
        w.feed(private(73, "build the export screen"))
        [ev] = w.store.events(type="you.said")
        self.assertEqual(ev.body, {"text": "build the export screen", "via": "telegram"})
        self.assertEqual(ev.key, "tg:msg:173")
        w.feed(private(74, None, sticker={}))
        self.assertIn("text and button taps only", w.bot.sent[-1]["text"])


class QuietTest(unittest.TestCase):
    def test_in_quiet(self):
        self.assertTrue(in_quiet("23:00-07:30", "2026-01-01T23:30:00Z", _utc()))
        self.assertTrue(in_quiet("23:00-07:30", "2026-01-01T03:00:00Z", _utc()))
        self.assertFalse(in_quiet("23:00-07:30", "2026-01-01T07:30:00Z", _utc()))
        self.assertTrue(in_quiet("12:00-13:00", "2026-01-01T12:59:00Z", _utc()))
        self.assertFalse(in_quiet("bad", "2026-01-01T12:00:00Z", _utc()))
        self.assertFalse(in_quiet(None, "2026-01-01T12:00:00Z", _utc()))

    def test_quiet_hours_send_silently(self):
        w = World(self, clock=Clock("2026-01-01T23:45:00Z"))
        gid = w.goal(actor="core", source="core")
        w.ask(gid)
        w.svc.sync()
        self.assertTrue(w.bot.sent[-1]["quiet"])


def _utc():
    from datetime import timezone
    return timezone.utc


class MakeBotTest(unittest.TestCase):
    def test_no_user_id_never_reads_the_token(self):
        calls = []
        b = make_bot(config(user_id=None), secret_fn=lambda name: calls.append(name) or TOKEN_LIKE)
        self.assertIsInstance(b, ConsoleBot)
        self.assertEqual(calls, [])

    def test_no_token_gives_console(self):
        b = make_bot(config(), secret_fn=lambda name: None)
        self.assertIsInstance(b, ConsoleBot)

    def test_token_gives_a_live_bot_for_the_owner(self):
        names = []
        b = make_bot(config(), secret_fn=lambda name: names.append(name) or TOKEN_LIKE)
        self.assertEqual(type(b).__name__, "Bot")
        self.assertEqual(b.user_id, OWNER_ID)
        self.assertEqual(names, ["roci-telegram"])


class LiveBot(ConsoleBot):
    """A ConsoleBot that passes for a live bot; `send_error` / `edit_error` raise once each."""
    console = False
    send_error = edit_error = None

    def send(self, *a, **kw):
        if self.send_error is not None:
            e, self.send_error = self.send_error, None
            raise e
        return super().send(*a, **kw)

    def edit(self, *a, **kw):
        if self.edit_error is not None:
            e, self.edit_error = self.edit_error, None
            raise e
        return super().edit(*a, **kw)


class FailureTest(unittest.TestCase):
    def quiet_logs(self, w):
        w.svc.log.disabled = True
        self.addCleanup(setattr, w.svc.log, "disabled", False)

    def test_account_errors_wait_instead_of_giving_up(self):
        for msg in ("sendMessage: Bad Request: chat not found", "sendMessage: Forbidden: bot was blocked by the user"):
            w = World(self)
            self.quiet_logs(w)
            w.svc.bot = w.bot = LiveBot()
            w.bot.send_error = TelegramError(msg, retryable=False)
            qid = w.ask(w.goal(actor="core", source="core"))
            w.svc.sync()
            self.assertIsNone(w.svc.find(qid, "question"))
            self.assertEqual(w.store.kv_keys("telegram:gaveup:"), [])
            w.clock.now = "2026-01-01T12:04:00Z"
            w.svc.sync()
            self.assertIsNone(w.svc.find(qid, "question"))          # still inside the account back-off
            w.clock.now = "2026-01-01T12:06:00Z"
            w.svc.sync()
            self.assertIsNotNone(w.svc.find(qid, "question"))
        self.assertTrue(TelegramError("x: HTTP 401", retryable=False, account=True).account)
        self.assertFalse(TelegramError("Bad Request: BUTTON_URL_INVALID", retryable=False).account)

    def test_a_message_error_still_gives_up_that_ref_only(self):
        w = World(self)
        self.quiet_logs(w)
        w.svc.bot = w.bot = LiveBot()
        w.bot.send_error = TelegramError("Bad Request: BUTTON_URL_INVALID", retryable=False)
        gid = w.goal(actor="core", source="core")
        q1 = w.ask(gid, key="k:1")
        q2 = w.ask(gid, key="k:2")
        w.svc.sync()
        self.assertIsNone(w.svc.find(q1, "question"))
        self.assertIsNotNone(w.svc.find(q2, "question"))

    def test_console_rows_are_resent_when_live(self):
        w = World(self)
        gid = w.goal(title="Build it")
        qid = w.ask(gid)
        w.svc.sync()
        old_q, old_s = w.svc.find(qid, "question"), w.svc.find(gid, "started")
        self.assertIsNotNone(old_q)
        from roci.telegram.service import TelegramService
        live = LiveBot()
        svc = TelegramService(w.store, config(), bot=live, registry=w.reg, clock=w.clock)
        svc.sync()
        texts = [m["text"] for m in live.sent]
        self.assertTrue(any(head(t).startswith(f"Started {gid}") for t in texts))
        self.assertTrue(any("Which way?" in t for t in texts))
        self.assertEqual(live.edits, [])
        self.assertIsNone(svc.row(old_q["id"])["msg_id"])          # fake ids can never be edited or tapped
        self.assertIsNone(svc.row(old_s["id"])["msg_id"])
        self.assertNotIn(old_q["id"], [r["id"] for r in svc._rows("SELECT * FROM tg_sent WHERE msg_id IS NOT NULL")])
        n = len(live.sent)
        svc.sync()
        self.assertEqual(len(live.sent), n)

    def test_failed_store_write_keeps_the_offset(self):
        w = World(self)
        self.quiet_logs(w)
        real, calls = w.store.record, []

        def flaky(ev):
            calls.append(ev.type)
            if len(calls) == 1:
                raise RuntimeError("database is locked")
            return real(ev)
        w.store.record = flaky
        w.bot.feed(private(7, "build the export screen"))
        with self.assertRaises(RuntimeError):
            w.svc.poll_once(0)
        self.assertIsNone(w.store.cursor_get("telegram:updates"))
        w.bot.feed(private(7, "build the export screen"))
        w.svc.poll_once(0)
        self.assertEqual(w.store.cursor_get("telegram:updates")["value"], "8")
        self.assertEqual(len(w.store.events(type="you.said")), 1)

    def test_an_update_that_keeps_failing_is_let_go_with_a_reply(self):
        w = World(self)
        self.quiet_logs(w)

        def broken(ev):
            raise RuntimeError("database is locked")
        w.store.record = broken
        for i in range(3):
            w.bot.feed(private(7, "hi"))
            if i < 2:
                with self.assertRaises(RuntimeError):
                    w.svc.poll_once(0)
            else:
                w.svc.poll_once(0)
        self.assertEqual(w.store.cursor_get("telegram:updates")["value"], "8")
        self.assertIn("try again", w.bot.sent[-1]["text"])

    def test_a_message_edit_error_does_not_stall_later_events(self):
        w = World(self)
        self.quiet_logs(w)
        w.svc.bot = w.bot = LiveBot()
        gid = w.goal(title="Build it")
        w.svc.sync()
        w.bot.edit_error = TelegramError("Bad Request: BUTTON_URL_INVALID", retryable=False)
        w.record("goal.state", {"state": "parked", "reason": "x"}, goal=gid, actor="owner")
        g2 = w.goal(title="Second")
        w.svc.sync()
        self.assertIsNotNone(w.svc.find(g2, "started"))
        self.assertEqual(int(w.store.kv_get("telegram:cursor")), w.store.last_seq())

    def test_a_tapped_proposal_goal_gets_started(self):
        w = World(self)
        gid = w.goal(actor="core", source="core")
        qid = w.ask(gid, options=[{"id": "start", "label": "Start"}, {"id": "skip", "label": "Skip"}])
        w.record("you.tapped", {"ref": qid, "option": "start", "via": "telegram"}, actor="owner")
        apply(w.store, [CreateGoal(key=f"{qid}:start", kind="sample", title="Proposed",
                                   inputs={"count": 2, "parts": ["a"]}),
                        CreateGoal(key="Q-999:start", kind="sample", title="Unknown",
                                   inputs={"count": 2, "parts": ["a"]})], w.clock(), w.reg)
        w.svc.sync()
        started = [m["text"] for m in w.bot.sent if head(m["text"]).startswith("Started")]
        self.assertEqual(len(started), 1)
        self.assertIn("Proposed", started[0])

    def test_pause_and_resume_take_a_lower_case_id(self):
        w = World(self)
        gid = w.goal()
        w.feed(private(80, f"/pause {gid.lower()}"))
        self.assertTrue(w.store.paused(gid))
        self.assertEqual(w.bot.sent[-1]["text"], f"Paused {gid}.")
        w.record("goal.state", {"state": "parked", "reason": "x"}, goal=gid, actor="owner")
        w.feed(private(81, f"/resume {gid.lower()}"))
        self.assertFalse(w.store.paused(gid))
        self.assertEqual(w.store.get_goal(gid)["state"], "open")


class PartBot(LiveBot):
    """Raises `error` on the send calls numbered in `fail` (1-based)."""

    def __init__(self, fail, error):
        super().__init__()
        self.fail, self.error, self.calls, self.key_error = set(fail), error, 0, None

    def edit_rows(self, *a, **kw):
        if self.key_error:
            raise self.key_error
        return super().edit_rows(*a, **kw)

    def send(self, *a, **kw):
        self.calls += 1
        if self.calls in self.fail:
            raise self.error
        return super().send(*a, **kw)


class FixRoundTest(unittest.TestCase):
    def quiet_logs(self, svc):
        svc.log.disabled = True
        self.addCleanup(setattr, svc.log, "disabled", False)

    def test_console_run_leaves_live_rows_for_the_live_bot(self):
        from roci.telegram.service import TelegramService
        w = World(self)
        w.svc.bot = w.bot = LiveBot()
        qid = w.ask(w.goal(actor="core", source="core"))
        w.svc.sync()
        row = w.svc.find(qid, "question")
        digest = w.store.kv_get(f"telegram:row:{row['id']}")
        console = ConsoleBot()
        csvc = TelegramService(w.store, config(), bot=console, registry=w.reg, clock=w.clock)
        w.record("you.tapped", {"ref": qid, "option": "A", "via": "board"}, actor="owner")
        csvc.sync()
        self.assertEqual(console.edits, [])
        self.assertFalse(any("Which way?" in m["text"] for m in console.sent))
        self.assertEqual(w.store.kv_get(f"telegram:row:{row['id']}"), digest)
        w.svc.sync()                                       # the live bot catches up
        self.assertEqual(w.bot.edits[-1]["msg_id"], row["msg_id"])
        self.assertIn("Chosen: A. Left", w.bot.edits[-1]["text"])
        self.assertEqual(w.store.kv_keys("telegram:stale:"), [])

    def test_a_failed_part_is_retried_on_the_next_sync(self):
        bot = PartBot({2}, TelegramError("sendMessage: network error (timed out)"))
        w = World(self, describe=lambda e: {"target": "#g", "draft": "\U0001F680" * 4500})
        w.svc.bot = w.bot = bot
        self.quiet_logs(w.svc)
        eid = w.effect(w.goal(actor="core", source="core"))
        w.svc.sync()
        self.assertEqual(len([m for m in bot.sent if "Full text" in m["text"]]), 1)
        rid = w.svc.find(eid, "approval")["id"]
        self.assertEqual(w.store.kv_keys("telegram:parts:"), [f"telegram:parts:{rid}"])
        w.svc.sync()
        parts = [m for m in bot.sent if "Full text" in m["text"]]
        self.assertEqual([p["text"].split("\n")[0] for p in parts], ["Full text 1/3", "Full text 2/3", "Full text 3/3"])
        self.assertEqual({p["reply_to"] for p in parts[1:]}, {parts[0]["msg_id"]})
        self.assertTrue(all(R.units(p["text"]) <= R.TEXT_MAX for p in parts))
        self.assertEqual(w.store.kv_keys("telegram:parts:"), [])
        self.assertEqual(len(w.svc._rows("SELECT * FROM tg_sent WHERE kind = 'part:approval'")), 2)
        n = len(bot.sent)
        w.svc.sync()
        self.assertEqual(len(bot.sent), n)

    LONG = {"target": "#g", "draft": "d" * 9000}

    def long(self, bot):
        w = World(self, describe=lambda e: self.LONG)
        w.svc.bot = w.bot = bot
        self.quiet_logs(w.svc)
        eid = w.effect(w.goal(actor="core", source="core"))
        w.svc.sync()
        return w, eid, w.svc.find(eid, "approval")

    def test_the_buttons_go_to_the_first_part_when_the_last_cannot_be_sent(self):
        w, eid, row = self.long(PartBot({3, 4, 5}, TelegramError("Bad Request: message is too long", retryable=False)))
        for _ in range(2):
            self.assertEqual(w.bot.key_edits, [], "it may still be sent")
            w.svc.sync()
        self.assertEqual([(e["msg_id"], len(e["rows"][0])) for e in w.bot.key_edits], [(row["msg_id"], 2)])
        self.assertEqual(w.store.kv_keys("telegram:parts:"), [])
        w.feed(tap(41, f"t:{row['id']}:0", row["msg_id"]))
        self.assertEqual(w.store.get_effect(eid)["state"], "pending")
        self.assertEqual((w.bot.edits[-1]["msg_id"], w.bot.edits[-1]["rows"]), (row["msg_id"], []))

    def test_the_move_to_the_first_part_is_tried_again(self):
        bot = PartBot({3, 4, 5}, TelegramError("Bad Request: message is too long", retryable=False))
        w, _, row = self.long(bot)
        bot.key_error = TelegramError("editMessageReplyMarkup: network error (timed out)")
        w.svc.sync()
        w.svc.sync()
        self.assertEqual(w.store.kv_keys("telegram:parts:"), [f"telegram:parts:{row['id']}"])
        bot.key_error = None
        w.clock.now = ids.add_seconds(w.clock.now, 31)      # it waits after a network error
        w.svc.sync()
        self.assertEqual([e["msg_id"] for e in bot.key_edits], [row["msg_id"]])
        self.assertEqual(w.store.kv_keys("telegram:parts:"), [])

    def test_a_last_part_that_comes_after_the_answer_has_no_buttons(self):
        w, eid, row = self.long(PartBot({3}, TelegramError("sendMessage: network error (timed out)")))
        w.record("you.tapped", {"ref": eid, "option": "send", "via": "board"}, actor="owner")
        w.svc.sync()
        parts = [m for m in w.bot.sent if "Full text" in m["text"]]
        self.assertEqual(len(parts), 3)
        self.assertEqual([keyboard_datas(m) for m in parts], [[], [], []])

    def test_a_stop_before_the_parts_are_queued_leaves_the_buttons_on_the_first_part(self):
        w = World(self, describe=lambda e: self.LONG)
        w.svc.bot = w.bot = LiveBot()
        self.quiet_logs(w.svc)
        eid = w.effect(w.goal(actor="core", source="core"))
        kv_set = w.store.kv_set

        def killed(key, value):
            if key.startswith("telegram:parts:"):
                raise KeyboardInterrupt
            return kv_set(key, value)
        w.store.kv_set = killed
        with self.assertRaises(KeyboardInterrupt):
            w.svc.sync()
        w.store.kv_set = kv_set
        w.svc.sync()
        row = w.svc.find(eid, "approval")
        self.assertEqual(w.bot.edits[-1]["msg_id"], row["msg_id"])
        self.assertTrue(keyboard_datas(w.bot.edits[-1]))

    def test_a_console_run_leaves_the_waiting_part_of_a_live_message(self):
        from roci.telegram.service import TelegramService
        w, eid, row = self.long(PartBot({3}, TelegramError("sendMessage: network error (timed out)")))
        console = ConsoleBot()
        TelegramService(w.store, config(), bot=console, registry=w.reg, clock=w.clock).sync()
        self.assertFalse(any("Full text 3/3" in m["text"] for m in console.sent))
        w.svc.sync()
        last = [m for m in w.bot.sent if "Full text 3/3" in m["text"]]
        self.assertEqual([bool(keyboard_datas(m)) for m in last], [True])

    def test_a_long_message_without_buttons_is_edited_with_one_call(self):
        w = World(self)
        w.svc.bot = w.bot = LiveBot()
        rid = w.svc.post("X-1", "brief", R.View("text", "d" * 9000))
        self.assertNotIn("keys", json.loads(w.store.kv_get(f"telegram:row:{rid}")))

    def test_a_long_message_sent_before_the_buttons_moved_still_works(self):
        """Its buttons are on the first part, and nothing says where."""
        w, eid, row = self.long(LiveBot())
        meta = json.loads(w.store.kv_get(f"telegram:row:{row['id']}"))
        del meta["keys"]
        w.store.kv_set(f"telegram:row:{row['id']}", json.dumps(meta))
        w.feed(tap(41, f"t:{row['id']}:0", row["msg_id"]))
        self.assertEqual(w.store.get_effect(eid)["state"], "pending")
        self.assertEqual((w.bot.edits[-1]["msg_id"], w.bot.edits[-1]["rows"]), (row["msg_id"], []))
        self.assertEqual(w.bot.key_edits, [])

    def test_parts_an_older_core_left_unsent_get_no_second_keyboard(self):
        w, _, row = self.long(PartBot({3}, TelegramError("sendMessage: network error (timed out)")))
        key = f"telegram:parts:{row['id']}"
        q = json.loads(w.store.kv_get(key))
        del q["rows"]
        w.store.kv_set(key, json.dumps(q))
        w.svc.sync()
        self.assertEqual(keyboard_datas([m for m in w.bot.sent if "Full text" in m["text"]][-1]), [])

    def test_a_part_that_keeps_failing_is_let_go_and_the_rest_still_go_out(self):
        bot = PartBot({2, 3, 4}, TelegramError("Bad Request: message is too long", retryable=False))
        w = World(self, describe=lambda e: {"target": "#g", "draft": "d" * 9000})
        w.svc.bot = w.bot = bot
        self.quiet_logs(w.svc)
        w.effect(w.goal(actor="core", source="core"))
        for _ in range(3):
            w.svc.sync()
        heads = [m["text"].split("\n")[0] for m in bot.sent if "Full text" in m["text"]]
        self.assertEqual(heads, ["Full text 1/3", "Full text 3/3"])
        self.assertEqual(w.store.kv_keys("telegram:parts:"), [])

    def test_proposal_goal_is_found_by_by_you(self):
        w = World(self)
        apply(w.store, [CreateGoal(key="triage:x:1", kind="sample", title="Proposed by you",
                                   inputs={"count": 2, "parts": ["a"]}, by="you"),
                        CreateGoal(key="triage:x:2", kind="sample", title="Not proposed",
                                   inputs={"count": 2, "parts": ["a"]})], w.clock(), w.reg)
        w.svc.sync()
        started = [m["text"] for m in w.bot.sent if head(m["text"]).startswith("Started")]
        self.assertEqual(len(started), 1)
        self.assertIn("Proposed by you", started[0])


if __name__ == "__main__":
    unittest.main()
