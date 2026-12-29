"""An item the sync skips (`TelegramService._guarded`) is in the log once, and forgotten when it is over."""

import unittest
from unittest import mock

from roci.telegram.bot import TelegramError

from ._util import World

LOG = "roci.telegram"


class SkipTest(unittest.TestCase):
    def setUp(self):
        self.w = World(self)
        self.svc = self.w.svc
        self.gid = self.w.goal()
        self.svc.sync()

    def failing(self, name, error=None):
        return mock.patch.object(self.svc, name, side_effect=error or RuntimeError("boom"))

    def test_an_open_question_is_logged_once_and_forgotten_when_answered(self):
        q = self.w.ask(self.gid)
        with self.failing("ensure"), self.failing("_on_event"), self.assertLogs(LOG, "ERROR") as log:
            for _ in range(3):
                self.svc.sync()
            lines = [r.getMessage() for r in log.records]
            self.assertEqual(lines.count(f"telegram sync skipped question {q}"), 1, lines)
            self.assertEqual(self.svc._skipped.keys(), [f"question {q}"], "the events are behind the cursor")
            self.w.record("question.answered", {"answer": "A", "by": "you"}, question=q, actor="owner")
            self.svc.sync()
            self.svc.sync()
        self.assertEqual(self.svc._skipped.keys(), [])

    def test_a_pass_that_backs_off_forgets_nothing(self):
        q = self.w.ask(self.gid)
        with self.failing("ensure"), self.assertLogs(LOG, "ERROR"):
            self.svc.sync()
        self.assertIn(f"question {q}", self.svc._skipped.keys())
        with self.failing("ensure", TelegramError("slow down", retry_after=5)), self.assertLogs(LOG, "WARNING"):
            self.svc.sync()
        self.assertIn(f"question {q}", self.svc._skipped.keys())


if __name__ == "__main__":
    unittest.main()
