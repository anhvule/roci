"""A wake whose terminal does not start is tried a few times, further and further apart, and then goes to the
manager like any session that cannot be recovered. The words that woke it are typed once if a later start
works; when the job is lost instead, the owner is told about his own."""

import unittest

from roci import ids
from roci.backends.base import BackendError, SessionSpec
from roci.engine import talk as talk_apply

from ._sleep import CMD, EVER, READY, RESUMED, WOKE, WakeCase
from ._util import WORDS

WITHDRAWN, UNCONFIRMED = "session.input.withdrawn", "session.input.unconfirmed"


class LimitCase(WakeCase):
    def asleep(self, *texts, **kw):
        super().asleep(*texts, **kw)
        self.count_from_here()

    def down(self, times=EVER):
        """The next `times` starts fail. `self.tries`: when each start was tried; `self.hooks`: the same for
        the adapter's `before_start`. Returns the function that ends it."""
        self.tries, self.hooks, left, start = [], [], [times], self.backend.start
        self.watch_hook()

        def fail(spec):
            self.tries.append(self.clock())
            if left[0]:
                left[0] -= 1
                raise BackendError(f"hc run failed ({len(self.tries)})", "error")
            return start(spec)
        self.backend.start = fail
        return lambda: left.__setitem__(0, 0)

    def watch_hook(self):
        self.runner.adapter(self.registry.worker("napper")).before_start = \
            lambda *a: self.hooks.append(self.clock())

    def restart(self):
        super().restart()
        self.watch_hook()

    def gaps(self):
        return [ids.seconds_between(b, a) for a, b in zip(self.tries, self.tries[1:])]

    def asked(self):
        return [c["body"]["reason"] for c in self.store.commands(type="AgentTurn")]


