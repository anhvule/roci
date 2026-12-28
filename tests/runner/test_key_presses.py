"""A key press (y, enter, esc, ctrl-c) that the core cannot press itself: it is stored with what the owner
saw (`session.keys.queued`), and the runner presses it at most once, only while that still holds. It is never
typed as text and never holds words back. When it was not pressed, or may not have been, he is told once.

The presses go through the HTTP route of a core on another machine; the core steps after each runner pass."""

import json
import unittest
from unittest import mock

from roci.api.app import Api, Request
from roci.backends.base import BackendError, SessionRef
from roci.engine import Core
from roci.engine import talk as talk_apply
from roci.keypress import CARD_SCREEN, same_screen
from roci.runner.runner import BLOCKED_SCREEN_MAX
from roci.store import fold

from .test_talk_runner import WORDS
from .test_talk_unsure import SECOND
from .test_typing_outcome import OutcomeCase, Stopped

OLD = "session.input.queued"
QUEUED, SENT, PRESSED, MISSED = (f"session.keys.{x}" for x in ("queued", "sent", "pressed", "missed"))
KEYS = {"y": ["y", "enter"], "enter": ["enter"], "esc": ["esc"], "ctrl-c": ["ctrl+c"]}
SCREEN = "Run rm build?\n1. Yes\n2. No"
WAS_NOT, MAY_NOT = "was not pressed", "may not have been pressed"


class KeyCase(OutcomeCase):
    """An active run job whose agent is blocked on a dialog; the owner has its card."""

    make = OutcomeCase.active_run

    def setUp(self):
        super().setUp()
        self.fails = {}
        talk_apply.mark_answers(self.store)
        self.store.kv_set(talk_apply.CUTOVER, 0)
        self.new_core()
        self.pressed = []
        self.real = self.backend.keys

        def keys(ref, names, only_if=None, kind=None):
            self.real(ref, names, only_if, kind)
            self.pressed.append(names)
            self.backend.find(ref.target).status = "working" if names[-1] == "enter" else "done"
        self.backend.keys = keys
        self.j = self.make()
        self.g = self.store.get_job(self.j)["goal"]
        self.look("done")
        self.look("blocked", SCREEN)
        self.tried.clear()

    def new_core(self):
        self.core = Core(self.store, self.registry, strict=True, keep_sessions=False)
        self.core.tell_undelivered = True

    def look(self, status, screen="", turn=1):
        """The agent is in `status`, and the runner has seen it."""
        t = self.t(self.j)
        t.screen = screen
        self.at_rest(self.j, turn, status)
        self.tick(2)

    def press(self, key="y", **data):
        api = Api(self.store, self.registry, results_dir=self.tmp, machine="core", clock=self.clock)
        r = api.r_job_keys(Request("POST", "", body=json.dumps({"keys": key, "via": "board", **data}).encode()), self.j)
        self.assertEqual((r.status, r.data["ok"], r.data["sent"], r.data["queued"]), (200, True, key, True))
        return self.store.last_seq()

    def park(self):
        if self.store.get_goal(self.g)["state"] != "parked":
            self.record("goal.state", {"state": "parked", "reason": "test"}, goal=self.g)

    def go(self, n=14, seconds=10):
        for _ in range(n):
            self.down_tick(seconds)
            self.core.step(self.clock())

    def without_runner(self, n=8, seconds=10):
        for _ in range(n):
            self.clock.advance(seconds)
            self.core.step(self.clock())

    def messages(self):
        self.core.step(self.clock())
        return [e["payload"]["text"] for e in self.store.list_effects(kind="telegram.send")]

    def ends(self, pressed=(), told=()):
        """These keys were pressed, once each; he got one message per entry of `told`, with that text; no
        key was typed; and it stays so, also after a restart of both."""
        for _ in range(2):
            self.assertEqual(self.pressed, [KEYS[k] for k in pressed])
            texts = self.messages()
            self.assertEqual(len(texts), len(told), texts)
            for want, text in zip(told, texts):
                self.assertIn(want, text)
            self.assertEqual([t for t in self.tried if t in ("", "y")], [], "never typed")
            self.assertEqual(len(self.store.events(type=PRESSED)) + len(self.store.events(type=MISSED)),
                             len(self.store.events(type=QUEUED)), "each press has one outcome")
            self.new_core()
            self.restart()
            self.assertEqual(self.runner.presses._unsure, {}, "settled: not looked at again")
            self.go(3, 61)

    def fail_keys(self, how):
        """The next press fails: `how` is raised, after the key arrived when it is a pair."""
        real, (arrives, error) = self.backend.keys, how if isinstance(how, tuple) else (False, how)

        def keys(*a, **kw):
            self.backend.keys = real
            if arrives:
                real(*a, **kw)
            raise error
        self.backend.keys = keys


