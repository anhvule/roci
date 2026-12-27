"""`telegram.send` through the effect worker, and the service inside the daemon with no token."""

import threading
import unittest

from roci.config import parse_config
from roci.daemon import Daemon
from roci.engine.core import apply
from roci.model import RequestEffect
from roci.runtime.ctx import Ctx
from roci.runtime.effects import EffectError, EffectWorker
from roci.telegram.bot import ConsoleBot, TelegramError
from roci.telegram.effect import TelegramSend
from roci.telegram.service import TelegramService

from ._util import OWNER_ID, SAMPLE, TOKEN_LIKE, World, config, private


class EffectTest(unittest.TestCase):
    def setUp(self):
        self.w = World(self, cfg=config('[effects]\nlive = ["telegram.send"]\n'))
        self.gid = self.w.goal(actor="core", source="core")
        cfg = self.w.svc.config
        self.worker = EffectWorker(self.w.store, self.w.reg, cfg, Ctx(cfg, self.w.store, clock=self.w.clock),
                                   clock=self.w.clock)
        self.worker.register_effect("telegram.send", TelegramSend(self.w.svc))

    def request(self, text, key="k:brief"):
        apply(self.w.store, [RequestEffect(key=key, goal=self.gid, kind="telegram.send",
                                           payload={"kind": "brief", "text": text, "goal": self.gid})],
              self.w.clock(), self.w.reg)
        return self.w.store.effect_by_key(key)

    def test_brief_is_sent_once_and_tracked(self):
        e = self.request("Good morning. Nothing waits on you.")
        self.assertEqual(self.worker.process(), [(e["id"], "sent")])
        [m] = self.w.bot.sent
        self.assertEqual(m["text"], "\u2600\ufe0f Daily brief\nGood morning. Nothing waits on you.")
        self.assertTrue(m["quiet"])                     # a brief is low priority: no sound
        row = self.w.svc.find(e["id"], "brief")
        self.assertEqual(row["msg_id"], m["msg_id"])
        self.assertEqual(self.w.store.get_effect(e["id"])["result"]["result"]["msg_id"], m["msg_id"])
        again = TelegramSend(self.w.svc).send({"kind": "brief", "text": "x"}, type("C", (), {"effect": e})())
        self.assertTrue(again["again"])
        self.assertEqual(len(self.w.bot.sent), 1)

    def test_saved_quota_warning_obeys_current_alert_policy(self):
        payload = {"kind": "brief", "title": "Quota warn: codex", "text": "Low quota (warn): weekly limit"}
        key = "quota:alert:default:codex:warn:2026-11-30T14:11:59Z:tg"
        # The persisted effect predates warn_alerts. Only a generated quota alert should be skipped.
        apply(self.w.store, [RequestEffect(key=key, goal=None, kind="telegram.send", payload=payload),
                             RequestEffect(key="manual-brief", goal=None, kind="telegram.send", payload=payload)],
              self.w.clock(), self.w.reg)
        self.w.svc.config = config("[quotas]\nwarn_alerts = false\n")
        effect = self.w.store.effect_by_key(key)
        self.assertEqual(self.worker.describe(effect)["draft"], "Quota warning disabled")
        self.worker.process()
        self.assertEqual(self.w.store.get_effect(effect["id"])["result"]["result"],
                         {"skipped": "quota warning disabled"})
        self.assertIsNone(self.w.svc.find(effect["id"], "brief"))
        self.assertEqual(len(self.w.bot.sent), 1)

    def test_reply_is_threaded_under_his_message_and_notifies(self):
        w = self.w
        w.feed(private(70, "what runs now?", msg_id=555))
        said = w.store.events(type="you.said")[-1]
        apply(w.store, [RequestEffect(key="k:reply", goal=None, kind="telegram.send",
                                      payload={"kind": "reply", "text": "Nothing runs.", "reply_to": said.seq}),
                        RequestEffect(key="k:digest", goal=self.gid, kind="telegram.send",
                                      payload={"kind": "digest", "text": "Today's news."}),
                        RequestEffect(key="k:stale", goal=None, kind="telegram.send",
                                      payload={"kind": "reply", "text": "Hm.", "reply_to": self.gid})],
              w.clock(), w.reg)
        self.worker.process()
        by_text = {m["text"].split(" ", 1)[1]: m for m in w.bot.sent}
        self.assertEqual(by_text["Nothing runs."]["reply_to"], 555)
        self.assertIsNone(by_text["Hm."]["reply_to"])
        self.assertFalse(by_text["Nothing runs."]["quiet"])     # 12:00 UTC: outside quiet hours
        self.assertFalse(by_text["Today's news."]["quiet"])

    def test_secret_in_a_brief_is_scrubbed(self):
        self.request(f"token is {TOKEN_LIKE}")
        self.worker.process()
        self.assertNotIn(TOKEN_LIKE, self.w.bot.sent[0]["text"])

    def test_errors_map_to_effect_errors(self):
        send = TelegramSend(self.w.svc)
        with self.assertRaises(EffectError) as cm:
            send.send({"text": "  "}, None)
        self.assertFalse(cm.exception.retryable)

        class Down(ConsoleBot):
            def send(self, *a, **kw):
                raise TelegramError("network error", retryable=True)
        self.w.svc.bot = Down()
        with self.assertRaises(EffectError) as cm:
            send.send({"text": "hi"}, None)
        self.assertTrue(cm.exception.retryable)
        self.assertEqual(self.w.svc._rows("SELECT * FROM tg_sent"), [])

    def test_describe(self):
        d = TelegramSend(self.w.svc).describe({"text": "hello"}, None)
        self.assertEqual(d["draft"], "hello")


