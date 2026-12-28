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

**Status:** ready-for-agent

- [ ] Tests first, failing on main: an unreadable terminal first, last and between others; one that can be read again later; a runner restart in between; an unexpected error for one session
- [ ] No existing test is changed, or each change is listed with its reason
- [ ] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [ ] Lands as its own branch and pull request
