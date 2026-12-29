"""One done job that goes wrong does not hold back the others (`Runner._tend_finished_inputs`): it stays
as it is and is tried again, and the other jobs are watched and get their words in the same pass."""

import unittest

from roci.backends.base import BackendError
from roci.runner.client import ClientError
from roci.runner.runner import KEPT_SHELL_S

from ._sleep import PASS_S, UnreadableCase
from ._util import WORDS, Stopped

ERRORS = (BackendError("hc get timed out", "timeout"), OSError("no such pipe"))


class DoneCase(UnreadableCase):
    """`self.in_pass` is true inside `_tend_finished_inputs`: the sweep after it reads the same things."""

    def setUp(self):
        super().setUp()
        self.in_pass = False
        self.watch_pass()

    def watch_pass(self):
        real = self.runner._tend_finished_inputs

        def tend():
            self.in_pass = True
            try:
                real()
            finally:
                self.in_pass = False

        self.runner._tend_finished_inputs = tend

    def waiting_words(self, n=2):
        pairs = self.done_sessions(n)
        for j, _ in pairs:
            self.queue(j)
        return pairs

    def listing_works(self):
        """As with hc, whose listing answers although one terminal cannot be read."""
        self.backend.list_info = lambda labels: [self.real_info(r) for r in self.backend.list(labels)]

    def fail_for(self, name, job, error, type_=None):
        """`client.<name>` raises for this job inside the pass; returns what ends that."""
        real = getattr(self.client, name)

        def call(arg, *a, **kw):
            jid = arg.get("job") if isinstance(arg, dict) else arg
            if jid == job and self.in_pass and (type_ is None or arg["type"] == type_):
                raise error
            return real(arg, *a, **kw)

        setattr(self.client, name, call)
        return lambda: setattr(self.client, name, real)

    def typed(self, pairs):
        return [self.term(s).sent for _, s in pairs]

    def waits(self, pairs):
        return [len(self.store.inbox(j)) for j, _ in pairs]

    def said(self, j):
        return [line for line in self.logs if line.startswith(f"{j}: ") and "tried again" in line]

    def assert_left_alone(self, j, s):
        row = self.store.get_session(s["id"])
        self.assertIsNone(row["closed"])
        self.assertNotEqual(row["status"], "gone")
        self.assertIn(j, self.runner._finished, "still watched")


class OneTerminalCannotBeReadTest(DoneCase):
    def check(self, listing_works):
        for error in ERRORS:
            for bad in (0, 1):
                with self.case(error=type(error).__name__, bad=bad):
                    if listing_works:
                        self.listing_works()
                    pairs = self.waiting_words()
                    self.unreadable(pairs[bad][1], error)
                    self.tick(PASS_S)
                    others = [[] if i == bad else [WORDS] for i in range(2)]
                    self.assertEqual(self.typed(pairs), others, self.logs)
                    for _ in range(5):
                        self.tick(PASS_S)
                    self.assertEqual(self.typed(pairs), others, self.logs)
                    self.assertEqual(self.waits(pairs), [int(i == bad) for i in range(2)])
                    self.assert_left_alone(*pairs[bad])
                    self.errors.clear()
                    for _ in range(3):
                        self.tick(PASS_S)
                    self.assertEqual(self.typed(pairs), [[WORDS], [WORDS]], self.logs)
                    self.assertEqual(self.waits(pairs), [0, 0])

    def test_in_the_watching_and_the_typing_step(self):
        self.check(listing_works=False)

    def test_in_the_typing_step_only(self):
        self.check(listing_works=True)

    def test_the_words_are_typed_once_after_a_restart(self):
        pairs = self.waiting_words()
        self.unreadable(pairs[0][1])
        self.tick(PASS_S)
        self.restart()
        self.watch_pass()
        self.tick(PASS_S)
        self.assertEqual(self.typed(pairs), [[], [WORDS]], self.logs)
        self.assert_left_alone(*pairs[0])
        self.errors.clear()
        for _ in range(3):
            self.tick(PASS_S)
        self.assertEqual(self.typed(pairs), [[WORDS], [WORDS]], self.logs)

    def test_it_is_not_read_again_for_the_typing(self):
        """A read that times out takes a minute: the listing and the watching have one each, no more."""
        pairs = self.waiting_words()
        self.unreadable(pairs[0][1])
        reads = []

        def info(ref):
            if self.in_pass and ref.terminal_name == pairs[0][1]["terminal_name"]:
                reads.append(1)
            return self.info(ref)

        self.backend.info = info
        self.tick(PASS_S)
        self.assertEqual((len(reads), self.typed(pairs)), (2, [[], [WORDS]]), self.logs)

    def test_a_listing_that_fails_in_another_way_is_asked_once_a_pass(self):
        pairs = self.waiting_words()
        asked = []

        def list_info(labels):
            if self.in_pass:
                asked.append(1)
                raise OSError("no such pipe")
            return [self.real_info(r) for r in self.backend.list(labels)]

        self.backend.list_info = list_info
        self.tick(PASS_S)
        self.assertEqual(len(asked), 1, self.logs)
        self.assertEqual(self.typed(pairs), [[WORDS], [WORDS]], self.logs)

    def test_a_kept_shell_is_not_closed_on_a_failed_read(self):
        [(j, s)] = self.waiting_words(1)
        self.listing_works()
        self.backend.kill_agent(s["terminal_name"])
        reads = []

        def info(ref):
            if self.in_pass and ref.terminal_name == s["terminal_name"]:
                reads.append(1)
                if len(reads) > 1:
                    raise BackendError("hc get timed out", "timeout")
            return self.real_info(ref)

        self.backend.info = info
        self.tick(PASS_S)
        reads.clear()
        self.tick(KEPT_SHELL_S + 1)
        self.assertIsNotNone(self.store.get_session(s["id"])["closed"], self.logs)
        self.assertIsNone(self.term(s), "a session is closed only with its terminal")


