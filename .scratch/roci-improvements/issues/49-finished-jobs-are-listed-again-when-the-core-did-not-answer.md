# 49: The runner lists the finished jobs again when the core did not answer at its start

**What to build:** in its first pass `Runner._tend_finished_inputs` (`roci/runner/runner.py`) lists the jobs that finished before it started, to go on watching their open sessions. It sets `_finished_seeded` before it asks the core. When one of those calls fails, the listing is never tried again until the runner restarts. Found by two workers (bead ro-spz, ticket 48) and confirmed from the code in the review of ticket 48; not reproduced yet.

What is lost until the next restart, for each job that finished before the start and is not listed:

- No `session.status` is stored, so a workflow that waits for a finished run to be at rest can wait for ever.
- Its dialogs are not looked at, and that its session is gone is not stored.

Words to such a job are still typed. It is silent: one log line, then nothing.

Rules:

- The flag is set only when all three lists were read. Until then each pass tries again. Adding a job twice does no harm.
- Jobs found before the call that failed are watched in that same pass or the next one, not lost.
- What ticket 48 built stays: words to active jobs are followed up also in a pass where this listing fails. Say in the answer whether they are today.
- Look at the other flags that are set once at the start in `roci/runner` (`open_seeded` in `delivery.py` is set after its reads). List any other that is set too early; fix it here if it is the same small change.

**Blocked by:** nothing

**Status:** ready-for-agent

- [ ] Reproduced on main first
- [ ] Tests first, failing on main: a failure of the first, the second and the third list
- [ ] No existing test is changed, or each change is listed with its reason
- [ ] The full test suite still passes with `--no-skips`
- [ ] Lands as its own branch and pull request