class DaemonTest(unittest.TestCase):
    def test_no_token_runs_console_and_the_daemon_starts(self):
        import tempfile
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        cfg = parse_config(f'machine = "test"\nstate_dir = "{state.name}"\n[packs]\npaths = ["{SAMPLE}"]\n'
                           f'[telegram]\nuser_id = {OWNER_ID}\n')
        asked = []
        d = Daemon(cfg, service_modules=("roci.telegram.service",), factories=[],
                   secret_fn=lambda name, env_var=None: asked.append(name) or None)
        before = {t.name for t in threading.enumerate()}
        d.start()
        try:
            [svc] = [s for s in d.services if isinstance(s, TelegramService)]
            self.assertTrue(svc.console)
            self.assertIsInstance(svc.bot, ConsoleBot)
            self.assertEqual(asked, ["roci-telegram"])
            self.assertIn(svc, d._started)
            self.assertIsInstance(d.effects.impl("telegram.send"), TelegramSend)
            self.assertTrue(d.loop.alive)
            self.assertEqual(len(d.store.events(type="core.started")), 1)
        finally:
            d.stop()
        left = {t.name for t in threading.enumerate()} - before
        self.assertFalse({n for n in left if n.startswith("roci-telegram")})

    def test_services_register_effect_kinds_before_the_effect_worker_starts(self):
        # G-82: a brief waiting at boot failed as "no implementation for effect kind 'telegram.send'".
        import tempfile
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        cfg = parse_config(f'machine = "test"\nstate_dir = "{state.name}"\n[packs]\npaths = ["{SAMPLE}"]\n'
                           f'[telegram]\nuser_id = {OWNER_ID}\n')
        d = Daemon(cfg, service_modules=("roci.telegram.service",), factories=[],
                   secret_fn=lambda name, env_var=None: None)
        seen, start = [], d.effects.start
        d.effects.start = lambda: (seen.append("telegram.send" in d.effects._impls), start())[1]
        d.start()
        try:
            self.assertEqual(seen, [True])
        finally:
            d.stop()


if __name__ == "__main__":
    unittest.main()
