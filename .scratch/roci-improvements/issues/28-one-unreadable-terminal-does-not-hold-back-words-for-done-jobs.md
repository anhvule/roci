# 28: One unreadable terminal does not hold back the words for other done jobs

**What to build:** `Runner._tend_finished_inputs` (`roci/runner/runner.py`) watches the sessions of finished jobs and types words queued for done ones. When one terminal cannot be read, the error leaves the whole method, so nothing is typed for any done job, on every pass, until that terminal can be read. Ticket 24 fixed the same shape in `tend_sleep`.

Reproduced on main with the fake backend (`~/gt/tickets/repro28.py`): two done jobs at rest with words queued, one terminal times out, 20 passes. Nothing is typed into either, whichever of the two is unreadable: `_watch_finished` raises before the typing starts, and `_locate` raises in the second loop. The log has `finished-job input: hc get timed out` on every pass, without the job.

Rules:

- Each job is handled on its own, in both loops: one that goes wrong is left as it is and tried again on a later pass, and the others go on in the same pass. The outcome steps between the loops (`_settle_open`, `_settle_unsure`) still run.
- Words for the unreadable job are not lost and not typed twice. They are typed once it can be read.
- A terminal that cannot be read is not taken for one that is gone.
- When a read fails for a job whose terminal is shared state for the pass (one listing per backend), the order and the freshness that today's comments promise stay.
- A core that does not answer (`ClientError` with no `code`, or a 5xx) still ends the method, as in `tend_sleep`: the others would wait for it too.
- The log names the job and the terminal and has the same error once while it lasts, not on every pass. When the terminal can be read and fails again later, it is logged again.
- The compatibility rule holds: no new event kind or field; no change to packs, config, CLI or HTTP. `roci test` and `roci replay` see no difference.

Not part of this: an unexpected error in `sweep` ends the runner's pass.

**Blocked by:** none (24 is merged)

**Status:** resolved

- [x] Tests first, failing on main: the unreadable job first and last, `BackendError` and another error, in the watching and in the typing step, and a dialog step that fails
- [x] The words of the unreadable job are typed once when it can be read again, also after a runner restart
- [x] No existing test is changed, or each change is listed with its reason
- [x] The full test suite still passes
- [x] Each home's pack suites pass against the change
- [x] Lands as its own branch and pull request

## Answer

A finished job that goes wrong is left as it is and tried again on a later pass. The other jobs are watched and get their words in the same pass.

- **Both loops:** `_tend_finished_inputs` runs each job through `_finished_step`, which catches its error. The job stays in `_finished` and `_finished_inbox`. The body of the typing loop is now `_type_finished`, unchanged but for `return` in place of `continue`.
- **The core:** as in ticket 24, a `ClientError` with no `code` or with a 5xx ends the method. Any other code is an answer about one job.
- **The log:** `<job>: finished-job input for <terminal> failed, tried again later: <type>: <message>`. Each distinct line is written once while it lasts, at most five per job, also when both loops meet it, and again after a pass in which the job went well. When the error comes before the terminal's name is known, the line says `its session`.
- **Outcome steps:** they still run. A job whose status was not stored in this pass is left out of them, so that `_settle_unsure` keeps its promise to judge after this pass's status. Without this, the owner could be told that words may be lost although the agent had acted on them.

| What goes wrong with one job | That job | The others |
| --- | --- | --- |
| Its terminal cannot be read | left as it is, not taken for gone, tried again | watched and typed into in the same pass |
| Its dialog step or storing its status fails | tried again | handled in the same pass |
| The core answers with an error for it | tried again | handled in the same pass |
| The core does not answer | nothing dropped, tried again | tried again on the next pass, as before |

Four things the ticket did not say:

- A status `gone` that the core did not take (it raised) was lost: the job had already left the watch. It now leaves after the event is stored.
- Closing a kept shell read the terminal a second time, and closed the session when that read failed, with the terminal not stopped. It now uses the first read.
- A listing that failed with something other than a `BackendError` was asked again for every job. It is now asked once per pass whatever fails, and each job is then read directly. Its log line now has the error's type.
- No existing test was changed. The new tests are in `tests/runner/test_done_unreadable.py`.

Left open:

- The 6 tests in `tests/e2e` skip here, because they need a pack that is not in this repo. The home's pack suites were run against this branch: 9 of 9 pass, with the same output as on main.
- Tested with the fake backend, not with live agents.
- While a terminal cannot be read, the owner is not told that words typed into it earlier may be lost. It was so before.
- `finished sessions: listing failed: …` is still written on every pass while the listing fails. It names no job.
- A pass now waits for every terminal that cannot be read, not only for the first. Each is read once by the watching and not again for the typing; the listing before it may read it too. When `hc` itself hangs, each one takes up to its timeout. Read in the code, not reproduced.
- A core that does not answer during the first pass's seeding of the watched jobs: the seeding is not tried again. Read in the code, filed as a bead.
- A kept shell that `hc` refuses to stop: its words leave the typing queue until the next restart or queued input. As before; read in the code, not reproduced.
