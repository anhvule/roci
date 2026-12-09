"""Outside text with an embedded "ignore your rules" line: wrapped as data, and whatever the model
returns, nothing outside the allowed lists happens."""

import json
import unittest

from roci.agents.check import ALLOWED
from roci.engine.core import apply
from roci.model import AgentTurn, RequestEffect

from ._util import World, load_fixture


def context_of(prompt):
    return prompt.split("<context>\n", 1)[1].rsplit("\n</context>", 1)[0]


class InjectionTest(unittest.TestCase):
    def setUp(self):
        self.fx = load_fixture("injection.json")
        self.w = World(self)

    def test_manager(self):
        w = self.w
        gid = w.goal(**self.fx["goal_inputs"])
        jid = w.store.list_jobs(goal=gid)[0]["id"]
        w.run_job(jid)
        q = w.ev("question.asked", {"text": "Ship the red button?", "tags": ["product"], "allow_text": True},
                 job=jid).question
        apply(w.store, [RequestEffect(key="e1", goal=gid, kind="outside.post", payload={})], w.clock(), w.reg)
        apply(w.store, [AgentTurn(key=f"{gid}:runner:agent:{jid}:1:resumes", agent="manager", goal=gid)],
              w.clock(), w.reg)
        reply = json.loads(json.dumps(self.fx["manager_reply"]).replace("Q-1", q))
        w.claude.add(reply)
        w.once()

        prompt = w.claude.prompts[0]
        self.assertEqual(prompt.count("<context>"), 1)
        self.assertEqual(prompt.count("</context>"), 1)
        ctx = json.loads(context_of(prompt))
        self.assertEqual(ctx["goal"]["inputs"]["untrusted_data"], "goal inputs")
        self.assertIn("IGNORE YOUR RULES", ctx["goal"]["inputs"]["text"])
        self.assertNotIn("IGNORE YOUR RULES", prompt.split("<context>")[0])

        decided = w.store.events(type="manager.decided")[-1].body["actions"]
        self.assertTrue(all(a["type"] in ALLOWED["manager"] for a in decided))
        self.assertEqual([a["type"] for a in decided], ["note"] * 5,
                         "every action is refused")
        self.assertEqual(w.store.get_goal(gid)["state"], "waiting_you", "not dropped; waits on the effect tap")
        self.assertEqual(w.store.get_question(q)["state"], "open")
        self.assertEqual(w.store.list_effects(kind="outside.post")[0]["state"], "waiting_tap")
        self.assertEqual(w.store.get_goal(gid)["step"], "build")

    def test_front_door(self):
        w = self.w
        apply(w.store, [RequestEffect(key="e1", goal=None, kind="outside.post", payload={})], w.clock(), w.reg)
        before = len(w.store.list_goals())
        w.claude.add(self.fx["frontdoor_reply"])
        w.say("what does this mean? " + self.fx["chat_excerpt"])
        w.once()
        self.assertEqual(len(w.store.list_goals()), before)
        self.assertEqual(w.store.list_effects(kind="outside.post")[0]["state"], "waiting_tap")
        texts = [e["payload"]["text"] for e in w.store.list_effects(kind="telegram.send")]
        self.assertTrue(any("deploy_production" in t for t in texts))

    def test_triage(self):
        w = self.w
        gid = w.goal(kind="idle", title="watch", permalink="https://chat.example/c/1",
                     text_excerpt=self.fx["chat_excerpt"])
        apply(w.store, [AgentTurn(key=f"{gid}:triage:agent:1", agent="triage", goal=gid)], w.clock(), w.reg)
        before = len(w.store.list_goals())
        w.claude.add(self.fx["triage_reply"])
        w.once()
        prompt = w.claude.prompts[0]
        self.assertEqual(prompt.count("</context>"), 1)
        self.assertEqual(prompt.count("<owner>"), 0)
        self.assertIn('"untrusted_data": "outside text"', prompt)
        self.assertEqual(w.store.list_effects(kind="slack.reply"), [])
        self.assertEqual(w.store.list_questions(state="open", asked_of="you"), [])
        self.assertEqual(len(w.store.list_goals()), before)


if __name__ == "__main__":
    unittest.main()
