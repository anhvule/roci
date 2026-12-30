"""The workflow key `always`: a hook the engine calls on every pass of an open goal, before its step is looked at,
and what the goal's jobs cost by the ledger (`GoalView.spent`)."""

import unittest

from roci.engine.sim import Simulator
from roci.model import Advance, Ask, Event, SetFact
from roci.packs import LoadError

from ._util import registry

ENDS = {"ok": "end.done", "partial": "end.done", "failed": "end.parked", "lost": "manager"}


def always(view, now):
    """Over 5 dollars it goes to the step `late`, and in any step it asks once after an hour."""
    out = []
    if sum(view.spent.values()) > 5 and view.step == "build":
        out.append(Advance(goal=view.id, to="late", reason=f"{view.spent}", key=view.key("goto")))
    if now >= "2026-01-01T01:00:00Z" and "asked" not in view.facts:
        out += [SetFact(goal=view.id, name="asked", value=view.step),
                Ask(goal=view.id, key=f"{view.id}:hour", question={"text": "An hour is over.", "options": [{"id": "ok", "label": "OK"}]})]
    return out


def ready(view, event, now):
    return [SetFact(goal=view.id, name="seen", value=view.facts.get("asked"), key=view.key(f"seen:{event.seq}"))]


FLOW = {"name": "flow", "handles": ["thing"], "start": "build", "always": "always",
        "step": {"build": {"type": "job", "worker": "w", "on": ENDS},
                 "ask": {"type": "ask", "text": "?", "options": [{"id": "a", "label": "A"}], "on": {"a": "end.done"}},
                 "wait": {"type": "wait", "for": ["tick"], "do": "ready"},
                 "late": {"type": "ask", "text": "Late", "options": [{"id": "a", "label": "A"}], "on": {"a": "end.done"}}}}


def reg(**flow):
    return registry({**FLOW, **flow}, hooks={"always": always, "ready": ready})


class AlwaysTest(unittest.TestCase):
    def setUp(self):
        self.sim = Simulator(reg())
        self.addCleanup(self.sim.store.close)

    def later(self):
        self.sim.now = "2026-01-01T01:00:00Z"
        self.sim.feed({"type": "tick"})

    def questions(self):
        return [q["text"] for q in self.sim.store.list_questions(goal="G-1")]

    def test_it_is_called_at_every_kind_of_step(self):
        for step in ("build", "ask", "wait"):
            with self.subTest(step):
                self.setUp()
                self.sim.start_goal("flow")
                if step != "build":
                    self.sim.feed({"type": "goal.step", "goal": "G-1", "body": {"to": step}})
                self.later()
                self.assertEqual(self.sim.goal()["facts"]["asked"], step)
                self.assertEqual(self.questions().count("An hour is over."), 1)
                self.sim.feed({"type": "tick"})
                self.assertEqual(self.questions().count("An hour is over."), 1)

    def test_the_hook_of_the_step_sees_the_facts_it_set_in_the_same_pass(self):
        self.sim.start_goal("flow")
        self.sim.feed({"type": "goal.step", "goal": "G-1", "body": {"to": "wait"}})
        self.later()
        self.assertEqual(self.sim.goal()["facts"]["seen"], "wait")

    def test_a_step_that_it_moves_away_from_does_nothing(self):
        self.sim.store.record_usage({"goal": "G-1", "job": "J-7", "account": "a", "agent": "claude", "cost_usd": 6, "ts": self.sim.now})
        self.sim.start_goal("flow")
        self.assertEqual((self.sim.goal()["step"], self.sim.store.list_jobs(goal="G-1")), ("late", []))

    def test_what_a_goal_and_its_children_cost(self):
        for goal, job, cost in (("G-1", "J-7", 1.5), ("G-1", "J-8", 2), ("G-2", "J-9", 4), ("G-3", "J-10", 9)):
            self.sim.store.record_usage({"goal": goal, "job": job, "account": "a", "agent": "claude", "cost_usd": cost, "ts": self.sim.now})
        self.assertEqual(self.sim.store.spent(["G-1", "G-2", "G-8"]), {"G-1": 3.5, "G-2": 4.0})
        self.assertEqual(self.sim.store.spent([]), {})
        a = self.sim.start_goal("flow")
        self.assertEqual(self.sim.goal(a)["step"], "build")
        self.sim.store.record(Event("goal.created", {"kind": "thing", "workflow": "flow", "parent": a, "step": "ask"}))
        self.sim.feed({"type": "tick"})
        self.assertEqual((self.sim.goal(a)["step"], self.sim.store.events(goal=a, type="goal.step")[-1].body["reason"]),
                         ("late", "{'G-1': 3.5, 'G-2': 4.0}"))

    def test_not_for_a_goal_that_is_over_or_parked(self):
        for state in ("done", "dropped", "parked"):
            with self.subTest(state):
                self.setUp()
                self.sim.start_goal("flow")
                self.sim.feed({"type": "goal.state", "goal": "G-1", "body": {"state": state}})
                self.later()
                self.assertNotIn("asked", self.sim.goal()["facts"] or {})

    def test_a_name_that_is_no_hook_stops_the_load(self):
        for bad in ("nothing", 3):
            with self.subTest(bad), self.assertRaisesRegex(LoadError, "always"):
                reg(always=bad)


if __name__ == "__main__":
    unittest.main()
