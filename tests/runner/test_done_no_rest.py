"""Words for a job that is done, on a backend that cannot say whether the agent is at rest (tmux). The agent's
own `roci result` is the report that lets the first of them in. What was typed since may have led the agent into
a dialog that Roci cannot see, so later words need a new report; without one for the start grace the owner's
own words are withdrawn and he is told once that they were not typed, and why."""

import unittest

from roci.backends import NAMES, NO_REST_STATUS, make_backend
from roci.backends.fake import FakeBackend
from roci.engine import talk as talk_apply
from roci.runner.client import ClientError
from roci.runner.runner import Runner

from ._util import RunnerCase

SENT, TYPED, WITHDRAWN = "session.input.sent", "session.input.typed", "session.input.withdrawn"
UNCONFIRMED = "session.input.unconfirmed"
FIRST, SECOND, THIRD = "Mind the log.", "And the tests.", "And the docs."


class DoneCase(RunnerCase):
    rest_status = False

    def setUp(self):
        super().setUp()
        self.backend = FakeBackend(self.machine, rest_status=self.rest_status)
        self.runner.backends["fake"] = self.backend
        self.g, self.j, self.s = self.started()
        self.terminal = self.term(self.s)

    def result(self, actor="worker:agent", **kw):
        self.record("job.result", {"verdict": "ok", "summary": "delivered"}, job=self.j, actor=actor,
                    key=f"{self.j}:result:1", **kw)
        self.assertEqual(self.store.get_job(self.j)["state"], "done")

    def words(self, *texts, sender="owner"):
        for text in texts:
            self.record("session.input.queued", {"job": self.j, "text": text, "from": sender}, job=self.j)

    def report(self):
        """What `roci progress` stores for a done job: the fold refuses it, but the agent did report."""
        ev = self.record("job.progress", {"text": "looked"}, job=self.j, actor="worker:agent")
        self.assertTrue(ev.rejected)

    def restart(self):
        self.runner = Runner(self.client, self.registry, {"fake": self.backend}, machine=self.machine,
                             state_dir=self.tmp, clock=self.clock, log=self.logs.append, spawn=lambda fn: fn(),
                             sleep=self._nap, mono=lambda: self._mono)
        self.runner.start()

    def go(self, seconds=20):
        for _ in range(seconds // 5):
            self.tick(5)

    @property
    def sent(self) -> list:
        return self.terminal.sent

    def waiting(self) -> list:
        return [i["text"] for i in self.store.inbox(self.j, unsent_only=True)]

    def told(self) -> list:
        for _ in range(2):          # the same events again tell nothing new
            talk_apply.tell_unsure(self.store, self.registry, self.store.events(), self.clock())
        return [e["payload"]["text"] for e in self.store.list_effects(goal=self.g, kind="telegram.send")]

    def told_once(self, *texts):
        told = self.told()
        self.assertEqual(len(told), len(texts), told)
        for message, text in zip(told, texts):
            self.assertIn("not delivered", message)
            self.assertIn("cannot see whether", message)
            self.assertTrue(message.endswith(f"They were: {text}"), message)
        self.assertEqual(len(self.store.events(job=self.j, type=UNCONFIRMED)), len(texts))


class NoRestStatusTest(DoneCase):
    def test_words_to_a_done_job_are_typed_once(self):
        self.result()
        self.go()
        self.words(FIRST)
        self.go(120)
        self.assertEqual(self.sent, [FIRST])
        for kind in (SENT, TYPED):
            self.assertEqual(len(self.store.events(job=self.j, type=kind)), 1, kind)
        self.assertEqual((self.waiting(), self.told()), ([], []))

    def test_words_that_waited_when_the_agent_finished_are_typed(self):
        self.words(FIRST)
        self.go()
        self.assertEqual(self.sent, [])
        self.result()
        self.go()
        self.assertEqual(self.sent, [FIRST])

    def test_later_words_are_told_when_the_agent_reports_nothing(self):
        self.result()
        self.words(FIRST, SECOND, THIRD)
        self.go(55)
        self.assertEqual((self.sent, self.waiting(), self.told()), ([FIRST], [SECOND, THIRD], []))
        self.go(15)
        self.assertEqual(self.waiting(), [])
        self.told_once(SECOND, THIRD)
        self.report()
        self.go(120)
        self.assertEqual(self.sent, [FIRST], "what he was told of is not typed later")
        self.told_once(SECOND, THIRD)

    def test_the_wait_counts_from_the_words(self):
        self.result()
        self.words(FIRST)
        self.go(300)
        self.words(SECOND)
        self.go(50)
        self.assertEqual((self.waiting(), self.told()), ([SECOND], []))
        self.go(15)
        self.told_once(SECOND)

    def test_the_wait_counts_from_the_last_input_too(self):
        self.words(FIRST, SECOND)
        self.go(300)
        self.result()
        self.go(50)
        self.assertEqual((self.sent, self.waiting(), self.told()), ([FIRST], [SECOND], []))
        self.go(20)
        self.told_once(SECOND)

    def test_a_report_lets_the_next_words_in(self):
        self.result()
        self.words(FIRST, SECOND)
        self.go()
        self.report()
        self.go(120)
        self.assertEqual(self.sent, [FIRST, SECOND])
        self.assertEqual(self.told(), [])

    def test_a_result_the_agent_did_not_give_is_no_report(self):
        for n, kw in enumerate(({"actor": "owner"}, {"source": self.runner.observe_source})):
            with self.subTest(**kw):
                if n:
                    self.setUp()
                self.result(**kw)
                self.words(FIRST)
                self.go(70)
                self.assertEqual(self.sent, [])
                self.told_once(FIRST)

    def test_a_runner_restart_types_and_tells_nothing_twice(self):
        self.result()
        self.words(FIRST, SECOND)
        self.go(10)
        self.restart()
        self.go(30)
        self.assertEqual((self.sent, self.told()), ([FIRST], []))
        self.go(40)
        self.restart()
        self.go(120)
        self.assertEqual(self.sent, [FIRST])
        self.told_once(SECOND)

    def broken(self, type_, stored):
        """The core does not answer when `type_` is stored; `stored`: it did store it."""
        append = self.client.append

        def down(ev):
            if ev["type"] != type_:
                return append(ev)
            if stored:
                append(ev)
            raise ClientError("no answer")
        self.client.append = down
        return lambda: setattr(self.client, "append", append)

    def test_he_is_told_once_when_the_core_does_not_answer(self):
        for n, (type_, stored) in enumerate([(t, s) for t in (WITHDRAWN, UNCONFIRMED) for s in (False, True)]):
            with self.subTest(type=type_, stored=stored):
                if n:
                    self.setUp()
                self.result()
                self.words(FIRST, SECOND)
                self.go(10)
                back = self.broken(type_, stored)
                self.go(70)
                back()
                self.go(10)
                self.assertEqual((self.sent, self.waiting()), ([FIRST], []))
                self.told_once(SECOND)

    def test_words_whose_sent_answer_was_lost_are_typed_once(self):
        self.result()
        self.go()
        back = self.broken(SENT, stored=True)
        self.words(FIRST)
        self.tick(5)
        self.assertEqual(self.sent, [])
        back()
        self.go(120)
        self.assertEqual((self.sent, self.told()), ([FIRST], []))

    def test_workflow_input_is_typed_too_and_never_told(self):
        self.result()
        self.words(FIRST, SECOND, sender="workflow")
        self.go(120)
        self.assertEqual(self.sent, [FIRST])
        self.assertEqual((self.waiting(), self.told()), ([SECOND], []), "it goes on waiting for a report")
        self.words(THIRD)
        self.go(70)
        self.assertEqual(self.waiting(), [SECOND])
        self.told_once(THIRD)
        self.report()
        self.go()
        self.assertEqual(self.sent, [FIRST, SECOND])

    def test_nothing_is_typed_or_told_in_a_terminal_without_the_jobs_label(self):
        self.result()
        self.terminal.labels["roci.job"] = "J-99"
        self.words(FIRST)
        self.go(120)
        self.assertEqual((self.sent, self.waiting(), self.told()), ([], [FIRST], []))

    def test_an_agent_that_exited_is_closed_so_the_words_go_on(self):
        self.result()
        self.go()
        self.backend.kill_agent(self.s["terminal_name"])
        self.words(FIRST)
        self.go(120)
        self.assertEqual((self.sent, self.waiting(), self.told()), ([], [FIRST], []))
        self.assertTrue(self.store.get_session(self.s["id"])["closed"], "the core moves them (`rehome`)")

    def test_words_behind_workflow_input_are_not_told_with_a_wrong_reason_when_the_agent_exited(self):
        self.result()
        self.backend.kill_agent(self.s["terminal_name"])
        self.words(FIRST, sender="workflow")
        self.words(SECOND)
        self.go(120)
        self.assertEqual((self.sent, self.waiting(), self.told()), ([], [FIRST, SECOND], []))


class RestStatusTest(DoneCase):
    rest_status = True

    def test_a_backend_that_shows_rest_waits_for_it_and_tells_nothing(self):
        self.result()
        self.backend.set_status(self.s["terminal_name"], "idle", turn=1)
        self.go()
        self.words(FIRST, SECOND)
        self.tick(5)
        self.assertEqual(self.sent, [FIRST])
        self.backend.set_status(self.s["terminal_name"], "working", turn=1)
        self.go(300)
        self.assertEqual((self.sent, self.waiting(), self.told()), ([FIRST], [SECOND], []))
        self.backend.set_status(self.s["terminal_name"], "idle", turn=2)
        self.go()
        self.assertEqual(self.sent, [FIRST, SECOND])


class NamesTest(unittest.TestCase):
    def test_the_core_knows_which_backends_show_no_rest(self):
        self.assertEqual([n for n in NAMES if not make_backend(n, "m1").rest_status], list(NO_REST_STATUS))


if __name__ == "__main__":
    unittest.main()
