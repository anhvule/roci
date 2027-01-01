"""The pack `autopilot` follows a ticket: what it asks Autopilot, what the owner sees, and what becomes of an answer."""
import json
import os
import sys
import unittest
from unittest import mock

from roci import ids
from roci.cli.text import format_now
from roci.engine.sim import run_pack_tests
from roci.model import Event
from roci.store import Store
from roci.telegram import html as H

from .world import (CORE_PACK, LIVE, NAMES, OPEN_END, PACK, PORT, PR, Q1, Q2, RELEASE, SINCE, VERIFY, Crash, World, asks, blocked,
                    checked, request, ticket, unapproved)


class Following(unittest.TestCase):
    def setUp(self):
        self.w = World(self)
        self.w.poll(2)

    def started(self):
        g = self.w.ask()
        self.w.status(ticket("running"))
        self.w.poll()
        self.assertEqual(self.w.goal(g), ("open", "following"))
        return g

    def test_start_asks_autopilot_once_whatever_the_repo(self):
        for tid, repo in (("WEB-1", "my-site"), ("API-2", "my-api"), ("DOCS-3", "never-heard-of"), ("X-4", None)):
            g = self.w.ask(tid, **({"repo": repo} if repo else {}))
            self.assertEqual(self.w.goal(g), ("open", "following"))
        self.assertEqual(self.w.calls("start"), [["start", t] for t in ("WEB-1", "API-2", "DOCS-3", "X-4")])
        self.assertEqual({j["worker"] for j in self.w.store.list_jobs()}, {"autopilot"})
        self.assertEqual({j["state"] for j in self.w.store.list_jobs()}, {"cancelled"})

    def test_what_start_says_reaches_the_owner(self):
        self.w.say("start", out="APP-7: asked for, and it waits: there is no room now [repo-cap-my-app]\n")
        self.w.ask()
        self.assertIn("there is no room now [repo-cap-my-app]", self.w.sent[-1]["text"])

    def test_refused_parks_with_the_reason_and_a_retry_asks_again(self):
        self.w.say("start", err="APP-7: will not start [last-edit-not-owner]\n", code=1)
        g = self.w.ask()
        self.assertEqual(self.w.goal(g), ("parked", "asking"))
        self.assertIn("will not start [last-edit-not-owner]", self.w.reason(g))
        self.w.say("start", out="APP-7: asked for\n")
        self.w.resume(g)
        self.assertEqual(self.w.goal(g), ("open", "following"))
        self.assertEqual(len(self.w.calls("start")), 2)

    def test_a_goal_waits_for_as_long_as_it_takes(self):
        g = self.started()
        self.w.now = ids.add_seconds(self.w.now, 40 * 86400)
        self.w.settle()
        self.w.poll(3)
        self.assertEqual(self.w.goal(g), ("open", "following"))

    def test_a_status_newer_than_the_pack_is_work(self):
        g = self.started()
        self.w.status(ticket("polishing"))
        self.w.poll()
        self.assertEqual(self.w.goal(g), ("open", "following"))

    def test_blocked_and_answered_by_a_tap(self):
        g = self.started()
        self.w.status(blocked(Q1, pr=PR))
        self.w.poll(3)
        q, = self.w.open()
        self.assertEqual([o["label"] for o in q["options"]], ["Clear the wait"])
        self.assertIn("is the copy right?", q["text"])
        self.assertFalse(q["allow_text"])
        self.w.tap(q)
        self.assertEqual(self.w.calls("answer"), [["answer", "APP-7", "--question", "aaa111", "--via", "roci"]])
        self.assertEqual(self.w.titles()[-1], "Your answer to APP-7 went through")
        self.assertTrue(self.w.sent[-1]["quiet"])
        n = len(self.w.sent)
        self.w.poll(8)                                      # the next pass has not run: nothing false, no second card
        self.assertEqual((self.w.open(), self.w.titles()[n:]), ([], []))
        self.w.status(ticket("running"))
        self.w.poll()
        self.assertEqual(self.w.goal(g), ("open", "following"))
        self.assertEqual(len(self.w.calls("answer")), 1)

    def test_answered_in_tower_or_the_terminal_says_nothing_false(self):
        for seen in (True, False):                          # whether a poll saw the question at all
            with self.subTest(seen=seen):
                g = self.started()
                n = len(self.w.sent)
                if seen:
                    self.w.status(blocked(Q1))
                    self.w.poll()
                self.w.status(blocked())
                self.w.poll(8)
                self.assertEqual((self.w.open(), self.w.titles()[n:]), ([], []))
                self.w.status(ticket("running"))
                self.w.poll()
                self.w.later(30)
                self.assertEqual(self.w.titles()[n:], [])
                self.w.status(ticket("delivered"))
                self.w.poll()
                self.assertEqual(self.w.goal(g)[0], "done")

    def test_answered_and_nothing_goes_on_is_told_once(self):
        """No `autopilot run` loops, or the ticket is blocked again with the same words and no button."""
        g = self.started()
        self.w.status(blocked(Q1))
        self.w.poll()
        self.w.tap(self.w.open()[0])
        n = len(self.w.sent)
        self.w.poll()
        self.w.later(11)
        self.w.later(60)
        self.assertEqual(self.w.titles()[n:], ["APP-7 is still blocked"])
        self.assertFalse(self.w.sent[-1]["quiet"])
        for words in ("If you answered it already", "autopilot run", "harness owner-token APP-7 clear", "is the copy right?"):
            self.assertIn(words, self.w.sent[-1]["text"])
        self.assertEqual(self.w.goal(g), ("open", "following"))

    def test_a_blocked_ticket_that_nobody_followed_is_told_in_the_end(self):
        w = World(self)
        w.status(blocked(Q1), ticket("blocked", "APP-8", detail="APP-8 needs you: x"))
        w.poll(3)
        w.later(30)
        w.poll(2)
        self.assertEqual(w.titles(), ["Tickets at Autopilot are blocked"])      # named once, and not again for its age
        w.status(blocked())
        w.poll()
        w.later(11)
        w.poll(2)
        self.assertEqual(w.titles()[1:], ["APP-7 is still blocked"])

    def test_a_tap_beside_the_event_that_ends_the_goal_is_not_lost(self):
        ends = {"duplicate": {"other": "G-99"}, "delivered": {}, "adopted": {}, "failed": {}}
        for tap_first in (True, False):
            for state, more in ends.items():
                with self.subTest(state, tap_first=tap_first):
                    w = World(self)
                    w.poll(2)
                    g = w.ask()
                    w.status(blocked(Q1))
                    w.poll()
                    q, = w.open()
                    events = [Event("you.tapped", {"ref": q["id"], "option": "1", "via": "telegram"}, source="telegram",
                                    actor="owner", ts=w.now),
                              Event("autopilot.ticket", {"ticket": "APP-7", "state": state, **more}, goal=g,
                                    source="trigger:autopilot", ts=w.now, key="end")]
                    for e in events if tap_first else reversed(events):
                        w.store.record(e)
                    w.settle()
                    self.assertEqual([c[3] for c in w.calls("answer")], ["aaa111"])
                    self.assertEqual(w.titles().count("Your tap on APP-7 was sent"), 1)
                    if state == "failed":                   # what came of it is old when the owner resumes the goal
                        w.resume(g)
                        self.assertNotIn("Your answer to APP-7 went through", w.titles())

    def test_only_the_newest_state_of_a_batch_counts(self):
        g = self.started()
        n = len(self.w.sent)
        self.w.pause(g)
        for state in (blocked(Q1), ticket("blocked", detail="APP-7 CI red: unit"), ticket("running")):
            self.w.status(state)
            self.w.poll()
        self.w.pause(g, False)
        self.assertEqual((self.w.open(), self.w.titles()[n:]), ([], []))

    def test_the_end_of_an_old_start_does_not_park_the_new_one(self):
        class Fails:
            def send(self, payload, ctx):
                raise sys.modules["roci.runtime.effects"].EffectError("busy", retryable=True)
        self.w.effects.register_effect("autopilot.start", Fails())
        g = self.w.ask()
        self.w.store.record(Event("goal.state", {"state": "parked"}, source="cli", actor="owner", goal=g, ts=self.w.now))
        self.w.settle()
        self.w.now = ids.add_seconds(self.w.now, 60)
        self.w.settle()
        self.w.resume(g)
        for _ in range(2):
            self.w.now = ids.add_seconds(self.w.now, 241)
            self.w.settle()
        old, new = self.w.store.list_effects(kind="autopilot.start")
        self.assertEqual((old["state"], new["state"]), ("failed", "pending"))
        self.assertEqual(self.w.goal(g), ("open", "asking"))

    def test_a_question_that_was_withdrawn_is_asked_again(self):
        self.started()
        for state in (blocked(Q1), ticket("running"), blocked(Q1)):
            self.w.status(state)
            self.w.poll()
        self.assertEqual([q["state"] for q in self.w.store.list_questions()], ["withdrawn", "open"])

    def test_a_refused_answer_does_not_bring_back_an_older_question(self):
        self.started()
        self.w.status(blocked(Q1))
        self.w.poll()
        self.w.say("answer", err="APP-7: not answered: x\n", code=1)
        q, = self.w.open()
        self.w.store.record(Event("you.tapped", {"ref": q["id"], "option": "1", "via": "telegram"}, source="telegram",
                                  actor="owner", ts=self.w.now))
        self.w.core.step(self.w.now)                        # the command has not run yet
        self.w.status(blocked(Q2))
        slot, = self.w.triggers.slots
        self.w.triggers.poll(slot, self.w.now)
        self.w.settle()
        self.assertEqual([q["options"][0]["mark"] for q in self.w.open()], ["bbb222"])
        self.assertEqual(len(self.w.store.list_questions()), 2)

    def test_a_request_that_waits_says_so_in_its_title(self):
        for said, title in (("asked for, and it waits: the Autopilot is paused", "APP-7 waits at Autopilot"),
                            ("asked for. A pass takes it within seconds", "Autopilot has APP-7"),
                            ("the Autopilot has it already, running", "Autopilot has APP-7")):
            w = World(self)
            w.poll(2)
            w.say("start", out=f"APP-7: {said}\n")
            w.ask()
            self.assertEqual(w.titles(), [title])
            self.assertEqual(w.sent[0]["status"] == "started", "waits" not in title)

    def test_blocked_again_with_the_same_words_is_another_question(self):
        self.started()
        self.w.status(blocked(Q1))
        self.w.poll()
        self.w.tap(self.w.open()[0])
        self.w.status(blocked(Q2))                          # it went on and stopped again between two polls
        self.w.poll()
        q, = self.w.open()
        self.w.tap(q)
        self.assertEqual([c[3] for c in self.w.calls("answer")], ["aaa111", "bbb222"])

    def test_blocked_without_a_button_twice_with_the_same_words(self):
        self.started()
        for _ in range(2):
            self.w.status(blocked())
            self.w.poll(2)
            self.w.later(11)
            self.w.poll(2)
            self.w.status(ticket("running"))
            self.w.poll(2)
        got = [p for p in self.w.sent if p["title"] == "APP-7 is still blocked"]
        self.assertEqual(len(got), 2)
        self.assertIn("harness owner-token APP-7 clear", got[0]["text"])
        self.assertIn("is the copy right?", got[0]["text"])
        self.assertFalse(got[0]["quiet"])
        keys = [e.key for e in self.w.store.events(type="autopilot.ticket")]
        self.assertEqual(len(keys), len(set(keys)))

    def test_an_old_card_does_not_answer_the_new_question(self):
        self.started()
        self.w.status(blocked(Q1))
        self.w.poll()
        old, = self.w.open()
        self.w.status(blocked(Q2))
        self.w.poll()
        self.assertEqual(self.w.store.get_question(old["id"])["state"], "withdrawn")
        self.assertTrue(self.w.tap(old).body.get("_rejected"))
        self.assertEqual(self.w.calls("answer"), [])

    def test_a_tap_that_beats_the_poll_carries_the_mark_that_was_seen(self):
        self.started()
        self.w.status(blocked(Q1))
        self.w.poll()
        self.w.status(blocked(Q2))                          # not polled yet
        self.w.say("answer", err="APP-7: too late, already answered or no longer open\n", code=3)
        self.w.tap(self.w.open()[0])
        self.assertEqual(self.w.calls("answer")[0][3], "aaa111")
        self.assertEqual(self.w.titles()[-1], "Too late for APP-7")
        self.w.poll()
        self.assertEqual(self.w.open()[0]["options"][0]["mark"], "bbb222")

    def test_a_refused_answer_is_told_and_asked_again(self):
        self.started()
        self.w.status(blocked(Q1))
        self.w.poll()
        self.w.say("answer", err="APP-7: a run cannot answer for the owner: $CLAUDECODE is set\n", code=1)
        self.w.tap(self.w.open()[0])
        self.assertEqual(self.w.titles()[-1], "Your answer to APP-7 was not taken")
        self.assertIn("$CLAUDECODE is set", self.w.sent[-1]["text"])
        q, = self.w.open()
        self.w.say("answer", out="ok")
        self.w.tap(q)
        self.assertEqual([c[3] for c in self.w.calls("answer")], ["aaa111", "aaa111"])

    def test_only_a_tap_of_the_owner_counts(self):
        self.started()
        self.w.status(blocked(Q1))
        self.w.poll()
        q, = self.w.open()
        self.w.store.record(Event("question.answered", {"answer": "yes", "option": "1", "by": "you", "source": "telegram"},
                                  source="core", actor="owner", question=q["id"], ts=self.w.now))
        self.w.settle()
        self.assertEqual(self.w.calls("answer"), [])
        q, = self.w.open()
        self.assertIn("Only a tap", q["text"])
        self.w.tap(q, via="cli")
        self.assertEqual(self.w.calls("answer"), [])
        self.assertEqual(len(self.w.open()), 1)

    def test_delivered_ends_the_goal(self):
        g = self.started()
        self.w.status(ticket("delivered", pr=PR, verdict="no-change-needed"))
        self.w.poll(2)
        self.assertEqual(self.w.goal(g), ("done", "end.done"))
        self.assertEqual(self.w.titles().count("APP-7 is delivered"), 1)
        self.assertIn("no-change-needed", self.w.sent[-1]["text"])
        self.assertEqual(self.w.sent[-1]["links"], [{"label": "Pull request", "url": PR}])

    def test_red_after_delivery_and_green_again_are_told(self):
        self.started()
        self.w.status(ticket("delivered", pr=PR))
        self.w.poll(2)
        self.w.status(ticket("blocked", pr=PR, detail="APP-7 CI red: unit"))
        self.w.poll(4)
        self.assertEqual(self.w.titles().count("APP-7 needs you"), 1)
        self.assertIn("CI red: unit", self.w.sent[-1]["text"])
        self.assertNotIn("owner-token", self.w.sent[-1]["text"])
        self.w.status(ticket("delivered", pr=PR))
        self.w.poll(4)
        self.assertEqual(self.w.titles().count("APP-7 is delivered"), 2)
        self.assertEqual(len(self.w.calls("start")), 1)
        self.assertEqual({g["state"] for g in self.w.store.list_goals()}, {"done"})

    def test_failed_and_lost_park_and_a_retry_after_reset_goes_on(self):
        for status in ("failed", "lost"):
            with self.subTest(status):
                self.w.status()
                self.w.poll(2)
                g = self.started()
                self.w.status(blocked(Q1))
                self.w.poll()
                self.w.status(ticket(status, detail="APP-7 stopped: disk full"))
                self.w.poll(3)
                self.assertEqual(self.w.goal(g), ("parked", "following"))
                self.assertIn("disk full", self.w.reason(g))
                self.assertIn("autopilot reset APP-7", self.w.reason(g))
                self.assertEqual(self.w.open(), [])
                self.w.status(requests=[{"id": "APP-7", "asked_at": "x"}])
                self.w.resume(g)
                self.w.poll()
                self.w.status(ticket("delivered"))
                self.w.poll()
                self.assertEqual(self.w.goal(g), ("done", "end.done"))

    def test_refused_by_a_later_pass_parks(self):
        g = self.w.ask()
        self.w.status(requests=[{"id": "APP-7", "asked_at": "x", "waits_for": "global-cap"}])
        self.w.poll(2)
        self.assertEqual(self.w.goal(g), ("open", "following"))
        self.w.status(refusals=[{"id": "APP-7", "reasons": ["last-edit-not-owner"]}])
        self.w.poll()
        self.assertEqual(self.w.goal(g), ("parked", "following"))
        self.assertIn("last-edit-not-owner", self.w.reason(g))

    def test_a_ticket_that_vanishes_parks_after_two_polls(self):
        g = self.started()
        self.w.status()
        self.w.poll()
        self.assertEqual(self.w.goal(g)[0], "open")
        self.w.poll()
        self.assertEqual(self.w.goal(g)[0], "parked")
        self.assertIn("no longer has APP-7", self.w.reason(g))

    def test_a_new_reason_to_wait_is_told_quietly(self):
        self.w.ask()
        for why in ("global-cap", "global-cap", "paused"):
            self.w.status(requests=[{"id": "APP-7", "asked_at": "x", "waits_for": why}])
            self.w.poll()
        self.assertEqual(self.w.titles().count("APP-7 still waits"), 1)

    def test_a_tap_that_ran_before_a_crash_is_not_applied_again(self):
        """The core runs the command again, with the same mark, and Autopilot answers that the question is closed."""
        self.started()
        self.w.status(blocked(Q1))
        self.w.poll()
        with mock.patch.object(Store, "append", side_effect=Crash), self.assertRaises(Crash):
            self.w.tap(self.w.open()[0])
        n = len(self.w.sent)
        self.w.restart()
        self.w.settle()
        self.assertEqual(self.w.calls("answer"), [["answer", "APP-7", "--question", "aaa111", "--via", "roci"]] * 2)
        self.assertEqual(self.w.titles()[n:], ["Too late for APP-7"])
        self.w.poll(3)
        self.assertEqual(self.w.titles()[n + 1:], [])
        self.assertIn("your answer had gone through before", self.w.sent[-1]["text"])

    def test_an_effect_that_is_not_live_is_said_plainly(self):
        w = World(self, live='["telegram.send"]')
        w.poll(2)
        g = w.ask()
        self.assertEqual(w.goal(g)[0], "parked")
        self.assertIn("[effects]", w.reason(g))
        self.assertEqual(w.calls("start"), [])