class LimitTest(LimitCase):
    def test_the_start_fails_for_ever(self):
        for text in (READY, WORDS):
            with self.case(text=text):
                self.asleep(text)
                self.down()
                before = len(self.logs)
                self.quick(120)             # ten minutes
                self.assertEqual((len(self.tries), len(self.hooks)), (4, 4), "the wake and three resumes")
                gaps = self.gaps()
                self.assertEqual(gaps, sorted(set(gaps)), "each wait is longer")
                self.assertGreaterEqual(gaps[0], 30)
                self.assertEqual(self.asked(), [f"{self.j}: resumes used up"])
                [line] = [x for x in self.logs[before:] if "hc run failed" in x]
                self.assertIn(self.j, line)
                self.assertIn(self.name, line)
                self.assertEqual((self.arrived, [i["seq"] for i in self.store.inbox(self.j)]), ([], self.queued))
                self.assertEqual((self.store.get_job(self.j)["state"], len(self.woken())), ("waiting", 1))

    def woken(self):
        return self.store.events(type=WOKE)

    def test_the_wait_grows_up_to_a_cap(self):
        self.runner.max_resumes = 9
        self.asleep(READY)
        self.down()
        self.quick(1000)
        gaps = self.gaps()
        self.assertEqual((len(gaps), gaps), (9, sorted(gaps)))
        self.assertEqual(gaps[-1], gaps[-2])
        self.assertLessEqual(gaps[-1], 600)

    def test_the_start_fails_three_times_then_works(self):
        for text, wake in ((READY, "fresh"), (WORDS, "fresh"), (READY, "resume")):
            with self.case(text=text, wake=wake):
                self.registry.worker("napper").raw["sleep"]["wake"] = wake
                self.asleep(text)
                self.down(3)
                self.quick(60)
                self.assertEqual(len(self.tries), 4)
                self.ends(*([READY] if text == READY else [CMD, WORDS]))
                self.assertEqual((len(self.tries), len(self.woken()), len(self.store.events(type=RESUMED))), (4, 1, 1))
                self.assertEqual(self.asked(), [])

    def test_the_runner_restarts_in_between(self):
        """It counts from the start again, but never tries on every pass."""
        for text in (READY, WORDS):
            with self.case(text=text):
                self.asleep(text)
                over = self.down()
                self.quick(10)
                self.assertEqual(len(self.tries), 2)
                self.restart()
                self.quick(10)
                self.assertEqual((len(self.tries), self.arrived), (4, []))
                over()
                self.quick(30)
                self.ends(*([READY] if text == READY else [CMD, WORDS]))
                self.assertEqual((len(self.tries), self.asked()), (5, []))

    def test_the_runner_restarts_after_the_limit(self):
        """It is still the same wake: no second command, and the manager is asked once."""
        for works in (True, False):
            with self.case(works=works):
                self.asleep(READY)
                over = self.down()
                self.quick(80)
                self.assertEqual((len(self.tries), len(self.asked())), (4, 1))
                if works:
                    over()
                self.restart()
                self.quick(80)
                self.assertEqual(len(self.asked()), 1)
                if works:
                    self.ends(READY)
                self.assertEqual((len(self.tries), self.arrived), (5, [READY]) if works else (8, []))

    def test_wakes_that_worked_do_not_use_up_the_tries(self):
        self.asleep(READY)
        self.passes(3)
        for n in range(3):
            self.slept(self.j, self.row())
            self.passes(2)
            self.queue(self.j, f"{READY} {n}")
            self.passes(3)
        self.assertEqual(len(self.arrived), 4)
        self.slept(self.j, self.row())
        self.passes(2)
        self.assertIsNotNone(self.row()["closed"])
        self.queue(self.j, WORDS)
        self.down(3)
        self.quick(60)
        self.assertEqual((len(self.tries), self.arrived[4:], self.asked()), (4, [CMD, WORDS], []))

    def test_a_terminal_that_shows_up_during_the_wait_is_kept(self):
        self.asleep(READY)
        start, late = self.backend.start, []

        def fail(spec):
            self.backend.start = start
            late.append(spec)
            raise BackendError("hc run timed out", "timeout")
        self.backend.start = fail
        self.tick(2)
        start(late[0])
        self.quick(3)
        self.ends(READY)
        self.assertEqual((self.did(), self.asked()), ((1, 0), []))

    def test_the_words_are_withdrawn_after_the_limit(self):
        self.asleep(READY)
        over = self.down()
        self.quick(80)
        self.record(WITHDRAWN, {"job": self.j, "input_seq": self.queued[0], "reason": "x"}, job=self.j)
        over()
        self.quick(20)
        self.assertEqual((len(self.tries), self.arrived, len(self.asked())), (4, [], 1))

    def test_the_words_are_withdrawn_before_the_manager_is_asked(self):
        """The job only waits then, and needs no terminal."""
        self.asleep(READY)
        self.down()
        for _ in range(80):
            if len(self.tries) < 4:
                self.quick(1)
        self.record(WITHDRAWN, {"job": self.j, "input_seq": self.queued[0], "reason": "x"}, job=self.j)
        self.quick(20)
        self.assertEqual((len(self.tries), self.asked()), (4, []))

    def test_a_terminal_from_before_the_sleep_that_does_not_stop_gets_no_words(self):
        """Also after the limit: its agent is not the one the words woke."""
        self.asleep(READY)
        s = self.row()
        self.backend.start(SessionSpec(name=self.name, cwd="/", argv=["old"], first_message="",
                                       labels=dict(s["labels"])))
        self.backend.move(self.name, s["terminal_address"])
        self.backend.set_status(self.name, "done", turn=2)

        def fail(ref):
            raise BackendError("hc stop timed out", "timeout")
        self.backend.stop = fail
        self.quick(80)
        self.assertEqual((self.arrived, self.asked()), ([], [f"{self.j}: resumes used up"]))

    def test_a_gone_folder_loses_the_job_after_the_limit(self):
        self.asleep(READY)
        self.down()
        self.runner.workdir_exists = lambda p: False
        self.quick(80)
        [lost] = self.store.events(type="job.lost")
        self.assertEqual((lost.body["reason"], self.store.get_job(self.j)["state"]), ("workdir", "lost"))


