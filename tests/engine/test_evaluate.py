"""Each step type of CONTRACTS § 7, driven through the real store and engine."""

import unittest

from roci.engine import EngineError, TemplateError, evaluate
from roci.model import Event

from ._util import job_flow, registry, run, sim_for, types


class Determinism(unittest.TestCase):
    def test_same_view_same_commands_same_keys(self):
        reg = registry(job_flow(enter=["linear.status:started"], inputs={"t": "{goal.inputs.t}"}))
        sim, gid = sim_for(self, reg, inputs={"t": "X-1"})
        view = sim.store.goal_view(gid)
        wf = reg.workflow("flow")
        a = [c.to_dict() for c in evaluate(view, wf, None, "2026-01-01T00:00:00Z")]
        b = [c.to_dict() for c in evaluate(view, wf, None, "2026-01-01T09:00:00Z")]
        self.assertEqual(a, b)
        self.assertTrue(all(c["key"] for c in a))

    def test_goal_without_step_advances_to_start(self):
        reg = registry(job_flow())
        sim, _ = sim_for(self, reg)
        e = sim.store.record(Event("goal.created", {"kind": "thing", "pack": "t", "workflow": "flow",
                                                   "title": "no step"}, source="test", ts=sim.now))
        cmds = sim.step()
        self.assertEqual(types(cmds)[:2], [("Advance", "build"), ("StartJob", "w")])
        self.assertEqual(cmds[0]["key"], f"{e.goal}:start")