class AnotherStepFailsTest(DoneCase):
    def test_storing_a_status_fails_for_one_job(self):
        for bad in (0, 1):
            with self.case(bad=bad):
                pairs = self.waiting_words()
                for _, s in pairs:
                    self.backend.set_status(s["terminal_name"], "done", turn=4)
                self.fail_for("append", pairs[bad][0], ValueError("no such field"), type_="session.status")
                self.tick(PASS_S)
                self.assertEqual(self.store.session_for_job(pairs[1 - bad][0])["turn"], 4)
                self.assertEqual(self.term(pairs[1 - bad][1]).sent, [WORDS], self.logs)

    def test_a_dialog_step_fails_for_one_job(self):
        for error in (ValueError("bad card"), BackendError("hc keys timed out", "timeout")):
            for bad in (0, 1):
                with self.case(error=type(error).__name__, bad=bad):
                    pairs = self.waiting_words()
                    seen = []

                    def dialogs(job, *a, bad_job=pairs[bad][0], error=error):
                        seen.append(job["id"])
                        if job["id"] == bad_job:
                            raise error
                        return False

                    self.runner._tend_dialogs = dialogs
                    self.tick(PASS_S)
                    self.assertEqual(sorted(seen), sorted(j for j, _ in pairs))
                    # the typing step has no dialog in it, so both get their words
                    self.assertEqual(self.typed(pairs), [[WORDS], [WORDS]], self.logs)

    def test_a_gone_status_that_is_not_stored_is_tried_again(self):
        [(j, s)] = self.done_sessions(1)
        self.listing_works()
        self.backend.stop(self.backend.list({})[0])
        mend = self.fail_for("append", j, ValueError("no such field"), type_="session.status")
        self.tick(PASS_S)
        mend()
        self.tick(PASS_S)
        self.assertEqual(self.store.get_session(s["id"])["status"], "gone", self.logs)

    def test_the_outcome_steps_still_run(self):
        pairs = self.waiting_words()
        self.listing_works()
        self.unreadable(pairs[0][1])
        def lost(ref, text, only_if=None):
            raise BackendError("hc send timed out", "timeout")

        self.backend.send = lost
        for _ in range(10):
            self.tick(PASS_S)
        [unconfirmed] = self.store.events(type="session.input.unconfirmed")
        self.assertEqual(unconfirmed.job, pairs[1][0])

    def test_an_unread_job_is_not_judged_on_an_old_status(self):
        for acted in (True, False):
            with self.case(acted=acted):
                [(j, s)] = self.waiting_words(1)

                def lost(ref, text, only_if=None):
                    raise BackendError("hc send timed out", "timeout")

                self.backend.send = lost
                self.tick(PASS_S)
                self.unreadable(s)
                for _ in range(10):
                    self.tick(PASS_S)
                self.assertEqual(self.store.events(type="session.input.unconfirmed"), [])
                if acted:
                    self.backend.set_status(s["terminal_name"], "done", turn=4)
                self.errors.clear()
                for _ in range(10):
                    self.tick(PASS_S)
                self.assertEqual(len(self.store.events(type="session.input.unconfirmed")), int(not acted), self.logs)

    def test_only_a_job_whose_status_is_not_stored_waits_for_its_outcome(self):
        """Its dialog step comes after the status, so a job that fails there is judged as always."""
        for step in ("status", "dialog"):
            with self.case(step=step):
                [(j, s)] = self.waiting_words(1)

                def lost(ref, text, only_if=None):
                    raise BackendError("hc send timed out", "timeout")

                self.backend.send = lost
                self.tick(PASS_S)
                self.assertEqual(len(self.store.events(type="session.input.sent")), 1, self.logs)
                if step == "status":
                    self.backend.set_status(s["terminal_name"], "done", turn=4)     # the agent did act on them
                    self.fail_for("append", j, ValueError("no such field"), type_="session.status")
                else:
                    def dialogs(*a):
                        raise ValueError("bad card")

                    self.runner._tend_dialogs = dialogs
                for _ in range(10):
                    self.tick(PASS_S)
                self.assertEqual(len(self.store.events(type="session.input.unconfirmed")), int(step == "dialog"),
                                 self.logs)

    def test_words_cut_short_by_a_stop_are_not_judged_while_it_is_unread(self):
        """The runner stopped while it typed: whether they arrived is told from the status, so that is read first."""
        [(j, s)] = self.waiting_words(1)
        send = self.backend.send

        def stops(ref, text, only_if=None):
            send(ref, text, only_if)
            raise Stopped

        self.backend.send = stops
        with self.assertRaises(Stopped):
            self.tick(PASS_S)
        self.backend.send = send
        self.unreadable(s)
        self.restart()
        self.watch_pass()
        for _ in range(10):
            self.tick(PASS_S)
        self.assertEqual(self.store.events(type="session.input.unsure"), [], self.logs)
        self.backend.set_status(s["terminal_name"], "done", turn=4)
        self.errors.clear()
        for _ in range(10):
            self.tick(PASS_S)
        self.assertEqual(self.store.events(type="session.input.unsure"), [], self.logs)
        self.assertEqual(len(self.store.events(type="session.input.typed")), 1, self.logs)
        self.assertEqual(self.typed([(j, s)]), [[WORDS]])

    def test_the_core_answers_with_an_error_for_one_job(self):
        for name in ("get_job", "inbox", "sessions"):
            with self.case(name=name):
                pairs = self.waiting_words()
                mend = self.fail_for(name, pairs[0][0], ClientError(f"{name}: 400 bad row", 400))
                self.tick(PASS_S)
                self.assertEqual(self.typed(pairs), [[], [WORDS]], self.logs)
                mend()
                self.tick(PASS_S)
                self.assertEqual(self.typed(pairs), [[WORDS], [WORDS]], self.logs)

    def test_the_core_does_not_answer(self):
        """The pass ends there, as nothing else would get an answer either. `inbox` is read in the typing step only."""
        for name in ("sessions", "inbox"):
            for error in (ClientError("timed out"), ClientError("502 bad gateway", 502)):
                with self.case(name=name, code=error.code):
                    pairs = self.waiting_words()
                    mend = self.fail_for(name, pairs[0][0], error)
                    self.tick(PASS_S)
                    self.assertEqual(self.typed(pairs), [[], []], self.logs)
                    mend()
                    self.tick(PASS_S)
                    self.assertEqual(self.typed(pairs), [[WORDS], [WORDS]], self.logs)

    def test_words_to_a_job_the_ended_pass_did_not_read_are_not_judged(self):
        """The core does not answer for one job, so the pass ends there: neither its status nor that of the jobs
        after it is stored, and what the agent did meanwhile is not known."""
        for acted in (True, False):
            for bad in (0, 1):
                with self.case(acted=acted, bad=bad):
                    pairs = self.waiting_words()

                    def lost(ref, text, only_if=None):
                        raise BackendError("hc send timed out", "timeout")

                    self.backend.send = lost
                    self.tick(PASS_S)
                    self.assertEqual(len(self.store.events(type="session.input.unsure")), 2, self.logs)
                    mend = self.fail_for("sessions", pairs[bad][0], ClientError("timed out"))
                    if acted:
                        for _, s in pairs:
                            self.backend.set_status(s["terminal_name"], "done", turn=4)
                    for _ in range(10):
                        self.tick(PASS_S)
                    told = {e.job for e in self.store.events(type="session.input.unconfirmed")}
                    self.assertEqual(told & {j for j, _ in pairs[bad:]}, set(), self.logs)
                    mend()
                    for _ in range(10):
                        self.tick(PASS_S)
                    told = sorted(e.job for e in self.store.events(type="session.input.unconfirmed"))
                    self.assertEqual(told, [] if acted else sorted(j for j, _ in pairs), self.logs)


