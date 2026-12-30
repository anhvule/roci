"""`usage` of `GET /v1/goals/<id>`: what the jobs of a goal used, in all and per role."""

from ._util import ServerCase


class GoalUsageTest(ServerCase):
    def used(self, goal, job, role, **row):
        self.store.record_usage({"agent": "claude", "model": "m", "source": "result", "job": job, "goal": goal, "role": role, **row})

    def test_the_usage_of_a_goal_per_role(self):
        g = self.drive_to_jobs()
        self.used(g, "J-1", "scout", cost_usd=0.5, input_tokens=100, output_tokens=10)
        self.used(g, "J-2", "dev", cost_usd=2.0, input_tokens=300, output_tokens=30)
        self.used(g, "J-3", "dev", cost_usd=1.0, input_tokens=200, output_tokens=20)
        self.used("G-99", "J-4", "dev", cost_usd=9.0)
        u = self.c.get(f"/v1/goals/{g}")["usage"]
        self.assertEqual((u["cost_usd"], u["turns"]), (3.5, 3), "the sums stay as they were")
        self.assertEqual(u["roles"], [
            {"role": "dev", "cost_usd": 3.0, "input_tokens": 500, "output_tokens": 50, "turns": 2},
            {"role": "scout", "cost_usd": 0.5, "input_tokens": 100, "output_tokens": 10, "turns": 1}])
