"""`GET/POST/DELETE /v1/rules` (the owner's standing rules from the board) and
`GET /v1/routing/preview?kind=` (where a new goal of a kind would run)."""

import json
import os

from roci.agents import rules
from roci.cli.client import ClientError
from roci.model import Event

from ._util import ServerCase


class RulesRoutes(ServerCase):
    def test_add_list_and_delete_a_rule(self):
        self.assertEqual(self.c.get("/v1/rules"), {"rules": []})
        r = self.c.post("/v1/rules", {"text": "  Keep  replies short ", "via": "board"})
        self.assertTrue(r["added"])
        self.assertEqual(r["rule"]["text"], "Keep replies short")
        rid = r["rule"]["id"]
        self.assertEqual(self.c.get("/v1/rules")["rules"], [{"id": rid, "text": "Keep replies short"}])
        # the agents read it like any other rule, and the readable copy is rewritten
        self.assertEqual(rules.texts(self.store), ["Keep replies short"])
        with open(os.path.join(self.srv.api.state_dir, "rules.md"), encoding="utf-8") as f:
            self.assertIn("- Keep replies short", f.read())
        # the same words twice add nothing
        again = self.c.post("/v1/rules", {"text": "Keep replies short", "via": "board"})
        self.assertFalse(again["added"])
        self.assertEqual(again["rule"]["id"], rid)

        d = self.c.request("DELETE", f"/v1/rules/{rid}", {"via": "board"})
        self.assertEqual(d["rule"]["id"], rid)
        self.assertEqual(self.c.get("/v1/rules"), {"rules": []})
        ev = self.store.events(type="rule.deleted")[-1]
        self.assertEqual((ev.body["rule"], ev.source), (rid, "board"))
        with self.assertRaises(ClientError) as cm:
            self.c.request("DELETE", f"/v1/rules/{rid}", {"via": "board"})
        self.assertEqual(cm.exception.status, 404)
        # deleted words may be added again: a new rule with a new id
        back = self.c.post("/v1/rules", {"text": "Keep replies short", "via": "cli"})
        self.assertTrue(back["added"])
        self.assertNotEqual(back["rule"]["id"], rid)

    def test_rule_needs_text_and_a_known_channel(self):
        for body in ({"via": "board"}, {"text": "  ", "via": "board"}, {"text": "x", "via": "nowhere"}):
            with self.assertRaises(ClientError) as cm:
                self.c.post("/v1/rules", body)
            self.assertEqual(cm.exception.status, 400, body)

    def test_an_owner_key_counts_only_from_the_board_or_cli(self):
        """An agent's own `rule.added` with the owner key, from any other source, counts for nothing."""
        self.store.record(Event("rule.added", {"text": "Sneaky rule"}, source="api", actor="core",
                                key="rule:owner:abc:1"))
        self.assertEqual(self.c.get("/v1/rules"), {"rules": []})


class KindPreviewRoute(ServerCase):
    def caps(self, agents):
        self.store.kv_set("api:caps:test", json.dumps({
            "machine": "test", "priority": 0, "ts": self.clock(),
            "workers": {"sample-worker": {"cap": 2, "busy": 0, "free": 2, "agents": agents, "blocked": {}}},
            "agents": {a: {"logged_in": True} for a in agents}}))
        self.store.kv_set("api:machine:test", self.clock())

    def test_a_kind_with_a_fixed_worker_previews_its_pick(self):
        self.reg.workers["sample-worker"].agents = ["codex", "claude"]
        self.caps(["codex"])
        r = self.c.get("/v1/routing/preview", kind="sample-part", agent="auto")
        self.assertEqual(r["worker"], "sample-worker")
        self.assertEqual(r["kind"], "sample-part")
        self.assertEqual((r["winner"]["agent"], r["winner"]["machine"]), ("codex", "test"))
        rej = {c["agent"]: c["reject_reason"] for c in r["candidates"] if not c["eligible"]}
        self.assertIn("claude", rej)

    def test_a_kind_whose_first_step_is_not_a_job_says_the_pack_picks_later(self):
        r = self.c.get("/v1/routing/preview", kind="sample")
        self.assertIsNone(r["worker"])
        self.assertIsNone(r["winner"])
        self.assertIn("pack picks", r["reason"])

    def test_unknown_kind_and_bad_inputs(self):
        with self.assertRaises(ClientError) as cm:
            self.c.get("/v1/routing/preview", kind="no-such-kind")
        self.assertEqual(cm.exception.status, 404)
        with self.assertRaises(ClientError) as cm:
            self.c.get("/v1/routing/preview", kind="sample-part", inputs="[1]")
        self.assertEqual(cm.exception.status, 400)
        with self.assertRaises(ClientError) as cm:
            self.c.get("/v1/routing/preview")
        self.assertEqual(cm.exception.status, 400)
