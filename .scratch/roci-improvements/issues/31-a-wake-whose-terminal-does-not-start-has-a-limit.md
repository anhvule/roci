# 31: A wake whose terminal does not start is not tried on every pass for ever

**What to build:** ticket 25 made a wake whose terminal did not start get tried again. It set no limit. After `session.woke` is stored, a `BackendError` from the start sets `mem.resume_failed` and returns (`roci/runner/runner.py:3196-3207`, reached through `tend_asleep` in `roci/runner/sleeping.py:214` from `runner.py:2414-2417`). Nothing on this path reads `resume_failed` or `max_resumes`.

Scenario: the terminal backend is down for an hour. Every pass runs the adapter's `before_start` hook (`runner.py:3131-3136`), tries one start and writes one "resume (fresh) failed" line. The job never reaches `recovery.decide`, so it never goes lost and the manager is never asked.

Rules:

- Tries are spaced out (the wait grows up to a cap), not one per pass.
- After the limit that already applies to other resumes, the job goes the way a session that cannot be recovered goes today: `recovery.decide` sees it.
- The words that woke the session are kept and typed once if a later start works; if the job goes lost, the owner is told they were not typed, as for other untyped words.
- The log names the job and the terminal once while the failure lasts.
- What tickets 18, 25 and 27 built stays. No new event kind, config key, CLI flag or HTTP route. If a new config key is the only good way to set the limit, it is optional with today's resume limit as its default.

**Blocked by:** live-testing 02

**Status:** resolved

- [x] Reproduced on main first with the fake backend: starts tried and hook calls over 60 passes
- [x] Tests first, failing on main: the start fails for ever; fails three times then works; the runner restarts in between
- [x] No existing test is changed, or each change is listed with its reason
- [x] The full test suite still passes
- [ ] Lands as its own branch and pull request

## Answer

A wake whose terminal does not start is tried again after 30 s, then after 1 and 2 minutes. When the wake and three more starts failed, `recovery.decide` sees the job and the manager is asked once ("resumes used up").

60 passes, 10 s apart, with a start that always fails (fake backend):

| | Before | Now |
| --- | --- | --- |
| Starts tried | 60 | 4 (at 0, 30, 90 and 210 s) |
| `before_start` calls | 60 | 4 |
| Log lines about the failed start | 60 | 1, with the job and the terminal |
| Manager asked | never | once |

- **The limit:** `SessionSleeper.start_failed` counts the failed starts of one wake, and `gave_up` compares them with `max_resumes`, so there is no new config key. The wake itself is not a resume, so the limit allows three more starts after it. Wakes that worked earlier do not count. The wait doubles up to 10 minutes, a cap that today's limit does not reach.
- **After the limit:** `Runner.tend` goes on to `recovery.decide` as if nothing ran there. A terminal from before the sleep that could not be stopped gets no words. A job whose folder is gone is lost.
- **The words:** they stay queued and are typed once by a later start. That is a later try, a start after a runner restart, or the new attempt when the job is retried.
- **A job that is lost, fails or is cancelled instead:** the inbox of such a run job was silent about the owner's own words. Now, when it is not retried within the start grace (60 s), they are withdrawn and `session.input.unconfirmed` is stored, so the core sends the message it sends for other words that did not arrive (`Runner._tell_unwoken`). A later retry does not type them. His answers are told by the core as before, and workflow input waits for a retry.

12 of the 21 new tests (`tests/runner/test_wake_limit.py`) fail on main; the other 9 guard what must stay. Each of 15 deliberate breaks of the fix is caught. `roci test` prints the same as on main for the three built-in packs.

One existing test was changed: `test_audit_wave1_runner.py`, `test_wake_from_sleep_preserves_input_when_backend_start_fails`. It expected the second start 2 s after the first; it now waits 30 s. What it checks is the same.

Left open:

- The 6 tests in `tests/e2e` skip here, because they need a pack that is not in this repo. The homes' pack suites were not run.
- Tested with the fake backend, not with live agents or a live `hc`.
- The count is in the runner's memory, as for other resumes whose start fails. A restart gives four new tries; the manager is not asked a second time.
- Which lost jobs had a wake that failed is in memory too. When the runner stops after that and the job is lost before it wakes the session again, or within the minute after the loss, the owner is not told, and the words wait for a retry, as before.
- The message says that the words may not have reached the agent, although here they certainly did not. Its text is in `engine/talk.py`, which ticket 30 changes.
- After the limit, new words do not start new tries: the job waits for the manager, as after a crash.
- Only a `BackendError` counts as a failed start. Any other error is still tried and logged on every pass.
- A crash recovery whose start fails is still tried on three passes in a row, with a log line each.
