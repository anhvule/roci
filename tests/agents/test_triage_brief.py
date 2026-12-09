"""Triage and brief turns on a fake `claude`."""

import unittest

from roci.agents import brief
from roci.engine.core import apply
from roci.model import AgentTurn

from ._util import World

TARGET = "https://chat.example/c/1"


class TriageTest(unittest.TestCase):
    def setUp(self):
        self.w = World(self)
        self.gid = self.w.goal(kind="idle", title="watch", permalink=TARGET, text_excerpt="can someone look at login?")
        apply(self.w.store, [AgentTurn(key=f"{self.gid}:triage:agent:1", agent="triage", goal=self.gid)],
              self.w.clock(), self.w.reg)

    def decide(self, *actions):
        self.w.claude.add({"actions": list(actions)})
        self.w.once()

    def test_context_labels_outside_text(self):
        self.decide({"type": "silence", "reason": "chat"})
        p = self.w.claude.prompts[0]
        self.assertIn('"untrusted_data": "outside text"', p)
        self.assertIn("can someone look at login?", p)

    def test_silence_ends_the_goal(self):
        self.decide({"type": "silence", "reason": "chat"})
        self.assertEqual(self.w.store.get_goal(self.gid)["state"], "done")

    def test_draft_reply_waits_for_a_tap(self):
        self.decide({"type": "draft_reply", "target": TARGET, "text": "On it."})
        [e] = self.w.store.list_effects(kind="slack.reply")
        self.assertEqual((e["state"], e["policy"], e["payload"]), ("waiting_tap", "tap",
                                                                   {"target": TARGET, "text": "On it."}))

    def test_draft_reply_to_an_unknown_target(self):
        self.decide({"type": "draft_reply", "target": "https://elsewhere", "text": "x"})
        self.assertEqual(self.w.store.list_effects(kind="slack.reply"), [])

    def test_propose_goal_starts_only_after_start(self):
        self.decide({"type": "propose_goal", "kind": "task", "title": "Look at login"})
        self.assertEqual([g for g in self.w.store.list_goals() if g["title"] == "Look at login"], [])
        [q] = self.w.store.list_questions(state="open", asked_of="you")
        self.assertEqual([o["id"] for o in q["options"]], ["start", "skip"])
        self.w.ev("you.tapped", {"ref": q["id"], "option": "start", "via": "telegram"}, actor="pat")
        self.w.once()
        [g] = [g for g in self.w.store.list_goals() if g["title"] == "Look at login"]
        self.assertEqual((g["kind"], g["links"]), ("task", {"seen": TARGET}))
        [created] = [e for e in self.w.store.events(type="goal.created") if e.goal == g["id"]]
        self.assertEqual(created.body.get("by"), "you")

    def test_propose_goal_skip(self):
        self.decide({"type": "propose_goal", "kind": "task", "title": "Look at login"})
        [q] = self.w.store.list_questions(state="open", asked_of="you")
        self.w.ev("you.tapped", {"ref": q["id"], "option": "skip", "via": "telegram"}, actor="pat")
        self.w.once()
        self.assertEqual([g for g in self.w.store.list_goals() if g["title"] == "Look at login"], [])

    def test_propose_unknown_kind(self):
        self.decide({"type": "propose_goal", "kind": "deploy", "title": "x"})
        self.assertEqual(self.w.store.list_questions(state="open", asked_of="you"), [])


class BriefTest(unittest.TestCase):
    def test_text_only(self):
        w = World(self)
        gid = w.goal(topic="a")
        w.claude.add({"actions": [{"type": "text", "text": "Nothing waits on you."}]})
        self.assertEqual(brief.write(w.turns, w.store, w.reg, "Pat", w.clock()), "Nothing waits on you.")
        ctx = brief.gather(w.store, w.clock())
        self.assertEqual(set(ctx), {"since", "waiting_on_you", "finished", "failed", "decided_without_you"})
        self.assertTrue(gid)

    def test_brief_agent_turn_sends_its_text(self):
        w = World(self)
        apply(w.store, [AgentTurn(key="brief:1", agent="brief")], w.clock(), w.reg)
        w.claude.add({"actions": [{"type": "text", "text": "Two goals finished."}]})
        w.once()
        [e] = w.store.list_effects(kind="telegram.send")
        self.assertEqual(e["payload"]["text"], "Two goals finished.")

    def test_failed_brief_turn_is_marked_failed(self):
        w = World(self)
        apply(w.store, [AgentTurn(key="brief:1", agent="brief")], w.clock(), w.reg)
        w.claude.add("garbage", "garbage")
        w.once()
        [row] = w.store.commands(type="AgentTurn")
        self.assertEqual(row["state"], "failed")
        self.assertEqual(w.store.list_effects(kind="telegram.send"), [])

    def test_empty_brief_sends_nothing(self):
        w = World(self)
        apply(w.store, [AgentTurn(key="brief:1", agent="brief")], w.clock(), w.reg)
        w.claude.add({"actions": [{"type": "text", "text": ""}]})
        w.once()
        self.assertEqual(w.store.list_effects(kind="telegram.send"), [])


if __name__ == "__main__":
    unittest.main()
