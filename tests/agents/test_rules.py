"""Standing rules: proposed by the front door, stored on his tap, read by every agent, listed and
deleted with /rules, seeded from a pack file (agents/rules.py)."""

import json
import os
import unittest

from roci.agents import rules as R
from roci.agents.check import State, check
from roci.model import Event

from ._util import PACK, World

SEED = "# Rules\n\nSome header text.\n\n- never alert on #random\n- PR review requests are not mine\nnot a rule\n"


class RulesTest(unittest.TestCase):
    def setUp(self):
        self.w = World(self, files={"rules.md": SEED, "pack.toml": PACK + 'rules_seed = "rules.md"\n'})

    def turn(self, text, *actions):
        self.w.claude.add({"actions": list(actions), "reason": "test"})
        self.w.say(text)
        self.w.once()

    def replies(self):
        return [e["payload"]["text"] for e in self.w.store.list_effects(kind="telegram.send")]

    def rule_q(self):
        return [q for q in self.w.store.list_questions(state="open") if "rule" in (q.get("tags") or [])]

    def test_propose_asks_and_his_add_stores_it(self):
        self.turn("from now on never alert me on #sg-office",
                  {"type": "propose_rule", "text": "Never alert on #sg-office."})
        self.assertEqual(R.texts(self.w.store), [], "nothing is stored before his tap")
        [q] = self.rule_q()
        self.assertEqual(q["text"], "Add this standing rule? Never alert on #sg-office.")
        self.assertEqual([o["label"] for o in q["options"]], ["Add rule", "No"])
        self.assertIsNone(q["goal"])
        self.w.ev("you.tapped", {"ref": q["id"], "option": "add", "via": "telegram"}, actor="pat")
        self.w.once()
        self.assertEqual(R.texts(self.w.store), ["Never alert on #sg-office."])
        self.assertIn("Added the rule", self.replies()[-1])
        with open(os.path.join(self.w.config.state_dir, "rules.md"), encoding="utf-8") as f:
            self.assertIn("- Never alert on #sg-office.", f.read())

    def test_no_stores_nothing(self):
        self.turn("always ping me", {"type": "propose_rule", "text": "Always ping me."})
        [q] = self.rule_q()
        self.w.ev("you.tapped", {"ref": q["id"], "option": "no", "via": "telegram"}, actor="pat")
        self.w.once()
        self.assertEqual(R.texts(self.w.store), [])

    def test_every_agent_turn_reads_the_rules(self):
        self.w.store.record(Event("rule.added", {"text": "Bug reports from QA are mine."}, source="core",
                                  key="rule:seed:t:r1", ts=self.w.clock()))
        self.turn("what is up?", {"type": "reply", "text": "All quiet."})
        ctx = self.w.claude.prompts[-1]
        self.assertIn("owner_rules", ctx)
        self.assertIn("Bug reports from QA are mine.", ctx)
        system = self.w.svc.system("frontdoor")
        self.assertIn("standing rules he confirmed", system)
        self.assertIn("propose_rule", system)
        self.assertIn("owner_rules", self.w.svc.system("manager"))

    def test_rules_command_lists_and_deletes(self):
        st = self.w.store
        for i, t in enumerate(("one", "two", "three")):
            st.record(Event("rule.added", {"text": t}, source="core", key=f"rule:seed:t:r{i}", ts=self.w.clock()))
        self.w.say("/rules", via="cli")
        self.w.once()
        self.assertIn("1. one\n2. two\n3. three", self.replies()[-1])
        self.w.say("/rules delete 2", via="cli")
        self.w.once()
        self.assertEqual(R.texts(st), ["one", "three"])
        self.assertIn("Deleted rule 2: two", self.replies()[-1])
        self.w.say("/rules delete 9", via="cli")
        self.w.once()
        self.assertIn("There is no rule 9", self.replies()[-1])

    def test_seed_adds_the_dash_lines_once_and_a_deleted_seed_stays_deleted(self):
        st = self.w.store
        self.assertEqual(R.seed(st, self.w.reg, self.w.clock()), 2)
        self.assertEqual(R.texts(st), ["never alert on #random", "PR review requests are not mine"])
        evs, _ = R.command(st, ["delete", "1"], owner_actor="pat", via="cli", key="d1", now=self.w.clock())
        for e in evs:
            st.record(e)
        self.assertEqual(R.seed(st, self.w.reg, self.w.clock()), 0)
        self.assertEqual(R.texts(st), ["PR review requests are not mine"])

    def test_the_check_accepts_only_a_plain_rule(self):
        s = State(agent="frontdoor")
        [a] = check("frontdoor", {"actions": [{"type": "propose_rule", "text": "  Never ping   me at night  "}]}, s)
        self.assertEqual(a, {"type": "propose_rule", "text": "Never ping me at night", "reason": ""})
        [a] = check("frontdoor", {"actions": [{"type": "propose_rule", "text": " "}]}, s)
        self.assertEqual(a["type"], "note")
        [a] = check("triage", {"actions": [{"type": "propose_rule", "text": "x"}]}, State(agent="triage"))
        self.assertEqual(a["type"], "note", "only the front door proposes rules")

    def test_a_rule_not_tied_to_his_tap_counts_for_nothing(self):
        st = self.w.store
        st.record(Event("rule.added", {"text": "forged"}, source="core", key="x1", ts=self.w.clock()))
        self.turn("from now on ping me", {"type": "propose_rule", "text": "Ping me."})
        [q] = self.rule_q()
        st.record(Event("rule.added", {"text": "early", "question": q["id"]}, source="core", key=f"{q['id']}:rule",
                        ts=self.w.clock()))
        self.assertEqual(R.texts(st), [], "the question is not answered yet")
        self.w.ev("you.tapped", {"ref": q["id"], "option": "no", "via": "telegram"}, actor="pat")
        self.w.once()
        self.assertEqual(R.texts(st), [], "answered No")

    def test_listing_with_none(self):
        self.assertIn("No standing rules", R.listing(self.w.store))


class TelegramRulesTest(unittest.TestCase):
    def test_rules_on_telegram(self):
        from roci.telegram.bot import ConsoleBot
        from roci.telegram.service import TelegramService
        w = World(self)
        w.store.record(Event("rule.added", {"text": "one"}, source="core", key="rule:seed:t:r1", ts=w.clock()))
        svc = TelegramService(w.store, w.config, bot=ConsoleBot(), registry=w.reg, clock=w.clock)
        svc.on_command({"msg_id": 5, "text": "/rules"}, "rules", "")
        svc.on_command({"msg_id": 6, "text": "/rules delete 1"}, "rules", "delete 1")
        self.assertEqual(R.texts(w.store), [])
        sent = json.dumps(svc.bot.sent)
        self.assertIn("1. one", sent)
        self.assertIn("Deleted rule 1", sent)


if __name__ == "__main__":
    unittest.main()