class EveryJob:
    """On an active run job and on an active talk job."""

    def test_each_key_goes_into_the_dialog_he_saw(self):
        for i, key in enumerate(KEYS):
            with self.subTest(key=key):
                if i:
                    self.setUp()
                self.press(key)
                self.go()
                self.ends([key])

    def test_only_esc_and_ctrl_c_go_into_a_busy_agent(self):
        for i, key in enumerate(KEYS):
            with self.subTest(key=key):
                if i:
                    self.setUp()
                self.look("working")
                self.press(key)
                self.go()
                self.ends(*(([key],) if key in ("esc", "ctrl-c") else ((), [WAS_NOT])))

    def test_no_key_goes_into_an_agent_at_rest(self):
        for i, key in enumerate(KEYS):
            with self.subTest(key=key):
                if i:
                    self.setUp()
                self.look("done")
                self.press(key)
                self.go()
                self.ends((), [WAS_NOT])

    def test_it_goes_before_waiting_words_and_does_not_hold_them_back(self):
        self.queue(self.j)
        self.press()
        self.queue(self.j, SECOND)
        self.go(1)
        self.assertEqual((self.pressed, self.tried), ([KEYS["y"]], []))
        self.look("done", turn=2)
        self.look("done", turn=3)
        self.assertEqual([t for t in self.tried if t in (WORDS, SECOND)], [WORDS, SECOND])

    def test_one_that_is_not_pressed_does_not_hold_words_back(self):
        self.press()
        self.queue(self.j)
        self.look("done", turn=2)
        self.look("done", turn=2)
        self.assertIn(WORDS, self.tried)
        self.go(3)
        self.assertEqual((self.pressed, len(self.messages())), ([], 1))

    def test_one_stored_before_the_update_is_dropped_without_a_message(self):
        for i, extra in enumerate(({}, {"key": "inbox:1:again"})):
            for who in ("core", "runner"):
                with self.subTest(extra=extra, first=who):
                    if i or who == "runner":
                        self.setUp()
                    first = self.record(OLD, {"job": self.j, "text": "y", "keys": "y", "from": "owner"}, job=self.j)
                    if extra:       # queued again by an older runner, which dropped `keys`
                        self.record("session.input.withdrawn", {"job": self.j, "input_seq": first.seq}, job=self.j)
                        self.record(OLD, {"job": self.j, "text": "y", "from": "owner", "order": first.seq},
                                    job=self.j, key=f"inbox:{first.seq}:again")
                    self.queue(self.j)
                    if who == "core":
                        self.core.step(self.clock())
                    self.look("done", turn=2)
                    self.go(2)
                    self.assertEqual([t for t in self.tried if t in ("y", WORDS)], [WORDS])
                    self.assertEqual((self.pressed, self.messages()), ([], []))

    def test_a_job_that_is_over(self):
        for i, (type_, body) in enumerate((("job.cancelled", {"reason": "x"}), ("job.lost", {"reason": "x"}),
                                           ("job.result", {"verdict": "ok", "summary": "x"}),
                                           ("job.result", {"verdict": "failed", "summary": "x"}))):
            with self.subTest(type=type_, body=body):
                if i:
                    self.setUp()
                self.park()
                before = self.messages()
                self.press()
                self.record(type_, body, job=self.j)
                self.go(3)
                self.assertEqual(self.pressed, [])
                new = [t for t in self.messages() if t not in before and " pressed" in t]
                self.assertEqual(len(new), 1, new)
                self.assertIn(WAS_NOT, new[0])
                self.assertEqual([t for t in self.tried if t in ("", "y")], [])