class JobStep(unittest.TestCase):
    def outcome(self, body, **step):
        sim, gid = sim_for(self, registry(job_flow(**step)))
        cmds = run(sim, "J-1", ("job.result", body))
        return sim, cmds

    def test_start_job_fields(self):
        reg = registry(job_flow(inputs={"t": "{goal.inputs.t}", "fixed": 3}, machine="m5", auto_merge=True,
                                mode="cleanup", kind="build-kind"))
        sim, gid = sim_for(self, reg, inputs={"t": "X-1"})
        c = sim.commands[0]
        self.assertEqual((c["type"], c["key"], c["worker"], c["inputs"], c["machine"], c["auto_merge"],
                          c["mode"], c["kind"]),
                         ("StartJob", "G-1:build:job:1", "w", {"t": "X-1", "fixed": 3}, "m5", True,
                          "cleanup", "build-kind"))
        j = sim.store.get_job("J-1")
        self.assertEqual((j["state"], j["auto_merge"], j["machine"], j["kind"]), ("ready", True, "m5", "build-kind"))

    def test_ok(self):
        sim, cmds = self.outcome({"verdict": "ok", "summary": "s"})
        self.assertEqual(types(cmds), [("Advance", "end.done"), ("SetGoalState", "done")])

    def test_partial(self):
        sim, cmds = self.outcome({"verdict": "partial", "summary": "s"})
        self.assertEqual(types(cmds), [("Advance", "end.parked"), ("SetGoalState", "parked")])
        self.assertEqual(sim.goal()["state"], "parked")

    def test_failed(self):
        sim, cmds = self.outcome({"verdict": "failed", "summary": "s"})
        self.assertEqual(types(cmds), [("Advance", "end.dropped"), ("SetGoalState", "dropped")])

    def test_cleaned_before_the_engine_saw_done_still_advances(self):
        sim, gid = sim_for(self, registry(job_flow()))
        run(sim, "J-1")
        for t, b in (("job.result", {"verdict": "partial", "summary": "s"}), ("job.cleaned", {})):
            sim.store.record(Event(t, b, source="test", job="J-1", ts=sim.now))
        cmds = sim.step()
        self.assertEqual(types(cmds), [("Advance", "end.parked"), ("SetGoalState", "parked")])
        self.assertEqual(sim.store.get_job("J-1")["state"], "cleaned")

    def test_failed_job_cleaned_before_the_engine_saw_it_takes_failed(self):
        sim, gid = sim_for(self, registry(job_flow()))
        run(sim, "J-1")
        for t, b in (("job.result", {"verdict": "failed", "summary": "s"}), ("job.cleaned", {})):
            sim.store.record(Event(t, b, source="test", job="J-1", ts=sim.now))
        self.assertEqual(types(sim.step()), [("Advance", "end.dropped"), ("SetGoalState", "dropped")])

    def test_job_cleaned_while_goal_paused(self):
        sim, gid = sim_for(self, registry(job_flow()))
        sim.feed({"type": "core.paused", "body": {"scope": gid}})
        run(sim, "J-1", ("job.result", {"verdict": "ok", "summary": "s"}), ("job.cleaned", {}))
        self.assertEqual(sim.goal()["step"], "build")
        sim.feed({"type": "core.resumed", "body": {"scope": gid}})
        self.assertEqual((sim.goal()["step"], sim.goal()["state"]), ("end.done", "done"))

    def test_reopened_at_end_parked_goes_to_manager(self):
        sim, gid = sim_for(self, registry(job_flow()))
        run(sim, "J-1", ("job.result", {"verdict": "partial", "summary": "s"}))
        self.assertEqual(sim.goal()["state"], "parked")
        cmds = sim.feed({"type": "goal.state", "goal": gid, "body": {"state": "open", "reason": "go on"}})
        self.assertEqual(types(cmds)[:2], [("Advance", "manager"), ("AgentTurn", None)])
        self.assertEqual(cmds[0]["reason"], "reopened at end.parked")

    def test_lost_without_retries_goes_on(self):
        sim, gid = sim_for(self, registry(job_flow()))
        cmds = run(sim, "J-1", ("job.lost", {"reason": "lease"}))
        self.assertEqual(types(cmds), [("Advance", "manager"), ("AgentTurn", None)])

    def test_lost_with_retries(self):
        sim, gid = sim_for(self, registry(job_flow(retries=2)))
        cmds = run(sim, "J-1", ("job.lost", {"reason": "x"}))
        self.assertEqual(types(cmds), [("RetryJob", "J-1")])
        self.assertEqual(cmds[0]["key"], "G-1:build:retry:1:1")
        cmds = run(sim, "J-1", ("job.lost", {"reason": "x"}))
        self.assertEqual(cmds[0]["key"], "G-1:build:retry:2:1")
        cmds = run(sim, "J-1", ("job.lost", {"reason": "x"}))
        self.assertEqual(types(cmds)[0], ("Advance", "manager"))
        self.assertEqual(sim.store.get_job("J-1")["attempt"], 3)

    def test_cancelled_while_goal_open_counts_as_failed(self):
        sim, gid = sim_for(self, registry(job_flow(retries=2)))
        cmds = run(sim, "J-1", ("job.cancelled", {"reason": "user"}))
        self.assertEqual(types(cmds)[0], ("Advance", "end.dropped"))

    def test_failed_is_not_retried(self):
        sim, gid = sim_for(self, registry(job_flow(retries=2)))
        cmds = run(sim, "J-1", ("job.result", {"verdict": "failed", "summary": "s"}))
        self.assertEqual(types(cmds)[0], ("Advance", "end.dropped"))

    def test_enter_effects(self):
        sim, gid = sim_for(self, registry(job_flow(enter=["linear.status:started"])))
        c = sim.commands[0]
        self.assertEqual((c["type"], c["key"], c["kind"], c["payload"]["arg"]),
                         ("RequestEffect", "G-1:build:enter:linear.status:1", "linear.status", "started"))
        self.assertEqual(sim.store.list_effects()[0]["state"], "pending")

    def test_route_hook(self):
        reg = registry(job_flow(worker="@route"), hooks={"route": lambda v: "w2" if v.inputs.get("x") else None})
        sim, _ = sim_for(self, reg, inputs={"x": 1})
        self.assertEqual(types(sim.commands), [("StartJob", "w2")])
        sim, _ = sim_for(self, reg, inputs={})
        self.assertEqual(types(sim.commands), [("Advance", "manager"), ("AgentTurn", None)])

    def test_same_worker(self):
        wf = job_flow(on={"ok": "again", "partial": "end.done", "failed": "end.done", "lost": "end.done"})
        wf["step"]["again"] = {"type": "job", "worker": "@same", "on": {
            "ok": "end.done", "partial": "end.done", "failed": "end.done", "lost": "end.done"}}
        sim, gid = sim_for(self, registry(wf))
        cmds = run(sim, "J-1", ("job.result", {"verdict": "ok", "summary": "s"}))
        self.assertEqual(types(cmds), [("Advance", "again"), ("StartJob", "w")])

    def test_revisit_starts_a_new_job(self):
        wf = job_flow(on={"ok": "check", "partial": "end.done", "failed": "end.done", "lost": "end.done"})
        wf["step"]["check"] = {"type": "ask", "text": "again?", "options": [{"id": "y", "label": "y"},
                                                                          {"id": "n", "label": "n"}],
                               "on": {"y": "build", "n": "end.done"}}
        sim, gid = sim_for(self, registry(wf))
        run(sim, "J-1", ("job.result", {"verdict": "ok", "summary": "s"}))
        cmds = sim.feed({"type": "you.tapped", "body": {"ref": "Q-1", "option": "y", "via": "telegram"}})
        self.assertEqual([c["key"] for c in cmds], ["G-1:check:goto:1", "G-1:build:job:2"])
        self.assertEqual(sim.store.get_job("J-2")["state"], "ready")

    def test_missing_template_value_raises(self):
        sim_reg = registry(job_flow(inputs={"t": "{goal.inputs.missing}"}))
        with self.assertRaises(TemplateError) as cm:
            sim_for(self, sim_reg)
        self.assertIn("goal.inputs.missing", str(cm.exception))

    def test_result_template(self):
        wf = job_flow(on={"ok": "two", "partial": "end.done", "failed": "end.done", "lost": "end.done"})
        wf["step"]["two"] = {"type": "job", "worker": "w", "inputs": {"pr": "{result.build.outputs.0.url}",
                                                                    "s": "was {result.build.summary}"},
                             "on": {"ok": "end.done", "partial": "end.done", "failed": "end.done",
                                    "lost": "end.done"}}
        sim, _ = sim_for(self, registry(wf))
        cmds = run(sim, "J-1", ("job.result", {"verdict": "ok", "summary": "fine",
                                               "outputs": [{"name": "PR", "url": "u/1"}]}))
        self.assertEqual(cmds[-1]["inputs"], {"pr": "u/1", "s": "was fine"})


