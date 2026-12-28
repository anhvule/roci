"""The line Roci queues when it closes a dialog whose card was answered in Roci (`Runner._dialog_close`), with
the runner and the core step together: it is typed once into the session that had the dialog, and never into
another one. When that session can no longer take it, it is withdrawn, the words behind it go on, and the
owner is told nothing: the answer on the card is the workflow's, which has it."""

import unittest

from roci import talk
from roci.backends.base import BackendError
from roci.engine.core import Core

from .test_answer_undelivered import UndeliveredCase
from .test_dialogs import OPTS, Cards, result_card
from .test_talk_runner import CLAUDE_ID, WORDS
from .test_typing_outcome import SENT, Stopped

KINDS = ("result", "choice")
QUEUED = "session.input.queued"


class LineCase(UndeliveredCase):
    def setUp(self):
        super().setUp()
        self.install()

    def install(self):
        self.cards = Cards(self.registry.worker("agent"))
        self.runner.adapters["agent"] = self.cards

    def restart(self):
        super().restart()
        self.install()

    # --- how a line comes to be queued -------------------------------------------------

    def result(self, j, kind, verdict="failed"):
        """The job's result, and what its card waits on in Roci: a tap effect, or the workflow's question."""
        body = {"verdict": verdict, "summary": "one ticket"}
        if kind == "choice":
            body["choice"] = {"options": OPTS}
        self.record("job.result", body, job=j, actor="worker:agent")
        self.record("goal.state", {"state": "parked", "reason": "test"}, goal=self.g)   # no next step here
        if kind == "result":
            return self.record("effect.requested", {"kind": "linear.create", "policy": "tap"}, goal=self.g).body["effect"]
        q = self.record("question.asked", {"text": "Which option?", "options": OPTS}, goal=self.g,
                        key=f"{self.g}:choose:ask:2").question
        self.record("question.routed", {"to": "you"}, question=q)
        return q

    def dialog(self, j, kind):
        """The job's session shows the card as a dialog and is blocked on it."""
        card = result_card() if kind == "result" else {**result_card(), "kind": "choice", "key": f"{self.g}:choose:ask:"}
        self.clock.advance(1)
        self.cards.cards = [{**card, "since": self.clock()}]
        self.at_rest(j, 0, "blocked")
        self.tick(5)

    def answer(self, kind, ref):
        """The owner answers the card in Roci."""
        if kind == "result":
            self.record("you.tapped", {"ref": ref, "option": "send", "via": "telegram"})
            self.record("effect.sent", {"effect": ref, "result": {}}, goal=self.g)
        else:
            self.record("you.tapped", {"ref": ref, "option": "B", "via": "board"})

    def over(self, kind="result", verdict="failed", esc=True):
        """The job reported its result with the dialog open. The card is answered in Roci; the runner closes
        the dialog and queues the line. Nothing is typed into a failed job, so the line waits there. Without
        `esc` the key fails, so the agent of a done job stays blocked and its line waits too."""
        self.g, j, _ = self.started()
        return self.answered(j, kind, verdict, esc)

    def answered(self, j, kind="result", verdict="failed", esc=True):
        self.dialog(j, kind)
        ref = self.result(j, kind, verdict)
        self.tick(5)
        self.answer(kind, ref)
        if not esc:
            self.backend.keys = self.no_keys
        self.tick(5)
        self.cards.cards = []
        return j

    def no_keys(self, *a, **kw):
        raise BackendError("no answer", "timeout")

    def second(self, kind="result", closing=True):
        """The dialog is open in the second attempt, and the result of the first settles its card. The job is
        running, so it can be lost. With `closing` the runner has closed the dialog and queued the line."""
        self.g, j, _ = self.started()
        ref = self.result(j, kind)
        self.retry(j)
        self.dialog(j, kind)
        self.answer(kind, ref)
        if closing:
            self.tick(5)
            self.cards.cards = []
        return j

    def retry(self, j, attempt=2, lost=False):
        """The job is started again: a new session, with no dialog."""
        if lost:
            self.assertIsNone(self.record("job.lost", {"reason": "lease"}, job=j).rejected)
        self.record("goal.state", {"state": "open", "reason": "test"}, goal=self.g)
        self.assertIsNone(self.record("job.retry", {"attempt": attempt}, job=j).rejected)
        self.tick(5)
        self.record("goal.state", {"state": "parked", "reason": "test"}, goal=self.g)
        self.assertEqual(int(self.session(j)["attempt"]), attempt, self.logs[-3:])

    # --- what is looked at ----------------------------------------------------------------

    def line(self, j):
        """The line that waits for job `j`: its inbox items from Roci."""
        return [i for i in self.store.inbox(job=j) if i["sender"] == "roci"]

    def lines(self):
        """Every try to type such a line, into any terminal."""
        return [t for t in self.tried if "Roci handles this result" in t or t.startswith("Roci: the card")]

    def keys(self):
        return [c for c in self.backend.calls if c[0] == "keys"]

    def typed_into(self, j):
        return [t for t in self.t(j).sent if "Roci handles this result" in t or t.startswith("Roci: the card")]

    def dropped(self, typed=0):
        """The line is typed `typed` times in all and waits nowhere, also after both programs started again.
        The owner is told nothing."""
        self.passes()
        self.restart()
        self.new_core()
        self.passes()
        self.assertEqual(len(self.lines()), typed, self.lines())
        self.assertEqual([i for i in self.store.inbox() if i["sender"] == "roci"], [])
        self.assertEqual([e["payload"]["text"] for e in self.store.list_effects(kind="telegram.send")], [])


