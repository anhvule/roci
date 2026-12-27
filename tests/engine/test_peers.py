"""Peers (a goal waits on other goals' link values), peer events, `more_inputs`, fanout `start_all`."""

import unittest

from roci.engine.evaluate import EngineError
from roci.packs import LoadError, parse_workflow
from roci.store import Store

from ._util import registry


def waits(view):
    return list((view.inputs or {}).get("waits_on") or [])


def gate(view, event, now):
    seen = [p["id"] for p in view.peers if (p.get("facts") or {}).get("thing", {}).get("ready")]
    if waits(view) and len(seen) == len(waits(view)):
        return [{"type": "Advance", "key": view.key("goto"), "goal": view.id, "to": "go",
                 "reason": f"peers ready: {','.join(seen)}"}]
    return []


def chain(view):
    """Wait on `waits_on`, then on what each peer itself waits on (one more level per round)."""
    out = set(waits(view))
    for p in view.peers:
        out |= set((p.get("inputs") or {}).get("waits_on") or [])
    return sorted(out)


def extra(view):
    return {"peer_count": len(view.peers), "added": True}


HOOKS = {"waits": waits, "gate": gate, "chain": chain, "extra": extra,
         "items": lambda view: [{"id": "a", "kind": "thing", "inputs": {}},
                                {"id": "b", "kind": "thing", "inputs": {}, "blocked_by": ["a"]}],
         "loop": lambda view: [{"id": "a", "kind": "thing", "blocked_by": ["b"]},
                               {"id": "b", "kind": "thing", "blocked_by": ["a"]}]}


def flow(peers="waits", **wait):
    w = {"type": "wait", "for": ["timer.set", "thing.changed", "goal.step"], "do": "gate",
         "after": "30d -> end.parked"}
    w.update(wait)
    return {"name": "flow", "handles": ["thing"], "start": "hold", "peers": peers,
            "step": {"hold": w,
                     "go": {"type": "job", "worker": "w", "more_inputs": "extra",
                            "inputs": {"t": "{goal.title}"},
                            "on": {"ok": "end.done", "partial": "end.done", "failed": "end.dropped",
                                   "lost": "manager"}}}}


class PeerTest(unittest.TestCase):
    def setUp(self):
        from roci.engine.sim import Simulator
        self.reg = registry(flow(), hooks=HOOKS)
        self.sim = Simulator(self.reg)
        self.addCleanup(self.sim.store.close)

    def start(self, title, links, waits_on=()):
        return self.sim.start_goal("flow", title=title, links=links, inputs={"waits_on": list(waits_on)})

    def ready(self, value):
        return self.sim.feed({"type": "thing.changed", "body": {"value": value}})

    def test_peer_event_re_evaluates_the_waiting_goal_at_once(self):
        a = self.start("a", {"thing": "A-1"})
        b = self.start("b", {"thing": "B-1"}, waits_on=["A-1"])
        self.assertEqual(self.sim.store.kv_get("core:watch:" + b), '["A-1"]')
        # the fold has no handler for thing.changed: set the fact by a goal-scoped event instead
        self.sim.store.conn.execute("UPDATE goals SET facts = ? WHERE id = ?",
                                    ('{"thing": {"ready": true}}', a))
        got = self.sim.feed({"type": "goal.step", "goal": a, "body": {"from": "hold", "to": "hold",
                                                                        "reason": "test"}})
        keys = [c["key"] for c in got]
        self.assertIn(f"{b}:hold:goto:1", keys)
        start = next(c for c in got if c["key"] == f"{b}:go:job:1")
        self.assertEqual(start["inputs"], {"t": "b", "peer_count": 1, "added": True})

    def test_a_peer_event_never_takes_an_on_transition(self):
        reg = registry(flow(on={"goal.state": "end.dropped"}, **{"for": ["timer.set", "goal.state"]}),
                       hooks=HOOKS)
        from roci.engine.sim import Simulator
        sim = Simulator(reg)
        self.addCleanup(sim.store.close)
        a = sim.start_goal("flow", title="a", links={"thing": "A-1"}, inputs={})
        b = sim.start_goal("flow", title="b", links={"thing": "B-1"}, inputs={"waits_on": ["A-1"]})
        sim.feed({"type": "goal.state", "goal": a, "body": {"state": "parked", "reason": "test"}})
        self.assertEqual(sim.goal(b)["step"], "hold")
        sim.feed({"type": "goal.state", "goal": b, "body": {"state": "parked", "reason": "test"}})
        sim.feed({"type": "goal.state", "goal": b, "body": {"state": "open", "reason": "test"}})
        self.assertEqual(sim.goal(b)["step"], "end.dropped")

    def test_watchers_and_peers_on_the_view(self):
        a = self.start("a", {"thing": "A-1"})
        b = self.start("b", {"thing": "B-1"}, waits_on=["A-1"])
        st = self.sim.store
        self.assertEqual(st.watchers_of(a), [b])
        self.assertEqual(st.watchers_of(b), [])
        self.assertEqual([g["id"] for g in st.peer_goals(["A-1"])], [a])
        self.assertIn("jobs", st.peer_goals(["A-1"])[0])

    def test_peers_hook_runs_again_to_follow_a_chain(self):
        reg = registry(flow(peers="chain"), hooks=HOOKS)
        from roci.engine.sim import Simulator
        sim = Simulator(reg)
        self.addCleanup(sim.store.close)
        sim.start_goal("flow", title="a", links={"thing": "A-1"}, inputs={})
        sim.start_goal("flow", title="b", links={"thing": "B-1"}, inputs={"waits_on": ["A-1"]})
        c = sim.start_goal("flow", title="c", links={"thing": "C-1"}, inputs={"waits_on": ["B-1"]})
        self.assertEqual(sim.store.kv_get("core:watch:" + c), '["A-1", "B-1"]')

    def test_a_final_goal_waits_on_nothing(self):
        b = self.start("b", {"thing": "B-1"}, waits_on=["A-1"])
        self.sim.feed({"type": "goal.state", "goal": b, "body": {"state": "dropped", "reason": "test"}})
        self.assertIsNone(self.sim.store.kv_get("core:watch:" + b))

    def test_peer_goals_matches_exact_values_only(self):
        st = Store.open(":memory:")
        self.addCleanup(st.close)
        from roci.engine.core import goal_created_event
        for title, v in (("x", "A_1"), ("y", "AB1"), ("z", "A%1")):
            st.record(goal_created_event(self.reg, "thing", title, links={"thing": v}))
        self.assertEqual([g["title"] for g in st.peer_goals(["A_1"])], ["x"])
        self.assertEqual([g["title"] for g in st.peer_goals(["A%1"])], ["z"])
        self.assertEqual(st.peer_goals([]), [])


