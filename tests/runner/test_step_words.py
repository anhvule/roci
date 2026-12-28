"""Words for a step the goal is not at (`only_at`) that come to a done job while its session falls asleep, with
the runner and the core step together: no agent is started for them (`engine.talk.rehome`)."""

import unittest

from roci.engine.core import Core

from .test_sleep_runner import WORDS, SleepRunnerCase

PASS_S = 20         # longer than `SLEEP_EVERY_S`: every tick is a sleep pass
READY = "Continue ticket X-1. — Roci: restack."


class StepWordsCase(SleepRunnerCase):
    def setUp(self):
        super().setUp()
        self.core = Core(self.store, self.registry, strict=True, keep_sessions=False, tell_undelivered=True)
        self.core.step(self.clock())

    def starts(self):
        return sum(c[0] == "start" for c in self.backend.calls)

    def words_as_it_falls_asleep(self, *words):
        """The words come after the runner's typing pass and before its sleep pass of the same tick; the core
        steps before the runner's next tick. The goal is at `build`, and parked so that no next job starts."""
        self.g, self.j, s = self.started(worker="napper")
        self.record("job.result", {"verdict": "ok", "summary": "delivered"}, job=self.j)
        self.record("goal.state", {"state": "parked", "reason": "test"}, goal=self.g)
        self.backend.set_status(s["terminal_name"], "done", turn=2)
        self.tick(5)
        self.core.step(self.clock())
        self.slept(self.j, s)
        tend_sleep = self.runner.sleeping.tend_sleep

        def late():
            self.runner.sleeping.tend_sleep = tend_sleep
            for text, sender, only_at in words:
                self.record("session.input.queued", {"job": self.j, "text": text, "from": sender,
                                                     **({"only_at": only_at} if only_at else {})}, job=self.j)
            tend_sleep()
        self.runner.sleeping.tend_sleep = late
        self.before = self.starts()
        self.tick(PASS_S)

    def passes(self, n=6):
        for _ in range(n):
            self.core.step(self.clock())
            self.tick(PASS_S)
            for t in list(self.backend.terminals.values()):
                if t.agent and t.status != "done":
                    self.backend.set_status(t.name, "done", turn=t.turn + 1)

    def typed(self):
        return [x for t in self.backend.terminals.values() for x in t.sent]


class StepWordsTest(StepWordsCase):
    def test_no_agent_starts_for_words_of_another_step(self):
        self.words_as_it_falls_asleep((READY, "roci", "review"))
        self.assertIsNone(self.store.session_for_job(self.j), "its session closed")
        self.passes()
        self.assertEqual(self.starts() - self.before, 0, "agents started for nothing")
        self.assertEqual([j["id"] for j in self.store.list_jobs(goal=self.g)], [self.j])
        self.assertEqual((self.store.inbox(unsent_only=True), self.typed()), ([], []))
        self.assertEqual(self.store.list_effects(kind="telegram.send"), [])

    def test_words_that_are_typed_still_cancel_the_sleep(self):
        self.words_as_it_falls_asleep((READY, "roci", "review"), (WORDS, "owner", None))
        self.passes()
        self.assertEqual((self.starts() - self.before, self.typed()), (0, [WORDS]), self.logs)

    def test_words_for_the_goals_step_wake_it_once(self):
        """They come after the terminal closed, so the core sends them on."""
        self.words_as_it_falls_asleep()
        self.record("session.input.queued", {"job": self.j, "text": WORDS, "from": "roci", "only_at": "build"},
                    job=self.j)
        self.passes()
        self.assertEqual((self.starts() - self.before, self.typed()), (1, [WORDS]), self.logs)


if __name__ == "__main__":
    unittest.main()
