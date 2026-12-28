# 24: One terminal that cannot be read does not stop the sleep pass

**What to build:** `SessionSleeper.tend_sleep` (`roci/runner/sleeping.py`) closes the terminals of sessions the core marked asleep. It reads each terminal first (`_locate`). When the backend cannot read one (a timeout, say), the error leaves the loop, so every session after it stays open, on every pass, until that terminal can be read. Ticket 10 left this open.

Reproduced on main (9bc80f7) with the fake backend: two done sessions marked asleep, the first unreadable. After 20 passes neither is closed; the log says only `sleep: cannot read`, without the job.

Rules:

- A session whose terminal cannot be read is left as it is: not closed, not woken, its mark not dropped. It is tried again on a later pass and closes once it can be read.
- The sessions after it are handled in the same pass, whatever goes wrong with one of them.
- When the core does not answer (`ClientError`), nothing is dropped and the pass is tried again later, as today.
- The log names the job and the terminal, and does not repeat the same line on every pass for ever.
- The compatibility rule holds: no new event kind or field; no change to packs, config, CLI or HTTP. `roci test` and `roci replay` see no difference.

**Blocked by:** None

**Status:** resolved

- [x] Tests first, failing on main: an unreadable terminal first, last and between others; one that can be read again later; a runner restart in between; an unexpected error for one session
- [x] No existing test is changed, or each change is listed with its reason
- [x] The full test suite still passes
- [x] Each home's pack suites pass against the change
- [x] Lands as its own branch and pull request

## Answer

A session that goes wrong in the sleep pass is left as it is and tried again on the next pass (15 s later at the earliest). The sessions after it are handled in the same pass.

- **The loop:** `tend_sleep` catches an error per session. The session is not closed or woken, and its mark stays in `_slept_todo`. After a runner restart the mark is read again from the stored events, as before.
- **The core:** a `ClientError` with no `code`, or with a 5xx, means that the core did not answer (the client counts it the same way). It ends the pass, as today, because every other session would wait for the core too. A `ClientError` with any other code is an answer about one session, so the others go on.
- **The log:** `<job>: sleep of <terminal> failed, tried again later: <type>: <message>`. Each distinct line is written once per sleep of a session, and again if the session sleeps again later. When the error comes before the terminal's name is known, the line has the session id instead.

| What goes wrong with one session | That session | The others |
| --- | --- | --- |
| Its terminal cannot be read | left as it is, tried again | handled in the same pass |
| Its terminal cannot be stopped | as before: stays open, tried again | handled in the same pass, as before |
| An unexpected error, or the core answers with an error | left as it is, tried again | handled in the same pass |
| The core does not answer | nothing dropped, tried again | tried again on the next pass, as before |

One thing the ticket did not say: the line for a terminal that cannot be stopped was also repeated on every pass. It keeps its text and is now written once too.

12 of the 17 new tests (`tests/runner/test_sleep_unreadable.py`) fail on main; the other 5 guard what must stay. No existing test was changed. Each of 9 deliberate breaks of the fix is caught. `roci test` prints the same as on main for the three built-in packs.

Left open:

- The 6 tests in `tests/e2e` skip here, because they need a pack that is not in this repo. The home's pack suites were run against this branch: 9 of 9 pass, with the same output as on main.
- Tested with the fake backend, not with live agents.
- A pass now waits for every terminal that cannot be read, not only for the first. When `hc` itself hangs, each one takes up to its 60 s timeout, and the runner does nothing else meanwhile. With one such terminal it is as before. Read in the code, not reproduced.
- The same bug is in `Runner._tend_finished_inputs`: a terminal that cannot be read holds back the queued words for the done jobs after it, and its log line has no job and comes back on every pass. Reproduced, not fixed here; filed as bead ro-d3g.
- An unexpected error (not a `BackendError` or `ClientError`) in the sweep, which runs after the sleep pass, still ends the runner's pass. Seen while writing the tests.
- The line for a core that does not answer (`sleep: …`) is still written on every pass, as before.
