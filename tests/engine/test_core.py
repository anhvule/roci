import unittest

from roci.engine import Core, apply, due_timers, expired_leases, goal_created_event
from roci.engine.sim import Simulator
from roci.model import (AgentTurn, Ask, CreateGoal, Event, RequestEffect, SendInput, SetTimer)
from roci.store import Store

from ._util import job_flow, registry, run, sim_for

T0 = "2026-01-01T00:00:00Z"


class PureSweeps(unittest.TestCase):
    def test_expired_leases(self):
        jobs = [{"id": "J-1", "state": "running", "lease_until": "2026-01-01T00:00:00Z"},
                {"id": "J-2", "state": "leased", "lease_until": "2026-01-01T00:04:00Z"},
                {"id": "J-3", "state": "done", "lease_until": "2025-01-01T00:00:00Z"},
                {"id": "J-4", "state": "waiting", "lease_until": None}]
        self.assertEqual([j["id"] for j in expired_leases(jobs, "2026-01-01T00:05:00Z")], [])
        self.assertEqual([j["id"] for j in expired_leases(jobs, "2026-01-01T00:05:01Z")], ["J-1"])
        self.assertEqual([j["id"] for j in expired_leases(jobs, "2026-01-01T00:09:01Z")], ["J-1", "J-2"])

    def test_due_timers(self):
        ts = [{"id": "T-1", "due": "2026-01-01T01:00:00Z", "fired": False},
              {"id": "T-2", "due": "2026-01-01T00:30:00Z", "fired": True}]
        self.assertEqual(due_timers(ts, "2026-01-01T00:59:59Z"), [])
        self.assertEqual([t["id"] for t in due_timers(ts, "2026-01-01T01:00:00Z")], ["T-1"])


class LeaseExpiry(unittest.TestCase):
    def test_lease_more_than_5_minutes_past_due_is_lost_on_next_step(self):
        sim, gid = sim_for(self, registry(job_flow()))
        run(sim, "J-1")                                     # leased until 00:01:30
        sim.now = "2026-01-01T00:06:30Z"
        sim.step()
        self.assertEqual(sim.store.get_job("J-1")["state"], "running")
        sim.now = "2026-01-01T00:06:31Z"
        cmds = sim.step()
        j = sim.store.get_job("J-1")
        self.assertEqual(j["state"], "lost")
        lost = sim.store.events(type="job.lost")
        self.assertEqual((len(lost), lost[0].body, lost[0].key), (1, {"reason": "lease"}, "J-1:lost:1"))
        self.assertEqual(cmds[0]["to"], "manager")
        sim.step()
        self.assertEqual(len(sim.store.events(type="job.lost")), 1)

    def test_renewed_lease_is_kept(self):
        sim, gid = sim_for(self, registry(job_flow()))
        run(sim, "J-1")
        sim.now = "2026-01-01T00:05:00Z"
        sim.feed({"type": "job.leased", "job": "J-1", "body": {"runner": "r1", "until": "2026-01-01T00:06:30Z"}})
        sim.now = "2026-01-01T00:11:00Z"
        sim.step()
        self.assertEqual(sim.store.get_job("J-1")["state"], "running")


