"""Closing a dialog whose card was answered in Roci (`Runner._dialog_close`), when the first try was cut
short: the runner stopped, the core's reply to the marker was lost, or the key press failed. The dialog is
closed once the runner can. A press that did arrive is never repeated into whatever the terminal shows then."""

import json
import os
import unittest

from roci.backends.base import BackendError
from roci.runner.client import ClientError
from roci.runner.closing import KEEP, TRIES, Closing
from roci.runner.runner import Runner
from roci.runner.session_ids import SessionIds

from .test_dialog_lines import KINDS, QUEUED, LineCase
from .test_dialogs import KEY, OPTS, question_card
from .test_typing_outcome import Stopped

ALL = ("question", *KINDS)
SCREEN = "Which one?\n> 1. v1\n  2. v2"
OTHER = "Delete the branch?\n> 1. yes\n  2. no"


class RetryCase(LineCase):
    def setUp(self):
        super().setUp()
        self.pressed = []           # what each try to press esc came to
        self.steps = []
        real = self.backend.keys

        def keys(ref, names, only_if=None, kind=None):
            step = self.steps.pop(0) if self.steps else "ok"
            self.pressed.append(step)
            if step in ("ok", "arrived", "stop after"):
                real(ref, names, only_if=only_if, kind=kind)
            if step in ("fails", "arrived"):
                raise BackendError("no answer", "timeout")
            if step in ("stop", "stop after"):
                raise Stopped
            if step == "refused":
                raise BackendError("waits on permission, not question", "status_mismatch")
        self.backend.keys = keys

    def restart(self):
        """The card files outlive the runner, and the worker's adapter reads them from the first pass on."""
        cards = self.cards.cards
        self.runner = Runner(self.client, self.registry, {"fake": self.backend}, machine="m1",
                             state_dir=self.tmp, clock=self.clock, log=self.logs.append,
                             session_ids=SessionIds(codex_db=self.codex_db))
        self.install()
        self.cards.cards = cards
        self.clock.advance(2)
        self.runner.start()

    def open(self, kind):
        """The card is answered in Roci, and its dialog is still open in the job's terminal."""
        self.g, j, _ = self.started()
        self.show(j, SCREEN)
        if kind == "question":
            self.clock.advance(1)
            self.cards.cards = [{**question_card(), "since": self.clock()}]
            q = self.record("question.asked", {"text": "Which API?", "options": OPTS}, job=j, actor="worker:agent",
                            key=KEY).question
            self.record("question.routed", {"to": "you"}, question=q)
            self.at_rest(j, 0, "blocked")
            self.tick(5)
            self.record("you.tapped", {"ref": q, "option": "B", "via": "board"})
            return j
        self.dialog(j, kind)
        ref = self.result(j, kind, "ok")
        self.tick(5)
        self.answer(kind, ref)
        return j

    def show(self, j, screen):
        self.t(j).screen = screen

    def lost_reply(self):
        """The core stores the marker, and its reply does not reach the runner."""
        append = self.client.append

        def once(ev):
            res = append(ev)
            if str(ev.get("key")).startswith("dialog:") and ev["key"].endswith(":closed"):
                self.client.append = append
                raise ClientError("no answer")
            return res
        self.client.append = once

    def first(self, how):
        """The first try to close the dialog, cut short."""
        if how == "lost reply":
            self.lost_reply()
            return self.down_tick(5)
        self.steps = [how]
        if not how.startswith("stop"):
            return self.tick(5)
        self.stopped(5)
        self.restart()

    def markers(self, j):
        return [e for e in self.store.events(job=j)
                if (e.key or "").startswith(f"dialog:{j}:") and e.key.endswith(":closed")]

    def esc(self):
        """How often esc reached the terminal."""
        return len(self.keys())

    def told(self):
        return [e["payload"]["text"] for e in self.store.list_effects(kind="telegram.send")]

    def closing_lines(self):
        return [x for x in self.logs if "dialog for" in x]

    def closed_once(self, j, kind):
        """Esc reached the dialog once, and the agent got its words once, also after both programs started again."""
        self.passes()
        self.restart()
        self.new_core()
        self.passes()
        self.assertEqual(self.esc(), 1, self.logs[-5:])
        words = "Owner chose B: v2" if kind != "result" else "Roci: the card ask-result.json"
        self.assertEqual([t[:len(words)] for t in self.t(j).sent], [words])
        self.assertEqual(self.store.inbox(job=j), [])
        self.silent(j)

    def silent(self, j):
        self.assertEqual(len(self.markers(j)), 1)
        self.assertEqual(self.told(), [])
        self.assertEqual([q for q in self.store.list_questions(job=j) if "blocked" in (q.get("tags") or [])], [])


