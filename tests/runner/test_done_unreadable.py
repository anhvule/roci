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


class ListedAgainTest(DoneCase):
    """The first pass lists the jobs that finished before the runner started, one list per state. When the core
    does not answer one of them, the listing is tried again on each pass until all were read."""

    STATES = ("done", "failed", "lost")
    ENDS = {"done": ("job.result", {"verdict": "ok", "summary": "delivered"}),
            "failed": ("job.result", {"verdict": "failed", "summary": "no"}),
            "lost": ("job.lost", {"reason": "lease"})}

    def ended(self):
        """`{state: (job, session)}`: a job of each state, its session open and at rest on turn 3."""
        out = {}
        for state in self.STATES:
            j = self.job(self.goal(), worker="napper")
            if out:
                self.tick(5)
            else:
                self.runner.start()
            s = self.store.session_for_job(j)
            type_, body = self.ENDS[state]
            self.record(type_, body, job=j)
            self.assertEqual(self.store.get_job(j)["state"], state)
            self.backend.set_status(s["terminal_name"], "done", turn=3)
            self.tick(5)
            out[state] = (j, s)
        return out

    def no_list(self, state, error=None):
        """The core does not answer the list of the jobs in `state`; returns what ends that."""
        real = self.client.list_jobs

        def list_jobs(*a, **kw):
            if kw.get("state") == state:
                raise error or ClientError("timed out")
            return real(*a, **kw)

        self.client.list_jobs = list_jobs
        return lambda: setattr(self.client, "list_jobs", real)

    def turns(self, jobs):
        return {state: self.store.get_session(s["id"])["turn"] for state, (_, s) in jobs.items()}

    def act(self, jobs, turn):
        for _, s in jobs.values():
            self.backend.set_status(s["terminal_name"], "done", turn=turn)

    def test_their_sessions_are_watched_once_the_core_answers(self):
        for bad in self.STATES:
            for error in (ClientError("timed out"), ClientError("502 bad gateway", 502)):
                with self.case(bad=bad, code=error.code):
                    jobs = self.ended()
                    mend = self.no_list(bad, error)
                    self.restart()
                    self.tick(PASS_S)
                    mend()
                    self.act(jobs, 4)
                    self.tick(PASS_S)
                    self.assertEqual(self.turns(jobs), dict.fromkeys(self.STATES, 4), self.logs)

    def test_that_a_session_is_gone_is_stored(self):
        for bad in self.STATES:
            with self.case(bad=bad):
                jobs = self.ended()
                mend = self.no_list(bad)
                self.restart()
                mend()
                for _, s in jobs.values():
                    del self.backend.terminals[self.term(s).address]
                self.tick(PASS_S)
                gone = {e.job for e in self.store.events(type="session.status") if e.body["status"] == "gone"}
                self.assertEqual(gone, {j for j, _ in jobs.values()}, self.logs)

    def test_those_found_before_the_call_that_failed_are_watched_while_it_lasts(self):
        for n, bad in enumerate(self.STATES):
            with self.case(bad=bad):
                jobs = self.ended()
                self.no_list(bad)
                self.restart()
                self.act(jobs, 4)
                self.tick(PASS_S)
                self.act(jobs, 5)
                self.tick(PASS_S)
                self.assertEqual(self.turns(jobs), {s: 5 if i < n else 3 for i, s in enumerate(self.STATES)}, self.logs)

    def test_a_goal_the_core_does_not_answer_for_is_asked_again(self):
        jobs = self.ended()
        goal = self.store.get_job(jobs["failed"][0])["goal"]
        real = self.client.get_goal

        def get_goal(gid):
            if gid == goal:
                raise ClientError("timed out")
            return real(gid)

        self.client.get_goal = get_goal
        self.restart()
        self.client.get_goal = real
        self.act(jobs, 4)
        self.tick(PASS_S)
        self.assertEqual(self.turns(jobs), dict.fromkeys(self.STATES, 4), self.logs)

    def test_words_to_a_done_job_are_typed_while_it_lasts(self):
        for bad in self.STATES:
            with self.case(bad=bad):
                pairs = self.waiting_words(1)
                self.no_list(bad)
                self.restart()
                for _ in range(3):
                    self.tick(PASS_S)
                self.assertEqual(self.typed(pairs), [[WORDS]], self.logs)

    def lose_typing(self):
        send = self.backend.send

        def lost(ref, text, only_if=None):
            if text == WORDS:
                raise BackendError("hc send timed out", "timeout")
            return send(ref, text, only_if)

        self.backend.send = lost

    def test_words_to_an_active_job_are_followed_up_while_it_lasts(self):
        for bad in self.STATES:
            with self.case(bad=bad):
                self.ended()
                j = self.job(self.goal(), worker="napper")
                self.tick(5)
                self.backend.set_status(self.store.session_for_job(j)["terminal_name"], "idle", turn=0)
                self.lose_typing()
                self.queue(j)
                self.no_list(bad)
                self.restart()
                for _ in range(10):
                    self.tick(PASS_S)
                self.assertEqual([e.job for e in self.store.events(type="session.input.unconfirmed")], [j], self.logs)

    def test_words_to_a_job_that_is_not_listed_yet_are_not_judged_on_an_old_status(self):
        for acted in (True, False):
            with self.case(acted=acted):
                [(j, s)] = self.waiting_words(1)
                self.lose_typing()
                self.tick(PASS_S)
                self.assertEqual(len(self.store.events(type="session.input.unsure")), 1, self.logs)
                mend = self.no_list("done")
                self.restart()
                if acted:
                    self.backend.set_status(s["terminal_name"], "done", turn=4)
                for _ in range(10):
                    self.tick(PASS_S)
                self.assertEqual(self.store.events(type="session.input.unconfirmed"), [], self.logs)
                mend()
                for _ in range(10):
                    self.tick(PASS_S)
                told = [e.job for e in self.store.events(type="session.input.unconfirmed")]
                self.assertEqual(told, [] if acted else [j], self.logs)

    def test_nor_when_the_core_ends_the_pass_at_a_watched_one(self):
        [(j, s)] = self.waiting_words(1)
        self.lose_typing()
        self.tick(PASS_S)
        other = self.job(self.goal(), worker="napper")
        self.tick(5)
        self.no_list("done")
        self.restart()
        self.record("job.result", {"verdict": "ok", "summary": "delivered"}, job=other)
        self.tick(5)
        self.assertEqual(self.runner._finished, {other}, "it finished under this runner, so it is watched")
        self.watch_pass()
        self.fail_for("sessions", other, ClientError("timed out"))
        self.backend.set_status(s["terminal_name"], "done", turn=4)
        for _ in range(10):
            self.tick(PASS_S)
        self.assertIn(j, self.runner.delivery.followed())
        self.assertEqual(self.store.events(type="session.input.unconfirmed"), [], self.logs)

    def test_an_error_that_is_not_the_cores_does_not_end_the_pass(self):
        for bad in self.STATES:
            with self.case(bad=bad):
                jobs = self.ended()
                active = self.job(self.goal(), worker="napper")
                self.tick(5)
                self.backend.set_status(self.store.session_for_job(active)["terminal_name"], "idle", turn=0)
                self.lose_typing()
                self.queue(active)
                mend = self.no_list(bad, ValueError("not json"))
                self.restart()
                for _ in range(10):
                    self.tick(PASS_S)
                self.assertEqual([e.job for e in self.store.events(type="session.input.unconfirmed")], [active], self.logs)
                mend()
                self.act(jobs, 4)
                self.tick(PASS_S)
                self.assertEqual(self.turns(jobs), dict.fromkeys(self.STATES, 4), self.logs)

    def unsure_words(self):
        """A done job whose typed words may be lost; the runner has not told so yet."""
        [(j, s)] = self.waiting_words(1)
        self.lose_typing()
        self.tick(PASS_S)
        self.assertEqual(len(self.store.events(type="session.input.unsure")), 1, self.logs)
        return j, s

    def told(self):
        return [e.job for e in self.store.events(type="session.input.unconfirmed")]

    def test_words_to_a_done_job_that_is_watched_are_followed_up_while_it_lasts(self):
        with self.case("found by the listing"):
            j, _ = self.unsure_words()
            self.no_list("failed")
            self.restart()
            for _ in range(10):
                self.tick(PASS_S)
            self.assertEqual(self.told(), [j], self.logs)
        with self.case("finished under this runner"):
            j = self.job(self.goal(), worker="napper")
            self.no_list("done")
            self.runner.start()
            self.record("job.result", {"verdict": "ok", "summary": "delivered"}, job=j)
            self.backend.set_status(self.store.session_for_job(j)["terminal_name"], "done", turn=3)
            self.tick(5)
            self.lose_typing()
            self.queue(j)
            for _ in range(10):
                self.tick(PASS_S)
            self.assertEqual(self.told(), [j], self.logs)

    def test_words_to_one_whose_session_is_gone_are_followed_up_while_it_lasts(self):
        j, s = self.unsure_words()
        self.no_list("failed")
        self.restart()
        del self.backend.terminals[self.term(s).address]
        for _ in range(10):
            self.tick(PASS_S)
        self.assertNotIn(j, self.runner._finished)
        self.assertEqual(self.told(), [j], self.logs)

    def test_a_job_with_nothing_to_watch_is_not_looked_at_again_while_it_lasts(self):
        for bad in ("failed", "lost"):
            with self.case(bad=bad):
                jobs = self.ended()
                for _, s in jobs.values():
                    del self.backend.terminals[self.term(s).address]
                    self.record("session.closed", {"session": s["id"], "reason": "test"})
                self.no_list(bad)
                self.restart()
                asked = []
                for name in ("get_job", "get_goal", "sessions", "inbox"):
                    real = getattr(self.client, name)
                    setattr(self.client, name, lambda *a, real=real, name=name: asked.append((name, *a)) or real(*a))
                for _ in range(3):
                    self.runner._tend_finished_inputs()
                self.assertEqual(asked, [])

    def test_it_is_said_again_now_and_then_while_it_lasts(self):
        self.ended()
        self.no_list("failed")
        self.restart()
        for _ in range(3 * 3600 // PASS_S):
            self.tick(PASS_S)
        said = len([line for line in self.logs if "timed out" in line])
        self.assertTrue(3 <= said <= 30, said)

    def test_it_is_logged_once_and_not_listed_again_after_it_was_read(self):
        jobs = self.ended()
        mend = self.no_list("failed")
        self.restart()
        for _ in range(10):
            self.tick(PASS_S)
        self.assertEqual(len([line for line in self.logs if "timed out" in line]), 1, self.logs)
        mend()
        self.tick(PASS_S)
        asked = []
        real = self.client.list_jobs
        self.client.list_jobs = lambda *a, **kw: asked.append(kw.get("state")) or real(*a, **kw)
        self.runner._tend_finished_inputs()
        self.assertEqual(asked, [])
        self.assertEqual(self.turns(jobs), dict.fromkeys(self.STATES, 3))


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