class Apply(unittest.TestCase):
    def setUp(self):
        self.reg = registry(job_flow(), space="per_goal")
        self.s = Store.open(":memory:")
        self.addCleanup(self.s.close)
        self.s.append(goal_created_event(self.reg, "thing", "t", ts=T0))

    def test_once_per_key(self):
        cmd = SetTimer(key="G-1:x:timer:1", goal="G-1", due=T0, kind="k", ref="r")
        self.assertEqual(len(apply(self.s, [cmd, cmd], T0, self.reg)), 1)
        self.assertEqual(apply(self.s, [cmd], T0, self.reg), [])
        self.assertEqual(len(self.s.list_timers()), 1)
        self.assertEqual(len(self.s.commands()), 1)

    def test_command_without_key_is_refused(self):
        with self.assertRaises(Exception):
            apply(self.s, [SetTimer(goal="G-1", due=T0, kind="k", ref="r")], T0, self.reg)

    def test_ask_appends_asked_and_routed_to_you(self):
        apply(self.s, [Ask(key="G-1:a:ask:1", goal="G-1", question={"text": "ok?"})], T0, self.reg)
        types = [e.type for e in self.s.events(goal="G-1")]
        self.assertEqual(types[-2:], ["question.asked", "question.routed"])
        self.assertEqual(self.s.get_question("Q-1")["asked_of"], "you")
        self.assertEqual(self.s.get_goal("G-1")["state"], "waiting_you")

    def test_agent_turn_is_pending_and_appends_nothing(self):
        n = self.s.last_seq()
        apply(self.s, [AgentTurn(key="G-1:manager:agent:1", agent="manager", goal="G-1", reason="r")], T0, self.reg)
        self.assertEqual(self.s.last_seq(), n)
        row = self.s.commands(type="AgentTurn")[0]
        self.assertEqual((row["state"], row["body"]["agent"], row["goal"]), ("pending", "manager", "G-1"))
        self.s.mark_command(row["key"], "done", T0)
        self.assertEqual(self.s.commands(state="pending"), [])

    def test_send_input_queues(self):
        self.s.append(Event("job.created", {"step": "build", "worker": "w"}, goal="G-1", ts=T0))
        apply(self.s, [SendInput(key="k1", job="J-1", text="Owner (via Roci): hi", sender="you")], T0, self.reg)
        self.assertEqual([i["text"] for i in self.s.inbox("J-1")], ["Owner (via Roci): hi"])

    def test_effect_policy_from_pack_and_override(self):
        self.s.append(Event("job.created", {"step": "build", "worker": "w", "auto_merge": True}, goal="G-1", ts=T0))
        self.s.append(Event("job.created", {"step": "build", "worker": "w"}, goal="G-1", ts=T0))
        apply(self.s, [
            RequestEffect(key="e1", goal="G-1", kind="linear.status"),
            RequestEffect(key="e2", goal="G-1", kind="note.send"),
            RequestEffect(key="e3", goal="G-1", kind="linear.status", policy="tap"),
            RequestEffect(key="e4", goal="G-1", kind="note.send", policy="auto", job="J-1"),
            RequestEffect(key="e5", goal="G-1", kind="note.send", policy="auto", job="J-2"),
            RequestEffect(key="e6", goal="G-1", kind="unknown.kind"),
            RequestEffect(key="e7", goal="G-1", kind="telegram.send"),
        ], T0, self.reg)
        got = {e["key"]: e["policy"] for e in self.s.list_effects()}
        self.assertEqual(got, {"e1": "auto", "e2": "tap", "e3": "tap", "e4": "tap", "e5": "tap",
                               "e6": "tap", "e7": "auto"})     # auto never lifts a tap kind but a merge

    def merge_store(self, guard):
        hooks = {} if guard is None else {"merge_guard": guard}
        reg = registry(job_flow(), hooks=hooks,
                       effects={"note.send": "tap", "github.pr.merge": "tap"})
        s = Store.open(":memory:")
        self.addCleanup(s.close)
        s.append(goal_created_event(reg, "thing", "x", ts=T0))
        s.append(Event("job.created", {"step": "build", "worker": "w", "auto_merge": True}, goal="G-1", ts=T0))
        s.append(Event("job.created", {"step": "build", "worker": "w"}, goal="G-1", ts=T0))
        return s, reg

    def test_auto_merge_needs_merge_kind_auto_merge_job_and_guard(self):
        seen = []

        def guard(view, effect):
            seen.append((view.id, effect["kind"], effect["payload"]))
            return effect["payload"].get("ok") is True

        s, reg = self.merge_store(guard)
        apply(s, [
            RequestEffect(key="m1", goal="G-1", job="J-1", kind="github.pr.merge", payload={"ok": True}, policy="auto"),
            RequestEffect(key="m2", goal="G-1", job="J-1", kind="github.pr.merge", payload={"ok": False}, policy="auto"),
            RequestEffect(key="m3", goal="G-1", job="J-2", kind="github.pr.merge", payload={"ok": True}, policy="auto"),
            RequestEffect(key="m4", goal="G-1", job="J-1", kind="note.send", payload={"ok": True}, policy="auto"),
            RequestEffect(key="m5", goal="G-1", job="J-1", kind="github.pr.merge", payload={"ok": True}),
        ], T0, reg)
        got = {e["key"]: (e["policy"], e["state"]) for e in s.list_effects()}
        self.assertEqual(got, {"m1": ("auto", "pending"), "m2": ("tap", "waiting_tap"),
                               "m3": ("tap", "waiting_tap"), "m4": ("tap", "waiting_tap"),
                               "m5": ("tap", "waiting_tap")})
        self.assertEqual(seen[0], ("G-1", "github.pr.merge", {"ok": True}))

    def test_a_kind_that_may_skip_the_tap_does_so_only_when_a_workflow_asks(self):
        s, reg = self.merge_store(None)
        reg.effects["note.send"] = {**reg.effects["note.send"], "policy": "tap", "may_skip_tap": True}
        apply(s, [RequestEffect(key=f"n{i}", goal=g, kind=k, policy=p) for i, (g, k, p) in enumerate((
            ("G-1", "note.send", "auto"), ("G-1", "note.send", None), ("G-1", "note.send", "tap"),
            (None, "note.send", "auto"), ("G-1", "github.pr.merge", "auto")))], T0, reg)
        self.assertEqual([e["policy"] for e in s.list_effects()], ["auto", "tap", "tap", "tap", "tap"])

    def test_auto_merge_without_or_with_a_raising_guard_is_tap(self):
        for guard in (None, lambda view, effect: 1 / 0, lambda view, effect: "yes"):
            s, reg = self.merge_store(guard)
            apply(s, [RequestEffect(key="m", goal="G-1", job="J-1", kind="github.pr.merge", policy="auto")],
                  T0, reg)
            self.assertEqual(s.list_effects()[0]["policy"], "tap")

    def test_goal_inputs_auto_merge_overrides_job_flag(self):
        s, reg = self.merge_store(lambda view, effect: True)
        # J-2 has auto_merge=False, but enabling goal.inputs.auto_merge lifts it to auto
        s.append(Event("goal.inputs", {"set": {"auto_merge": True}}, source="board", actor="you", goal="G-1", ts=T0))
        apply(s, [RequestEffect(key="m1", goal="G-1", job="J-2", kind="github.pr.merge", policy="auto")], T0, reg)
        # J-1 has auto_merge=True, but disabling goal.inputs.auto_merge keeps it at tap
        s.append(Event("goal.inputs", {"set": {"auto_merge": False}}, source="board", actor="you", goal="G-1", ts=T0))
        apply(s, [RequestEffect(key="m2", goal="G-1", job="J-1", kind="github.pr.merge", policy="auto")], T0, reg)
        got = {e["key"]: e["policy"] for e in s.list_effects()}
        self.assertEqual(got, {"m1": "auto", "m2": "tap"})

    def test_create_goal_spaces(self):
        self.assertEqual(self.s.get_goal("G-1")["space"], "roci-g1")
        apply(self.s, [CreateGoal(key="c1", kind="thing", title="child", parent="G-1")], T0, self.reg)
        self.assertEqual(self.s.get_goal("G-2")["space"], "roci-g1")
        shared = registry(job_flow())
        e = goal_created_event(shared, "thing", "x")
        self.assertEqual(e.body["space"], "roci-t")
        self.assertEqual(e.body["step"], "build")

    def test_space_by_input_groups_goals_by_slug(self):
        reg = registry(job_flow(), space={"thing": "builds", "default": "shared"}, space_by_input="topic")
        # Goal with slug gets namespaced project space (never collides with builds or g12)
        e1 = goal_created_event(reg, "thing", "first", inputs={"topic": "Alpha_Feature.v2"})
        self.assertEqual(e1.body["space"], "roci-s-alpha-feature-v2")
        e_res = goal_created_event(reg, "thing", "reserved", inputs={"topic": "builds"})
        self.assertEqual(e_res.body["space"], "roci-s-builds")
        e_comma = goal_created_event(reg, "thing", "comma", inputs={"topic": "slug-a,slug-b"})
        self.assertEqual(e_comma.body["space"], "roci-s-slug-a")
        # Without the input, falls back to policy
        e_plain = goal_created_event(reg, "thing", "plain", inputs={})
        self.assertEqual(e_plain.body["space"], "roci-builds")
        # Child without the input inherits its parent's slug space
        e_child = goal_created_event(reg, "thing", "answer", parent="G-1", parent_space="roci-s-alpha")
        self.assertEqual(e_child.body["space"], "roci-s-alpha")
        # Child with the input under a generic work-type parent upgrades to its slug space
        e_up = goal_created_event(reg, "thing", "filed", parent="G-2", parent_space="roci-builds",
                                  inputs={"topic": "beta"})
        self.assertEqual(e_up.body["space"], "roci-s-beta")
        # Child with the input under a legacy per-goal parent stays in that parent's open space
        e_leg = goal_created_event(reg, "thing", "legacy-child", parent="G-3", parent_space="roci-g3",
                                   inputs={"topic": "beta"})
        self.assertEqual(e_leg.body["space"], "roci-g3")

    def test_unknown_goal_kind(self):
        with self.assertRaises(Exception):
            apply(self.s, [CreateGoal(key="c2", kind="nope", title="x")], T0, self.reg)
        self.assertFalse(self.s.has_command("c2"))