class CutShortTest(RetryCase):
    def test_the_dialog_is_closed_once_the_runner_can(self):
        for kind in ALL:
            for how in ("stop", "lost reply", "fails"):
                with self.subTest(kind=kind, how=how):
                    self.setUp()
                    j = self.open(kind)
                    self.first(how)
                    self.assertEqual((self.esc(), self.t(j).status, len(self.markers(j))), (0, "blocked", 1))
                    self.closed_once(j, kind)

    def test_an_active_job_with_a_result_card(self):
        for how in ("stop", "lost reply", "fails"):
            with self.subTest(how=how):
                self.setUp()
                j = self.second("result", closing=False)
                self.show(j, SCREEN)
                self.first(how)
                self.assertEqual((self.store.get_job(j)["state"], self.esc()), ("running", 0))
                self.tick(61)
                self.tick(2)
                self.tick(2)
                self.assertEqual((self.esc(), len(self.typed_into(j))), (1, 1))

    def test_after_a_lost_reply_it_is_closed_on_the_next_pass(self):
        """The runner pressed nothing, so there is nothing to wait for."""
        self.open("choice")
        self.first("lost reply")
        self.tick(5)
        self.assertEqual(self.esc(), 1)

    def test_a_failed_press_is_given_time_to_arrive(self):
        self.open("choice")
        self.first("fails")
        for _ in range(5):
            self.tick(10)
        self.assertEqual(len(self.pressed), 1)
        self.tick(10)
        self.assertEqual(self.pressed, ["fails", "ok"])

    def test_the_marker_was_not_stored(self):
        for kind in ALL:
            with self.subTest(kind=kind):
                self.setUp()
                j = self.open(kind)
                back = self.refuse(QUEUED, "job.progress")
                self.down_tick(5)
                back()
                self.assertEqual((self.markers(j), self.pressed), ([], []))
                self.closed_once(j, kind)

    def test_several_stops_and_failures(self):
        j = self.open("choice")
        self.first("stop")
        self.steps = ["fails", "stop"]
        self.tick(61)
        self.stopped(61)
        self.restart()
        self.closed_once(j, "choice")

    def test_the_screen_cannot_be_read_before_the_first_press(self):
        """Esc is pressed once all the same, as before: a screen that can never be read must not keep the dialog open.
        Without it a later try could not tell the dialog from another one, so there is none."""
        def no(error):
            def read(*a, **kw):
                if error is None:
                    return " \n"
                raise error
            return read
        for error in (BackendError("no answer", "timeout"), UnicodeDecodeError("utf-8", b"x", 0, 1, "bad"), None):
            for step, tries in (("ok", 1), ("fails", 1)):
                with self.subTest(error=error, step=step):
                    self.setUp()
                    j = self.open("result")
                    self.backend.read = no(error)
                    self.steps = [step]
                    self.passes()
                    self.assertEqual((len(self.pressed), len(self.markers(j))), (tries, 1))
                    self.assertEqual(self.esc(), 1 if step == "ok" else 0)

    def test_the_stored_events_are_those_of_a_first_try_that_works(self):
        for kind in ALL:
            seen = []
            for how in ("ok", "stop", "lost reply", "fails"):
                self.setUp()
                j = self.open(kind)
                self.first(how)
                self.passes()
                [m] = self.markers(j)
                seen.append((m.type, m.body, sorted({e.type for e in self.store.events()})))
            with self.subTest(kind=kind):
                self.assertEqual(seen, seen[:1] * 4)


