"""Words the owner sent before he answered a job's question do not hold the answer back on a backend that cannot
say whether the agent is at rest (tmux). There words wait for a report of the agent, and an agent that waits for
the answer reports nothing. The answer goes in first; the words follow in the order they came."""

import unittest

from roci.backends.fake import FakeBackend
from roci.runner.client import ClientError
from roci.runner.runner import Runner

from ._util import RunnerCase

SENT, TYPED = "session.input.sent", "session.input.typed"
FIRST, SECOND = "Mind the log.", "And the tests."


class AnswerCase(RunnerCase):
    rest_status = False

    def setUp(self):
        super().setUp()
        self.backend = FakeBackend(self.machine, rest_status=self.rest_status)
        self.runner.backends["fake"] = self.backend
        self.g, self.j, self.s = self.started()

    def ask(self, text="Which API?"):
        q = self.record("question.asked", {"text": text}, job=self.j, actor="worker:agent").question
        self.record("question.routed", {"to": "you"}, question=q)
        return q

    def answer(self, q, text):
        self.record("question.answered", {"answer": text, "by": "owner", "source": "board"}, question=q, actor="owner")
        return f"Owner (via Roci): {text}"

    def words(self, *texts):
        for text in texts:
            self.record("session.input.queued", {"job": self.j, "text": text, "from": "owner"}, job=self.j)

    def report(self, text="halfway"):
        self.record("job.progress", {"text": text}, job=self.j, actor="worker:agent")

    def restart(self):
        self.runner = Runner(self.client, self.registry, {"fake": self.backend}, machine=self.machine,
                             state_dir=self.tmp, clock=self.clock, log=self.logs.append, spawn=lambda fn: fn(),
                             sleep=self._nap, mono=lambda: self._mono)
        self.runner.start()

    def go(self, n=4):
        for _ in range(n):
            self.tick(5)

    @property
    def sent(self) -> list:
        return self.term(self.s).sent

    def all_typed(self, *texts):
        """`texts` were typed once each in this order, each stored as sent and as typed; nothing is left."""
        self.go()
        self.assertEqual(self.sent, list(texts))
        for kind in (SENT, TYPED):
            self.assertEqual(len(self.store.events(job=self.j, type=kind)), len(texts), kind)
        self.assertEqual(self.store.inbox(self.j, unsent_only=True), [])


class NoRestStatusTest(AnswerCase):
    def test_the_answer_goes_before_the_words_that_wait(self):
        q = self.ask()
        self.words(FIRST, SECOND)
        self.go()
        self.assertEqual(self.sent, [], "the agent reported nothing since")
        self.assertEqual(self.store.get_job(self.j)["state"], "waiting")
        blue = self.answer(q, "blue")
        self.go()
        self.assertEqual(self.sent, [blue])
        self.assertEqual(self.store.get_job(self.j)["state"], "running")
        self.report()
        self.go()
        self.assertEqual(self.sent, [blue, FIRST], "one report lets one of the words in, as before")
        self.report("later")
        self.all_typed(blue, FIRST, SECOND)

    def test_the_answer_alone_does_not_let_the_words_in(self):
        q = self.ask()
        self.words(FIRST)
        blue = self.answer(q, "blue")
        self.tick(5)
        self.assertEqual(self.sent, [blue])
        self.go()
        self.assertEqual(self.sent, [blue])

    def test_words_that_may_be_typed_keep_their_place_before_the_answer(self):
        q = self.ask()
        self.words(FIRST)
        self.report()
        blue = self.answer(q, "blue")
        self.all_typed(FIRST, blue)

    def test_two_answers_keep_their_order(self):
        one, two = self.ask("Which API?"), self.ask("Which colour?")
        self.words(FIRST)
        v1 = self.answer(one, "v1")
        blue = self.answer(two, "blue")
        self.go()
        self.assertEqual(self.sent, [v1, blue])
        self.report()
        self.all_typed(v1, blue, FIRST)

    def test_a_runner_restart_types_nothing_twice(self):
        q = self.ask()
        self.words(FIRST)
        blue = self.answer(q, "blue")
        self.restart()
        self.go()
        self.assertEqual(self.sent, [blue])
        self.restart()
        self.go()
        self.assertEqual(self.sent, [blue])
        self.report()
        self.all_typed(blue, FIRST)

    def test_an_answer_whose_sent_event_is_not_stored_is_typed_once_later(self):
        q = self.ask()
        self.words(FIRST)
        blue = self.answer(q, "blue")
        append = self.client.append

        def down(ev):
            if ev["type"] == SENT:
                raise ClientError("no answer")
            return append(ev)
        self.client.append = down
        self.go()
        self.assertEqual(self.sent, [], "nothing is typed before `session.input.sent` is stored")
        self.client.append = append
        self.go()
        self.assertEqual(self.sent, [blue])
        self.report()
        self.all_typed(blue, FIRST)

    def test_the_answer_waits_when_the_program_ended(self):
        q = self.ask()
        self.words(FIRST)
        blue = self.answer(q, "blue")
        self.backend.kill_agent(self.s["terminal_name"])
        self.backend.late_agent = True          # keep the resumed program from reporting
        self.tick(5)
        self.assertNotIn(blue, self.sent)


class RestStatusTest(AnswerCase):
    rest_status = True

    def test_a_backend_that_shows_rest_types_in_the_order_things_came(self):
        q = self.ask()
        self.backend.set_status(self.s["terminal_name"], "working", turn=1)
        self.words(FIRST)
        blue = self.answer(q, "blue")
        self.go()
        self.assertEqual(self.sent, [], "not at rest: the answer waits too")
        self.backend.set_status(self.s["terminal_name"], "idle", turn=2)
        self.tick(5)
        self.assertEqual(self.sent, [FIRST])
        self.backend.set_status(self.s["terminal_name"], "idle", turn=3)
        self.tick(5)
        self.assertEqual(self.sent, [FIRST, blue])


if __name__ == "__main__":
    unittest.main()
