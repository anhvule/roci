"""The board's box for a goal whose workflow takes the owner's words: on a phone and on a desktop width."""

import json
import os
import unittest

from ._util import SAMPLE
from .test_browser import CHROME, OVERFLOW, _InBrowser

PACK = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "packs", "feature")


@unittest.skipUnless(CHROME, "no Chrome found (or ROCI_SKIP_BROWSER is set)")
class ChangeRequest(_InBrowser):
    packs = (SAMPLE, PACK)

    def setUp(self):
        super().setUp()
        self.reg.pack("feature").config["repos"] = [{"name": "shop", "path": "/work/shop"}]

    def feature(self, step, state=None, **facts):
        """A feature parked at a step, so that no job of it starts here."""
        gid = self.store.record({"type": "goal.created", "source": "test", "body": {
            "kind": "feature", "pack": "feature", "workflow": "feature", "title": "Baskets", "step": step, "inputs": {"repo": "shop"},
            "facts": facts}}).goal
        self.store.record({"type": "goal.state", "source": "test", "goal": gid, "body": {"state": state or "parked"}})
        self.box = f'[data-said="{gid}"]'
        return gid

    def js(self, selector, do):
        return self.page.eval(f"(() => {{ const el = document.querySelector({json.dumps(selector)}); return {do}; }})()")

    def test_the_owner_writes_the_change_in_a_box_and_reads_what_became_of_it(self):
        for width, mobile in ((390, True), (1200, False)):
            with self.subTest(width=width):
                gid = self.feature("write", plan_given=True)
                self.open("goal-" + gid, width=width, mobile=mobile)
                self.assertEqual(self.text(self.box + " summary").strip(), "Change request…")
                self.assertFalse(self.js(self.box, "el.open"), "folded until it is asked for")
                self.assertFalse(self.has(f'[data-steer="{gid}"]'), "one box, not a second one to a session")
                self.js(self.box + " summary", "el.click(), 1")
                self.assertEqual(json.loads(self.page.eval(OVERFLOW))["bad"], [])
                self.js(self.box + " textarea", "(el.focus(), el.value = 'Mail it.\\nTo all.', 1)")
                self.js(self.box + " button[type=submit]", "el.click(), 1")
                self.page.wait_for(f"!document.querySelector({json.dumps(self.box + ' textarea')}).value")
                [ev] = self.store.events(type="goal.said", goal=gid)
                self.assertEqual((ev.body["text"], ev.source), ("Mail it.\nTo all.", "board"))
                self.assertIn("The writer of the tickets gets it", self.text("#toast"))
                self.no_errors()
                self.page.close()
                self.page = None

    def test_a_feature_that_takes_none_now_says_why(self):
        gid = self.feature("grill")
        self.open("goal-" + gid)
        self.assertIn("is not approved yet", self.text(self.box))
        self.assertFalse(self.has(self.box + " textarea"))
        self.go("goal-" + self.feature("merge", state="dropped"))
        self.assertIn("was dropped", self.text(self.box))
        self.no_errors()

    def test_the_page_of_its_workflow_is_drawn(self):
        """It has far more ways through it than could be tried one by one."""
        self.open("workflow-feature")
        self.assertIn("Approve change", self.text("body"))
        self.no_errors()

    def test_a_goal_of_another_workflow_keeps_its_box_to_the_session(self):
        gid = self.s["g_run"]
        self.open("goal-" + gid)
        self.assertFalse(self.has("[data-said]"))
        self.assertTrue(self.has(f'[data-steer="{gid}"]'))


if __name__ == "__main__":
    unittest.main()
