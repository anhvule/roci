# 32: A context rotation that has to wait does not spin or hold back the owner's words

**What to build:** in `SessionSleeper.maybe_rotate_context` (`roci/runner/sleeping.py:343-348`) the 60 s check mark is dropped (`_ctx_checked.pop(sid)`) before `_resume` is called. When `_resume` returns False without stopping the terminal, because the runner is paused or the agent is blocked (`roci/runner/runner.py:3123-3128`), the method still returns True.

On every pass after that: the transcript is read again, `_resume` is called again, two lines are logged, and `Runner.tend` returns early (`runner.py:2453-2455`). The words that wait are not typed and recovery is skipped for as long as the pause lasts.

Rules:

- A rotation that cannot go ahead now is tried again no more often than the context check itself (60 s), and is logged once while it waits.
- While it waits, the pass goes on for that job: recovery still runs. Whether the waiting words are typed into the old terminal or kept for the new one is a choice for this ticket; say which in the answer, and keep "typed once".
- When the pause ends or the agent is no longer blocked, the rotation happens and the words are typed once.
- What ticket 27 built stays. No new event kind or field.

**Blocked by:** 31 (same files), live-testing 02

**Status:** ready-for-agent

- [ ] Reproduced on main first: transcript reads and log lines over 60 passes with the runner paused
- [ ] Tests first, failing on main: paused runner, blocked agent, and each ending
- [ ] No existing test is changed, or each change is listed with its reason
- [ ] The full test suite still passes
- [ ] Lands as its own branch and pull request