class WaitStep(unittest.TestCase):
    def flow(self, **step):
        s = {"type": "wait", "for": ["github.pr.merged", "github.pr.changed"],
             "on": {"github.pr.merged": "end.done"}}
        s.update(step)
        return {"name": "flow", "handles": ["thing"], "start": "review", "step": {"review": s}}

    def test_for_and_on(self):
        sim, gid = sim_for(self, registry(self.flow()), links={"pr": "u/9"})
        self.assertEqual(sim.commands, [])
        cmds = sim.feed({"type": "github.pr.merged", "body": {"repo": "o/r", "number": 9, "url": "u/9"}})
        self.assertEqual(types(cmds), [("Advance", "end.done"), ("SetGoalState", "done")])

    def test_do_hook(self):
        from roci.model import RequestEffect

        def on_change(view, event, now):
            if event.body.get("checks") == "green":
                return [RequestEffect(goal=view.id, kind="note.send", payload={"text": "green"})]
            return []

        reg = registry(self.flow(do="on_change"), hooks={"on_change": on_change})
        sim, gid = sim_for(self, reg, links={"pr": "u/9"})
        cmds = sim.feed({"type": "github.pr.changed", "body": {"url": "u/9", "checks": "red"}})
        self.assertEqual(cmds, [])
        cmds = sim.feed({"type": "github.pr.changed", "body": {"url": "u/9", "checks": "green"}})
        self.assertEqual(types(cmds), [("RequestEffect", None)])
        self.assertRegex(cmds[0]["key"], r"^G-1:review:do:\d+:0:1$")
        self.assertEqual(sim.store.list_effects()[0]["state"], "waiting_tap")
        self.assertEqual(sim.goal()["state"], "waiting_you")

    def test_after_sets_timer_and_fires(self):
        sim, gid = sim_for(self, registry(self.flow(after="2h -> end.parked")))
        self.assertEqual(sim.commands[0]["due"], "2026-01-01T02:00:00Z")
        self.assertEqual(sim.advance(7199), [])
        cmds = sim.advance(1)
        self.assertEqual(types(cmds), [("Advance", "end.parked"), ("SetGoalState", "parked")])

    def test_listed_event_stored_before_timer_fired_wins(self):
        from roci.engine import Core
        sim, gid = sim_for(self, registry(self.flow(after="1h -> end.parked")), links={"pr": "u/9"})
        sim.store.record(Event("github.pr.merged", {"repo": "o/r", "number": 9, "url": "u/9"},
                               source="test", ts="2026-01-01T00:59:59Z"))
        sim.now = "2026-01-01T01:00:05Z"
        cmds = sim.step()
        self.assertEqual(types(cmds), [("Advance", "end.done"), ("SetGoalState", "done")])
        fired = sim.store.events(type="timer.fired")
        self.assertEqual(len(fired), 1)     # the timer fired, after the event, and lost
        self.assertGreater(fired[0].seq, sim.store.events(type="github.pr.merged")[0].seq)
        self.assertIsInstance(sim.core, Core)

    def test_timer_fired_before_a_listed_event_wins(self):
        sim, gid = sim_for(self, registry(self.flow(after="1h -> end.parked")), links={"pr": "u/9"})
        sim.now = "2026-01-01T01:00:05Z"
        sim.core.sweep(sim.now)             # timer.fired stored first, not yet evaluated
        sim.store.record(Event("github.pr.merged", {"repo": "o/r", "number": 9, "url": "u/9"},
                               source="test", ts=sim.now))
        self.assertEqual(types(sim.step()), [("Advance", "end.parked"), ("SetGoalState", "parked")])

    def test_events_before_entering_are_ignored(self):
        wf = job_flow(on={"ok": "review", "partial": "end.done", "failed": "end.done", "lost": "end.done"})
        wf["step"]["review"] = {"type": "wait", "for": ["job.progress"], "on": {"job.progress": "end.dropped"}}
        sim, gid = sim_for(self, registry(wf))
        sim.feed({"type": "job.leased", "job": "J-1", "body": {"runner": "r", "until": "2026-01-01T00:01:30Z"}})
        sim.feed({"type": "job.started", "job": "J-1", "body": {"session": "S"}})
        sim.feed({"type": "job.progress", "job": "J-1", "body": {"text": "before"}})
        cmds = sim.feed({"type": "job.result", "job": "J-1", "body": {"verdict": "ok", "summary": "s"}})
        self.assertEqual(types(cmds), [("Advance", "review")])
        self.assertEqual(sim.goal()["step"], "review")


