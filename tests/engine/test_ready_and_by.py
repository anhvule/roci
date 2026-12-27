"""§ 10: github.pr.ready auto rule; § 4: goal.created may carry by; § 6: Ask holds_goal."""

import unittest

from roci.engine import apply, goal_created_event
from roci.model import Ask, CreateGoal, Event, RequestEffect
from roci.store import Store

from ._util import job_flow, registry

T0 = "2026-01-01T00:00:00Z"


def store(test, guard):
    hooks = {} if guard is None else {"merge_guard": guard}
    reg = registry(job_flow(), hooks=hooks,
                   effects={"github.pr.merge": "tap", "github.pr.ready": "tap", "note.send": "tap"})
    s = Store.open(":memory:")
    test.addCleanup(s.close)
    s.append(goal_created_event(reg, "thing", "x", ts=T0))
    s.append(Event("job.created", {"step": "build", "worker": "w", "auto_merge": True}, goal="G-1", ts=T0))
    s.append(Event("job.created", {"step": "build", "worker": "w"}, goal="G-1", ts=T0))
    return s, reg


class PrReadyPolicy(unittest.TestCase):
    def test_ready_is_auto_under_the_merge_rule(self):
        kinds = []

        def guard(view, effect):
            kinds.append(effect["kind"])
            return effect["payload"].get("ok") is True

        s, reg = store(self, guard)
        apply(s, [
            RequestEffect(key="r1", goal="G-1", job="J-1", kind="github.pr.ready", payload={"ok": True}, policy="auto"),
            RequestEffect(key="r2", goal="G-1", job="J-1", kind="github.pr.ready", payload={"ok": False}, policy="auto"),
            RequestEffect(key="r3", goal="G-1", job="J-2", kind="github.pr.ready", payload={"ok": True}, policy="auto"),
            RequestEffect(key="r4", goal="G-1", job="J-1", kind="github.pr.ready", payload={"ok": True}),
        ], T0, reg)
        got = {e["key"]: e["policy"] for e in s.list_effects()}
        self.assertEqual(got, {"r1": "auto", "r2": "tap", "r3": "tap", "r4": "tap"})
        self.assertIn("github.pr.ready", kinds)

    def test_ready_without_a_guard_is_tap(self):
        s, reg = store(self, None)
        apply(s, [RequestEffect(key="r", goal="G-1", job="J-1", kind="github.pr.ready", policy="auto")], T0, reg)
        self.assertEqual(s.list_effects()[0]["policy"], "tap")


class GoalBy(unittest.TestCase):
    def test_by_you_is_kept_in_the_event_body(self):
        reg = registry(job_flow())
        self.assertEqual(goal_created_event(reg, "thing", "x", by="you").body["by"], "you")
        self.assertNotIn("by", goal_created_event(reg, "thing", "x").body)
        s = Store.open(":memory:")
        self.addCleanup(s.close)
        apply(s, [CreateGoal(key="c1", kind="thing", title="proposal", by="you")], T0, reg)
        [e] = s.events(type="goal.created")
        self.assertEqual(e.body["by"], "you")
        self.assertEqual(s.get_goal(e.goal)["state"], "open")


class AskHoldsGoal(unittest.TestCase):
    def test_ask_with_holds_goal_false_leaves_the_goal_open(self):
        reg = registry(job_flow())
        s = Store.open(":memory:")
        self.addCleanup(s.close)
        s.append(goal_created_event(reg, "thing", "x", ts=T0))
        apply(s, [Ask(key="G-1:fd:ask:1", goal="G-1", question={"text": "Send to J-1?", "holds_goal": False})],
              T0, reg)
        self.assertEqual(s.get_question("Q-1")["asked_of"], "you")
        self.assertEqual(s.get_goal("G-1")["state"], "open")


if __name__ == "__main__":
    unittest.main()
