"""Goals of a workflow with `manager = false` (the core `notify`) never get a manager turn from the
stall, answered-question or failed-effect triggers."""

import os
import unittest

from roci.agents.manager import plan_triggers
from roci.packs import load_packs

CORE_PACK = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                         "packs", "core")
NOW = "2026-01-02T12:00:00Z"
OLD = "2026-01-01T00:00:00Z"


class ManagerOffTest(unittest.TestCase):
    def setUp(self):
        self.wfs = dict(load_packs([CORE_PACK]).workflows)

    def goal(self, workflow, gid="G-1"):
        return {"id": gid, "state": "open", "workflow": workflow, "created": OLD, "updated": OLD}

    def test_stalled_notify_gets_no_turn_but_a_brief_does(self):
        out = plan_triggers([self.goal("notify"), self.goal("daily-brief", "G-2")], {}, [], self.wfs, set(),
                            NOW, 3600)
        self.assertEqual([t.goal for t in out], ["G-2"])

    def test_answered_question_and_failed_effect_of_a_notify_goal_get_no_turn(self):
        q = {"id": "Q-1", "goal": "G-1", "state": "answered", "tags": ["manager"]}
        e = {"id": "E-9", "goal": "G-1", "key": "G-1:other:x:1", "kind": "telegram.send", "payload": {}}
        self.assertEqual(plan_triggers([self.goal("notify")], {}, [e], self.wfs, set(), NOW, 0, [q]), [])


if __name__ == "__main__":
    unittest.main()