class EndsTest(RetryCase):
    """A press that never works, or that must not be made again."""

    def test_a_press_that_always_fails_ends(self):
        for kind in ALL:
            with self.subTest(kind=kind):
                self.setUp()
                j = self.open(kind)
                self.steps = ["fails"] * 50
                self.first("fails")
                self.steps = ["fails"] * 50
                for n in range(20):
                    self.tick(61)
                    if n == 2:
                        self.restart()
                self.assertEqual(len(self.pressed), TRIES, "the tries before a restart count")
                self.assertLessEqual(len(self.closing_lines()), 3, self.closing_lines())
                self.assertIn("given up", self.closing_lines()[-1])
                self.silent(j)

    def test_a_runner_that_stops_at_every_press_does_not_go_on_for_ever(self):
        self.open("choice")
        self.steps = ["stop"] * 50
        for _ in range(10):
            try:
                self.tick(61)
            except Stopped:
                self.restart()
        self.assertEqual(len(self.pressed), TRIES)

    def test_the_line_waits_when_no_try_works_and_goes_when_he_closes_the_dialog(self):
        j = self.open("choice")
        self.steps = ["fails"] * 50
        for _ in range(10):
            self.tick(61)
        self.at_rest(j, 1)
        self.tick(2)
        self.assertEqual((self.esc(), len(self.typed_into(j))), (0, 1))

    def test_a_refused_press_is_not_tried_again(self):
        """The terminal waits on something else than a question: it is not the dialog any more."""
        self.open("choice")
        self.first("refused")
        self.passes()
        self.assertEqual(self.pressed, ["refused"])

    def test_a_terminal_that_takes_no_keys(self):
        self.open("choice")
        tries = []

        def keys(*a, **kw):
            tries.append(a)
            raise NotImplementedError
        self.backend.keys = keys
        self.passes(5)
        self.assertEqual((len(tries), len(self.closing_lines())), (1, 1))

    def test_a_press_that_worked_is_not_repeated_while_the_status_is_late(self):
        """A second esc into an agent at rest opens something else."""
        j = self.open("choice")
        self.tick(5)
        self.at_rest(j, 0, "blocked")
        self.passes()
        self.restart()
        self.passes()
        self.assertEqual(self.pressed, ["ok"])


    def test_a_screen_that_stays_another_one_ends(self):
        j = self.open("choice")
        self.first("fails")
        self.show(j, OTHER)
        self.passes(TRIES + 3)
        self.assertIn("given up", self.closing_lines()[-1])
        self.show(j, SCREEN)
        self.passes()
        self.assertEqual(self.pressed, ["fails"])

    def test_a_failed_call_that_took_long(self):
        """The time to arrive counts from the end of the call."""
        self.open("choice")
        keys = self.backend.keys

        def slow(*a, **kw):
            self.backend.keys = keys
            self.clock.advance(90)
            return keys(*a, **kw)
        self.backend.keys = slow
        self.first("fails")
        self.tick(5)
        self.assertEqual(self.pressed, ["fails"])
        self.tick(61)
        self.assertEqual(self.pressed, ["fails", "ok"])

    def test_a_marker_the_core_refuses(self):
        """As before: the dialog is left open, also after a restart."""
        j = self.open("question")
        self.record("job.result", {"verdict": "ok", "summary": "x"}, job=j, actor="worker:agent")
        self.record("goal.state", {"state": "parked", "reason": "test"}, goal=self.g)
        self.tick(5)
        self.assertIn("left open", self.closing_lines()[-1])
        self.passes()
        self.restart()
        self.passes()
        self.assertEqual(self.pressed, [])

    def test_a_refused_marker_whose_reply_was_lost(self):
        j = self.open("question")
        self.record("job.result", {"verdict": "ok", "summary": "x"}, job=j, actor="worker:agent")
        self.record("goal.state", {"state": "parked", "reason": "test"}, goal=self.g)
        self.first("lost reply")
        self.passes()
        self.assertEqual(self.pressed, [], "the core refused it: the dialog is left open, as without the lost reply")