class OnlyACommand(unittest.TestCase):
    """A wait no button at Autopilot can answer, and a Verification in flight."""

    def setUp(self):
        self.w = World(self)
        self.w.poll(2)
        self.g = self.w.ask()
        self.w.status(ticket("running"))
        self.w.poll()

    def now(self):
        return format_now({"time": self.w.now, "goals": self.w.store.active_goals(),
                           "questions": self.w.store.list_questions(state="open", asked_of="you")})

    def test_it_is_a_question_and_now_lists_it(self):
        self.assertIn("Nothing waits on you.", self.now())
        self.w.status(unapproved())
        self.w.poll()                                       # at once, and not after ten minutes
        q, = self.w.open()
        self.assertIn(f"`{VERIFY}`", q["text"])
        self.assertIn("in the repo my-app", q["text"])
        self.assertEqual([o["label"] for o in q["options"]], ["I ran it, look again"])
        self.assertEqual(self.w.goal(self.g), ("waiting_you", "following"))
        self.assertIn("Waiting on you (1)", self.now())
        self.assertIn(f"{q['id']}  {self.g}", self.now())
        self.w.later(60)
        self.assertEqual(([x["id"] for x in self.w.open()], self.w.titles()), ([q["id"]], ["Autopilot has APP-7"]))

    def test_it_closes_by_itself(self):
        self.w.status(unapproved())
        self.w.poll()
        self.w.status(ticket("running"))
        self.w.poll()
        self.assertEqual((self.w.open(), self.w.goal(self.g)[0]), ([], "open"))
        self.assertIn("Nothing waits on you.", self.now())

    def test_the_tap_looks_at_once_and_the_card_comes_again(self):
        self.w.status(unapproved())
        self.w.poll()
        n = len(self.w.calls("status"))
        self.w.tap(self.w.open()[0])                        # no poll in between
        self.assertEqual(len(self.w.calls("status")), n + 1)
        q, = self.w.open()
        self.assertIn("Still so when Roci looked just now", q["text"])
        self.assertIn(f"`{VERIFY}`", q["text"])
        self.w.poll(5)
        self.assertEqual([x["id"] for x in self.w.open()], [q["id"]])
        self.assertEqual(self.w.calls("answer"), [])

    def test_the_tap_after_it_worked(self):
        self.w.status(unapproved())
        self.w.poll()
        self.w.status(ticket("delivered", pr=PR))
        self.w.tap(self.w.open()[0])
        self.assertEqual(self.w.open(), [])
        self.w.poll(2)
        self.assertEqual((self.w.goal(self.g)[0], self.w.titles().count("APP-7 is delivered")), ("done", 1))
        self.assertEqual(self.w.by_itself(), [])

    def test_another_command_is_another_card(self):
        self.w.status(unapproved())
        self.w.poll()
        old, = self.w.open()
        self.w.status(unapproved(command="harness verify APP-7", happened="The Verifier did not pass the pull request: x"))
        self.w.tap(old)
        self.w.poll(3)
        q, = self.w.open()
        self.assertIn("`harness verify APP-7`", q["text"])
        self.assertEqual(len(self.w.store.list_questions()), 2)

    def test_a_look_that_cannot_be_had_loses_no_card(self):
        """`autopilot.look` is not in `live` yet, or Autopilot cannot be read: the next good poll tells where it stands."""
        for live in (LIVE, LIVE.replace(', "autopilot.look"', "")):
            with self.subTest(live):
                w = World(self, live=live)
                w.poll(2)
                g = w.ask()
                w.status(unapproved())
                w.poll()
                good = w.canned["status"]
                if live == LIVE:
                    w.say("status", out="x")
                w.tap(w.open()[0])
                self.assertEqual(w.open(), [])
                w.say("status", **good)
                w.poll()
                self.assertEqual((len(w.open()), w.goal(g)[0]), (1, "waiting_you"))

    def test_the_state_of_a_ticket_wins_over_an_older_look(self):
        """The trigger saw the ticket go on while the look, which read earlier, was still on its way."""
        self.w.status(unapproved())
        self.w.poll()
        q, = self.w.open()
        self.w.store.record(Event("you.tapped", {"ref": q["id"], "option": "1", "via": "telegram"}, source="telegram",
                                  actor="owner", ts=self.w.now))
        self.w.core.step(self.w.now)
        self.w.status(ticket("running"))
        self.w.triggers.poll(self.w.triggers.slots[0], self.w.now)
        self.w.core.step(self.w.now)
        self.w.status(unapproved())
        self.w.effects.process(self.w.now)
        self.w.status(ticket("running"))
        self.w.settle()
        self.w.poll(2)
        self.assertEqual(self.w.open(), [])

    def test_a_tap_that_answers_has_the_command_beside_it(self):
        self.w.status(blocked({**Q1, "means": "The finding stays open."}, happened="The run disputes V1-F1", repo="my-app",
                              command='harness owner-token APP-7 dismiss V1-F1 --note "<why>" && harness verify APP-7 --dismiss V1-F1'))
        self.w.poll()
        q, = self.w.open()
        shown = H.rich(q["text"])
        self.assertIn('<code>harness owner-token APP-7 dismiss V1-F1 --note "&lt;why&gt;" &amp;&amp; harness verify APP-7 --dismiss V1-F1</code>',
                      shown.replace("&quot;", '"'))
        self.assertIn("your own words in the place of", q["text"])
        self.assertEqual([(o["label"], o["effect"]) for o in q["options"]], [("Clear the wait", "The finding stays open.")])
        self.w.tap(q)
        self.assertEqual([c[3] for c in self.w.calls("answer")], ["aaa111"])

    def test_a_verification_is_said_once_and_quietly(self):
        n = len(self.w.sent)
        self.w.status(ticket("running", verifying={"since": SINCE}))
        self.w.poll(3)
        self.w.later(30)
        self.w.restart()
        self.w.poll(2)
        self.assertEqual(self.w.titles()[n:], ["APP-7 is being verified"])
        self.assertTrue(self.w.sent[-1]["quiet"])
        self.assertEqual(self.w.store.get_goal(self.g)["facts"]["verifying"], SINCE)
        self.w.status(ticket("running"))
        self.w.poll()
        self.assertIsNone(self.w.store.get_goal(self.g)["facts"].get("verifying"))
        self.w.status(ticket("running", verifying={"since": "2026-12-31T19:40:00+08:00"}))
        self.w.poll(2)
        self.assertEqual(self.w.titles()[n:], ["APP-7 is being verified"] * 2)

    def test_a_run_that_waits_while_it_is_verified_is_not_still_blocked(self):
        n = len(self.w.sent)
        self.w.status(blocked(verifying={"since": SINCE}))
        self.w.poll(2)
        self.w.later(30)
        self.assertEqual((self.w.titles()[n:], self.w.open()), (["APP-7 is being verified"], []))

    def test_after_the_owners_own_verification_the_old_words_bring_no_card(self):
        """Autopilot keeps its last pass's words until the next one, also when that Verification passed."""
        for passed in (True, False):
            with self.subTest(passed=passed):
                w = World(self)
                w.poll(2)
                g = w.ask()
                w.status(unapproved())
                w.poll()
                w.status(checked())
                w.poll(2)
                self.assertEqual((w.open(), w.goal(g)[0]), ([], "open"))
                w.status(unapproved())
                w.poll(8)
                self.assertEqual(w.open(), [])
                if passed:
                    w.status(ticket("delivered", pr=PR))
                    w.poll(2)
                    self.assertEqual((w.goal(g)[0], len(w.store.list_questions())), ("done", 1))
                else:
                    w.later(11)
                    self.assertEqual(len(w.open()), 1)

    def test_another_reason_after_a_verification_is_told_at_once(self):
        self.w.status(checked())
        self.w.poll()
        self.w.status(unapproved(happened="The Verifier did not pass the pull request: tests fail", command="harness verify APP-7"))
        self.w.poll()
        self.assertEqual(len(self.w.open()), 1)

    def test_what_a_new_autopilot_adds_is_no_news_of_an_old_ticket(self):
        w = World(self)
        w.poll(2)
        g = w.ask()
        w.status(ticket("failed", detail="x"))
        w.poll(2)
        self.assertEqual(w.goal(g)[0], "parked")
        n = len(w.sent)
        w.status(ticket("failed", detail="x", command="autopilot reset APP-7"))
        w.poll(3)
        self.assertEqual((w.titles()[n:], len(w.store.list_goals())), ([], 1))

    def test_a_command_that_cannot_be_shown_as_it_is_is_not_shown(self):
        for bad in ("harness `x`", "a\nb", "x" * 301, "harness\u202e verify"):
            with self.subTest(bad[:12]):
                w = World(self)
                w.poll(2)
                w.ask()
                w.status(unapproved(command=bad, happened=Outside.EVIL))
                w.poll()
                q, = w.open()
                self.assertIn("`autopilot status --json`", q["text"])
                self.assertNotIn(bad, q["text"])
                shown = H.rich(q["text"]).replace(f'<a href="{PR}">', "")
                for word in ("<a ", "<b>", "\u202e", "/stop_all", "@bot", "evil.example"):
                    self.assertNotIn(word, shown)