class RunJobTest(EveryJob, KeyCase):
    def test_a_dialog_that_changed_in_the_same_turn(self):
        self.press()
        self.t(self.j).screen = "Run curl?\n1. Yes\n2. No"
        self.go()
        cards = self.store.list_questions(job=self.j)
        self.assertEqual(len(cards), 2, "the new dialog gets a card, once")
        self.assertIn("Run curl?", cards[1]["text"])
        self.press("esc", question=cards[1]["id"])
        self.go()
        self.ends(["esc"], ["the dialog has changed"])

    def test_the_next_dialog_right_after_a_press_gets_a_card(self):
        def keys(*a, **kw):
            self.real(*a, **kw)
            self.pressed.append(a[1])
        self.backend.keys = keys        # the agent looks blocked all along
        self.press()
        self.go(2)
        self.assertEqual(len(self.store.list_questions(job=self.j)), 1, "the screen did not change yet")
        self.t(self.j).screen = "Run curl?"
        self.go()
        self.assertEqual(len(self.store.list_questions(job=self.j)), 2)
        self.ends(["y"])

    def test_a_dialog_that_closed(self):
        self.press()
        self.at_rest(self.j, 2, "done")
        self.go()
        self.ends((), [WAS_NOT])

    def test_the_same_question_again_is_another_dialog(self):
        """Between the press and the look the agent was seen at work: the text is the same, the dialog not."""
        self.press()
        s = self.session(self.j)
        for status in ("working", "blocked"):
            self.record("session.status", {"session": s["id"], "job": self.j, "status": status, "turn": 1}, job=self.j)
        self.go(1)
        self.ends((), ["the dialog has changed"])

    def test_a_dialog_with_no_card_or_an_unreadable_screen(self):
        read = self.backend.read
        self.press()

        def no(*_a):
            raise BackendError("no screen", "timeout")
        self.backend.read = no
        self.go(1)
        self.backend.read = read
        self.ends((), [WAS_NOT])

    def test_a_long_screen_is_compared_by_the_part_on_the_card(self):
        self.look("done")
        self.look("blocked", "x" * 3 * BLOCKED_SCREEN_MAX + "\nRun it?\n")
        self.press()
        self.go()
        self.ends(["y"])

    def test_a_press_from_a_card_never_interrupts_a_busy_agent(self):
        card = self.store.list_questions(job=self.j)[-1]["id"]
        self.look("working")
        self.press("ctrl-c", question=card)
        self.go()
        self.ends((), [WAS_NOT])

    def test_a_busy_agent_in_a_later_turn_is_not_interrupted(self):
        self.look("working")
        self.press("esc")
        self.at_rest(self.j, 2, "working")
        self.go()
        self.ends((), ["the agent has moved on"])

    def test_an_agent_that_exited(self):
        self.press()
        self.backend.kill_agent(self.t(self.j).name)
        self.go(1)
        self.assertEqual((self.pressed, len(self.messages())), ([], 1))

    def test_an_agent_that_exited_and_still_looks_blocked(self):
        self.press()
        self.t(self.j).agent = False
        self.tick(5)
        self.assertEqual(self.pressed, [])
        self.assertEqual([e.body["reason"] for e in self.store.events(type=MISSED)], ["the agent is not running"])

    def test_the_same_screen_in_another_session(self):
        self.press()
        n = self.store.events(type=QUEUED)[0].seq
        self.runner.presses.load()
        s, ref = self.session(self.j), self.t(self.j)
        info = self.backend.info(self.backend_ref(ref))
        self.assertFalse(self.runner.presses.tend(self.store.get_job(self.j), {**s, "id": "S-99"},
                                                  self.backend_ref(ref), info, self.backend))
        self.assertEqual(self.pressed, [])
        self.assertEqual(self.store.event_by_key(f"keys:{n}:claim").body["reason"], "the job has another session now")

    def backend_ref(self, t):
        return SessionRef("fake", "m1", t.name, t.address)

    def test_a_terminal_that_cannot_tell_what_the_agent_waits_for(self):
        self.look("working")
        self.press("esc")
        self.backend.rest_status = False
        self.go(1)
        self.assertEqual((self.pressed, len(self.messages())), ([], 1))

    def test_a_backend_without_keys(self):
        self.press()
        self.fail_keys(NotImplementedError())
        self.go()
        self.ends((), ["takes no keys"])

    def test_a_session_that_closed_or_fell_asleep(self):
        self.press()
        self.park()
        self.record("session.closed", {"session": self.session(self.j)["id"], "reason": "asleep"}, job=self.j)
        self.without_runner(1, 5)
        self.assertEqual((self.pressed, len(self.messages())), ([], 1))
        self.assertIn("its session has closed", self.messages()[0])

    def test_a_retried_job(self):
        self.press()
        self.record("job.lost", {"reason": "x"}, job=self.j)
        self.record("job.retry", {}, job=self.j)
        self.go(2, 5)
        t = self.t(self.j)
        t.screen = SCREEN
        self.at_rest(self.j, 1, "blocked")
        self.go(3)
        self.assertEqual((self.pressed, len(self.messages())), ([], 1))
        self.assertNotIn("y", self.tried)

    # --- time -------------------------------------------------------------------------

    def test_a_runner_that_is_down_for_a_minute(self):
        self.press()
        self.without_runner(5)
        self.assertEqual(self.messages(), [])
        self.without_runner(1)
        self.assertEqual(len(self.messages()), 1)
        self.go()
        self.ends((), ["60 s"])

    def test_a_core_that_is_down(self):
        for i, (n, end) in enumerate(((3, (["y"],)), (8, ((), [WAS_NOT])))):
            with self.subTest(passes=n):
                if i:
                    self.setUp()
                self.press()
                back = self.core_down()
                for _ in range(n):
                    self.down_tick(10)
                self.assertEqual(self.pressed, [])
                back()
                self.go()
                self.ends(*end)

    def test_a_runner_whose_clock_is_behind_cannot_press_what_the_core_gave_up(self):
        self.press()
        self.without_runner(7)
        self.clock.advance(-70)
        self.tick()
        self.assertEqual((self.pressed, len(self.messages())), ([], 1))

    # --- several ----------------------------------------------------------------------

    def test_a_press_made_before_another_one_was_pressed_is_dropped(self):
        self.press("y")
        self.press("y")
        self.press("esc")
        self.go()
        self.ends(["y"], ["another key was pressed", "another key was pressed"])

    def test_a_press_after_one_that_may_have_failed_goes_into_the_same_dialog(self):
        self.press("y")
        self.fail_keys(BackendError("x", "timeout"))
        self.go(1)
        self.press("y")
        self.go()
        self.ends(["y"], [MAY_NOT])

    # --- lost answers, failures, stops --------------------------------------------------

    def test_a_lost_answer_before_the_press(self):
        for i, stored in enumerate((True, False)):
            for restart in (False, True):
                with self.subTest(stored=stored, restart=restart):
                    if i or restart:
                        self.setUp()
                    self.press()
                    back = self.refuse(SENT, answer_lost=stored)
                    self.down_tick(5)
                    self.assertEqual((self.pressed, len(self.store.events(type=SENT))), ([], int(stored)))
                    back()
                    if restart:
                        self.restart()
                    self.go()
                    self.ends(*(((), [MAY_NOT]) if stored and restart else (["y"],)))

    def test_a_lost_answer_after_the_press(self):
        for i, stored in enumerate((True, False)):
            for restart in (False, True):
                with self.subTest(stored=stored, restart=restart):
                    if i or restart:
                        self.setUp()
                    self.press()
                    back = self.refuse(PRESSED, answer_lost=stored)
                    self.down_tick(5)
                    self.assertEqual(self.pressed, [KEYS["y"]])
                    back()
                    if restart:
                        self.restart()
                    self.go()
                    self.ends(["y"])

    def test_a_lost_answer_to_a_miss(self):
        for i, stored in enumerate((True, False)):
            with self.subTest(stored=stored):
                if i:
                    self.setUp()
                self.look("done")
                self.press()
                back = self.refuse(MISSED, answer_lost=stored)
                self.down_tick(5)
                back()
                self.go()
                self.ends((), [WAS_NOT])

    def test_a_runner_that_stops_at_the_press(self):
        for i, arrives in enumerate((False, True)):
            with self.subTest(arrives=arrives):
                if i:
                    self.setUp()
                self.press()
                self.fail_keys((arrives, Stopped()))
                self.stopped()
                self.restart()
                self.go()
                self.ends(*((["y"],) if arrives else ((), [MAY_NOT])))

    def test_a_press_that_fails(self):
        for i, (kind, told) in enumerate((("timeout", MAY_NOT), ("error", MAY_NOT), ("not_found", WAS_NOT),
                                          ("status_mismatch", WAS_NOT), ("spawn", WAS_NOT))):
            with self.subTest(kind=kind):
                if i:
                    self.setUp()
                self.press()
                self.fail_keys(BackendError("x", kind))
                self.go()
                self.ends((), [told])

    def test_a_press_that_failed_but_worked(self):
        self.press()
        self.fail_keys((True, BackendError("x", "timeout")))
        self.go()
        self.ends(["y"])

    def test_a_press_that_failed_but_led_to_the_next_dialog(self):
        self.press()
        self.fail_keys(BackendError("x", "timeout"))
        self.go(1)
        self.assertEqual(len(self.store.events(type=SENT)), 1, "it was tried")
        self.t(self.j).screen = "Run curl?"
        self.go()
        self.ends()

    def test_a_stop_after_the_press_that_led_to_the_next_dialog(self):
        self.press()

        def keys(ref, names, only_if=None, kind=None):
            self.backend.keys = self.real
            self.real(ref, names, only_if, kind)
            self.pressed.append(names)
            self.t(self.j).screen = "Run curl?"
            raise Stopped
        self.backend.keys = keys
        self.stopped()
        self.restart()
        self.go()
        self.assertEqual(len(self.store.list_questions(job=self.j)), 2, "it has a card")
        self.ends(["y"])

    def test_a_press_claimed_by_an_overlapping_runner_that_then_stopped(self):
        old = self.runner
        n = self.press()
        self.record(SENT, {"job": self.j, "keys_seq": n, "session": self.session(self.j)["id"], "by": "other"},
                    job=self.j, key=f"keys:{n}:claim", source=old.source)
        self.go()
        self.ends((), [MAY_NOT])

    def test_a_job_that_ends_before_an_unsure_press_is_settled(self):
        self.press()
        self.park()
        self.fail_keys(BackendError("x", "timeout"))
        self.go(1)
        self.record("job.cancelled", {"reason": "x"}, job=self.j)
        self.go(8)
        texts = [t for t in self.messages() if " pressed" in t]
        self.assertEqual(len(texts), 1, texts)
        self.assertIn(MAY_NOT, texts[0])

    def test_two_runners_that_overlap_press_once(self):
        old, press = self.runner, self.press()
        self.restart()
        self.runner, new = old, self.runner
        self.assertEqual(self.pressed, [KEYS["y"]], "the new one pressed it at its start")
        t = self.t(self.j)
        t.status = "blocked"
        self.tick(2)
        self.assertEqual((self.pressed, press > 0, new is not old), ([KEYS["y"]], True, True))

    def test_what_he_is_told(self):
        self.look("done")
        self.press("ctrl-c")
        self.go()
        self.assertEqual(self.messages(), [
            f"{self.g}: Ctrl+C was not pressed for {self.j}: no dialog is open. Roci will not press it later. "
            "Look at the session, and press it again if it is still needed."])

    def test_the_events_of_a_press(self):
        n = self.press("esc")
        self.go(2)
        s = self.session(self.j)
        card = self.store.list_questions(job=self.j)[0]["id"]
        self.assertEqual(self.store.get_event(n).body, {
            "job": self.j, "keys": "esc", "from": "owner", "session": s["id"], "status": "blocked", "turn": 1,
            "question": card})
        sent = self.store.events(type=SENT)[0]
        self.assertEqual((sent.key, sent.body["keys_seq"], sent.body["session"]), (f"keys:{n}:claim", n, s["id"]))
        done = self.store.events(type=PRESSED)[0]
        self.assertEqual((done.key, done.body), (f"keys:{n}:outcome", {"job": self.j, "keys_seq": n}))
        self.assertEqual(self.store.inbox(job=self.j), [])
        self.assertEqual(self.store.events(type=OLD), [])