class ArrivedTest(RetryCase):
    """The press arrived although the runner does not know it."""

    HOW = ("arrived", "stop after")

    def later(self, j, turn, screen, status="blocked"):
        self.at_rest(j, turn, status)
        self.show(j, screen)

    def arrived(self, kind, how, turn, screen):
        """The press arrives, and before the runner looks again the agent is blocked on something else."""
        self.setUp()
        j = self.open(kind)
        self.steps = [how]
        if how == "arrived":
            self.tick(5)
            self.later(j, turn, screen)
        else:
            self.stopped(5)
            self.later(j, turn, screen)
            self.restart()
        self.passes(5)
        self.restart()
        self.passes(5)
        self.assertEqual(self.esc(), 1, "no second esc")
        return j

    def test_the_agent_is_at_rest(self):
        for kind in ALL:
            for how in self.HOW:
                with self.subTest(kind=kind, how=how):
                    self.setUp()
                    j = self.open(kind)
                    self.first(how)
                    self.closed_once(j, kind)

    def test_another_dialog_in_a_later_turn(self):
        for kind in ALL:
            for how in self.HOW:
                for screen in (SCREEN, OTHER):
                    with self.subTest(kind=kind, how=how, screen=screen):
                        self.arrived(kind, how, 1, screen)

    def test_another_dialog_in_the_same_turn(self):
        for kind in ALL:
            for how in self.HOW:
                with self.subTest(kind=kind, how=how):
                    self.arrived(kind, how, 0, OTHER)

    def test_at_rest_with_a_status_that_is_late(self):
        """The screen shows no dialog any more, but the status still says blocked."""
        for how in self.HOW:
            with self.subTest(how=how):
                self.arrived("choice", how, 0, "> ")

    def test_a_prompt_after_the_runner_saw_the_agent_at_rest(self):
        """Even one that looks the same in the same turn."""
        j = self.open("result")
        self.first("arrived")
        self.at_rest(j, 0, "working")
        self.tick(5)
        self.later(j, 0, SCREEN)
        self.passes()
        self.assertEqual(self.esc(), 1)

    def test_the_screen_cannot_be_read_again(self):
        self.open("choice")
        self.first("fails")

        def no(*a, **kw):
            raise BackendError("no answer", "timeout")
        self.backend.read = no
        self.passes(TRIES + 3)
        self.assertEqual(self.pressed, ["fails"], "it cannot be told: not pressed")
        self.assertLessEqual(len(self.closing_lines()), 3)


class AsTodayTest(RetryCase):
    def test_he_closes_the_dialog_himself(self):
        for how in ("stop", "lost reply", "fails"):
            with self.subTest(how=how):
                self.setUp()
                j = self.open("choice")
                self.first(how)
                self.at_rest(j, 1)
                self.tick(2)
                self.tick(2)
                self.assertEqual(len(self.typed_into(j)), 1)
                self.at_rest(j, 2, "blocked")
                self.passes()
                self.assertEqual(self.esc(), 0, "a later prompt is not that dialog")

    def test_the_job_is_started_again(self):
        """The marker is for the job: a dialog of the same card file in the new session is left alone."""
        for how in ("stop", "lost reply", "fails"):
            with self.subTest(how=how):
                self.setUp()
                j = self.second("result", closing=False)
                self.show(j, SCREEN)
                self.first(how)
                self.retry(j, 3, lost=True)
                self.at_rest(j, 0, "blocked")
                self.show(j, SCREEN)
                self.passes()
                self.assertEqual(self.esc(), 0)

    def test_the_new_session_is_blocked_at_the_first_look(self):
        """Nothing in its own events tells its dialog from the one of the session before."""
        j = self.second("result", closing=False)
        self.show(j, SCREEN)
        self.first("fails")
        start = self.backend.start

        def blocked(spec):
            ref = start(spec)
            self.backend.set_status(spec.name, "blocked", 0, SCREEN)
            return ref
        self.backend.start = blocked
        self.retry(j, 3, lost=True)
        self.passes()
        self.assertEqual(self.esc(), 0)

    def test_a_job_that_is_over(self):
        for how, type_ in (("cancelled", "job.cancelled"), ("lost", "job.lost")):
            with self.subTest(how=how):
                self.setUp()
                j = self.second("result", closing=False)
                self.first("fails")
                self.record(type_, {"reason": "stop"}, job=j)
                self.passes()
                self.assertEqual((self.lines(), self.told()), ([], []))