class OwnersChoice(unittest.TestCase):
    """The Forward-port and a blocking question of the run: the answer says which, or says it in the owner's words."""

    def setUp(self):
        self.w = World(self)
        self.w.poll(2)
        self.g = self.w.ask()
        self.w.status(ticket("running"))
        self.w.poll()

    def card(self, question, w=None, **more):
        w = w or self.w
        w.status(asks(question, **more))
        w.poll()                                            # at once, and not after ten minutes
        q, = w.open()
        return q

    def answers(self, w=None):
        return [c[1:] for c in (w or self.w).calls("answer")]

    def test_each_button_of_the_forward_port(self):
        for option in ("1", "2"):
            with self.subTest(option):
                w = World(self)
                w.poll(2)
                g = w.ask()
                q = self.card(PORT, w)
                self.assertEqual([(o["id"], o["label"], o["effect"]) for o in q["options"]],
                                 [(str(n), c["text"], c["means"]) for n, c in enumerate(PORT["choices"], 1)])
                self.assertEqual(w.goal(g), ("waiting_you", "following"))
                w.tap(q, option=option)
                self.assertEqual(self.answers(w), [["APP-7", "--question", "fff444", "--via", "roci", "--choice", option]])
                self.assertEqual(w.titles()[-1], "Your answer to APP-7 went through")
                w.poll(5)
                self.assertEqual((w.open(), w.titles()[-1]), ([], "Your answer to APP-7 went through"))

    def test_words_for_the_forward_port_wait_for_the_button(self):
        self.w.write(self.card(PORT), "main has\n no summary screen")
        self.assertEqual(self.answers(), [])
        q, = self.w.open()
        self.assertIn('"main has no summary screen"', q["text"])
        self.w.poll(3)
        self.assertEqual([x["id"] for x in self.w.open()], [q["id"]])
        self.w.tap(q)
        self.assertEqual(self.answers(), [["APP-7", "--question", "fff444", "--via", "roci", "--choice", "1",
                                           "--words=main has no summary screen"]])
        self.assertEqual(self.w.titles()[-1], "Your answer to APP-7 went through")

    def test_the_owners_earlier_answer_is_first_and_says_where(self):
        q = self.card(RELEASE)
        first, second = q["options"]
        self.assertEqual([o["label"].replace("\u2060", "") for o in q["options"]], ["release/1.4", "release/2.0"])
        self.assertEqual(first["effect"].replace("\u2060", ""), "Your own earlier answer, from " + RELEASE["choices"][0]["owner_said"])
        self.assertNotIn("effect", second)
        self.assertTrue(q["allow_text"])
        self.w.tap(q, option="2")
        self.assertEqual(self.answers(), [["APP-7", "--question", "eee555", "--via", "roci", "--choice", "2"]])

    def test_the_owners_own_words(self):
        for question in (RELEASE, OPEN_END):
            for said, sent in ((" release/3.0,\n please ", "release/3.0, please"), ("--gate stop", "--gate stop"), ("a `b` \u2014 c", "a `b` \u2014 c")):
                with self.subTest(said, choices="choices" in question):
                    w = World(self)
                    w.poll(2)
                    w.ask()
                    q = self.card(question, w)
                    w.restart()
                    w.write(q, said, via="board")
                    self.assertEqual(self.answers(w), [["APP-7", "--question", "eee555", "--via", "roci", "--words=" + sent]])
                    self.assertEqual(w.titles()[-1], "Your answer to APP-7 went through")

    def test_a_question_without_choices_has_no_button(self):
        q = self.card(OPEN_END)
        self.assertEqual((q["options"], q["allow_text"]), ([], True))
        self.assertEqual(self.w.goal(self.g)[0], "waiting_you")
        self.w.poll(3)
        self.assertEqual([x["id"] for x in self.w.open()], [q["id"]])

    def test_only_the_owners_own_answer_counts(self):
        """`cli` may be an agent, and an option beside words is what the front door read into them."""
        for question in (RELEASE, OPEN_END, PORT):
            with self.subTest(question["id"], choices="choices" in question):
                w = World(self)
                w.poll(2)
                w.ask()
                w.write(self.card(question, w), "the first", via="cli")
                w.write(w.open()[0], "the first", option="1")
                if question.get("choices"):
                    w.tap(w.open()[0], via="cli")
                self.assertEqual((self.answers(w), len(w.open())), ([], 1))
                self.assertIn("does not count", w.open()[0]["text"])
                self.assertEqual(w.open()[0]["text"].count("does not count"), 1)

    def test_an_answer_that_is_refused_is_told_and_asked_again(self):
        for question, said in ((PORT, "no such screen"), (OPEN_END, "release/3.0")):
            with self.subTest(question["id"]):
                w = World(self)
                w.poll(2)
                w.ask()
                w.say("answer", err="APP-7: not answered: x\n", code=1)
                w.write(self.card(question, w), said)
                if question is PORT:
                    w.tap(w.open()[0], option="2")
                self.assertEqual(w.titles()[-1], "Your answer to APP-7 was not taken")
                q, = w.open()
                w.say("answer", out="ok")
                if question is PORT:
                    self.assertIn(said, q["text"])
                    w.tap(q, option="2")
                else:
                    w.write(q, said)
                first, second = self.answers(w)
                self.assertEqual((first, first[-1]), (second, "--words=" + said))

    def test_another_question_takes_the_old_card_away(self):
        old = self.card(OPEN_END)
        new = self.card({**OPEN_END, "mark": "eee666", "id": "Q2", "text": "Which unit?"})
        self.assertNotEqual(old["id"], new["id"])
        self.w.write(old, "release/3.0")
        self.assertEqual(self.answers(), [])
        self.w.write(new, "cents")
        self.assertEqual([a[2] for a in self.answers()], ["eee666"])

    def test_words_that_beat_the_next_question_answer_their_own(self):
        """The core takes the reply in between: the card it was for is the old one, whatever is asked by now."""
        old = self.card(OPEN_END)
        self.w.status(asks({**OPEN_END, "mark": "eee666", "text": "Which unit?"}))
        self.w.now = ids.add_seconds(self.w.now, 30)
        self.w.triggers.poll(self.w.triggers.slots[0], self.w.now)
        self.w.write(old, "release/3.0")
        self.assertEqual([a[2] for a in self.answers()], ["eee555"])
        self.assertEqual(len(self.w.open()), 1)

    def test_words_beside_the_event_that_ends_the_goal_are_not_lost(self):
        q = self.card(RELEASE)
        self.w.write(q, "release/3.0", settle=False)
        self.w.store.record(Event("autopilot.ticket", {"ticket": "APP-7", "state": "delivered"}, goal=self.g,
                                  source="trigger:autopilot", ts=self.w.now, key="end"))
        self.w.settle()
        self.assertEqual([a[-1] for a in self.answers()], ["--words=release/3.0"])
        self.assertEqual(self.w.titles().count("Your tap on APP-7 was sent"), 1)

    def test_more_choices_than_a_card_has_buttons(self):
        q = self.card({**RELEASE, "choices": [{"text": f"branch {n}"} for n in range(1, 9)]})
        self.assertEqual([o["label"] for o in q["options"]], [f"branch {n}" for n in range(1, 7)])
        for rest in ("branch 7", "branch 8"):
            self.assertIn(rest, q["text"])

    def test_words_from_outside_stay_words(self):
        q = self.card({**RELEASE, "text": Outside.EVIL, "choices": [{"text": Outside.EVIL, "owner_said": Outside.EVIL}, {"text": "b"}]})
        for shown in (q["text"], q["options"][0]["label"], q["options"][0]["effect"]):
            for bad in ("<a ", "<code>id", "<b>", "\u202e", "/stop_all", "@bot", "evil.example"):
                self.assertNotIn(bad, H.rich(shown))

    def test_what_is_no_question_is_said_and_not_guessed(self):
        for bad in ({**RELEASE, "mark": ""}, {**RELEASE, "choices": [{}]}, {**RELEASE, "choices": [{"text": 7}]}, {**PORT, "choices": []}, "x"):
            with self.subTest(str(bad)[:60]):
                w = World(self)
                w.poll(2)
                w.ask()
                w.status(asks({**RELEASE}) | {"blocking_question": bad})
                w.poll(3)
                self.assertEqual((w.open(), w.titles()[-1]), ([], "Roci cannot follow Autopilot"))

    def test_an_answer_given_elsewhere_closes_the_card(self):
        self.card(RELEASE)
        n = len(self.w.sent)
        self.w.status(blocked(why=f"Q1: {RELEASE['text']}"))
        self.w.poll(3)
        self.assertEqual((self.w.open(), self.w.titles()[n:]), ([], []))

