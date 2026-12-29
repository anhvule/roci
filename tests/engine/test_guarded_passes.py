"""The passes of a core step beside the workflow rounds (`Core._guarded`): one that fails costs only itself, is in
the log once while it fails and once when it works again, and its `core:error:<name>` goes then."""

import sqlite3
import unittest
from unittest import mock

from roci.engine import core as core_mod
from roci.engine.core import Core

from .test_talk_core import Base

LOG = "roci.engine.core"
# the name in kv -> where its function is
PASSES = {"answers": (core_mod.talk_apply, "mark_answers"), "keys": (core_mod.presses, "withdraw_old"),
          "dialog-lines": (core_mod.talk_apply, "closed_dialogs"), "rehome": (core_mod.talk_apply, "rehome"),
          "undelivered": (core_mod.talk_apply, "undelivered"), "keep": (core_mod.talk_apply, "keep")}


class Guarded(Base):
    def setUp(self):
        super().setUp()
        self.gid = self.goal(ticket="APP-1")
        self.new_core()
        self.step()

    def new_core(self, **kw):
        self.core = Core(self.store, self.reg, tell_undelivered=True, **kw)

    def failing(self, name, error="boom"):
        return mock.patch.object(*PASSES[name], side_effect=RuntimeError(error))

    def error(self, name):
        return self.store.kv_get(f"core:error:{name}")


class PassTest(Guarded):
    def test_logged_once_while_it_fails_and_once_when_it_works_again(self):
        for name in PASSES:
            with self.subTest(name), self.assertLogs(LOG, "INFO") as log:
                with self.failing(name):
                    for _ in range(3):
                        self.step()
                        self.assertEqual(self.error(name), "RuntimeError: boom")
                self.step()
                self.assertIsNone(self.error(name))
                self.step()
                what = Core.PASSES[name]
                self.assertEqual([(r.levelname, r.getMessage(), bool(r.exc_info)) for r in log.records],
                                 [("ERROR", f"{what} failed", True), ("INFO", f"{what} works again", False)])

    def test_the_next_failure_is_logged_again(self):
        with self.assertLogs(LOG, "ERROR") as log:
            for _ in range(2):
                with self.failing("keep"):
                    self.step()
                self.step()
        self.assertEqual(len(log.records), 2)

    def test_the_key_has_the_newest_error(self):
        with self.assertLogs(LOG, "ERROR") as log:
            for error in ("one", "two"):
                with self.failing("rehome", error):
                    self.step()
        self.assertEqual((self.error("rehome"), len(log.records)), ("RuntimeError: two", 1))

    def test_the_others_and_the_workflow_go_on(self):
        for name in PASSES:
            with self.subTest(name), self.failing(name), self.assertLogs(LOG, "ERROR"):
                gid = self.goal(ticket=name)        # steps the core
                self.assertEqual(len(self.store.list_jobs(goal=gid)), 1)
                self.assertEqual([k for k in self.store.kv_keys("core:error:")], [f"core:error:{name}"])
            self.step()

    def test_the_first_step_can_store_the_cutover_later(self):
        for key in (core_mod.talk_apply.ANSWERS_CUTOVER, core_mod.talk_apply.UNDELIVERED_CUTOVER):
            self.store.kv_set(key, None)
        with self.failing("answers"), self.assertLogs(LOG, "ERROR"):
            self.step()
        self.assertIsNone(self.store.kv_get(core_mod.talk_apply.ANSWERS_CUTOVER))
        self.step()
        self.assertIsNotNone(self.store.kv_get(core_mod.talk_apply.ANSWERS_CUTOVER))

    def test_a_key_an_earlier_process_left_goes(self):
        for name in (*PASSES, "unsure"):
            self.store.kv_set(f"core:error:{name}", "RuntimeError: old")
        self.store.kv_set(f"core:error:{self.gid}", "EngineError: a goal's error is not a pass's")
        self.new_core()
        self.step()
        self.assertEqual(self.store.kv_keys("core:error:"), [f"core:error:{self.gid}"])

    def test_nothing_is_written_when_all_goes_well(self):
        self.step()
        with mock.patch.object(self.store, "kv_set", wraps=self.store.kv_set) as kv, self.assertNoLogs(LOG, "INFO"):
            self.step()
        self.assertEqual([c.args[0] for c in kv.call_args_list if c.args[0].startswith("core:error:")], [])

    def test_strict_raises(self):
        for name in PASSES:
            with self.subTest(name), self.failing(name), self.assertRaises(RuntimeError):
                self.new_core(strict=True)
                self.step()
            self.assertIsNone(self.error(name))


class SharedKeyTest(Guarded):
    """`core:error:keys` is the key of a pass and of the notices about key presses: it stays while either fails."""

    def setUp(self):
        super().setUp()
        [self.jid] = [j["id"] for j in self.store.list_jobs(goal=self.gid)]

    def missed(self):
        n = self.ev("session.keys.queued", {"job": self.jid, "keys": "y", "from": "pat"}, job=self.jid).seq
        self.ev("session.keys.missed", {"job": self.jid, "keys_seq": n, "reason": "gone"}, job=self.jid)

    def test_it_stays_while_a_notice_is_untold(self):
        self.missed()
        locked = mock.patch.object(core_mod.presses, "tell", side_effect=sqlite3.OperationalError("locked"))
        with locked, self.assertLogs(LOG, "ERROR"):
            for _ in range(3):
                self.step()
                self.assertEqual(self.error("keys"), "OperationalError: locked")
            self.new_core()
            self.step()
            self.assertEqual(self.error("keys"), "OperationalError: locked")
        self.step()
        self.assertEqual((self.error("keys"), self.store.kv_keys("core:untold:")), (None, []))

    def test_it_stays_while_the_pass_fails(self):
        self.missed()
        with mock.patch.object(core_mod.presses, "tell", side_effect=sqlite3.OperationalError("locked")), \
                self.assertLogs(LOG, "ERROR"):
            self.step()
        with self.failing("keys"), self.assertLogs(LOG, "ERROR"):
            self.step()
        self.assertEqual((self.error("keys"), self.store.kv_keys("core:untold:")), ("RuntimeError: boom", []))
        self.step()
        self.assertIsNone(self.error("keys"))


if __name__ == "__main__":
    unittest.main()