class CoreStep(unittest.TestCase):
    def test_error_parks_goal_and_others_continue(self):
        reg = registry(job_flow(inputs={"x": "{goal.inputs.x}"}))
        s = Store.open(":memory:")
        self.addCleanup(s.close)
        s.append(goal_created_event(reg, "thing", "broken", ts=T0))
        s.append(goal_created_event(reg, "thing", "fine", inputs={"x": 1}, ts=T0))
        rep = Core(s, reg).step(T0)
        self.assertEqual([g for g, _ in rep.errors], ["G-1"])
        self.assertEqual(s.get_goal("G-1")["state"], "parked")
        self.assertIn("goal.inputs.x", s.kv_get("core:error:G-1"))
        self.assertEqual(s.list_jobs(goal="G-2")[0]["state"], "ready")

    def test_paused_scope_skips(self):
        reg = registry(job_flow())
        s = Store.open(":memory:")
        self.addCleanup(s.close)
        s.append(Event("core.paused", {"scope": "t"}, ts=T0))
        s.append(goal_created_event(reg, "thing", "x", ts=T0))
        Core(s, reg).step(T0)
        self.assertEqual(s.list_jobs(), [])
        s.append(Event("core.resumed", {"scope": "t"}, ts=T0))
        s.append(Event("tick", ts="2026-01-01T00:01:00Z"))
        Core(s, reg).step("2026-01-01T00:01:00Z")
        self.assertEqual(len(s.list_jobs()), 1)

    def wait_flow(self, **step):
        s = {"type": "wait", "for": ["you.said"], "on": {"you.said": "end.done"}}
        s.update(step)
        return {"name": "flow", "handles": ["thing"], "start": "w", "step": {"w": s}}

    def test_event_while_paused_is_kept_for_the_resumed_goal(self):
        for scope in ("G-1", "t", "all"):
            sim = Simulator(registry(self.wait_flow()))
            self.addCleanup(sim.store.close)
            gid = sim.start_goal("flow")
            sim.feed({"type": "core.paused", "body": {"scope": scope}})
            sim.feed({"type": "you.said", "goal": gid, "body": {"text": "go"}})
            self.assertEqual(sim.goal(gid)["step"], "w", scope)
            sim.feed({"type": "core.resumed", "body": {"scope": scope}})
            self.assertEqual((sim.goal(gid)["step"], sim.goal(gid)["state"]), ("end.done", "done"), scope)
            self.assertEqual(sim.store.kv_keys(Core.HELD), [])

    def test_event_while_paused_is_kept_until_a_later_tick(self):
        sim = Simulator(registry(self.wait_flow()))
        self.addCleanup(sim.store.close)
        gid = sim.start_goal("flow")
        sim.feed({"type": "core.paused", "body": {"scope": "t"}})
        sim.feed({"type": "you.said", "goal": gid, "body": {"text": "go"}})
        sim.feed({"type": "tick"})
        self.assertEqual(sim.goal(gid)["step"], "w")
        sim.store.record(Event("core.resumed", {"scope": "t"}, source="test", ts=sim.now))
        sim.store.kv_set(Core.CURSOR, sim.store.last_seq())   # resumed seen, held goal not touched
        sim.feed({"type": "tick", "ts": "2026-01-01T00:01:00Z"})
        self.assertEqual(sim.goal(gid)["state"], "done")

    def test_stopping_paused_goal_cancels_jobs_and_clears_pause(self):
        for scope in ("G-1", "t", "all"):
            reg = registry(job_flow())
            s = Store.open(":memory:")
            self.addCleanup(s.close)
            core = Core(s, reg)
            s.append(goal_created_event(reg, "thing", "x", ts=T0))
            core.step(T0)
            [j] = s.list_jobs(goal="G-1")
            self.assertEqual(j["state"], "ready", scope)
            s.append(Event("core.paused", {"scope": scope}, ts=T0))
            core.step(T0)
            s.append(Event("goal.state", {"state": "dropped", "reason": "stop"}, goal="G-1", ts=T0))
            core.step(T0)
            self.assertEqual(s.get_goal("G-1")["state"], "dropped", scope)
            self.assertEqual(s.get_job(j["id"])["state"], "cancelled", scope)
            self.assertIsNone(s.kv_get("fold:paused:G-1"), scope)
            self.assertIsNone(s.kv_get(Core.HELD + "G-1"), scope)

    def test_heal_final_cleans_saved_dropped_goal_with_ready_job(self):
        """Matches saved DB state where a paused goal was stopped before final bypassed pause."""
        reg = registry(job_flow())
        s = Store.open(":memory:")
        self.addCleanup(s.close)
        core = Core(s, reg)
        s.append(goal_created_event(reg, "thing", "x", ts=T0))
        core.step(T0)
        [j] = s.list_jobs(goal="G-1")
        s.append(Event("core.paused", {"scope": "G-1"}, ts=T0))
        s.append(Event("goal.state", {"state": "dropped", "reason": "stop"}, goal="G-1", ts=T0))
        # Simulate old code: cursor already past stop, stale paused + held keys, job still ready.
        s.conn.execute("INSERT OR REPLACE INTO kv(key, value) VALUES(?, ?)", ("fold:paused:G-1", T0))
        s.conn.commit()
        s.kv_set(Core.HELD + "G-1", 1)
        s.kv_set(Core.CURSOR, s.last_seq())
        self.assertEqual(s.get_job(j["id"])["state"], "ready")
        core.step("2026-01-01T00:01:00Z")
        self.assertEqual(s.get_job(j["id"])["state"], "cancelled")
        self.assertIsNone(s.kv_get("fold:paused:G-1"))
        self.assertIsNone(s.kv_get(Core.HELD + "G-1"))

    def test_final_goal_withdraws_open_questions(self):
        wf = {
            "name": "ask_wait", "handles": ["thing"], "start": "wait",
            "step": {
                "wait": {
                    "type": "wait", "for": ["timer.set", "github.pr.merged"],
                    "on": {"github.pr.merged": "end.done"}, "do": "ask_once",
                    "after": "1d -> end.done",
                },
            },
        }

        def ask_once(view, ev, now):
            if ev.type == "timer.set":
                return [{"type": "Ask", "key": view.key("ask"), "goal": view.id,
                         "question": {"text": "Approve?", "options": [{"id": "skip", "label": "Skip"}]}}]
            return []

        reg = registry(wf, hooks={"ask_once": ask_once})
        s = Store.open(":memory:")
        self.addCleanup(s.close)
        core = Core(s, reg)
        s.append(goal_created_event(reg, "thing", "x", links={"pr": "https://github.com/o/r/pull/1"}, ts=T0))
        core.step(T0)
        [q] = s.list_questions(goal="G-1")
        self.assertEqual(q["state"], "open")
        s.append(Event("github.pr.merged", {"url": "https://github.com/o/r/pull/1"}, ts=T0))
        core.step(T0)
        self.assertEqual(s.get_goal("G-1")["state"], "done")
        self.assertEqual(s.get_question(q["id"])["state"], "withdrawn")

    def test_event_that_errored_is_kept_for_the_reopened_goal(self):
        calls = []

        def flaky(view, event, now):
            calls.append(event.seq)
            if len(calls) == 1:
                raise RuntimeError("boom")
            return []

        reg = registry(self.wait_flow(do="flaky"), hooks={"flaky": flaky})
        s = Store.open(":memory:")
        self.addCleanup(s.close)
        s.append(goal_created_event(reg, "thing", "x", ts=T0))
        core = Core(s, reg)
        core.step(T0)
        s.append(Event("you.said", {"text": "go"}, goal="G-1", ts=T0))
        rep = core.step(T0)
        self.assertEqual([g for g, _ in rep.errors], ["G-1"])
        self.assertEqual(s.get_goal("G-1")["state"], "parked")
        s.append(Event("goal.state", {"state": "open", "reason": "fixed"}, goal="G-1", ts=T0))
        core.step(T0)
        self.assertEqual(s.get_goal("G-1")["state"], "done")
        self.assertEqual(calls[0], calls[1])

    def test_error_parks_a_waiting_you_goal_and_stops_erroring(self):
        def boom(view, event, now):
            raise RuntimeError("boom")

        reg = registry(self.wait_flow(do="boom", enter=["note.send:hi"]), hooks={"boom": boom})
        s = Store.open(":memory:")
        self.addCleanup(s.close)
        s.append(goal_created_event(reg, "thing", "x", ts=T0))
        core = Core(s, reg)
        core.step(T0)
        self.assertEqual(s.get_goal("G-1")["state"], "waiting_you")     # the tap effect
        s.append(Event("you.said", {"text": "go"}, goal="G-1", ts=T0))
        rep = core.step(T0)
        self.assertEqual([g for g, _ in rep.errors], ["G-1"])
        self.assertEqual(s.get_goal("G-1")["state"], "parked")
        last = s.events(type="goal.state")[-1]
        self.assertEqual(last.body["reason"], "engine error: RuntimeError: boom")
        s.append(Event("you.said", {"text": "again"}, goal="G-1", ts=T0))
        rep = core.step(T0)
        self.assertEqual((rep.errors, rep.evaluated), ([], []))
        self.assertEqual(len(s.events(type="goal.state")), 1)

    def test_event_while_parked_is_kept_for_the_reopened_goal(self):
        sim = Simulator(registry(self.wait_flow()))
        self.addCleanup(sim.store.close)
        gid = sim.start_goal("flow")
        sim.feed({"type": "goal.state", "goal": gid, "body": {"state": "parked", "reason": "hold"}})
        sim.feed({"type": "you.said", "goal": gid, "body": {"text": "go"}})
        self.assertEqual(sim.goal(gid)["step"], "w")
        sim.feed({"type": "goal.state", "goal": gid, "body": {"state": "open", "reason": "go on"}})
        self.assertEqual(sim.goal(gid)["state"], "done")

    def test_timer_due_at_once_fires_in_the_same_step(self):
        sim = Simulator(registry(self.wait_flow(after="0m -> end.dropped")))
        self.addCleanup(sim.store.close)
        gid = sim.start_goal("flow")
        self.assertEqual((sim.goal(gid)["step"], sim.goal(gid)["state"]), ("end.dropped", "dropped"))

    def test_tick_reevaluates_and_cursor_advances(self):
        reg = registry(job_flow())
        s = Store.open(":memory:")
        self.addCleanup(s.close)
        s.append(goal_created_event(reg, "thing", "x", ts=T0))
        core = Core(s, reg)
        core.step(T0)
        cursor = int(s.kv_get(Core.CURSOR))
        self.assertEqual(cursor, s.last_seq())
        rep = core.step(T0)
        self.assertEqual(rep.events, 0)

    def test_simulator_feed_returns_new_commands_only(self):
        sim = Simulator(registry(job_flow()))
        self.addCleanup(sim.store.close)
        sim.start_goal("flow")
        self.assertEqual(len(sim.commands), 1)
        self.assertEqual(sim.step(), [])