class VersionsTest(RetryCase):
    def forget(self):
        """What this version keeps beside the marker is not there."""
        path = os.path.join(self.tmp, "dialogs.json")
        if os.path.exists(path):
            os.remove(path)

    def test_a_marker_of_a_runner_before_the_update(self):
        """Whether its press arrived cannot be told: the dialog stays for him to close, as before."""
        for kind in ALL:
            with self.subTest(kind=kind):
                self.setUp()
                j = self.open(kind)
                self.steps = ["stop"]
                self.stopped(5)
                self.forget()
                self.restart()
                self.passes()
                self.assertEqual((self.esc(), len(self.markers(j))), (0, 1))
                self.at_rest(j, 1)
                self.tick(2)
                self.tick(2)
                self.assertEqual(len(self.t(j).sent), 1)
                self.silent(j)

    def test_a_file_that_cannot_be_used(self):
        for text in ("", "{", "[]", '{"x": 1}', "null"):
            with self.subTest(text=text):
                self.setUp()
                with open(os.path.join(self.tmp, "dialogs.json"), "w", encoding="utf-8") as f:
                    f.write(text)
                j = self.open("choice")
                self.first("stop")
                self.closed_once(j, "choice")

    def test_an_entry_that_cannot_be_used(self):
        for row in (None, 1, {}, {"tries": "x"}, {"tries": 1}):
            with self.subTest(row=row):
                self.setUp()
                j = self.open("choice")
                self.steps = ["stop"]
                self.stopped(5)
                with open(os.path.join(self.tmp, "dialogs.json"), "w", encoding="utf-8") as f:
                    json.dump({f"dialog:{j}:ask-result.json": row}, f)
                self.restart()
                self.passes()
                self.assertEqual(self.pressed, ["stop"])
                self.assertEqual([x for x in self.logs if "Error" in x], [])

    def test_an_entry_with_a_value_that_cannot_be_used(self):
        """All else in it matches the open dialog."""
        for bad in ({"at": 5}, {"at": "garbage"}, {"at": {}}, {"at": True}, {"tries": -1000}, {"tries": True}):
            with self.subTest(bad=bad):
                self.setUp()
                j = self.open("choice")
                self.steps = ["stop"]
                self.stopped(5)
                path = os.path.join(self.tmp, "dialogs.json")
                with open(path, encoding="utf-8") as f:
                    [(base, row)] = json.load(f).items()
                with open(path, "w", encoding="utf-8") as f:
                    json.dump({base: {**row, **bad}}, f)
                self.restart()
                self.passes()
                self.assertEqual(self.pressed, ["stop"])
                self.assertEqual([x for x in self.logs if "Error" in x], [])

    def test_a_file_that_cannot_be_written(self):
        """The running runner still knows; one that starts again does not press."""
        os.mkdir(os.path.join(self.tmp, "dialogs.json"))
        j = self.open("choice")
        self.first("fails")
        self.closed_once(j, "choice")

    def test_the_file_holds_no_text_of_the_screen_and_is_emptied(self):
        self.open("choice")
        self.first("fails")
        path = os.path.join(self.tmp, "dialogs.json")
        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.assertNotIn("v1", text)
        self.assertEqual(len(json.loads(text)), 1)
        self.passes()
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {})

    def test_the_file_is_emptied_when_he_closes_the_dialog(self):
        j = self.open("choice")
        self.first("fails")
        self.at_rest(j, 1)
        self.tick(2)
        with open(os.path.join(self.tmp, "dialogs.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {})

    def test_the_oldest_entries_go(self):
        path = os.path.join(self.tmp, "sub", "dialogs.json")
        c = Closing(path, self.logs.append)
        for n in range(KEEP + 2):
            c.put(f"d{n}", {"tries": 0})
        c = Closing(path, self.logs.append)
        self.assertEqual([c.get(f"d{n}") for n in (0, 1, 2, KEEP + 1)], [None, None, {"tries": 0}, {"tries": 0}])


if __name__ == "__main__":
    unittest.main()
