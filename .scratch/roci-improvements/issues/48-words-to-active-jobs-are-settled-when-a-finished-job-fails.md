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

**Status:** ready-for-agent

- [ ] The test above, committed before the fix
- [ ] Words to a finished job whose status was not stored are still not judged in that pass
- [ ] The docs of `_settle_inputs` and `README-dev.md` no longer say that the step is skipped
- [ ] The full test suite passes
- [ ] Lands as its own branch and pull request