class QueuedTest(LineCase):
    def test_the_line_is_queued_for_the_session_that_had_the_dialog(self):
        for kind, text in (("result", "Roci: the card ask-result.json was answered outside this terminal"),
                           ("choice", "Owner chose B: v2\nRoci handles this result.")):
            with self.subTest(kind=kind):
                self.setUp()
                j = self.over(kind)
                [item] = self.line(j)
                ev = self.store.get_event(item["seq"])
                self.assertEqual((ev.key, ev.body["from"]), (f"dialog:{j}:ask-result.json:closed", "roci"))
                self.assertTrue(item["text"].startswith(text), item["text"])
                self.assertEqual(self.lines(), [], "nothing is typed into a failed job")


class RetryTest(LineCase):
    def test_a_retry_before_the_core_step_does_not_type_it(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                self.setUp()
                j = self.over(kind)
                self.retry(j)
                self.at_rest(j, 1)
                self.tick(2)
                self.tick(2)
                self.assertEqual(self.typed_into(j), [], "the new session had no dialog")
                self.dropped()

    def test_a_retry_after_the_core_step_does_not_type_it(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                self.setUp()
                j = self.over(kind)
                self.core.step(self.clock())
                self.assertEqual(self.line(j), [], "a failed job is never typed into: withdrawn at once")
                self.retry(j)
                self.at_rest(j, 1)
                self.dropped()

    def test_the_core_step_between_the_retry_and_the_new_session(self):
        j = self.over()
        self.record("job.retry", {"attempt": 2}, job=j)
        self.core.step(self.clock())
        self.assertEqual(self.line(j), [])
        self.dropped()

    def test_a_lost_job_that_is_started_again(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                self.setUp()
                j = self.second(kind)
                self.assertEqual((self.store.get_job(j)["state"], len(self.line(j))), ("running", 1))
                self.retry(j, 3, lost=True)
                self.at_rest(j, 1)
                self.tick(2)
                self.tick(2)
                self.assertEqual(self.typed_into(j), [])
                self.dropped()

    def test_a_second_retry(self):
        j = self.over()
        self.retry(j)
        self.retry(j, 3, lost=True)
        self.at_rest(j, 1)
        self.dropped()

    def test_words_behind_the_line_are_typed(self):
        for core_first in (False, True):
            with self.subTest(core_first=core_first):
                self.setUp()
                j = self.over()
                self.queue(j)
                self.retry(j)
                if core_first:
                    self.core.step(self.clock())
                self.at_rest(j, 1)
                self.tick(2)
                self.assertEqual(self.t(j).sent, [WORDS], "his words wait for the retry; the line does not go first")
                self.dropped()

    def test_a_line_from_before_the_update(self):
        """Nothing in the line says which session it was for: that is read from the events around it."""
        j = self.over()
        self.restart()
        self.new_core()
        self.retry(j)
        self.at_rest(j, 1)
        self.dropped()


class StaysTest(LineCase):
    """In the session that had the dialog it is typed once, as on main."""

    def test_an_active_job_gets_it_once(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                self.setUp()
                j = self.second(kind)
                self.core.step(self.clock())
                self.tick(2)
                self.assertEqual(len(self.typed_into(j)), 1)
                self.dropped(typed=1)

    def test_a_done_job_with_an_open_session_gets_it_once(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                self.setUp()
                j = self.over(kind, "ok")
                self.assertEqual(self.store.get_job(j)["state"], "done")
                self.core.step(self.clock())
                self.tick(2)
                self.tick(2)
                self.assertEqual(len(self.typed_into(j)), 1)
                self.dropped(typed=1)

    def test_it_waits_while_the_agent_of_its_session_is_busy(self):
        j = self.second()
        self.at_rest(j, 1, "working")
        self.passes()
        self.assertEqual((len(self.line(j)), self.lines()), (1, []), "it only waits: not withdrawn")
        self.at_rest(j, 2)
        self.tick(2)
        self.dropped(typed=1)

    def test_a_done_job_whose_agent_is_still_blocked_keeps_it_until_he_closes_the_dialog(self):
        j = self.over("choice", "ok", esc=False)
        self.passes()
        self.assertEqual((len(self.line(j)), self.lines()), (1, []), "its session is open: it only waits")
        self.cards.cards = []
        self.at_rest(j, 1)
        self.tick(2)
        self.assertEqual(len(self.typed_into(j)), 1)
        self.dropped(typed=1)

    def test_a_core_without_a_runner_leaves_it(self):
        """The pack simulator and `roci replay` build the core like this."""
        j = self.over()
        Core(self.store, self.registry, strict=True, keep_sessions=False).step(self.clock())
        self.assertEqual(len(self.line(j)), 1)


class OverTest(LineCase):
    """Its session can never take it: it is withdrawn, and nobody is told."""

    def test_a_failed_job_that_is_not_started_again(self):
        self.over()
        self.dropped()

    def test_a_lost_job_that_is_not_started_again(self):
        j = self.second()
        self.record("job.lost", {"reason": "lease"}, job=j)
        self.dropped()

    def test_a_cancelled_job(self):
        j = self.second()
        self.record("job.cancelled", {"reason": "stop"}, job=j)
        self.dropped()

    def test_a_done_job_whose_session_closed_first(self):
        j = self.over("choice", "ok", esc=False)
        self.assertEqual((self.store.get_job(j)["state"], len(self.line(j))), ("done", 1))
        self.close(j)
        self.dropped()

    def test_a_done_job_whose_session_fell_asleep_starts_no_talk_job_for_it(self):
        """The rehome pass sends workflow input of a sleeping done job on to the goal's next session."""
        j = self.over("choice", "ok", esc=False)
        s = self.session(j)
        self.core.step(self.clock())
        self.record("session.slept", {"session": s["id"], "job": j, "wake": "fresh", "after_min": 10}, job=j)
        self.record("session.closed", {"session": s["id"], "reason": "sleep"}, job=j)
        self.core.step(self.clock())
        self.assertEqual(self.line(j), [])
        self.assertEqual([x["id"] for x in self.store.list_jobs(goal=self.g) if x["mode"] == "talk"], [],
                         "no talk job was started for it")
        self.assertEqual(len(self.store.events(type=QUEUED)), 1, "and it was not queued anywhere else")

    def test_a_job_that_is_lost_and_started_again_within_one_core_step(self):
        """The line is withdrawn in that same step, before any runner can start the new session."""
        j = self.second()
        self.at_rest(j, 1, "working")
        self.core.step(self.clock())
        self.assertEqual(len(self.line(j)), 1)
        sweep, done = self.core.sweep, []

        def lost_and_retried(now):
            if not done:
                done.append(self.record("job.lost", {"reason": "lease"}, job=j))
                self.record("job.retry", {"attempt": 3}, job=j)
            return sweep(now)
        self.core.sweep = lost_and_retried
        self.core.step(self.clock())
        self.assertEqual((self.store.get_job(j)["attempt"], self.line(j)), (3, []))

    def test_a_line_whose_session_is_not_known(self):
        self.g = self.goal()
        j = self.job(self.g)
        self.record(QUEUED, {"job": j, "from": "roci", "text": "Roci: the card x"}, job=j,
                    key=f"dialog:{j}:ask-result.json:closed")
        self.core.step(self.clock())
        self.assertEqual(self.line(j), [])
        self.assertEqual(self.store.list_effects(kind="telegram.send"), [])

    def test_a_newer_session_of_the_same_attempt(self):
        """The runner starts one session per attempt. If a job ever gets a second one, the line is not for it."""
        j = self.second()
        self.at_rest(j, 1, "working")
        first = self.store.events(job=j, type="session.started")[-1]
        self.record("session.started", {**first.body, "session": None, "terminal_name": "another"}, job=j)
        self.assertEqual(len(self.store.list_sessions(job=j)), 3)
        self.core.step(self.clock())
        self.assertEqual(self.line(j), [])

    def test_the_goal_is_over(self):
        j = self.over()
        self.record("goal.state", {"state": "dropped", "reason": "stop"}, goal=self.g)
        self.dropped()
        self.assertEqual(self.line(j), [])


class BrokenTest(LineCase):
    def stop_at_esc(self):
        keys = self.backend.keys

        def die(*a, **kw):
            self.backend.keys = keys
            raise Stopped
        self.backend.keys = die

    def test_a_stop_between_the_line_and_esc_and_then_a_retry(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                self.setUp()
                j = self.second(kind, closing=False)
                self.stop_at_esc()
                self.stopped(5)
                self.assertEqual((len(self.line(j)), self.keys()), (1, []), "queued, and esc was not pressed")
                self.restart()
                self.cards.cards = []
                self.retry(j, 3, lost=True)
                self.at_rest(j, 1)
                self.tick(2)
                self.assertEqual(self.typed_into(j), [])
                self.dropped()

    def test_a_stop_between_the_line_and_esc_and_he_closes_the_dialog_himself(self):
        j = self.second(closing=False)
        self.stop_at_esc()
        self.stopped(5)
        self.restart()
        self.core.step(self.clock())
        self.tick(5)
        self.assertEqual((len(self.line(j)), self.lines()), (1, []), "the agent is still blocked: it waits")
        self.cards.cards = []
        self.at_rest(j, 1)
        self.tick(2)
        self.assertEqual(len(self.typed_into(j)), 1)
        self.dropped(typed=1)

    def test_a_lost_reply_to_the_line_and_then_a_retry(self):
        j = self.second(closing=False)
        back = self.refuse(QUEUED, answer_lost=True)
        self.down_tick(5)
        back()
        self.assertEqual((len(self.line(j)), self.keys()), (1, []), "stored, and the runner does not know it")
        self.tick(5)
        self.cards.cards = []
        self.retry(j, 3, lost=True)
        self.at_rest(j, 1)
        self.tick(2)
        self.assertEqual(self.typed_into(j), [])
        self.dropped()

    def test_a_lost_reply_when_it_is_about_to_be_typed_and_then_a_retry(self):
        """Ticket 19 queues such a line again. The copy is the same line."""
        j = self.second()
        back = self.refuse(SENT, answer_lost=True)
        self.tick(2)
        back()
        [again] = self.line(j)
        self.assertRegex(self.store.get_event(again["seq"]).key, r"^inbox:\d+:again$")
        self.at_rest(j, 1, "working")
        self.tick(2)
        self.retry(j, 3, lost=True)
        self.at_rest(j, 1)
        self.tick(2)
        self.assertEqual(self.lines(), [])
        self.dropped()

    def test_a_copy_that_was_queued_again_is_typed_once_in_its_session(self):
        j = self.second()
        back = self.refuse(SENT, answer_lost=True)
        self.tick(2)
        back()
        self.core.step(self.clock())
        self.tick(2)
        self.tick(2)
        self.assertEqual(len(self.typed_into(j)), 1)
        self.dropped(typed=1)

    def moved(self):
        """A copy of the line on the goal's talk job, whose session is older than the line and busy."""
        self.g, j, _ = self.started()
        other = self.talk(self.g, resume={"agent": "claude", "id": CLAUDE_ID, "cwd": self.tmp}, text=None)
        self.tick(2)
        self.at_rest(other, 0, "working")
        self.answered(j, "choice", "ok", esc=False)
        [item] = self.line(j)
        self.close(j)
        self.record("session.input.withdrawn", {"job": j, "input_seq": item["seq"], "reason": "moved"}, job=j)
        self.record(QUEUED, {"job": other, "text": item["text"], "from": "roci", "rehomed_from": item["seq"]},
                    job=other, key=f"rehome:{item['seq']}:queued")
        return other

    def test_a_copy_that_moved_to_another_job_is_not_typed(self):
        other = self.moved()
        self.at_rest(other, 1)
        self.tick(2)
        self.tick(2)
        self.assertEqual(self.lines(), [])
        self.dropped()

    def test_a_copy_that_moved_to_another_job_is_withdrawn_by_the_core(self):
        other = self.moved()
        self.core.step(self.clock())
        self.assertEqual(self.line(other), [])

    def test_the_core_does_not_take_the_runners_withdrawal(self):
        """The line is left out all the same, and the words behind it go on."""
        j = self.over()
        self.queue(j)
        back = self.refuse("session.input.withdrawn")
        self.retry(j)
        self.at_rest(j, 1)
        self.tick(2)
        self.assertEqual((self.t(j).sent, len(self.line(j))), ([WORDS], 1))
        back()
        self.dropped()


class VersionsTest(LineCase):
    def test_an_older_runner_with_this_core(self):
        """It would type the line; the core withdraws it in the step that sees the retry."""
        for kind in KINDS:
            with self.subTest(kind=kind):
                self.setUp()
                j = self.over(kind)
                self.runner._without_other_sessions_lines = lambda job, pending, *a: pending
                self.retry(j)
                self.core.step(self.clock())
                self.at_rest(j, 1)
                self.tick(2)
                self.tick(2)
                self.assertEqual((self.lines(), self.line(j)), ([], []))

    def test_this_runner_with_an_older_core(self):
        """No core step looks at it: the runner does not type it, and withdraws it itself."""
        j = self.over()
        self.queue(j)
        self.retry(j)
        self.at_rest(j, 1)
        for _ in range(3):
            self.tick(61)
        self.assertEqual(([t for t in self.tried if t == WORDS], self.lines(), self.line(j)), ([WORDS], [], []))


class WithTicket17Test(LineCase):
    def test_an_answer_to_a_workers_own_question_is_told_once_and_the_line_is_not_typed(self):
        """A choice card whose question the worker asked itself: his answer is ticket 17's to tell, once."""
        self.g, j, _ = self.started()
        self.dialog(j, "choice")
        self.record("job.result", {"verdict": "failed", "summary": "x", "choice": {"options": OPTS}}, job=j,
                    actor="worker:agent")
        self.record("goal.state", {"state": "parked", "reason": "test"}, goal=self.g)
        q = self.record("question.asked", {"text": "Which option?", "options": OPTS}, job=j, actor="worker:agent",
                        key=f"{self.g}:choose:ask:2").question
        self.record("question.routed", {"to": "you"}, question=q)
        self.tick(5)
        self.answer("choice", q)
        self.tick(5)
        self.cards.cards = []
        self.assertEqual(len(self.line(j)), 1)
        self.retry(j)
        self.at_rest(j, 1)
        self.passes()
        self.restart()
        self.new_core()
        self.passes()
        told = [e["payload"]["text"] for e in self.store.list_effects(kind="telegram.send")]
        self.assertEqual(len(told), 1, told)
        self.assertIn(f"your answer to {q} did not reach the agent", told[0])
        self.assertEqual((self.lines(), self.line(j)), ([], []))


class LineOfTest(unittest.TestCase):
    """`talk.closed_dialog_line` and `talk.session_before`, the two pure parts."""

    EVENTS = {
        10: ("dialog:J-1:ask.json:closed", {"from": "roci", "text": "x"}),
        11: ("inbox:10:again", {"from": "roci", "text": "x", "order": 10}),
        12: ("rehome:11:queued", {"from": "roci", "text": "x", "rehomed_from": 11}),
        20: ("q:1", {"from": "owner", "text": "dialog closed"}),
        21: ("dialog:J-1:ask.json:closed", {"from": "owner", "text": "x"}),
        22: ("J-1:note", {"from": "roci", "text": "x"}),
        23: ("inbox:23:again", {"from": "roci", "text": "x", "order": 23}),
    }

    def test_the_line_and_its_copies(self):
        got = {n: talk.closed_dialog_line(self.EVENTS.get, n) for n in (*self.EVENTS, 99)}
        self.assertEqual(got, {10: 10, 11: 10, 12: 10, 20: None, 21: None, 22: None, 23: None, 99: None})

    def test_the_newest_session_started_before_it(self):
        started = [(5, "S-1"), (30, "S-2"), (40, "S-3")]
        self.assertEqual([talk.session_before(started, n) for n in (4, 6, 30, 31, 50)],
                         [None, "S-1", "S-1", "S-2", "S-3"])


if __name__ == "__main__":
    unittest.main()
