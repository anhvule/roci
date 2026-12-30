"""Words to a goal whose workflow takes them, over HTTP: the message route, the command line and what the goal's
page is told. The workflow is that of the feature pack."""

import io
import os
from unittest import mock

from roci.cli.main import main
from roci.model import Event

from ._util import SAMPLE, TICKET, ServerCase

PACK = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "packs", "feature")


class SaidRoutes(ServerCase):
    packs = (SAMPLE, TICKET, PACK)

    def goal(self, step=None, **facts):
        g = self.store.record(Event("goal.created", {
            "kind": "feature", "pack": "feature", "workflow": "feature", "title": "Baskets", "step": step or "scout",
            "inputs": {"repo": "shop"}, "facts": facts}, source="test")).goal
        return g

    def test_refused_before_the_plan_is_approved(self):
        g = self.goal()
        r = self.c.post(f"/v1/goals/{g}/message", {"text": "Make it blue.", "via": "board"})
        self.assertEqual((r["plan"]["how"], r["sent"], r["seq"]), ("refuse", False, None))
        self.assertIn("not approved yet", r["plan"]["text"])
        self.assertEqual(self.store.events(type="goal.said"), [])
        said = self.c.get(f"/v1/goals/{g}")["said"]
        self.assertEqual(said["label"], "Change request")
        self.assertIn("not approved yet", said["refused"])

    def test_taken_later_from_the_board_and_from_the_command_line(self):
        g = self.goal("turn", plan_given=True, turn={"since": "2026-01-01T00:00:00Z", "has": True},
                      tickets=[{"id": "01", "title": "Share", "minutes": 5}])
        self.assertIsNone(self.c.get(f"/v1/goals/{g}")["said"]["refused"])
        r = self.c.post(f"/v1/goals/{g}/message", {"text": "Make it blue.", "via": "board", "key": "k"})
        self.assertEqual((r["plan"]["how"], r["sent"], r["job"]), ("flow", True, None))
        [ev] = self.store.events(type="goal.said")
        self.assertEqual((ev.goal, ev.body["text"], ev.actor, ev.source, ev.seq), (g, "Make it blue.", "owner", "board", r["seq"]))
        out = io.StringIO()
        self.assertEqual(main(["msg", g, "And round."], env={"ROCI_URL": self.srv.url}, out=out, err=out), 0)
        self.assertIn("change", out.getvalue().lower())
        self.assertEqual([e.body["text"] for e in self.store.events(type="goal.said")], ["Make it blue.", "And round."])

    def test_a_hook_that_fails_does_not_take_the_page_with_it(self):
        g = self.goal("turn", plan_given=True)
        with mock.patch.object(self.reg.hooks_for("feature"), "take_words", side_effect=KeyError("tickets")), \
                self.assertLogs("roci.engine.talk", "ERROR"):
            said = self.c.get(f"/v1/goals/{g}")["said"]
            r = self.c.post(f"/v1/goals/{g}/message", {"text": "Make it blue.", "via": "board"})
        self.assertTrue(said["refused"])
        self.assertEqual((r["plan"]["how"], r["sent"]), ("refuse", False))

    def test_a_goal_of_another_workflow_says_nothing_of_it(self):
        g = self.drive_to_jobs()
        self.assertNotIn("said", self.c.get(f"/v1/goals/{g}"))