class AskStep(unittest.TestCase):
    def flow(self, **extra):
        s = {"type": "ask", "text": "Ship {goal.title}?", "tags": ["approval"],
             "options": [{"id": "go", "label": "Go"}, {"id": "stop", "label": "Stop"}],
             "on": {"go": "end.done", "stop": "end.dropped"}}
        s.update(extra)
        return {"name": "flow", "handles": ["thing"], "start": "approve", "step": {"approve": s}}

    def test_ask_and_tap(self):
        sim, gid = sim_for(self, registry(self.flow()), title="v2")
        c = sim.commands[0]
        self.assertEqual((c["type"], c["key"], c["question"]["text"], c["question"]["tags"]),
                         ("Ask", "G-1:approve:ask:1", "Ship v2?", ["approval"]))
        q = sim.store.get_question("Q-1")
        self.assertEqual((q["state"], q["asked_of"], q["allow_text"]), ("open", "you", False))
        self.assertEqual(sim.goal()["state"], "waiting_you")
        cmds = sim.feed({"type": "you.tapped", "body": {"ref": "Q-1", "option": "stop", "via": "board"}})
        self.assertEqual(types(cmds), [("Advance", "end.dropped"), ("SetGoalState", "dropped")])

    def test_text_answer(self):
        flow = self.flow(allow_text=True)
        flow["step"]["approve"]["on"]["text"] = "end.parked"
        sim, gid = sim_for(self, registry(flow))
        cmds = sim.feed({"type": "question.answered", "question": "Q-1",
                         "body": {"answer": "later please", "by": "you", "source": "telegram"}})
        self.assertEqual(types(cmds)[0], ("Advance", "end.parked"))


