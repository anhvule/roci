# 10: Sleeping sessions moved out of the runner

**What to build:** The runner's handling of sleeping sessions (deciding a session is asleep, closing its terminal, cancelling the sleep when the agent turns busy, waking it) lives in its own class instead of inside the large runner class. The runner holds that class and calls it from the same points in its pass as today.

This is a pure move with no behaviour change. Follow the shape used for the lease extraction: a separate class with a narrow interface, not a mixin. Any method name that tests or packs call on the runner stays there as a thin forwarding method. A behaviour fix found on the way goes in its own pull request.

Sleeping sessions already have their own runner test file. It should pass without edits.

**Blocked by:** 08 (Lease logic moved out of the API class)

**Status:** resolved

- [x] Sleep handling lives in its own class in the runner package, held by the runner
- [x] The existing sleeping-session runner tests pass unchanged
- [x] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [x] Lands as its own branch and pull request (the owner asked for a PR per ticket)

## Answer

Sleep handling lives in `SessionSleeper` (`roci/runner/sleeping.py`). `Runner` builds one as `runner.sleeping` and calls it from the same points in its pass: `tend_sleep()`, `asleep(…)`, `tend_asleep(…)` and `maybe_rotate_context(…)`.

The moved methods keep their text. Their names lose the underscore, and `_sleep_at` is now set in the constructor. The two intervals and the state only these methods use moved with them. `runner._slept_todo` stays readable, because a test reads it. No forwarding method was needed: no test or pack in this repo calls a moved name.

Two things for ticket 11:

- Starting the new terminal stays in `Runner._resume`, which talk jobs use too. `_watching_stop` also stays, because it changes the runner's own lists of finished jobs.
- Each argument of the class is a function that asks the runner at the call. Existing tests replace `runner.emit` and `runner.client` on a built runner, so a copy would be stale.

10,410 runner passes in 491 scenarios, 400 of them random, gave byte-identical events, database tables, log lines and backend calls on main and on the branch. The comparison caught each of 65 ways the branch was broken on purpose. Three of those show only in the recorded calls between the class and the runner, not in those four outputs. `tests/runner/test_sleeping.py` tests the class without a runner. Pull request: #13.

Left open:

- The homes' pack suites were not run, because they are not in this repo. Run them before this is merged.
- Three bugs that were there before, not fixed here:
  - If the backend cannot read one terminal marked asleep, the sleep pass ends there every time, and the sessions after it stay open until it can be read.
  - If the core refuses `session.slept` at the context cap, the terminal is already stopped but the session stays open, and the next pass starts a new terminal.
  - If the core refuses `session.woke`, a new terminal is started and stopped again on every pass.