class NoLoop(unittest.TestCase):
    """A request that no `autopilot run` takes up, as Autopilot says it since 0.7.109."""
    WAITS, GOES = "APP-7 waits, and no Autopilot loop runs", "APP-7 waits for no loop any more"

    def setUp(self):
        self.w = World(self)
        self.w.poll(2)
        self.w.say("start", out="APP-7: asked for, and it waits: no `autopilot run` is looping\n")
        self.idle()
        self.g = self.w.ask()

    def idle(self, **more):
        self.w.status(requests=[request(waits_for_loop=True, **more)], looping=False)

    def loops(self, **more):
        self.w.status(requests=[request(**more)], looping=True)

    def test_it_is_told_once_and_aloud_with_the_command(self):
        self.w.poll(3)
        self.w.later(600)
        self.w.restart()
        self.w.poll(2)
        self.assertEqual(self.w.titles(), ["APP-7 waits at Autopilot", self.WAITS])
        self.assertFalse(self.w.sent[-1]["quiet"])
        self.assertIn(f"<code>python3 {self.w.dir}/standin.py run</code>", H.rich(self.w.sent[-1]["text"]))
        self.assertEqual(self.w.goal(self.g), ("open", "following"))

    def test_a_loop_that_starts_ends_it_quietly(self):
        for taken in (True, False):                         # whether a poll saw the request while the loop ran
            with self.subTest(taken=taken):
                self.setUp()
                self.w.poll()
                n = len(self.w.sent)
                if not taken:
                    self.loops()
                    self.w.poll(2)
                self.w.status(ticket("running"), looping=True)
                self.w.poll(3)
                self.assertEqual(self.w.titles()[n:], [self.GOES])
                self.assertTrue(self.w.sent[-1]["quiet"])
                self.w.status(ticket("delivered", pr=PR), looping=True)
                self.w.poll()
                self.assertEqual(self.w.goal(self.g), ("done", "end.done"))

    def test_it_is_told_again_only_after_a_loop_ran(self):
        self.w.poll()
        n = len(self.w.sent)
        self.w.resume(self.g)                               # another round of the same goal
        self.idle(waits_for="paused")
        self.w.poll(2)
        self.assertEqual(self.w.titles()[n:], ["APP-7 waits at Autopilot", "APP-7 still waits"])      # as before
        self.loops(waits_for="paused")
        self.w.poll(2)
        self.idle(waits_for="paused")
        self.w.poll(2)
        self.assertEqual(self.w.titles()[n + 2:], [self.GOES, self.WAITS])
        self.assertIn("paused", self.w.sent[-2]["text"])

    def test_a_request_that_ends_while_no_loop_runs_says_only_why(self):
        self.w.poll()
        n = len(self.w.sent)
        self.w.status(refusals=[{"id": "APP-7", "reasons": ["last-edit-not-owner"]}], looping=False)
        self.w.poll()
        self.assertEqual((self.w.goal(self.g)[0], self.w.titles()[n:]), ("parked", []))
        self.idle()
        self.w.resume(self.g)
        self.w.poll(2)
        self.assertNotIn(self.WAITS, self.w.titles()[n:])   # no loop ran in between

    def test_each_goal_has_its_own(self):
        self.w.ask("APP-8")
        self.w.status(requests=[request(t, waits_for_loop=True) for t in ("APP-7", "APP-8", "APP-9")], looping=False)
        self.w.poll(3)
        self.assertEqual([t for t in self.w.titles() if "no Autopilot loop" in t], [self.WAITS, self.WAITS.replace("7", "8")])
        self.assertEqual(len(self.w.store.list_goals()), 2)             # nobody asked Roci for APP-9

    def test_an_autopilot_that_does_not_say_it_gives_what_it_gave(self):
        w = World(self)
        w.poll(2)
        w.say("start", out="APP-7: asked for, and it waits: no `autopilot run` is looping\n")
        w.status(requests=[request()])
        g = w.ask()
        w.poll(3)
        w.status(ticket("running"))
        w.poll(2)
        self.assertEqual((w.titles(), w.goal(g)), (["APP-7 waits at Autopilot"], ("open", "following")))

