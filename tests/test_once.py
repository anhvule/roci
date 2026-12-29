"""`roci.once.Once`: what was already said, by key, and that it is forgotten."""

import json
import unittest
from unittest import mock

from roci.api.app import Api
from roci.once import Once
from roci.runtime import restart

from .runtime.test_restart import T0, World


class OnceTest(unittest.TestCase):
    def setUp(self):
        self.o = Once()

    def test_each_thing_once_per_key(self):
        self.assertEqual([self.o.first("J-1", "a"), self.o.first("J-1", "a"), self.o.first("J-1", "b"),
                          self.o.first("J-2", "a")], [True, False, True, True])
        self.assertEqual((self.o.has("J-1", "b"), self.o.has("J-2", "b"), self.o.has("J-3")), (True, False, False))
        self.assertEqual((self.o.anywhere("b"), self.o.anywhere("c")), (True, False))

    def test_a_key_alone(self):
        self.assertEqual([self.o.first("keep"), self.o.has("keep"), self.o.first("keep")], [True, True, False])

    def test_at_most(self):
        self.assertEqual([self.o.first("J-1", x, most=2) for x in "abca"], [True, True, False, False])

    def test_changed_knows_only_the_last(self):
        self.assertEqual([self.o.changed("wait", x) for x in "aaba"], [True, False, True, True])

    def test_a_question_adds_no_key(self):
        self.o.has("J-1", "a")
        self.o.anywhere("a")
        self.assertEqual(self.o.keys(), [])

    def test_forget(self):
        self.o.first("J-1", "a")
        self.o.forget("J-1")
        self.o.forget("J-2")
        self.assertEqual(self.o.keys(), [])
        self.assertTrue(self.o.first("J-1", "a"))

    def test_keep(self):
        for k in ("J-1", "J-2", "J-3"):
            self.o.first(k)
        self.o.keep({"J-2": 1, "J-9": 1})
        self.assertEqual(self.o.keys(), ["J-2"])


class ForgottenTest(unittest.TestCase):
    """The two places in the core that hold one note each: the same error is logged again once it had ended."""

    def test_an_unreadable_run_time(self):
        api = Api.__new__(Api)
        api.store, api._bad_times = mock.Mock(list_usage=lambda goal: []), Once()
        good = {"id": "J-1", "state": "done", "created": "2026-01-01T00:00:00Z", "updated": "2026-01-01T00:01:00Z"}
        bad = {**good, "updated": "soon"}
        with self.assertLogs("roci", "WARNING") as log:
            for job in (bad, bad, good, bad):
                api._goal_usage("G-1", [job])
        self.assertEqual(len(log.records), 2, log.output)

    def test_an_unreadable_time_of_the_wish_to_restart(self):
        w = World(self)
        w.job("brief", "running")           # so it keeps waiting
        with self.assertLogs("roci", "WARNING") as log:
            for at in ("soon", "soon", T0, "soon"):
                w.store.kv_set(restart.WANTED_KV, json.dumps({"at": at, "goals": []}))
                w.svc.check()
        self.assertEqual(len([x for x in log.output if "has waited is not known" in x]), 2, log.output)


if __name__ == "__main__":
    unittest.main()
