"""Workflow keys `announce` (what the owner is told when a goal starts) and `manager = false` (the
workflow never reaches the manager agent, and through it the owner)."""

import unittest

from roci.engine.announce import MISSING, announce_of, announce_text
from roci.packs import LoadError, parse_workflow

from ._util import job_flow, registry, sim_for, types

PATH = "/virtual/t/workflows/flow.toml"


def effect_flow(**top):
    d = {"name": "flow", "handles": ["thing"], "start": "send",
         "step": {"send": {"type": "effect", "effect": "note.send", "payload": {"text": "hi"},
                           "on": {"sent": "end.done", "declined": "end.done", "failed": "end.parked"}}}}
    d.update(top)
    return d


class LoaderTest(unittest.TestCase):
    def test_announce_values(self):
        self.assertIsNone(parse_workflow(job_flow(), PATH, "t", check_hooks=False).announce)
        self.assertIs(parse_workflow({**job_flow(), "announce": False}, PATH, "t", check_hooks=False).announce,
                      False)
        wf = parse_workflow({**job_flow(), "announce": "Waits for {goal.links.pr}"}, PATH, "t", check_hooks=False)
        self.assertEqual(wf.announce, "Waits for {goal.links.pr}")
        for bad in (True, "", "  ", 3, ["x"]):
            with self.assertRaises(LoadError) as c:
                parse_workflow({**job_flow(), "announce": bad}, PATH, "t", check_hooks=False)
            self.assertIn("announce", str(c.exception))

    def test_announce_templates_read_goal_or_facts_only(self):
        with self.assertRaises(LoadError) as c:
            parse_workflow({**job_flow(), "announce": "{result.build.summary}"}, PATH, "t", check_hooks=False)
        self.assertIn("goal or facts", str(c.exception))
        parse_workflow({**job_flow(), "announce": "{facts.pr.state} {goal.title}"}, PATH, "t", check_hooks=False)

    def test_manager_false_rejects_manager_targets(self):
        with self.assertRaises(LoadError) as c:     # job_flow sends `lost` to manager
            parse_workflow({**job_flow(), "manager": False}, PATH, "t", check_hooks=False)
        self.assertIn("manager", str(c.exception))
        with self.assertRaises(LoadError):
            parse_workflow({**effect_flow(manager=False), "manager_may": ["send"]}, PATH, "t", check_hooks=False)
        with self.assertRaises(LoadError):
            parse_workflow(effect_flow(manager="no"), PATH, "t", check_hooks=False)
        wf = parse_workflow(effect_flow(manager=False), PATH, "t", check_hooks=False)
        self.assertFalse(wf.manager)
        self.assertTrue(parse_workflow(effect_flow(), PATH, "t", check_hooks=False).manager)


