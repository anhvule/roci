"""What the runner logs or notes once about a job (`Runner._forget_gone`): kept while the job can still say it
again, forgotten when the job is gone."""

import unittest
from unittest import mock

from roci.backends.base import BackendError
from roci.runner import hosts
from roci.runner.client import ClientError
from roci.runner.closing import TRIES
from roci.runner.runner import FORGET_EVERY_S, Runner

from .test_dialog_retry import RetryCase
from .test_dialogs import DialogCase, question_card


class LogOnceTest(DialogCase):
    def noted(self):
        """The jobs that something is kept about."""
        r = self.runner
        return sorted({k for said in (r._once, r._resumed_stored, r._resumed_found, r._held_logged, r._pick_logged,
                                      r._dialog_left, r._closing_logged, *r.sleeping.noted()) for k in said.keys()})

    def picked(self):
        """A job with a pick the runner did not take: logged once."""
        g, j, s = self.started()
        self.ask(j)
        self.cards.cards = [question_card({"option": "B"})]
        self.tick(5)
        self.tick(5)
        self.assertEqual((self.lines("is not taken"), self.noted()), (1, [j]))
        return g, j, s

    def lines(self, text):
        return len([x for x in self.logs if text in x])

    def later(self):
        for _ in range(3):
            self.tick(FORGET_EVERY_S)

    def end(self, j, state="done"):
        if state == "cancelled":
            self.record("job.cancelled", {"reason": "x"}, job=j)
        else:
            self.record("job.result", {"verdict": "ok" if state == "done" else "failed", "summary": "x"}, job=j,
                        actor="worker:agent")
        self.assertEqual(self.store.get_job(j)["state"], state)

    def test_a_job_that_runs_is_kept(self):
        _, j, _ = self.picked()
        self.later()
        self.assertEqual((self.noted(), self.lines("is not taken")), ([j], 1))

    def test_a_job_that_ended_is_forgotten_with_its_terminal(self):
        _, j, s = self.picked()
        self.end(j)
        self.later()
        self.assertEqual(self.noted(), [j], "its session is still watched")
        self.backend.lose(s["terminal_name"])
        self.later()
        self.assertEqual((self.noted(), self.lines("is not taken")), ([], 1))

    def test_a_cancelled_job_is_forgotten(self):
        _, j, _ = self.picked()
        self.end(j, "cancelled")
        self.later()
        self.assertEqual(self.noted(), [])

    def test_a_failed_job_is_kept_until_its_goal_is_over(self):
        g, j, s = self.picked()
        self.end(j, "failed")
        self.backend.lose(s["terminal_name"])
        self.later()
        self.assertNotIn(j, self.runner._finished)
        self.assertEqual(self.noted(), [j], "it may be retried")
        self.record("goal.state", {"state": "dropped", "reason": "x"}, goal=g)
        self.later()
        self.assertEqual(self.noted(), [])

    def test_a_retried_job_logs_nothing_twice(self):
        _, j, s = self.picked()
        self.end(j, "failed")
        self.backend.lose(s["terminal_name"])
        self.later()
        self.record("job.retry", {"attempt": 2}, job=j)
        self.later()
        self.assertEqual((self.store.get_job(j)["state"], self.noted(), self.lines("is not taken")), ("running", [j], 1))

    def test_every_kind_of_note_goes(self):
        _, j, _ = self.picked()
        r = self.runner
        for said in (r._once, r._resumed_stored, r._resumed_found, r._held_logged, r._dialog_left, r._closing_logged,
                     *r.sleeping.noted()):
            said.first(j, "x")
        self.end(j, "cancelled")
        self.later()
        self.assertEqual(self.noted(), [])

    def test_a_core_that_does_not_answer_forgets_nothing(self):
        _, j, _ = self.picked()
        self.end(j, "cancelled")
        self.tick(5)
        with mock.patch.object(self.client, "get_job", side_effect=ClientError("down")):
            self.later()
        self.assertEqual(self.noted(), [j])
        self.later()
        self.assertEqual(self.noted(), [])

    def test_a_section_or_adapter_is_kept_until_it_works(self):
        with mock.patch.object(Runner, "adapter", side_effect=RuntimeError("boom")):
            self.runner._run_adapter_ticks()
            self.later()
            self.assertIn("adapter of agent", self.noted())
        self.runner._run_adapter_ticks()
        self.assertEqual((self.noted(), self.lines("agent: adapter not loaded")), ([], 1))

    def test_two_jobs_with_one_agent_session_log_one_line(self):
        self.runner.usage_reader = hosts.read_session_usage
        s = {"agent_session": "abc-1", "agent_host": "claude", "machine": self.machine}
        with mock.patch.object(hosts, "_find_claude_session_file", side_effect=RuntimeError("boom")):
            for j in ("J-1", "J-2", "J-1"):
                self.runner._session_usage({"id": j}, s)
        self.assertEqual((self.lines("usage not read"), self.noted()), (1, ["J-1", "J-2"]))


class ScreenTest(RetryCase):
    def test_a_screen_that_cannot_be_read_is_logged_once_for_all_tries(self):
        self.open("question")
        self.first("stop")          # the next runner looks at the screen before it presses again
        with mock.patch.object(self.backend, "read", side_effect=BackendError("no answer", "timeout")) as read:
            for _ in range(TRIES + 1):
                self.tick(self.runner.resume_wait_s)
        self.assertGreater(read.call_count, 1)
        self.assertEqual(len([x for x in self.logs if "its screen was not read: BackendError" in x]), 1, self.logs)


if __name__ == "__main__":
    unittest.main()
