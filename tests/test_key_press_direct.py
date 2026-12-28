"""A key press for a session on the core's own machine is pressed directly with `hc keys`, from the board's
HTTP route and from Telegram alike: only into the dialog on the card he used, and never twice. What it cannot
settle goes to the runner (`session.keys.queued`, `tests/runner/test_key_presses.py`)."""

import os
import stat
import tempfile
import unittest
from unittest.mock import patch

from roci.cli.client import ClientError
from roci.model import Event

from .api._util import ServerCase
from .test_audit_wave1_frontdoor_api import TgWorld, tap

QUEUED = "session.keys.queued"
FIRST, SECOND = "Run ls?\n1. Yes", "Run rm build?\n1. Yes"
OK, SLOW, FAILS, GONE = "exit 0", "exec sleep 5", "echo broken >&2; exit 1", "echo '{\"error\":{\"kind\":\"not_found\"}}' >&2; exit 1"
OLD_INPUT = "session.input.queued"


class Stub:
    """An `hc` that logs each `keys` call, then does `then`; `read` prints `screen`."""

    def stub(self, then=OK, screen=FIRST):
        d = tempfile.mkdtemp(prefix="roci-hc-stub-")
        self.addCleanup(lambda: [os.remove(os.path.join(d, n)) for n in os.listdir(d)] and os.rmdir(d))
        self.log = os.path.join(d, "log")
        with open(os.path.join(d, "screen"), "w") as f:
            f.write(screen or "")
        path = os.path.join(d, "hc")
        read = f"cat {d}/screen; exit 0" if screen is not None else "exit 1"
        with open(path, "w") as f:
            f.write(f'#!/bin/sh\nif [ "$1" = read ]; then {read}; fi\necho "$@" >> {self.log}\n{then}\n')
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        p = patch.dict(os.environ, {"HC": path})
        p.start()
        self.addCleanup(p.stop)

    def pressed(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return f.read().splitlines()

    @staticmethod
    def card(screen):
        return {"text": f"t1 is blocked and needs you in its terminal (t1). Its screen:\n{screen}",
                "tags": ["approval", "blocked"], "allow_text": False,
                "options": [{"id": "done", "label": "I handled it in the terminal"}]}


class HttpTest(Stub, ServerCase):
    def begin(self, status="blocked", machine="test", cards=(FIRST,)):
        self.drive_to_jobs()
        self.j = self.lease()["jobs"][0]["id"]
        self.start_job(self.j, "S-1")
        self.rec("session.started", {"session": "S-1", "job": self.j, "attempt": 1, "machine": machine, "backend": "hc",
                                     "terminal_name": "t1", "terminal_address": "t1", "status": status})
        self.cards = [self.rec("question.asked", self.card(c)).question for c in cards]

    def rec(self, type_, body):
        return self.store.record(Event(type_, body, source="runner:test", actor="core", job=self.j, ts=self.clock()))

    def press(self, key="y", **data):
        return self.c.post(f"/v1/jobs/{self.j}/keys", {"keys": key, "via": "board", **data})

    def queued(self):
        self.assertEqual(self.store.events(type=OLD_INPUT), [], "never stored as input")
        return [e.body["keys"] for e in self.store.events(type=QUEUED)]

    def test_the_dialog_on_the_card(self):
        self.stub()
        self.begin()
        for data in ({}, {"question": self.cards[0]}):
            r = self.press(**data)
            self.assertEqual((r["sent"], r["queued"], r.get("unsure")), ("y", False, None))
        self.assertEqual((self.pressed(), self.queued()), (["keys t1 y enter"] * 2, []))

    def test_another_dialog_than_the_one_on_the_card(self):
        self.stub(screen=SECOND)
        self.begin()
        for data in ({"question": self.cards[0]}, {}):
            r = self.press(**data)      # the runner says that it was not pressed and raises the new card
            self.assertEqual((r["ok"], r["queued"]), (True, True))
        self.assertEqual((self.pressed(), self.queued()), ([], ["y", "y"]))

    def test_a_card_that_is_not_the_newest_or_not_open(self):
        self.stub(screen=SECOND)
        self.begin(cards=(FIRST, SECOND))
        self.store.record(Event("question.answered", {"option": "done"}, source="test", actor="you",
                                question=self.cards[1], ts=self.clock()))
        for card in self.cards:
            with self.assertRaises(ClientError) as err:
                self.press(question=card)
            self.assertEqual(err.exception.status, 409)
        self.assertEqual((self.pressed(), self.queued()), ([], []))

    def test_a_screen_that_cannot_be_read_leaves_it_to_the_runner(self):
        self.stub(screen=None)
        self.begin()
        self.assertTrue(self.press()["queued"])
        self.assertEqual((self.pressed(), self.queued()), ([], ["y"]))

    def test_no_card(self):
        self.stub()
        self.begin(status="working", cards=())
        self.assertFalse(self.press("ctrl-c")["queued"])
        self.assertEqual(self.pressed(), ["keys t1 ctrl+c"])

    def test_a_press_that_may_have_worked_is_not_queued(self):
        for i, then in enumerate((SLOW, FAILS)):
            with self.subTest(then=then):
                if i:
                    self.tearDown()
                    self.setUp()
                self.stub(then)
                self.begin()
                with patch("roci.keypress.DIRECT_TIMEOUT_S", 0.5, create=True):
                    r = self.press()
                self.assertEqual((r["ok"], r["queued"], r.get("unsure")), (True, False, True))
                self.assertEqual((self.pressed(), self.queued()), (["keys t1 y enter"], []))

    def test_a_press_that_certainly_failed_is_queued(self):
        self.stub(GONE)
        self.begin()
        self.assertTrue(self.press()["queued"])
        with patch.dict(os.environ, {"HC": "/nonexistent/hc"}):
            self.assertTrue(self.press("esc")["queued"])
        self.assertEqual(self.queued(), ["y", "esc"])

    def test_what_a_caller_can_send(self):
        self.stub()
        self.begin()
        for bad in (7, "", "G-1", "Q-999"):
            with self.subTest(question=bad), self.assertRaises(ClientError) as err:
                self.press(question=bad)
            self.assertIn(err.exception.status, (400, 409))
        self.assertEqual((self.pressed(), self.queued()), ([], []))


class TelegramTest(Stub, unittest.TestCase):
    def begin(self, machine=None, cards=(FIRST,)):
        self.w = w = TgWorld(self)
        g = w.goal(title="B")
        machine = machine or w.svc.config.machine
        w.record("job.created", {"step": "work", "worker": "sample-worker", "mode": "run", "inputs": {}, "attempt": 1}, goal=g)
        self.j = j = w.store.list_jobs(goal=g)[0]["id"]
        w.record("job.leased", {"runner": "r1", "machine": machine, "until": "2026-01-01T13:00:00Z"}, job=j)
        w.record("job.started", {"session": "S-1"}, job=j)
        w.record("session.started", {"session": "S-1", "job": j, "attempt": 1, "machine": machine, "backend": "hc",
                                     "terminal_name": "t1", "terminal_address": "t1", "status": "blocked"}, job=j)
        self.rows = []
        for c in cards:
            q = w.record("question.asked", self.card(c), goal=g, job=j).question
            w.record("question.routed", {"to": "you"}, question=q)
            w.svc.sync()
            self.rows.append(w.svc.find(q, "question"))

    def tap(self, row=0, n=40):
        r = self.rows[row]
        self.w.svc.handle_update(tap(n, f"t:{r['id']}:1", r["msg_id"]))
        return self.w.bot.answers[-1]["text"]

    def queued(self):
        self.assertEqual(self.w.store.events(type=OLD_INPUT), [], "never stored as input")
        return [e.body for e in self.w.store.events(type=QUEUED)]

    def test_the_dialog_on_the_card(self):
        self.stub()
        self.begin()
        self.assertIn("Sent y", self.tap())
        self.assertEqual((self.pressed(), self.queued()), (["keys t1 y enter"], []))

    def test_the_card_of_an_older_dialog(self):
        self.stub(screen=SECOND)
        self.begin(cards=(FIRST, SECOND))
        self.assertIn("Not pressed", self.tap(0))
        self.assertEqual((self.pressed(), self.queued()), ([], []))
        self.assertIn("Sent y", self.tap(1, 41))
        self.assertEqual(self.pressed(), ["keys t1 y enter"])

    def test_a_newer_dialog_that_has_no_card_yet(self):
        self.stub(screen=SECOND)
        self.begin()
        self.assertIn("Queued y", self.tap())
        self.assertEqual((self.pressed(), len(self.queued())), ([], 1))

    def test_a_press_that_may_have_worked_is_not_queued(self):
        self.stub(SLOW)
        self.begin()
        with patch("roci.keypress.DIRECT_TIMEOUT_S", 0.5, create=True):
            self.assertIn("may not have been pressed", self.tap())
        self.assertEqual((self.pressed(), self.queued()), (["keys t1 y enter"], []))

    def test_another_machine(self):
        self.stub()
        self.begin(machine="elsewhere")
        self.assertIn("Queued y", self.tap())
        self.assertEqual(self.pressed(), [])
        self.assertEqual([(b["keys"], b["question"], b["session"], b["status"]) for b in self.queued()],
                         [("y", self.rows[0]["ref"], "S-1", "blocked")])


if __name__ == "__main__":
    unittest.main()