class ByItself(unittest.TestCase):
    def setUp(self):
        self.w = World(self)
        self.w.poll(2)

    def test_it_gets_one_goal_that_never_starts(self):
        self.w.status(ticket("running"))
        self.w.poll(3)
        g, = self.w.by_itself()
        self.w.status(blocked(Q1))
        self.w.poll(2)
        self.w.tap(self.w.open()[0])
        self.w.status(ticket("failed", detail="x"))
        self.w.poll(2)
        self.assertEqual(self.w.goal(g["id"])[0], "parked")
        self.w.resume(g["id"])                              # still failed, so it says so and parks again
        self.w.poll(2)
        self.assertEqual(self.w.goal(g["id"])[0], "parked")
        self.assertEqual(len(self.w.store.list_goals()), 1)
        self.assertEqual(self.w.calls("start"), [])
        self.assertEqual(self.w.titles().count("Autopilot works on APP-7"), 1)

    def test_the_owner_asks_at_the_same_moment(self):
        self.w.status(ticket("running"))
        slot, = self.w.triggers.slots
        self.w.triggers.poll(slot, self.w.now)              # the event is there, the row has not run
        g = self.w.ask()
        self.w.poll(3)
        self.assertEqual([x["id"] for x in self.w.store.list_goals()], [g])

    def test_the_owner_asks_a_moment_later(self):
        self.w.status(blocked(Q1))
        self.w.poll(3)
        old, = self.w.by_itself()
        g = self.w.ask()
        self.w.poll(3)
        self.assertEqual(self.w.goal(old["id"]), ("done", "end.done"))
        self.assertEqual(self.w.goal(g)[0], "waiting_you")
        self.assertEqual([q["goal"] for q in self.w.open()], [g])

    def test_asked_twice(self):
        a, b = self.w.ask(), self.w.ask("app-7")
        self.w.status(ticket("running"))
        self.w.poll(3)
        self.assertEqual((self.w.goal(a)[0], self.w.goal(b)[0]), ("open", "done"))
        self.assertIn(f"{a} follows it", self.w.sent[-1]["text"])

    def test_a_first_poll_does_not_flood(self):
        w = World(self)
        w.status(*[ticket("delivered", f"APP-{i}") for i in range(40)], ticket("blocked", "APP-50", detail="APP-50 needs you: x"))
        w.poll(5)
        self.assertEqual(w.titles(), ["Tickets at Autopilot are blocked"])
        self.assertIn("APP-50", w.sent[0]["text"])
        w.status(ticket("running", "APP-50"))
        w.poll(2)
        self.assertEqual(len(w.goals("autopilot-ticket")), 1)

    def test_a_state_that_is_no_news_makes_no_goal(self):
        self.w.status(ticket("cleaned", "APP-1"), ticket("adopted", "APP-2"), ticket("cleaning", "APP-3"),
                      requests=[{"id": "APP-4", "asked_at": "x"}], refusals=[{"id": "APP-5", "reasons": ["no-label"]}])
        self.w.poll(3)
        self.assertEqual(self.w.store.list_goals(), [])

    def test_a_tap_while_paused_waits_for_the_resume(self):
        self.w.status(blocked(Q1))
        self.w.poll(2)
        self.w.store.record(Event("core.paused", {"scope": "autopilot"}, source="cli", actor="owner", ts=self.w.now))
        self.w.tap(self.w.open()[0])
        self.assertEqual(self.w.calls("answer"), [])
        self.w.store.record(Event("core.resumed", {"scope": "autopilot"}, source="cli", actor="owner", ts=self.w.now))
        self.w.settle()
        self.assertEqual(len(self.w.calls("answer")), 1)

    def test_paused_asks_nothing_and_comes_back_quietly(self):
        self.w.store.record(Event("core.paused", {"scope": "autopilot"}, source="cli", actor="owner", ts=self.w.now))
        n = len(self.w.calls())
        self.w.status(*[ticket("delivered", f"APP-{i}") for i in range(40)])
        self.w.poll(3)
        self.assertEqual(len(self.w.calls()), n)
        self.w.now = ids.add_seconds(self.w.now, 21 * 86400)
        self.w.store.record(Event("core.resumed", {"scope": "autopilot"}, source="cli", actor="owner", ts=self.w.now))
        self.w.poll(3)
        self.assertEqual(self.w.sent, [])