class RefusedClaimTest(KeyCase):
    """The core refuses `session.keys.sent`. It keeps the refused event under the claim's key, so it does not give
    up on that press itself."""

    def refuse_claims(self):
        def no(conn, ev):
            raise fold.Rejected("not now")
        p = mock.patch.dict(fold.HANDLERS, {SENT: no})
        p.start()
        self.addCleanup(p.stop)
        return p.stop

    def refused(self):
        self.press()
        back = self.refuse_claims()
        self.go(1)
        back()
        [ev] = self.store.events(type=SENT)
        self.assertEqual((ev.body["_rejected"], ev.body["by"]), ("not now", self.runner.presses._by))

    def test_a_turn_that_ends_by_itself_is_no_sign_of_it(self):
        self.refused()
        self.look("done", turn=2)
        self.go()
        self.ends((), [WAS_NOT])
        self.assertIn("the core refused it", self.messages()[0])

    def test_an_agent_that_stays_on_the_dialog(self):
        self.refused()
        self.assertEqual(len(self.messages()), 1, "told at once: there is nothing to wait for")
        self.go()
        self.ends((), [WAS_NOT])

    def test_a_lost_answer_to_the_miss(self):
        for i, stored in enumerate((True, False)):
            with self.subTest(stored=stored):
                if i:
                    self.setUp()
                back = self.refuse(MISSED, answer_lost=stored)
                self.refused()
                self.go(8)
                back()
                self.look("done", turn=2)
                self.go()
                self.ends((), [WAS_NOT])

    def test_the_next_press_is_made(self):
        self.refused()
        self.press("esc")
        self.go()
        self.ends(["esc"], [WAS_NOT])


