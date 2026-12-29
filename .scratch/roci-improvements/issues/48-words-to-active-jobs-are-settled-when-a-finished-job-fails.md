# 48: Words to active jobs are settled also when the core cannot answer for a finished job

**What to build:** the runner follows up input with no known outcome in one step, `Runner._settle_inputs`, for finished and active jobs. That step is inside `_tend_finished_inputs`, after every finished job was watched. When the core does not answer (or answers 5xx) for one finished job, that pass ends there, and the words of every active job stay unsettled too. While it lasts, the owner is not told that a message to an active job may not have reached the agent.

This is the change of behaviour that ticket 40 names and leaves for a pull request of its own.

Reproduced on main (05013e6) and on ticket 40's branch: the test below fails on both. It fits `tests/runner/test_run_unsure.py`, class `ToldTest` (`ClientError` is in `roci.runner.client`):

```python
    def test_a_finished_job_the_core_cannot_answer_for_does_not_hold_back_an_active_one(self):
        done = self.done_run()
        self.g = self.goal(title="Another")
        j = self.job(self.g)
        self.tick(2)
        self.at_rest(j, 0)
        self.fails = {WORDS: "lost"}
        self.queue(j)
        self.tick(2)
        read = self.client.sessions

        def sessions(jid):
            if jid == done:
                raise ClientError("no answer")
            return read(jid)
        self.client.sessions = sessions
        self.wait()
        self.assertEqual(self.seqs(UNCONFIRMED), [self.seq(j, WORDS)])
```

The words of finished jobs must still wait: their session's status of this pass is not stored. In a trial, a `try` around the loop over `self._finished` that calls `self._settle_inputs(self._finished)` on a `ClientError` and raises it again made the test pass; the full suite was not run with it. A core that is down altogether then gets one more failed call for each such input on each pass, with its log line.

**Blocked by:** 40

**Status:** resolved

- [x] The test above, committed before the fix
- [x] Words to a finished job whose status was not stored are still not judged in that pass
- [x] The docs of `_settle_inputs` and `README-dev.md` no longer say that the step is skipped
- [x] The full test suite passes
- [ ] Lands as its own branch and pull request

## Answer

When the core ends the pass while the runner watches the finished jobs, `Runner._tend_finished_inputs` now still calls `_settle_inputs`, for every job but the watched finished ones, and then raises the error again as before. Nothing else of the pass changes: no words are typed into finished jobs in it.

**One difference from the trial in this ticket.** The trial skipped all of `self._finished`. A lost or failed job that is retried is active again, but stays in that set until a pass watches it. When the job the core cannot answer for comes before it, no pass does, and its words were still held back. So the jobs this runner holds are not skipped: `tend` looks after their sessions, as for any active job.

**Tests.** Three are new, and no existing test is changed:

- `test_a_finished_job_the_core_cannot_answer_for_does_not_hold_back_an_active_one` (from this ticket): fails on main. Committed before the fix.
- `test_nor_one_that_was_lost_and_is_retried_meanwhile`: fails on main and with the trial's fix. Found while fixing, so it is committed with the fix.
- `test_words_to_a_job_the_ended_pass_did_not_read_are_not_judged` (`tests/runner/test_done_unreadable.py`): passes on main; it holds the second box. It fails when the fix skips only the jobs that went wrong. Committed before the fix.

The suite ran by module, three at a time, under `tests.leakcheck --no-skips`: 147 modules, 2,562 tests, all passed, none skipped.

Left open:

- In a pass that ends this way the words of all watched finished jobs wait, also of those whose status was stored before the core failed. That is as it was on main.
- With a core that is down altogether, each open or due input of a job that is not skipped costs one more failed call and one log line per pass, as this ticket says. It was so before when no finished job was watched.
- Seen in the code, not tested and not changed: `_finished_seeded` is set before the finished jobs are listed. If the core does not answer that list in the first pass after a start, the runner does not list them again until it restarts, so it does not watch the sessions of jobs that finished before.
- The homes' pack suites, CI and the pull request. `ruff` is not installed here; the change adds one import, which is used.
