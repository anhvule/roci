"""Updating a queued goal's message (`goal.words`, `allow_edit_words`) across fold, API, CLI,
Telegram and front door."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest

from roci.agents import check as ACheck
from roci.agents import frontdoor as FD
from roci.api.app import Api, Request
from roci.cli.main import main as cli_main
from roci.config import Config
from roci.engine.core import Core, goal_created_event
from roci.model import Event
from roci.packs import load_packs
from roci.store import Store
from roci.telegram.bot import ConsoleBot
from roci.telegram.service import TelegramService


def _write_pack(root: str) -> str:
    pdir = os.path.join(root, "editpack")
    os.makedirs(os.path.join(pdir, "workflows"), exist_ok=True)
    os.makedirs(os.path.join(pdir, "workers"), exist_ok=True)
    with open(os.path.join(pdir, "pack.toml"), "w", encoding="utf-8") as f:
        f.write('name = "editpack"\nversion = "0.1.0"\n'
                'intake = [{ kind = "fix", workflow = "fix", command = "fix", menu = "Queue a fix" },\n'
                '          { kind = "plain", workflow = "plain" }]\n')
    with open(os.path.join(pdir, "workers", "fixer.toml"), "w", encoding="utf-8") as f:
        f.write('name = "fixer"\nbackend = "hc"\nhost = "claude"\ncwd = "."\ncap = 1\nlive = true\n')
    with open(os.path.join(pdir, "workflows", "fix.toml"), "w", encoding="utf-8") as f:
        f.write('name = "fix"\nhandles = ["fix"]\nstart = "run"\nmanager = false\nallow_edit_words = true\n'
                '[step.run]\ntype = "job"\nworker = "fixer"\n'
                'inputs = { words = "{goal.words}", title = "{goal.title}" }\n'
                'on.ok = "end.done"\non.partial = "end.done"\non.failed = "end.done"\non.lost = "end.dropped"\n')
    with open(os.path.join(pdir, "workflows", "plain.toml"), "w", encoding="utf-8") as f:
        f.write('name = "plain"\nhandles = ["plain"]\nstart = "run"\nmanager = false\n'
                '[step.run]\ntype = "job"\nworker = "fixer"\n'
                'inputs = { words = "{goal.words}", title = "{goal.title}" }\n'
                'on.ok = "end.done"\non.partial = "end.done"\non.failed = "end.done"\non.lost = "end.dropped"\n')
    return pdir


def _req(method: str, path: str, body=None) -> Request:
    raw = json.dumps(body).encode("utf-8") if body is not None else b""
    return Request(method, path, {}, {}, raw)


class GoalWordsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pack_dir = _write_pack(self.tmp.name)
        self.reg = load_packs([self.pack_dir])
        self.store = Store.open(":memory:", "owner")
        self.core = Core(self.store, self.reg)
        self.api = Api(self.store, self.reg, results_dir=self.tmp.name, clock=lambda: "2026-11-25T00:00:00Z")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def _create(self, kind="fix", words="old message\nmore detail"):
        ev = self.store.record(goal_created_event(self.reg, kind, "old message", words=words,
                                                  source="telegram", actor="owner", ts="2026-11-25T00:00:00Z"))
        self.core.step("2026-11-25T00:00:00Z")
        return ev.goal

    def test_api_updates_queued_goal_and_ready_job_inputs_and_survives_rebuild(self):
        gid = self._create("fix", "old issue")
        jobs = self.store.list_jobs(goal=gid)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["state"], "ready")
        self.assertEqual(jobs[0]["inputs"]["words"], "old issue")

        res = self.api.handle(_req("POST", f"/v1/goals/{gid}/words", {"words": "new issue\nline two", "via": "board"}))
        self.assertEqual(res.status, 200, res.data)
        self.assertEqual(res.data["words"], "new issue\nline two")
        self.assertEqual(res.data["title"], "new issue")

        g = self.store.get_goal(gid)
        self.assertEqual(g["words"], "new issue\nline two")
        self.assertEqual(g["title"], "new issue")
        j = self.store.list_jobs(goal=gid)[0]
        self.assertEqual(j["inputs"]["words"], "new issue\nline two")
        self.assertEqual(j["inputs"]["title"], "new issue")

        # Event replay rebuilds the exact same goal and job inputs.
        self.store.rebuild()
        self.assertEqual(self.store.get_goal(gid)["words"], "new issue\nline two")
        self.assertEqual(self.store.list_jobs(goal=gid)[0]["inputs"]["words"], "new issue\nline two")

    def test_api_refuses_non_editable_workflow_and_started_or_finished_goal(self):
        plain = self._create("plain", "cannot edit")
        res = self.api.handle(_req("POST", f"/v1/goals/{plain}/words", {"words": "changed", "via": "board"}))
        self.assertEqual(res.status, 409)
        self.assertIn("do not support", res.data["error"]["message"])

        gid = self._create("fix", "queued issue")
        jid = self.store.list_jobs(goal=gid)[0]["id"]
        self.store.record(Event("job.leased", {"runner": "m5", "until": "2026-11-25T00:05:00Z"},
                                source="runner:m5", actor="core", job=jid, ts="2026-11-25T00:00:10Z"))
        res2 = self.api.handle(_req("POST", f"/v1/goals/{gid}/words", {"words": "too late", "via": "board"}))
        self.assertEqual(res2.status, 409)
        self.assertIn("already started", res2.data["error"]["message"])
        self.assertEqual(self.store.get_goal(gid)["words"], "queued issue")

        # Empty words rejected with 400.
        gid2 = self._create("fix", "still queued")
        res3 = self.api.handle(_req("POST", f"/v1/goals/{gid2}/words", {"words": "   ", "via": "board"}))
        self.assertEqual(res3.status, 400)

        # Workflows endpoint advertises allow_edit_words.
        wfs = {w["name"]: w for w in self.api.handle(_req("GET", "/v1/workflows")).data["workflows"]}
        self.assertTrue(wfs["fix"]["allow_edit_words"])
        self.assertFalse(wfs["plain"]["allow_edit_words"])

    def test_telegram_edit_command_by_id_and_reply_and_refusal(self):
        bot = ConsoleBot()
        cfg = Config(raw={"telegram": {"user_id": 1}, "owner": {"actor": "owner", "name": "Owner"}})
        svc = TelegramService(self.store, cfg, bot=bot, registry=self.reg, clock=lambda: "2026-11-25T00:00:00Z")
        gid = self._create("fix", "first wording")
        svc.sync()
        card = svc.find(gid, "started")
        self.assertIsNotNone(card)

        # Edit by explicit goal id.
        svc.on_text({"msg_id": 10, "text": f"/edit {gid} better wording\nextra line"})
        self.assertEqual(self.store.get_goal(gid)["words"], "better wording\nextra line")
        self.assertEqual(self.store.list_jobs(goal=gid)[0]["inputs"]["words"], "better wording\nextra line")
        self.assertIn(f"Updated {gid}: better wording", bot.sent[-1]["text"])

        # Edit by replying to the goal's Telegram card.
        svc.on_text({"msg_id": 11, "text": "/edit third wording", "reply_to": card["msg_id"]})
        self.assertEqual(self.store.get_goal(gid)["words"], "third wording")
        self.assertIn(f"Updated {gid}: third wording", bot.sent[-1]["text"])

        # Refused once leased.
        jid = self.store.list_jobs(goal=gid)[0]["id"]
        self.store.record(Event("job.leased", {"runner": "m5", "until": "2026-11-25T00:05:00Z"},
                                source="runner:m5", actor="core", job=jid, ts="2026-11-25T00:00:10Z"))
        svc.on_text({"msg_id": 12, "text": f"/edit {gid} too late"})
        self.assertIn("already started", bot.sent[-1]["text"])
        self.assertEqual(self.store.get_goal(gid)["words"], "third wording")

    def test_frontdoor_update_words_check_and_plan(self):
        gid = self._create("fix", "initial words")
        plain = self._create("plain", "plain words")
        said = self.store.record(Event("you.said", {"text": f"update {gid} to new words", "via": "telegram"},
                                       source="telegram", actor="owner", ts="2026-11-25T00:00:05Z"))
        ctx, state = FD.gather(self.store, self.reg, said)
        goals_by_id = {g["id"]: g for g in ctx["goals"]}
        self.assertTrue(goals_by_id[gid].get("editable"))
        self.assertNotIn("editable", goals_by_id[plain])

        # Allowed on queued editable goal.
        acts = ACheck.check("frontdoor", {"actions": [{"type": "update_words", "goal": gid,
                                                       "words": "new words from chat", "reason": "owner asked"}]},
                            state)
        self.assertEqual(acts[0]["type"], "update_words")
        p = FD.plan(acts, said, state, owner_actor="owner", owner_name="Owner", titles={})
        self.assertEqual(len(p.events), 1)
        self.assertEqual(p.events[0].type, "goal.words")
        self.store.record(p.events[0])
        self.assertEqual(self.store.get_goal(gid)["words"], "new words from chat")

        # Refused on non-editable workflow.
        bad = ACheck.check("frontdoor", {"actions": [{"type": "update_words", "goal": plain,
                                                      "words": "nope", "reason": "try"}]}, state)
        self.assertEqual(bad[0]["type"], "note")
        self.assertIn("do not support", bad[0]["text"])

    def test_cli_edit_subcommand_is_owner_only(self):
        out, err = io.StringIO(), io.StringIO()
        rc = cli_main(["edit", "G-1", "hi"], env={"ROCI_JOB": "J-1"}, out=out, err=err)
        self.assertEqual(rc, 2)
        self.assertIn("refused inside a job session", err.getvalue())


if __name__ == "__main__":
    unittest.main()
