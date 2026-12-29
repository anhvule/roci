# 47: A kept shell with waiting words is closed every time

**What to build:** `tests.e2e.test_talk_goal.TalkGoalE2E.test_a_kept_shell_is_closed_and_his_words_rehomed_and_delivered` timed out twice on 2026-12-29, on two branches that did not touch that code: once in CI on Python 3.11, once on a worker's machine while other suites ran beside it. Both times it waited for "the kept shell closed". The runner log of the CI run ends with `J-2: talk turn delivered; its session stays open`. Alone, the test passed 5 times of 5. It runs in CI only since live-testing 03.

In the test a talk job is done, its agent exits and leaves a shell (`kill_agent`), and the owner sends words. The runner must close that shell so that the words are moved to a new talk job. If the runner can miss this for good, the owner's words wait for ever on a live instance.

- Find out why the wait can time out: reproduce it (many runs, also under load), or show from the code what order of events leaves the shell open. Say whether the product can get stuck, or only be slow, or whether the test is at fault.
- Fix the cause where it is. If it is the test (for example a step that races the runner's pass), fix it without loosening what it checks.
- Do not just raise the timeout.

**Blocked by:** nothing

**Status:** resolved

- [x] Reproduced, or the cause shown from the code, with the numbers (runs, failures)
- [ ] A test that fails on main for the cause found, where one is possible
- [x] No existing test is changed, or each change is listed with its reason
- [x] The full test suite still passes with `--no-skips`
- [ ] Lands as its own branch and pull request

## Answer

The test is at fault; the product cannot get stuck here. The runner closes a kept shell only after two readings `KEPT_SHELL_S` = 15 s apart, on purpose, and `World.until` in `tests/e2e/_world.py` waits `TIMEOUT_S` = 15 s. The two are the same length, so the test passed only by a rounding gain: the runner's clock has whole seconds, so the 15 s are over up to one second early, depending on the fraction of the second in which the wait begins. A wait that begins at the top of a second gains nothing and times out; a slow machine, whose passes take longer, uses up what is left. The log ends with "its session stays open" because the runner logs nothing between the first reading and the close.

In a live instance the words go on at the first pass after those 15 s, whatever the fraction. A runner restart forgets the first reading, looks at every done job again, and starts the 15 s anew.

On unchanged code (macOS, Python 3.15, other work running beside it):

| Runs | Result |
| --- | --- |
| The test as it is | 1 of 3 timed out |
| The limit raised to 40 s, to measure only | 9 of 9 closed, 14.11 to 14.53 s after the wait began; the later in the second it began, the sooner |
| The 15 s limit, the wait begun at .00 / .02 / .50 of a second (one run each) | timed out / passed / passed |

The fix is in the test only. It waits until the runner has read the kept shell once, checks that the shell is still open, and puts the runner's clock `KEPT_SHELL_S` ahead, so the second reading comes on the next pass. No timeout was raised. After the fix the test passed at .00, .50 and .98 (one run each) and 10 times of 10 in a row, and takes about 2 s instead of 16 s.

**The changed test:** `test_a_kept_shell_is_closed_and_his_words_rehomed_and_delivered`, for the reason above. Every check it had is still there; "one reading does not close it" is new. In two copies with the runner broken on purpose it fails as it should: when the shell is never closed ("timed out waiting for the kept shell closed"), and when it is closed on the first reading ("one reading does not close it").

**No separate test that fails on main:** the runner does what it should, so there is no product fault to hold. The old test itself fails on main when its wait begins at the top of a second.

The whole suite ran by module, three at a time, under `tests.leakcheck --no-skips`: 142 modules, 2,492 tests, all passed, none skipped. No CHANGELOG line: a home notices nothing.

Left open:

- The test reads `runner._kept_seen`, a private field, to know that the first reading was made. If that field is renamed the test fails at once, with a clear error.
- The suite was not run in one piece, nor on Python 3.11 or 3.13, where CI saw the timeouts; CI does that.
- The homes' pack suites, CI and the pull request. `ruff` is not installed here; the imports of the changed file were checked with a small script.
