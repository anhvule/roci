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

**Status:** resolved

- [x] Reproduced on main first
- [x] Tests first, failing on main: a failure of the first, the second and the third list
- [x] No existing test is changed, or each change is listed with its reason
- [x] The full test suite still passes with `--no-skips`
- [ ] Lands as its own branch and pull request

## Answer

The listing is a method of its own now, `Runner._list_finished`. It sets `_finished_seeded` after the three lists were read. When a call fails, the jobs found so far are watched in the same pass, the rest of the pass goes on (words are typed and followed up), and every pass lists again until all were read. The failure is logged once while it lasts, no longer as the end of the pass.

**Words to active jobs, on main today:** they were not followed up in the pass where the listing failed, because the error ended the pass before `_settle_inputs`. They were in the next one, because the listing was never tried again. With only the flag moved, a list that keeps failing would have held them back for as long as it lasts. So a failed listing does not end the pass any more.

**Words to a finished job that is not found yet** wait. On main they were judged on the status an earlier runner had stored, so the owner could be told that words may not have arrived although the agent had acted on them. While the listing is not complete, `_settle_inputs` leaves out each job with input to follow up (`InputDelivery.followed`) that is neither held nor watched.

**Any error counts, not only a core that does not answer.** With the flag set last, an unexpected error in the listing would otherwise end every pass from then on.

**The other flags in `roci/runner`:** none is set too early. `InputDelivery.open_seeded` and `KeyPresses._seeded` are both set after their reads. Two reads of `Runner.start` have no flag, but are also never tried again when they fail (a log line only): the pause scopes the core holds (`_open_scopes`) and the session id lookups (`_seed_lookups`). Each needs a retry of its own, so they are not in this change (bead ro-pqw).

**Tests.** Nine are new, in `ListedAgainTest` (`tests/runner/test_done_unreadable.py`); no existing test is changed.

- Failing on main, committed before the fix: the sessions are watched, and a gone one is stored, after a failure of the first, the second and the third list; a goal the core did not answer for; words to a job that is not listed yet are not judged.
- Passing on main, committed before the fix, to hold what was there: jobs found before the failed call are watched; words to a done job are typed; words to an active job are followed up; one log line, and no more listing once all were read.
- Added with the fix: `test_nor_when_the_core_ends_the_pass_at_a_watched_one`. It fails when the jobs not found yet are left out only in a pass that goes to its end.

The suite ran by module, three at a time, under `tests.leakcheck --no-skips`: 147 modules, 2,571 tests, all passed, none skipped.

Left open:

- While the listing is not complete, words to a cancelled job, or to one that waits to be leased again, are not followed up either: the runner cannot tell them from a finished job without another call. They are once all lists were read.
- One failed or lost job whose goal the core never answers for keeps the listing incomplete, and the jobs after it in the lists are not watched meanwhile. On main they were not watched at all.
- With a core that is down altogether, each pass makes one more failed call until the finished jobs are listed.
- Bead ro-spz has the first report of this and can be closed when this lands.
- The homes' pack suites, CI and the pull request. `ruff` is not installed here; the change adds no import and no unused name.
