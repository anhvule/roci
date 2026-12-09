import unittest

from roci.cli import text


class Formatting(unittest.TestCase):
    def test_goals_table(self):
        out = text.format_goals([{"id": "G-1", "state": "open", "step": "build", "kind": "ticket",
                                  "title": "A very long title " * 10}])
        self.assertTrue(out.splitlines()[1].endswith("…"))
        self.assertEqual(text.format_goals([]), "No goals.")

    def test_why_drops_noise_and_lease_renewals(self):
        evs = [{"seq": 1, "ts": "2026-01-01T00:00:00Z", "type": "job.leased", "job": "J-1",
                "body": {"runner": "r"}},
               {"seq": 2, "ts": "2026-01-01T00:00:30Z", "type": "job.leased", "job": "J-1",
                "body": {"runner": "r"}},
               {"seq": 3, "ts": "2026-01-01T00:00:31Z", "type": "tick", "body": {}},
               {"seq": 4, "ts": "2026-01-01T00:00:40Z", "type": "job.result", "job": "J-1",
                "body": {"verdict": "ok", "summary": "done", "_rejected": "job J-1 is leased, not running"}}]
        out = text.format_why({"id": "J-1", "goal": "G-1", "step": "b", "worker": "w", "state": "leased",
                               "attempt": 1}, evs)
        self.assertEqual(out.count("leased by r"), 1)
        self.assertNotIn("tick", out)
        self.assertIn("REJECTED: job J-1 is leased, not running", out)

    def test_goal_withdrawn_question_is_not_asked_of_anyone(self):
        out = text.format_goal({"goal": {"id": "G-1", "title": "t"},
                                "questions": [{"id": "Q-1", "state": "withdrawn", "text": "Send?",
                                               "asked_of": "owner"},
                                              {"id": "Q-2", "state": "open", "text": "Pick?",
                                               "asked_of": "owner"}]})
        self.assertIn("Q-1  withdrawn  Send?", out)
        self.assertNotIn("Send? (asked of", out)
        self.assertIn("Pick? (asked of owner)", out)

    def test_now_lists_effects_waiting(self):
        out = text.format_now({"time": "2026-01-01T00:00:00Z", "paused": ["all"], "questions": [],
                               "effects": [{"id": "E-1", "goal": "G-1", "kind": "linear.comment",
                                            "describe": {"target": "a ticket"}}],
                               "goals": [], "jobs": []})
        self.assertIn("(paused: all)", out)
        self.assertIn("E-1  G-1  linear.comment -> a ticket", out)