class EffectStep(unittest.TestCase):
    def flow(self):
        return {"name": "flow", "handles": ["thing"], "start": "post", "step": {"post": {
            "type": "effect", "effect": "note.send", "payload": {"text": "About {goal.title}"},
            "on": {"sent": "end.done", "declined": "end.dropped", "failed": "manager"}}}}

    def test_request_and_outcomes(self):
        for final, want in (("sent", "end.done"), ("declined", "end.dropped"), ("failed", "manager")):
            sim, gid = sim_for(self, registry(self.flow()), title="X")
            c = sim.commands[0]
            self.assertEqual((c["type"], c["key"], c["payload"]), ("RequestEffect", "G-1:post:effect:1",
                                                                   {"text": "About X"}))
            self.assertEqual(sim.store.get_effect("E-1")["state"], "waiting_tap")
            if final == "declined":
                sim.feed({"type": "you.tapped", "body": {"ref": "E-1", "option": "skip", "via": "telegram"}})
            else:
                sim.feed({"type": "you.tapped", "body": {"ref": "E-1", "option": "send", "via": "telegram"}})
                if final == "sent":
                    sim.feed({"type": "effect.sent", "body": {"effect": "E-1", "result": {}, "dry_run": True}})
                else:
                    sim.feed({"type": "effect.failed", "body": {"effect": "E-1", "error": "x", "attempt": 1,
                                                                "retryable": False}})
            self.assertEqual(sim.goal()["step"], want, final)

    def test_resume_reopens_only_an_opted_in_skipped_tap(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                flow = self.flow()
                step = flow["step"]["post"]
                step["on"]["declined"] = "end.parked"
                step["resume_on_decline"] = enabled
                reg = registry(flow)
                sim, gid = sim_for(self, reg, title="Original")
                sim.feed({"type": "you.tapped", "body": {"ref": "E-1", "option": "skip", "via": "board"}})
                self.assertEqual(sim.goal()["state"], "parked")

                # Even if the template and default policy changed, the renewed tap uses the saved draft.
                reg.workflow("flow").step("post").payload = {"text": "Changed"}
                reg.effects["note.send"]["policy"] = "auto"
                cmds = sim.feed({"type": "goal.state", "goal": gid, "body": {"state": "open"}})
                if not enabled:
                    self.assertEqual(types(cmds), [("Advance", "manager"), ("AgentTurn", None)])
                    continue
                self.assertEqual(types(cmds), [("Advance", "post"), ("RequestEffect", None)])
                reopened = sim.store.get_effect("E-2")
                self.assertEqual((reopened["state"], reopened["policy"], reopened["payload"]),
                                 ("waiting_tap", "tap", {"text": "About Original"}))
                self.assertEqual(sim.step(), [])


class FanoutStep(unittest.TestCase):
    def regs(self, items):
        parent = {"name": "flow", "handles": ["thing"], "start": "split", "step": {"split": {
            "type": "fanout", "items": "items", "on": {"all_done": "end.done", "any_dropped": "end.parked"}}}}
        child = {"name": "child", "handles": ["part"], "start": "work", "step": {"work": {
            "type": "job", "worker": "w", "inputs": {"n": "{goal.inputs.n}"},
            "on": {"ok": "end.done", "partial": "end.done", "failed": "end.dropped", "lost": "end.dropped"}}}}
        return registry(parent, child, hooks={"items": lambda view: items})

    def test_order_by_blocked_by_then_all_done(self):
        items = [{"id": "c", "kind": "part", "title": "C", "inputs": {"n": 3}, "blocked_by": ["a", "b"]},
                 {"id": "a", "kind": "part", "title": "A", "inputs": {"n": 1}},
                 {"id": "b", "kind": "part", "title": "B", "inputs": {"n": 2}, "blocked_by": ["a"]}]
        sim, gid = sim_for(self, self.regs(items))
        created = [c for c in sim.commands if c["type"] == "CreateGoal"]
        self.assertEqual([c["key"] for c in created], ["G-1:split:child:a:1"])
        run(sim, "J-1", ("job.result", {"verdict": "ok", "summary": "a"}))
        self.assertEqual(sim.commands[-1]["type"], "StartJob")
        self.assertEqual(sim.store.get_goal("G-3")["title"], "B")
        run(sim, "J-2", ("job.result", {"verdict": "ok", "summary": "b"}))
        self.assertEqual(sim.store.get_goal("G-4")["title"], "C")
        cmds = run(sim, "J-3", ("job.result", {"verdict": "ok", "summary": "c"}))
        self.assertEqual(types(cmds)[-2:], [("Advance", "end.done"), ("SetGoalState", "done")])

    def test_any_dropped(self):
        items = [{"id": "a", "kind": "part", "inputs": {"n": 1}}, {"id": "b", "kind": "part", "inputs": {"n": 2}}]
        sim, gid = sim_for(self, self.regs(items))
        cmds = run(sim, "J-1", ("job.result", {"verdict": "failed", "summary": "a"}))
        self.assertIn(("Advance", "end.parked"), types(cmds))

    def test_empty_items_done_at_once(self):
        sim, gid = sim_for(self, self.regs([]))
        self.assertEqual(types(sim.commands), [("Advance", "end.done"), ("SetGoalState", "done")])

    def test_cycle_is_an_error(self):
        items = [{"id": "a", "kind": "part", "blocked_by": ["b"]}, {"id": "b", "kind": "part", "blocked_by": ["a"]}]
        with self.assertRaises(EngineError) as cm:
            sim_for(self, self.regs(items))
        self.assertIn("cycle", str(cm.exception))

    def test_unknown_blocker_is_an_error(self):
        with self.assertRaises(EngineError):
            sim_for(self, self.regs([{"id": "a", "kind": "part", "blocked_by": ["zz"]}]))


class ManagerAndEnd(unittest.TestCase):
    def test_manager_turn_once_per_visit(self):
        wf = job_flow(on={"ok": "manager", "partial": "end.done", "failed": "end.done", "lost": "end.done"},
                      retries=0)
        wf["manager_may"] = ["build"]
        sim, gid = sim_for(self, registry(wf))
        cmds = run(sim, "J-1", ("job.result", {"verdict": "ok", "summary": "s"}))
        self.assertEqual([c["key"] for c in cmds], ["G-1:build:goto:1", "G-1:manager:agent:1"])
        self.assertEqual(sim.store.commands(type="AgentTurn")[0]["state"], "pending")
        self.assertEqual(sim.advance(60), [])
        sim.feed({"type": "goal.step", "goal": gid, "body": {"to": "build", "reason": "manager restart"}})
        cmds = run(sim, "J-2", ("job.result", {"verdict": "ok", "summary": "s"}))
        self.assertEqual([c["key"] for c in cmds], ["G-1:build:goto:2", "G-1:manager:agent:2"])

    def manager_flow(self, **step):
        s = dict(retries=0, on={"ok": "end.done", "partial": "end.done", "failed": "manager", "lost": "manager"})
        s.update(step)
        wf = job_flow(**s)
        wf["manager_may"] = ["build"]
        return registry(wf)

    def manager_retry(self, sim, n):
        from roci.engine import apply
        from roci.model import RetryJob
        apply(sim.store, [RetryJob(key=f"agent:retry:{n}", job="J-1")], sim.now, sim.registry)
        return sim.step()

    def test_manager_retry_job_then_ok_takes_the_job_steps_transition(self):
        sim, gid = sim_for(self, self.manager_flow())
        cmds = run(sim, "J-1", ("job.result", {"verdict": "failed", "summary": "s"}))
        self.assertEqual([c["key"] for c in cmds], ["G-1:build:goto:1", "G-1:manager:agent:1"])
        self.assertEqual(types(self.manager_retry(sim, 1)), [("RetryJob", "J-1")])     # nothing from the engine
        self.assertEqual(sim.store.get_job("J-1")["state"], "ready")
        cmds = run(sim, "J-1", ("job.result", {"verdict": "ok", "summary": "s"}))
        self.assertEqual(types(cmds), [("Advance", "end.done"), ("SetGoalState", "done")])
        self.assertEqual(cmds[0]["key"], "G-1:manager:goto:1")
        self.assertEqual((sim.goal()["step"], sim.goal()["state"]), ("end.done", "done"))

    def test_lost_job_retried_by_the_manager(self):
        sim, gid = sim_for(self, self.manager_flow())
        run(sim, "J-1", ("job.lost", {"reason": "lease"}))
        self.assertEqual(sim.goal()["step"], "manager")
        self.manager_retry(sim, 1)
        cmds = run(sim, "J-1", ("job.lost", {"reason": "lease"}))     # on.lost = manager: ask again
        seq = sim.store.events(type="job.lost")[-1].seq
        self.assertEqual([c["key"] for c in cmds], [f"G-1:manager:agent:1:{seq}"])
        self.manager_retry(sim, 2)
        cmds = run(sim, "J-1", ("job.result", {"verdict": "ok", "summary": "s"}))
        self.assertEqual(types(cmds), [("Advance", "end.done"), ("SetGoalState", "done")])
        self.assertEqual(sim.store.get_job("J-1")["attempt"], 3)

    def test_lost_job_within_retries_at_the_manager_step_is_retried(self):
        sim, gid = sim_for(self, self.manager_flow(retries=2))
        run(sim, "J-1", ("job.result", {"verdict": "failed", "summary": "s"}))
        self.manager_retry(sim, 1)
        cmds = run(sim, "J-1", ("job.lost", {"reason": "lease"}))      # attempt 2 <= retries 2
        self.assertEqual([c["key"] for c in cmds], ["G-1:manager:retry:J-1:2:1"])
        cmds = run(sim, "J-1", ("job.lost", {"reason": "lease"}))      # attempt 3: on.lost = manager
        self.assertEqual(types(cmds), [("AgentTurn", None)])

    def test_manager_retried_job_keeps_running_its_step_do_hook(self):
        from roci.model import SendInput

        def watch_handoff(view, job, now):
            out = []
            for ev in view.events:
                if ev.type == "job.handoff" and ev.job == job["id"]:
                    out.append(SendInput(key=f"{view.id}:handoff:{ev.seq}", job=job["id"],
                                         text=f"saw:{ev.body.get('kind')}", sender="core"))
            return out

        wf = job_flow(do="watch_handoff", retries=0,
                      on={"ok": "end.done", "partial": "end.done", "failed": "manager", "lost": "manager"})
        wf["manager_may"] = ["build"]
        sim, gid = sim_for(self, registry(wf, hooks={"watch_handoff": watch_handoff}))
        run(sim, "J-1", ("job.lost", {"reason": "lease"}))
        self.assertEqual(sim.goal()["step"], "manager")
        self.manager_retry(sim, 1)
        cmds = sim.feed({"type": "job.handoff", "goal": gid, "job": "J-1", "body": {"kind": "tell"}})
        self.assertEqual(types(cmds), [("SendInput", "J-1")])
        self.assertEqual(sim.store.inbox(job="J-1")[-1]["text"], "saw:tell")
        cmds = run(sim, "J-1", ("job.result", {"verdict": "ok", "summary": "s"}))
        self.assertEqual(types(cmds), [("Advance", "end.done"), ("SetGoalState", "done")])

    def test_reopen_at_the_manager_step_gets_a_new_agent_turn(self):
        sim, gid = sim_for(self, self.manager_flow())
        run(sim, "J-1", ("job.result", {"verdict": "failed", "summary": "s"}))
        sim.feed({"type": "goal.state", "goal": gid, "body": {"state": "parked", "reason": "hold"}})
        cmds = sim.feed({"type": "goal.state", "goal": gid, "body": {"state": "open", "reason": "go on"}})
        seq = sim.store.events(type="goal.state")[-1].seq
        self.assertEqual([c["key"] for c in cmds], [f"G-1:manager:agent:1:{seq}"])
        self.assertEqual(cmds[0]["reason"], "reopened at the manager step")

    def test_finished_job_with_no_transition_gets_a_new_agent_turn(self):
        from roci.engine import apply
        from roci.model import StartJob
        sim, gid = sim_for(self, self.manager_flow())
        run(sim, "J-1", ("job.result", {"verdict": "failed", "summary": "s"}))
        apply(sim.store, [StartJob(key="agent:job", goal=gid, step="manager", worker="w")], sim.now, sim.registry)
        sim.step()
        cmds = run(sim, "J-2", ("job.result", {"verdict": "ok", "summary": "looked"}))
        seq = sim.store.events(type="job.result")[-1].seq
        self.assertEqual([c["key"] for c in cmds], [f"G-1:manager:agent:1:{seq}"])
        self.assertEqual(sim.goal()["step"], "manager")

    def test_final_goal_cancels_active_jobs(self):
        sim, gid = sim_for(self, registry(job_flow()))
        sim.feed({"type": "job.leased", "job": "J-1", "body": {"runner": "r", "until": "2026-01-01T00:01:30Z"}})
        cmds = sim.feed({"type": "you.tapped", "body": {"ref": gid, "option": "stop", "via": "telegram"}})
        self.assertEqual(types(cmds), [("CancelJob", "J-1")])
        self.assertEqual(cmds[0]["key"], "G-1:cancel:J-1")
        self.assertEqual(sim.store.get_job("J-1")["state"], "cancelled")

    def test_parked_goal_does_nothing(self):
        sim, gid = sim_for(self, registry(job_flow()))
        sim.feed({"type": "goal.state", "goal": gid, "body": {"state": "parked"}})
        cmds = run(sim, "J-1", ("job.result", {"verdict": "ok", "summary": "s"}))
        self.assertEqual(cmds, [])
        cmds = sim.feed({"type": "goal.state", "goal": gid, "body": {"state": "open"}})
        self.assertEqual(types(cmds), [("Advance", "end.done"), ("SetGoalState", "done")])


if __name__ == "__main__":
    unittest.main()