class Broken(unittest.TestCase):
    CASES = {"too old": dict(err="usage: autopilot.py\nautopilot.py: error: unrecognized arguments: --json\n", code=2),
             "no json": dict(out="ticket  repo  status\n"), "empty": dict(out=""),
             "version": dict(out='{"version": 2, "tickets": [], "refusals": []}'),
             "true is no version": dict(out='{"version": true, "tickets": [], "refusals": []}'),
             "form": dict(out='{"version": 1, "tickets": [{"id": "APP-7"}], "refusals": []}'),
             "unreadable": dict(err="Ledger cannot be read", code=1)}

    def test_one_message_and_nothing_else(self):
        for name, canned in self.CASES.items():
            with self.subTest(name):
                w = World(self)
                w.poll(2)
                g = w.ask()
                n = len(w.sent)
                w.say("status", **canned)
                w.poll(3)
                w.restart()
                w.poll(3)
                self.assertEqual(w.titles()[n:], ["Roci cannot follow Autopilot"])
                self.assertEqual(w.goal(g), ("open", "following"))      # neither gone nor refused
                w.status(ticket("running"))
                w.poll(6)
                self.assertEqual(w.titles()[n + 1:], ["Roci follows Autopilot again"])

    def test_one_good_poll_between_bad_ones_is_no_recovery(self):
        w = World(self)
        w.poll(2)
        good = w.canned["status"]
        for _ in range(4):
            w.say("status", out="x")
            w.poll(2)
            w.say("status", **good)
            w.poll()
        self.assertEqual(w.titles(), ["Roci cannot follow Autopilot"])

    def test_missing(self):
        w = World(self)
        w.poll(2)
        os.rename(os.path.join(w.dir, "standin.py"), os.path.join(w.dir, "gone.py"))
        w.poll(5)
        self.assertEqual(w.titles(), ["Roci cannot follow Autopilot"])
        self.assertIn(f"{w.dir}/standin.py", w.sent[0]["text"])
        g = w.ask()
        self.assertEqual(w.goal(g)[0], "parked")
        self.assertIn("could not be used", w.reason(g))

    def test_a_start_that_an_old_checkout_does_not_know_is_no_refusal(self):
        for canned in (dict(err="usage: …\nerror: invalid choice: 'start'\n", code=2),
                       dict(err="Traceback (most recent call last):\n  boom\n", code=1)):
            w = World(self)
            w.poll(2)
            w.say("start", **canned)
            g = w.ask()
            self.assertEqual(w.goal(g)[0], "parked")
            self.assertIn("could not be used", w.reason(g))
            self.assertNotIn("will not build", w.reason(g))

    def test_a_command_has_a_time_limit(self):
        w = World(self)
        w.poll(2)
        w.say("start", sleep=5)
        w.say("status", sleep=5)
        mod = sys.modules[type(w.triggers.slots[0].instance).__module__]
        with mock.patch.object(mod, "STATUS_S", 0.2):
            w.poll(2)
        self.assertIn("did not finish", w.sent[0]["text"])
        start = w.registry.load_class("adapters.autopilot.AutopilotStart", "autopilot")
        with mock.patch.object(sys.modules[start.__module__].call, "__defaults__", None), \
                mock.patch.dict(sys.modules[start.__module__].call.__kwdefaults__, {"timeout": 0.2}):
            w.effects.register_effect("autopilot.start", start())
            g = w.ask()
            self.assertEqual(w.goal(g), ("open", "asking"))
            for _ in range(4):
                w.now = ids.add_seconds(w.now, 300)
                w.settle()
        self.assertEqual(w.goal(g)[0], "parked")
        self.assertEqual(len(w.calls("start")), 4)

    def test_an_agent_environment_is_told_once_before_a_tap(self):
        w = World(self)
        for name in NAMES:
            os.environ[name] = "1"
        w.poll(3)
        w.restart()
        w.poll(3)
        self.assertEqual(w.titles(), ["Taps for Autopilot will be refused"])
        self.assertIn("CLAUDECODE", w.sent[0]["text"])
        with open(os.path.join(w.dir, "calls.jsonl"), encoding="utf-8") as f:
            self.assertLessEqual(set(NAMES), set(json.loads(f.readline())["env"]))    # it is passed on as it is


