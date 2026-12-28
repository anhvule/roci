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

**Status:** ready-for-agent

- [ ] Tests first, failing on main: the unreadable job first and last, `BackendError` and another error, in the watching and in the typing step, and a dialog step that fails
- [ ] The words of the unreadable job are typed once when it can be read again, also after a runner restart
- [ ] No existing test is changed, or each change is listed with its reason
- [ ] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [ ] Lands as its own branch and pull request