class LogTest(DoneCase):
    def test_it_names_the_job_and_the_terminal_once(self):
        for listing_works in (False, True):
            for error in ERRORS:
                with self.case(listing_works=listing_works, error=type(error).__name__):
                    if listing_works:
                        self.listing_works()
                    pairs = self.waiting_words()
                    j, s = pairs[0]
                    self.unreadable(s, error)
                    for _ in range(20):
                        self.tick(PASS_S)
                    [line] = self.said(j)
                    self.assertIn(s["terminal_name"], line)
                    self.assertIn(str(error), line)
                    self.assertEqual(self.said(pairs[1][0]), [])

    def test_an_error_whose_text_always_changes_is_not_logged_for_ever(self):
        [(j, s)] = self.done_sessions(1)
        for n in range(30):
            self.unreadable(s, BackendError(f"hc get timed out, request {n}", "timeout"))
            self.tick(PASS_S)
        self.assertEqual(len(self.said(j)), 5)

    def test_a_new_error_and_a_later_one_are_logged(self):
        [(j, s)] = self.done_sessions(1)
        first, other = ERRORS
        for error in (first, other, first):
            self.unreadable(s, error)
            for _ in range(3):
                self.tick(PASS_S)
        self.assertEqual(len(self.said(j)), 2, self.logs)
        self.errors.clear()
        self.tick(PASS_S)
        self.unreadable(s, first)
        for _ in range(3):
            self.tick(PASS_S)
        self.assertEqual(len(self.said(j)), 3, self.logs)


if __name__ == "__main__":
    unittest.main()
