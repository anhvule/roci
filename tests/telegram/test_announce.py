"""A workflow's `announce` on Telegram (text in place of "Started", or no message at all), and
`telegram.send`'s `max_age` (an out-of-date message fails instead of going out late)."""

import os
import unittest

from roci.engine.core import apply, goal_created_event
from roci.model import RequestEffect
from roci.packs import load_packs
from roci.runtime.ctx import Ctx
from roci.runtime.effects import EffectWorker
from roci.store import Store
from roci.telegram.bot import ConsoleBot
from roci.telegram.effect import TelegramSend
from roci.telegram.service import TelegramService

from ._util import Clock, head, World, config, tap

CORE_PACK = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                         "packs", "core")
TEXT = "Roci started nothing here. It waits for your merge of {goal.links.pr}. Stop only takes it off the board."


def world(test, announce):
    w = World(test)
    w.reg.workflow("sample-flow").announce = announce
    return w


class AnnounceTest(unittest.TestCase):
    def goal(self, w):
        ev = w.store.record(goal_created_event(w.reg, "sample", "Adopted run", inputs={"count": 2, "parts": ["a"]},
                                               links={"pr": "https://git.example/o/r/pull/7"},
                                               source="cli", actor="owner", ts=w.clock()))
        return ev.goal

    def test_text_replaces_started_and_keeps_stop(self):
        w = world(self, TEXT)
        gid = self.goal(w)
        w.svc.sync()
        [m] = w.bot.sent
        self.assertEqual(head(m["text"]).split("\n")[:4],
                         [f"Noted {gid}", "Adopted run", "", "Roci started nothing here. It waits for your merge "
                          "of PR #7 (https://git.example/o/r/pull/7). Stop only takes it off the board."])
        self.assertIn('<a href="https://git.example/o/r/pull/7">PR #7</a>', m["html"])
        self.assertFalse(m["text"].startswith("Started"))
        self.assertEqual([b["text"] for row in m["rows"] for b in row], ["Stop"])
        row = w.svc.find(gid, "started")
        w.feed(tap(60, f"t:{row['id']}:0", m["msg_id"]))
        self.assertEqual(w.store.get_goal(gid)["state"], "dropped")
        self.assertTrue(head(w.bot.edits[-1]["text"]).startswith(f"Stopped {gid}\nAdopted run"))
        self.assertIn("Chosen: Stop", w.bot.edits[-1]["text"])
        self.assertNotIn("Roci started nothing", w.bot.edits[-1]["text"])   # plain once ended
        self.assertEqual(w.bot.edits[-1]["rows"], [])

    def test_false_sends_no_started_and_no_result(self):
        w = world(self, False)
        gid = self.goal(w)
        w.svc.sync()
        w.record("goal.state", {"state": "done", "reason": "finished"}, goal=gid, actor="core")
        w.svc.sync()
        self.assertEqual(w.bot.sent, [])

    def test_default_is_unchanged(self):
        w = world(self, None)
        gid = self.goal(w)
        w.svc.sync()
        self.assertEqual(head(w.bot.sent[0]["text"]).split("\n")[:2], [f"Started {gid}", "Adopted run"])

    def test_core_notify_workflow_sends_no_started(self):
        reg = load_packs([CORE_PACK])
        store, bot, clock = Store.open(":memory:"), ConsoleBot(), Clock()
        self.addCleanup(store.close)
        svc = TelegramService(store, config(), bot=bot, registry=reg, clock=clock)
        store.record(goal_created_event(reg, "notify", "Roci is online", inputs={"text": "Roci is online."},
                                        source="cli", actor="owner", ts=clock()))
        svc.sync()
        self.assertEqual(bot.sent, [])
        self.assertIs(reg.workflow("notify").announce, False)
        self.assertFalse(reg.workflow("notify").manager)


class MaxAgeTest(unittest.TestCase):
    def setUp(self):
        self.w = World(self, cfg=config('[effects]\nlive = ["telegram.send"]\n'))
        self.gid = self.w.goal(actor="core", source="core")
        cfg = self.w.svc.config
        self.worker = EffectWorker(self.w.store, self.w.reg, cfg, Ctx(cfg, self.w.store, clock=self.w.clock),
                                   clock=self.w.clock)
        self.worker.register_effect("telegram.send", TelegramSend(self.w.svc))

    def request(self, key, max_age="1h"):
        apply(self.w.store, [RequestEffect(key=key, goal=self.gid, kind="telegram.send",
                                           payload={"kind": "notify", "text": "Late news.", "goal": self.gid,
                                                    "max_age": max_age})],
              self.w.clock(), self.w.reg)
        return self.w.store.effect_by_key(key)

    def test_in_time_goes_out(self):
        e = self.request("k:1")
        self.w.clock.now = "2026-01-01T12:59:00Z"
        self.assertEqual(self.worker.process(), [(e["id"], "sent")])

    def test_out_of_date_fails_at_once_and_sends_nothing(self):
        e = self.request("k:2")
        self.w.clock.now = "2026-01-01T14:15:00Z"
        self.assertEqual(self.worker.process(), [(e["id"], "failed")])
        row = self.w.store.get_effect(e["id"])
        self.assertEqual(row["state"], "failed")
        self.assertIn("out of date", row["result"]["error"])
        self.assertEqual(self.w.bot.sent, [])

    def test_a_bad_max_age_fails_without_retries(self):
        e = self.request("k:3", max_age="soon")
        self.assertEqual(self.worker.process(), [(e["id"], "failed")])
        self.assertIn("bad max_age", self.w.store.get_effect(e["id"])["result"]["error"])


if __name__ == "__main__":
    unittest.main()