class NoManagerTest(unittest.TestCase):
    def test_reopen_at_end_parked_drops_instead_of_calling_the_manager(self):
        reg = registry(effect_flow(manager=False), effects={"note.send": "auto"})
        sim, gid = sim_for(self, reg)
        e = sim.store.list_effects(goal=gid)[0]["id"]
        sim.feed({"type": "effect.failed", "body": {"effect": e, "error": "boom", "attempt": 1, "retryable": False}})
        self.assertEqual(sim.store.get_goal(gid)["state"], "parked")
        out = sim.feed({"type": "goal.state", "goal": gid, "actor": "you", "body": {"state": "open"}})
        self.assertEqual(types(out), [("Advance", "end.dropped"), ("SetGoalState", "dropped")])
        self.assertIn("this workflow has no manager", out[0]["reason"])
        self.assertFalse(any(c["type"] in ("AgentTurn", "Ask") for c in sim.commands))
        self.assertEqual(sim.store.list_questions(goal=gid), [])

    def test_with_a_manager_the_reopen_still_goes_to_the_manager(self):
        reg = registry(effect_flow(), effects={"note.send": "auto"})
        sim, gid = sim_for(self, reg)
        e = sim.store.list_effects(goal=gid)[0]["id"]
        sim.feed({"type": "effect.failed", "body": {"effect": e, "error": "boom", "attempt": 1, "retryable": False}})
        out = sim.feed({"type": "goal.state", "goal": gid, "actor": "you", "body": {"state": "open"}})
        self.assertEqual(types(out)[0], ("Advance", "manager"))
        self.assertTrue(any(c["type"] == "AgentTurn" for c in out))

    def test_failed_effect_reason_carries_the_error(self):
        reg = registry(effect_flow(), effects={"note.send": "auto"})
        sim, gid = sim_for(self, reg)
        e = sim.store.list_effects(goal=gid)[0]["id"]
        out = sim.feed({"type": "effect.failed", "body": {"effect": e, "error": "chat not found", "attempt": 1,
                                                         "retryable": False}})
        self.assertEqual(out[0]["reason"], f"effect {e} failed: chat not found")

    def test_engine_made_manager_moves_drop_too(self):
        flow = job_flow(worker="@route", on={"ok": "end.done", "partial": "end.done", "failed": "end.dropped",
                                             "lost": "end.dropped"})
        flow["manager"] = False
        reg = registry(flow, hooks={"route": lambda view: None})   # no worker: the engine would call the manager
        sim, gid = sim_for(self, reg)
        self.assertEqual(sim.store.get_goal(gid)["state"], "dropped")
        self.assertFalse(any(c["type"] == "AgentTurn" for c in sim.commands))


class HookAdvanceTest(unittest.TestCase):
    def test_a_hook_advance_to_manager_drops_and_its_agent_turn_is_skipped(self):
        def gate(view, event, now):
            return [{"type": "Advance", "key": view.key("goto"), "goal": view.id, "to": "manager", "reason": "odd"},
                    {"type": "AgentTurn", "key": view.key("agent"), "agent": "manager", "goal": view.id}]
        flow = {"name": "flow", "handles": ["thing"], "start": "w", "manager": False,
                "step": {"w": {"type": "wait", "for": ["ping"], "do": "gate"}}}
        reg = registry(flow, hooks={"gate": gate})
        sim, gid = sim_for(self, reg)
        out = sim.feed({"type": "ping", "goal": gid, "body": {}})
        self.assertEqual(types(out), [("Advance", "end.dropped"), ("SetGoalState", "dropped")])
        self.assertEqual(out[0]["reason"], "odd; this workflow has no manager")
        self.assertFalse(any(c["type"] == "AgentTurn" for c in sim.commands))


class AnnounceTextTest(unittest.TestCase):
    def wf(self, announce):
        return parse_workflow({**job_flow(), "announce": announce}, PATH, "t", check_hooks=False)

    def test_renders_goal_and_facts(self):
        goal = {"id": "G-4", "title": "T", "inputs": {"ticket": "X-1"}, "links": {"pr": "https://h/p/1"},
                "facts": {"pr": {"state": "open"}}, "space": "roci-t"}
        text = announce_text(self.wf("Waits for {goal.links.pr} ({goal.inputs.ticket}, {facts.pr.state}) "
                                     "in {goal.space}. {{literal}}"), goal)
        self.assertEqual(text, "Waits for https://h/p/1 (X-1, open) in roci-t. {literal}")

    def test_a_missing_value_reads_unknown(self):
        self.assertEqual(announce_text(self.wf("Waits for {goal.links.pr}"), {"id": "G-1", "links": {}}),
                         f"Waits for {MISSING}")

    def test_no_text(self):
        self.assertIsNone(announce_text(None, {}))
        self.assertIsNone(announce_text(parse_workflow(job_flow(), PATH, "t", check_hooks=False), {}))
        off = parse_workflow({**job_flow(), "announce": False}, PATH, "t", check_hooks=False)
        self.assertIs(announce_of(off), False)
        self.assertIsNone(announce_text(off, {}))


if __name__ == "__main__":
    unittest.main()
