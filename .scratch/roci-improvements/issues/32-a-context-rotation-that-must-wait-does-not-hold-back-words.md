# 32: A context rotation that has to wait does not spin or hold back the owner's words

**What to build:** in `SessionSleeper.maybe_rotate_context` (`roci/runner/sleeping.py:343-348`) the 60 s check mark is dropped (`_ctx_checked.pop(sid)`) before `_resume` is called. When `_resume` returns False without stopping the terminal, because the runner is paused or the agent is blocked (`roci/runner/runner.py:3123-3128`), the method still returns True.

On every pass after that: the transcript is read again, `_resume` is called again, two lines are logged, and `Runner.tend` returns early (`runner.py:2453-2455`). The words that wait are not typed and recovery is skipped for as long as the pause lasts.

Rules:

- A rotation that cannot go ahead now is tried again no more often than the context check itself (60 s), and is logged once while it waits.
- While it waits, the pass goes on for that job: recovery still runs. Whether the waiting words are typed into the old terminal or kept for the new one is a choice for this ticket; say which in the answer, and keep "typed once".
- When the pause ends or the agent is no longer blocked, the rotation happens and the words are typed once.
- What ticket 27 built stays. No new event kind or field.

**Blocked by:** 31 (same files), live-testing 02

**Status:** resolved

- [x] Reproduced on main first: transcript reads and log lines over 60 passes with the runner paused
- [x] Tests first, failing on main: paused runner, blocked agent, and each ending
- [x] No existing test is changed, or each change is listed with its reason
- [x] The full test suite still passes
- [ ] Lands as its own branch and pull request

## Answer

A rotation that cannot go ahead now is tried again with the next context check, and the pass goes on for that job. **The words that wait are typed into the old terminal**, not kept for the new one: a pause can last for hours, and a session under the cap gets its words during a pause too.

60 passes, 5 s apart, a running job at rest and over the cap with words queued (fake backend):

| | Before | Now |
| --- | --- | --- |
| Transcript reads, runner paused or agent logged out | 60 | 7 |
| Log lines about the rotation that waits | 120 | 1 |
| Words typed | 0 | 1 |
| Recovery ("go on" to an agent without a result) | never | once |

The 7 reads are one a minute and one after each new turn, which is what the context check does for any session.

- **The wait:** `SessionSleeper.maybe_rotate_context` runs the preflight before it calls `_resume`. When that fails it logs one line for this agent (`_rotation_waits`), keeps the 60 s mark and returns False, so `Runner.tend` types the words and runs recovery.
- **The end:** the next check, at most 60 s later or after a new turn, rotates the session. Words typed before are not typed again; words that come after go into whichever terminal runs.
- **An old terminal that cannot be stopped** did the same on main (60 tries, 60 `before_start` calls, no words typed), so it is handled the same way: 7 tries, and the words are typed. Such a try no longer counts as a resume of the attempt and does not reset what recovery knows about the turns. Without that, the agent would be told to go on after every try.
- **The progress line:** a rotation that waits no longer writes "waiting: … is logged out" as the job's progress, because the job goes on. The `core.paused` message about the agent is sent as before.

10 of the 16 new tests (`tests/runner/test_rotation_waits.py`) fail on main; the other 6 guard what must stay. Each of 7 deliberate breaks of the fix is caught. No existing test was changed. The full suite passes (2,385 tests, 6 skipped, run in parts with the leak check). `roci test` prints the same as on main for the three built-in packs.

Left open:

- The 6 tests in `tests/e2e` skip here, because they need a pack that is not in this repo. The homes' pack suites and `ruff` were not run.
- Tested with the fake backend, not with live agents or a live `hc`.
- Words typed into an agent that is logged out reach an agent that cannot answer them, as in a session under the cap. When it then counts as at rest, it can be rotated or closed with those words unanswered.
- A job that waits quietly still goes to sleep at the cap during a pause, because closing starts nothing. Words that come after that wait for the pause to end, as for any sleeping session.
- When the old terminal cannot be stopped, `_resume` still logs the error on each try, so about once a minute.
- A context sleep (not a rotation) whose stop fails is still tried and logged on every pass.
- A crash recovery that waits for a pause to end still logs "resume waits" on every pass.