if __name__ == "__main__":
    unittest.main()


class CloseAfter(unittest.TestCase):
    """A workflow's `close_after`: a goal done from a listed step marks its jobs cleaned."""

    def flow(self, close_after):
        d = job_flow(on={"ok": "end.done", "partial": "end.done", "failed": "end.dropped", "lost": "manager"})
        if close_after is not None:
            d["close_after"] = close_after
        sim, gid = sim_for(self, registry(d))
        jid = sim.store.list_jobs(goal=gid)[0]["id"]
        run(sim, jid, ("job.result", {"verdict": "ok", "summary": "s"}))
        self.assertEqual(sim.store.get_goal(gid)["state"], "done")
        return sim.store.get_job(jid)["state"]

    def test_done_from_a_listed_step_cleans_the_jobs(self):
        self.assertEqual(self.flow(["build"]), "cleaned")

    def test_without_it_the_job_stays_done(self):
        self.assertEqual(self.flow(None), "done")

    def test_a_step_the_workflow_lacks_is_refused(self):
        with self.assertRaises(Exception) as cm:
            self.flow(["nope"])
        self.assertIn("close_after", str(cm.exception))

    def dropped(self, close_after):
        d = job_flow(on={"ok": "end.done", "partial": "end.done", "failed": "end.dropped", "lost": "manager"})
        if close_after is not None:
            d["close_after"] = close_after
        sim, gid = sim_for(self, registry(d))
        jid = sim.store.list_jobs(goal=gid)[0]["id"]
        run(sim, jid, ("job.result", {"verdict": "failed", "summary": "s"}))
        self.assertEqual(sim.store.get_goal(gid)["state"], "dropped")
        return sim.store.get_job(jid)["state"]

    def test_dropped_goal_of_a_close_after_workflow_cleans_the_jobs(self):
        # G-173: a failed roci-fix goal dropped by Resume kept its Antigravity terminal open
        self.assertEqual(self.dropped(["build"]), "cleaned")

    def test_dropped_without_close_after_also_cleans_the_job(self):
        # G-277/G-280: dropped pr-review goals (no close_after) kept their terminals
        self.assertEqual(self.dropped(None), "cleaned")

    def _retried_via_manager(self, close_after):
        d = job_flow(on={"ok": "end.done", "partial": "end.done", "failed": "end.dropped", "lost": "manager"},
                     retries=0)
        d["step"]["other"] = {"type": "wait", "for": ["tick"], "after": "1h -> end.done"}
        if close_after is not None:
            d["close_after"] = close_after
        sim, gid = sim_for(self, registry(d))
        jid = sim.store.list_jobs(goal=gid)[0]["id"]
        run(sim, jid, ("job.lost", {"reason": "lease"}))
        self.assertEqual(sim.store.get_goal(gid)["step"], "manager")
        sim.feed({"type": "job.retry", "job": jid, "body": {"attempt": 2}})
        run(sim, jid, ("job.result", {"verdict": "ok", "summary": "s"}))
        self.assertEqual(sim.store.get_goal(gid)["state"], "done")
        return sim, gid, jid

    def test_done_from_manager_after_retry_of_listed_step_cleans_the_jobs(self):
        # G-627/G-645: a retried job finishing ok at `manager` recorded `from="manager"`, skipping `close_after`.
        sim, gid, jid = self._retried_via_manager(["build"])
        self.assertEqual(sim.store.get_job(jid)["state"], "cleaned")
        steps = [e for e in sim.store.goal_events(gid) if e.type == "goal.step" and not e.rejected]
        self.assertEqual(steps[-1].body.get("from"), "manager")
        self.assertEqual(steps[-1].body.get("via"), "build")

    def test_done_from_manager_after_retry_of_unlisted_step_keeps_job_done(self):
        sim, _, jid = self._retried_via_manager(["other"])
        self.assertEqual(sim.store.get_job(jid)["state"], "done")

    def test_done_from_manager_without_via_falls_back_to_prior_step(self):
        d = job_flow(on={"ok": "end.done", "partial": "end.done", "failed": "end.dropped", "lost": "manager"},
                     retries=0)
        d["close_after"] = ["build"]
        reg = registry(d)
        sim, gid = sim_for(self, reg)
        jid = sim.store.list_jobs(goal=gid)[0]["id"]
        run(sim, jid, ("job.lost", {"reason": "lease"}))
        sim.store.record(Event("job.retry", {"attempt": 2}, job=jid, ts="2026-01-01T00:05:00Z"))
        sim.store.record(Event("job.leased", {"runner": "r1", "until": "2026-01-01T00:10:00Z"},
                               job=jid, ts="2026-01-01T00:05:01Z"))
        sim.store.record(Event("job.started", {"session": "S-2"}, job=jid, ts="2026-01-01T00:05:02Z"))
        sim.store.record(Event("job.result", {"verdict": "ok", "summary": "s"},
                               job=jid, ts="2026-01-01T00:06:00Z"))
        # Legacy goal.step recorded without `via`:
        sim.store.record(Event("goal.step", {"from": "manager", "to": "end.done", "reason": f"job {jid} ok"},
                               goal=gid, ts="2026-01-01T00:06:01Z"))
        sim.store.record(Event("goal.state", {"state": "done", "reason": f"job {jid} ok"},
                               goal=gid, ts="2026-01-01T00:06:01Z"))
        wf = reg.workflow(sim.store.get_goal(gid)["workflow"])
        sim.core._close_after(gid, wf, "done", "2026-01-01T00:06:02Z")
        self.assertEqual(sim.store.get_job(jid)["state"], "cleaned")