class LostTest(LimitCase):
    """The job ends while the words that woke its session still wait."""

    def ended(self, how="job.lost", passes=80, sender="owner"):
        self.asleep(WORDS, sender=sender)
        self.over = self.down()
        self.quick(passes)
        self.assertEqual(self.told(), [])
        self.record(how, {"reason": "lease"}, job=self.j)

    def retry(self):
        """A new attempt, with its own terminal."""
        self.record("job.retry", {}, job=self.j)
        self.tick(5)
        self.name = self.store.session_for_job(self.j)["terminal_name"]
        self.quick(40)

    def test_the_owner_is_told_once(self):
        for how, passes in (("job.lost", 80), ("job.lost", 3), ("job.cancelled", 80)):
            with self.case(how=how, passes=passes):
                self.ended(how, passes)
                self.quick(5)
                self.assertEqual(self.told(), [], "it may be retried at once")
                self.quick(20)
                self.assertEqual(self.told(), [WORDS])
                self.assertEqual(self.store.inbox(self.j), [])
                self.over()
                self.restart()
                self.quick(20)
                self.assertEqual((self.told(), self.arrived), ([WORDS], []))

    def test_a_retry_after_that_does_not_type_them(self):
        self.ended()
        self.quick(20)
        self.over()
        self.retry()
        self.assertEqual((self.told(), self.arrived.count(WORDS)), ([WORDS], 0))

    def test_a_retry_at_once_types_them(self):
        self.ended()
        self.quick(3)
        self.over()
        self.retry()
        self.assertEqual((self.told(), self.arrived.count(WORDS)), ([], 1), self.logs[-5:])

    def test_a_retry_that_is_lost_too_waits_again(self):
        """The terminal program is still down, so the new attempt does not start either."""
        self.ended()
        self.quick(9)
        self.record("job.retry", {}, job=self.j)
        self.quick(6)
        self.assertEqual((len(self.store.events(type="job.lost")), self.store.get_job(self.j)["state"]), (2, "lost"))
        self.assertEqual(self.told(), [], "75 s after the first loss, 30 s after the second")
        self.quick(10)
        self.assertEqual(self.told(), [WORDS])

    def test_words_the_core_does_not_withdraw_are_not_told(self):
        """Someone else took them: they may be typed, or told, there."""
        self.ended()
        self.fault(WITHDRAWN, "refused")
        self.quick(30)
        self.assertEqual((self.told(), self.store.events(type=UNCONFIRMED)), ([], []))

    def test_the_manager_retries_the_job_after_the_limit(self):
        self.asleep(WORDS)
        over = self.down()
        self.quick(80)
        self.assertEqual(len(self.asked()), 1)
        over()
        self.retry()
        self.assertEqual((self.told(), self.arrived.count(WORDS)), ([], 1))

    def test_workflow_input_waits_for_a_retry(self):
        self.ended(sender="roci")
        self.quick(30)
        self.assertEqual((self.told(), len(self.store.inbox(self.j))), ([], 1))
        self.over()
        self.retry()
        self.assertEqual((self.told(), self.arrived.count(WORDS)), ([], 1))

    def test_the_core_does_not_answer_when_that_is_stored(self):
        for type_, how, times in ((t, h, n) for t in (WITHDRAWN, UNCONFIRMED)
                                  for h, n in (("down", 3), ("lost", 1))):
            with self.case(type=type_, how=how, times=times):
                self.ended()
                self.fault(type_, how, times)
                self.quick(30)
                self.assertEqual((self.told(), self.store.inbox(self.j)), ([WORDS], []))

    def test_words_typed_after_a_later_start_are_not_told(self):
        self.asleep(READY)
        self.down(2)
        self.quick(40)
        self.assertEqual(self.arrived, [READY])
        self.queue(self.j, WORDS)
        self.record("job.lost", {"reason": "lease"}, job=self.j)
        self.quick(30)
        self.assertEqual((self.told(), len(self.store.inbox(self.j))), ([], 1), "as before: they wait for a retry")

    def test_his_answer_is_told_by_the_core(self):
        """Once, with the question (`engine.talk.undelivered`): the runner leaves it alone."""
        self.asleep()
        self.store.kv_set(talk_apply.CUTOVER, 0)
        talk_apply.mark_answers(self.store)
        q = self.record("question.asked", {"text": "Which colour?", "options": [], "blocking": False},
                        goal=self.g, job=self.j, source="runner:m1").question
        self.record("question.answered", {"answer": "blue", "by": "owner", "source": "telegram"}, question=q)
        self.record("session.input.queued", {"job": self.j, "text": "blue", "from": f"answer:{q}"}, job=self.j,
                    key=f"{q}:typed")
        self.down()
        self.quick(80)
        self.record("job.lost", {"reason": "lease"}, job=self.j)
        self.quick(30)
        self.assertEqual((self.store.events(type=UNCONFIRMED), len(self.store.inbox(self.j))), ([], 1))
        talk_apply.undelivered(self.store, self.registry, self.clock(), self.store.last_seq())
        [text] = [e["payload"]["text"] for e in self.store.list_effects(goal=self.g, kind="telegram.send")]
        self.assertIn("Which colour?", text)


if __name__ == "__main__":
    unittest.main()
