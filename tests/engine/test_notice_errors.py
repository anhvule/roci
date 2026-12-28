"""An error while the owner is told about one event (`tell_unsure`, `presses.tell`) costs only that notice,
and only until the cause has gone. Nothing is told twice, and the log names the event once."""

import logging
import sqlite3
import unittest
from unittest import mock

from roci.engine import core as core_mod
from roci.engine.core import Core
from roci.keypress import MISSED, QUEUED

from .test_talk_core import Base

HUGE = 2 ** 70          # valid JSON, but no seq the store can look up: it raises every time
LOG = "roci.engine.core"


class Notices:
    """`events(n)` stores n events that each cause one notice; `bad()` one that raises every time."""

    error_key = ""

    def setUp(self):
        super().setUp()
        self.gid = self.goal(ticket="APP-1")
        [self.jid] = [j["id"] for j in self.store.list_jobs(goal=self.gid)]
        self.start(self.jid, "idle")
        self.step()
        self.new_core()

    def new_core(self):
        self.core = Core(self.store, self.reg, keep_sessions=False)

    def told(self):
        return [e["payload"]["text"] for e in self.store.list_effects(goal=self.gid, kind="telegram.send")]

    def ends(self, *words):
        """One notice per entry, and no more of them later, also after a restart of the core."""
        for _ in range(2):
            self.step()
            texts = self.told()
            self.assertEqual(len(texts), len(words), texts)
            for w in words:
                self.assertEqual(len([t for t in texts if w in t]), 1, (w, texts))
            self.new_core()

    def failing(self, times, error=None):
        """The store of the first `times` notices raises."""
        real, left = core_mod.apply, [times]

        def apply(store, commands, now, registry=None):
            if left[0] and any(c.key.endswith(":told") for c in commands):
                left[0] -= 1
                raise error or sqlite3.OperationalError("database is locked")
            return real(store, commands, now, registry)
        return mock.patch.object(core_mod, "apply", apply)

    def test_the_first_of_three_fails_once(self):
        words = self.three()
        with self.failing(1), self.assertLogs(LOG, "ERROR") as log:
            self.step()
        self.assertEqual(len(self.told()), 2, "the other two are told in the same step")
        self.assertEqual(len(log.records), 1)
        self.assertIn("database is locked", self.store.kv_get(self.error_key))
        self.ends(*words)

    def test_all_of_them_fail_for_some_steps(self):
        words = self.three()
        with self.failing(9), self.assertLogs(LOG, "ERROR") as log:
            for _ in range(3):
                self.step()
                self.assertEqual(self.told(), [])
        self.assertEqual(len(log.records), 3, "each event once")
        self.ends(*words)

    def test_an_event_that_fails_every_time(self):
        a, bad, b = self.one("aaa"), self.bad(), self.one("bbb")
        with self.assertLogs(LOG, "ERROR") as log:
            self.step()
            self.ends(a, b)
        self.assertEqual(len(log.records), 1)
        self.assertIn(str(bad), log.records[0].getMessage())
        c = self.one("ccc")
        self.ends(a, b, c)

    def test_a_failure_that_cannot_be_kept_leaves_the_batch_for_the_next_step(self):
        words = self.three()
        cursor = self.store.kv_get(Core.CURSOR)
        real = self.store.kv_set

        def locked(key, value):
            if key.startswith("core:untold:"):
                raise sqlite3.OperationalError("database is locked")
            return real(key, value)
        with self.failing(1), mock.patch.object(self.store, "kv_set", locked), \
                self.assertRaises(sqlite3.OperationalError):
            self.step()
        self.assertEqual(self.store.kv_get(Core.CURSOR), cursor)
        self.ends(*words)

    def test_a_batch_that_is_read_again_logs_a_kept_event_once(self):
        words = self.three()
        real, kept = self.store.kv_set, []

        def locked_after_one(key, value):
            if key.startswith("core:untold:") and value is not None:
                if kept:
                    raise sqlite3.OperationalError("database is locked")
                kept.append(key)
            return real(key, value)
        with self.failing(4), self.assertLogs(LOG, "ERROR") as log:
            with mock.patch.object(self.store, "kv_set", locked_after_one), \
                    self.assertRaises(sqlite3.OperationalError):
                self.step()
            self.step()         # fails again for the first, as a kept event and as one of the batch
        self.assertEqual((len(log.records), len(self.told())), (1, 2))
        self.ends(*words)

    def test_the_workflow_goes_on(self):
        self.three()
        self.ev("job.result", {"verdict": "ok", "summary": "built"}, job=self.jid)
        with self.failing(9), self.assertLogs(LOG, "ERROR"):
            self.step()
        self.assertEqual(self.store.get_goal(self.gid)["step"], "review")

    def test_strict_raises(self):
        self.one("aaa")
        self.core.strict = True
        with self.failing(1), self.assertRaises(sqlite3.OperationalError):
            self.step()

    def test_nothing_is_kept_when_all_went_well(self):
        words = self.three()
        with self.assertNoLogs(LOG, logging.WARNING):
            self.ends(*words)
        self.assertEqual(self.store.kv_keys("core:untold:"), [])

    def test_nothing_is_kept_once_it_was_told(self):
        words = self.three()
        with self.failing(1), self.assertLogs(LOG, "ERROR"):
            self.step()
        self.assertEqual(len(self.store.kv_keys("core:untold:")), 1)
        self.ends(*words)
        self.assertEqual(self.store.kv_keys("core:untold:"), [])

    def three(self):
        return [self.one(w) for w in ("aaa", "bbb", "ccc")]


class UnsureTest(Notices, Base):
    error_key = "core:error:unsure"

    def queued(self, word):
        return self.ev("session.input.queued", {"job": self.jid, "text": word, "from": "pat"}, job=self.jid).seq

    def one(self, word):
        self.ev("session.input.unconfirmed", {"job": self.jid, "input_seq": self.queued(word)}, job=self.jid)
        return word

    def bad(self):
        return self.ev("session.input.unconfirmed", {"job": self.jid, "input_seq": HUGE}, job=self.jid).seq

    def test_a_message_that_fails_does_not_lose_the_others_of_its_result(self):
        talk = self.talk_job(self.gid)
        self.start(talk, "idle")
        seqs = [self.ev("session.input.queued", {"job": talk, "text": w, "from": "pat"}, job=talk).seq
                for w in ("aaa", "bbb")]
        self.ev("job.result", {"verdict": "partial", "summary": "x", "unsure_inputs": [seqs[0], HUGE, seqs[1]]}, job=talk)
        with self.assertLogs(LOG, "ERROR") as log:
            self.step()
            self.ends("aaa", "bbb")
        self.assertEqual(len(log.records), 1)


class KeysTest(Notices, Base):
    error_key = "core:error:keys"

    def one(self, word):
        n = self.ev(QUEUED, {"job": self.jid, "keys": "y", "from": "pat"}, job=self.jid).seq
        self.ev(MISSED, {"job": self.jid, "keys_seq": n, "reason": word}, job=self.jid)
        return word

    def bad(self):
        return self.ev(MISSED, {"job": self.jid, "keys_seq": HUGE, "reason": "x"}, job=self.jid).seq


if __name__ == "__main__":
    unittest.main()