class FanoutStartAllTest(unittest.TestCase):
    def fan(self, items, start_all=True):
        return {"name": "fan", "handles": ["fan"], "start": "build",
                "step": {"build": {"type": "fanout", "items": items, "start_all": start_all,
                                   "on": {"all_done": "end.done", "any_dropped": "manager"}}}}

    def test_every_child_starts_at_once(self):
        from roci.engine.sim import Simulator
        reg = registry(self.fan("items"), flow(), hooks=HOOKS)
        sim = Simulator(reg)
        self.addCleanup(sim.store.close)
        sim.start_goal("fan", title="f")
        keys = [c["key"] for c in sim.commands if c["type"] == "CreateGoal"]
        self.assertEqual(keys, ["G-1:build:child:a:1", "G-1:build:child:b:1"])

    def test_without_it_a_blocked_child_waits(self):
        from roci.engine.sim import Simulator
        reg = registry(self.fan("items", False), flow(), hooks=HOOKS)
        sim = Simulator(reg)
        self.addCleanup(sim.store.close)
        sim.start_goal("fan", title="f")
        self.assertEqual([c["key"] for c in sim.commands if c["type"] == "CreateGoal"], ["G-1:build:child:a:1"])

    def test_the_cycle_check_still_holds(self):
        from roci.engine.sim import Simulator
        reg = registry(self.fan("loop"), flow(), hooks=HOOKS)
        sim = Simulator(reg)
        self.addCleanup(sim.store.close)
        with self.assertRaises(EngineError):
            sim.start_goal("fan", title="f")


class LoaderTest(unittest.TestCase):
    def test_missing_hooks_and_bad_values_are_refused(self):
        from types import SimpleNamespace
        h = SimpleNamespace(gate=gate, extra=extra)
        with self.assertRaises(LoadError):
            parse_workflow(flow(peers="nope"), "/v/f.toml", "t", h)
        bad = flow(peers=None)
        del bad["peers"]
        bad["step"]["go"]["more_inputs"] = "nope"
        with self.assertRaises(LoadError):
            parse_workflow(bad, "/v/f.toml", "t", h)
        fan = {"name": "fan", "handles": ["fan"], "start": "b",
               "step": {"b": {"type": "fanout", "items": "gate", "start_all": "yes",
                              "on": {"all_done": "end.done", "any_dropped": "manager"}}}}
        with self.assertRaises(LoadError):
            parse_workflow(fan, "/v/f.toml", "t", h)



class FactAndHandledTest(unittest.TestCase):
    def test_set_fact_records_and_removes_a_goal_decision(self):
        from roci.engine.core import apply
        from roci.engine.sim import Simulator
        from roci.model import SetFact
        sim = Simulator(registry(flow(), hooks=HOOKS))
        self.addCleanup(sim.store.close)
        g = sim.start_goal("flow", title="a", links={"thing": "A-1"}, inputs={})
        apply(sim.store, [SetFact(key="k1", goal=g, name="choice", value="G-9")], sim.now, sim.registry)
        self.assertEqual(sim.goal(g)["facts"]["choice"], "G-9")
        apply(sim.store, [SetFact(key="k2", goal=g, name="choice", value=None)], sim.now, sim.registry)
        self.assertNotIn("choice", sim.goal(g)["facts"])
        sim.store.rebuild()
        self.assertNotIn("choice", sim.goal(g)["facts"])

    def test_a_failed_effect_the_workflow_handles_calls_no_manager(self):
        from roci.agents.manager import plan_triggers
        goals = [{"id": "G-1", "state": "open", "workflow": "flow"}]
        effs = [{"id": "E-1", "goal": "G-1", "kind": "x", "key": "G-1:hold:x:1", "payload": {"handled_by": "workflow"}},
                {"id": "E-2", "goal": "G-1", "kind": "x", "key": "G-1:hold:y:1", "payload": {}}]
        out = plan_triggers(goals, {}, effs, {}, set(), "2026-01-01T00:00:00Z", 0)
        self.assertEqual([c.key for c in out], ["E-2:manager:agent"])


if __name__ == "__main__":
    unittest.main()