class LeftoverTest(KeyCase):
    """What the runner keeps about a press ends with it."""

    def cost(self):
        """How often one pass reads a terminal, and all cards of the goal."""
        reads, cards = [], []
        read, events = self.backend.read, self.client.events

        def count_read(*a, **kw):
            reads.append(a)
            return read(*a, **kw)

        def count_events(*a, **kw):
            if kw.get("type") == "question.asked":
                cards.append(kw)
            return events(*a, **kw)
        with mock.patch.object(self.backend, "read", count_read), \
                mock.patch.object(self.client, "events", count_events):
            self.go(1)
        return len(reads), len(cards)

    def test_a_missed_press_costs_nothing_while_the_dialog_stays_open(self):
        for i, error in enumerate((BackendError("x", "timeout"), BackendError("x", "not_found"),
                                   BackendError("x", "status_mismatch"), NotImplementedError())):
            with self.subTest(error=repr(error)):
                if i:
                    self.setUp()
                self.go(2)
                before = self.cost()
                self.press()
                self.fail_keys(error)
                self.go()
                self.assertEqual(len(self.messages()), 1)
                self.assertEqual(self.cost(), before)

    def test_a_press_another_runner_claimed_costs_nothing_once_it_is_missed(self):
        self.go(2)
        before = self.cost()
        n = self.press()
        self.record(SENT, {"job": self.j, "keys_seq": n, "session": self.session(self.j)["id"], "by": "other"},
                    job=self.j, key=f"keys:{n}:claim", source=self.runner.source)
        self.go()
        self.assertIn(MAY_NOT, self.messages()[0])
        self.assertEqual(self.cost(), before)

    def test_an_older_missed_press_does_not_end_the_watch_of_a_newer_one(self):
        first = self.press()
        self.fail_keys(BackendError("x", "timeout"))
        self.go(4)
        n = self.press("esc")
        self.record(SENT, {"job": self.j, "keys_seq": n, "session": self.session(self.j)["id"], "by": "other"},
                    job=self.j, key=f"keys:{n}:claim", source=self.runner.source)
        self.go(4)
        self.assertEqual([e.body["keys_seq"] for e in self.store.events(type=MISSED)], [first])
        self.t(self.j).screen = "Run curl?"
        self.go()
        self.assertEqual([e.body["keys_seq"] for e in self.store.events(type=PRESSED)], [n],
                         "the next dialog is a sign")
        self.assertEqual(len(self.store.list_questions(job=self.j)), 2)

    def test_a_dialog_that_came_just_before_the_press_gets_a_card(self):
        """The agent moved on between the look and the press, and is blocked again at the next look."""
        self.press()
        real = self.backend.keys

        def keys(*a, **kw):
            self.backend.keys = real
            self.t(self.j).screen = "Run curl?"
            raise BackendError("x", "status_mismatch")
        self.backend.keys = keys
        self.go()
        self.assertEqual(len(self.store.list_questions(job=self.j)), 2)
        self.ends((), [WAS_NOT])

    def test_a_press_for_a_job_the_runner_does_not_hold_is_dropped(self):
        self.park()
        self.record("job.cancelled", {"reason": "x"}, job=self.j)
        self.go(1)
        self.assertNotIn(self.j, self.runner.held)
        self.record(QUEUED, {"job": self.j, "keys": "y", "from": "owner"}, job=self.j)
        self.go(2)
        self.assertEqual(len(self.runner.presses._waiting), 1, "the job may still come back in time")
        self.go(6)
        self.assertEqual(self.runner.presses._waiting, {})