class Outside(unittest.TestCase):
    EVIL = "evil.example/y `id` **now** {goal.id} $(touch x); [a](https://evil.example/x) /stop_all @bot <b>\nsecond\u202e line"

    def test_words_from_outside_stay_words(self):
        w = World(self)
        w.poll(2)
        g = w.ask()
        w.status(ticket("blocked", detail=self.EVIL, pr="javascript:alert(1)", title=self.EVIL,
                        question={"mark": "$(touch x)", "label": self.EVIL}))
        w.poll()
        q, = w.open()
        shown = H.rich(q["text"])
        for bad in ("<a ", "<code>id", "<b>", "\u202e", "/stop_all", "@bot", "evil.example"):
            self.assertNotIn(bad, shown)
        self.assertIn("{goal.id} $(touch x);", shown.replace("\u2060", ""))
        w.tap(q)
        self.assertEqual(w.calls("answer")[0][3], "$(touch x)")
        self.assertNotIn("x", os.listdir(w.dir))
        w.status(ticket("blocked", detail=self.EVIL, pr="javascript:alert(1)"))
        w.poll()
        self.assertEqual(w.sent[-1]["links"], [])
        self.assertNotIn("<a ", H.rich(w.sent[-1]["text"]))
        w.status(ticket("failed", detail=self.EVIL))
        w.poll()
        self.assertNotIn("<a ", H.rich(w.reason(g)))

    def test_error_words_of_autopilot_stay_words(self):
        w = World(self)
        w.poll(2)
        w.say("status", err=self.EVIL, code=1)
        w.poll(3)
        shown = H.rich(w.sent[0]["text"])
        for bad in ("<a ", "<code>id", "<b>", "\u202e", "/stop_all", "@bot", "evil.example"):
            self.assertNotIn(bad, shown)
        self.assertIn("<code>autopilot status --json</code>", shown)

    def test_a_link_to_the_pr_stays(self):
        w = World(self)
        w.poll(2)
        w.ask()
        w.status(blocked(Q1, pr=PR))
        w.poll()
        self.assertIn(f'<a href="{PR}">', H.rich(w.open()[0]["text"]))

    def test_a_ticket_id_is_never_an_option(self):
        w = World(self)
        w.poll(2)
        for bad in ("--help", "APP-7 --x", "`x`", "", "7; rm"):
            g = w.ask(bad)
            self.assertEqual(w.goal(g)[0], "parked", bad)
            self.assertIn("is no ticket id", w.reason(g))
        self.assertEqual(w.calls("start"), [])

    def test_the_pack_opens_no_file_of_autopilot(self):
        """But the one result.json that its status names, which `result.py` reads. `investigate.py` opens the diagnosis of the
        pack `bug` and the evidence folder it makes itself."""
        for name in ("hooks.py", "adapters/autopilot.py", "adapters/investigate.py", "adapters/result.py"):
            with open(os.path.join(PACK, name), encoding="utf-8") as f:
                text = f.read()
            for word in ("read_text", "ledger.json", "HARNESS_HOME", ".harness", "listdir", "glob",
                         *(["open("] if name in ("hooks.py", "adapters/autopilot.py") else [])):
                self.assertNotIn(word, text)


class Simulated(unittest.TestCase):
    def test_every_scenario_of_the_pack(self):
        results = run_pack_tests(PACK, extra_packs=[CORE_PACK])
        self.assertGreaterEqual(len(results), 30)
        for r in results:
            with self.subTest(r.name):
                self.assertTrue(r.ok, "\n".join(r.failures))