class TalkJobTest(EveryJob, KeyCase):
    make = OutcomeCase.active_talk

    def test_an_old_press_in_flight_is_not_told(self):
        """An older runner typed the key as text and could not confirm it."""
        self.look("done")
        q = self.record(OLD, {"job": self.j, "text": "", "keys": "esc", "from": "owner"}, job=self.j)
        self.record("session.input.sent", {"job": self.j, "input_seq": q.seq}, job=self.j, key=f"inbox:{q.seq}:sent")
        self.record("job.result", {"verdict": "partial", "summary": "x", "unsure_inputs": [q.seq]}, job=self.j)
        self.assertEqual(self.messages(), [])


class NoRunnerTest(KeyCase):
    def test_an_old_press_on_a_closed_session_is_not_moved_on_as_words(self):
        self.park()
        self.record("job.result", {"verdict": "ok", "summary": "x"}, job=self.j)
        before = self.messages()
        q = self.record(OLD, {"job": self.j, "text": "y", "keys": "y", "from": "owner"}, job=self.j)
        self.record("session.closed", {"session": self.session(self.j)["id"], "reason": "x"}, job=self.j)
        self.without_runner(3)
        self.assertEqual([e.seq for e in self.store.events(type=OLD)], [q.seq])
        self.assertEqual((self.messages(), self.store.inbox()), (before, []))

    def test_a_rebuild_keeps_the_events(self):
        self.press()
        self.go(2)
        kinds = [e.type for e in self.store.events() if e.type.startswith("session.keys.")]
        self.assertEqual(kinds, [QUEUED, SENT, PRESSED])
        self.store.rebuild()
        self.assertEqual([e.type for e in self.store.events() if e.type.startswith("session.keys.")], kinds)
        self.assertEqual(self.store.list_effects(kind="telegram.send"), [])

    def test_a_card_is_compared_whole(self):
        card = f"t1 is blocked. {CARD_SCREEN}Run a?"
        self.assertTrue(same_screen(card, "\nRun a?\n\n"))
        for screen in ("Run a? Run b?", "Run", ""):
            self.assertFalse(same_screen(card, screen), screen)
        self.assertFalse(same_screen("no screen on it", "no screen on it"))


class OlderCoreTest(KeyCase):
    """A core before this version stores a press as input. The runner neither presses nor types it."""

    def test_it_is_withdrawn(self):
        self.look("done")
        q = self.record(OLD, {"job": self.j, "text": "", "keys": "enter", "from": "owner"}, job=self.j)
        self.queue(self.j)
        self.tick(2)
        self.tick(2)
        self.assertEqual((self.pressed, [t for t in self.tried if t in ("", WORDS)]), ([], [WORDS]))
        self.assertEqual([e.body["input_seq"] for e in self.store.events(type="session.input.withdrawn")], [q.seq])

    def test_a_core_that_does_not_take_the_withdrawal(self):
        self.look("done")
        self.record(OLD, {"job": self.j, "text": "", "keys": "enter", "from": "owner"}, job=self.j)
        back = self.refuse("session.input.withdrawn")
        self.down_tick(2)
        self.assertEqual([t for t in self.tried if t == ""], [])
        back()
        self.tick(2)
        self.assertEqual(self.store.inbox(job=self.j), [])


if __name__ == "__main__":
    unittest.main()
