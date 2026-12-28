# 03: No test is skipped in CI

**What to build:** `spec.md`, part 2.

- `tests/e2e/test_build_ticket.py:20` and `tests/e2e/test_talk_goal.py:18` skip unless `<repo>/../packs/dev` exists (`tests/e2e/_world.py:39`). They are the suite's 6 skips, here and in CI. Make them run on the rehearsal pack of ticket 01 when there is no dev pack; inside a home that has one they use it as today. If the rehearsal pack needs a second worker for them (a build worker and an answerer), add it.
- CI fails when any test is skipped: `tests/leakcheck.py:121` passes on a skip today. The check is on in CI through a flag or env; a local run without tmux or Chrome still passes and prints what it skipped.
- `ApiServer.stop()` costs about 0.24 s a test: `httpd.shutdown()` waits on `poll_interval=0.2` (`roci/api/server.py:201-211`, `tests/api/_util.py:48`), which makes `tests/api` take 26 s for 159 tests. Make the stop prompt for tests without changing how the server behaves for an instance.
- Three tests prove that something did not happen by sleeping, so they can pass wrongly under load: `tests/api/test_leasing.py:89`, `tests/runtime/test_notify.py:52` (and `tests/agents/test_service.py:76`, which roci-improvements 29 fixes). Give each a signal to wait for.

**Blocked by:** 01

**Status:** resolved

- [ ] CI reports 0 skipped on Python 3.11 and 3.13
- [ ] A test skipped on purpose fails CI
- [x] `tests/api` time before and after, in the answer
- [x] The full test suite still passes
- [ ] Lands as its own branch and pull request

## Answer

The suite skips nothing where tmux and Chrome are installed, and CI's command now fails on a skip.

- **The end-to-end tests:** with no `packs/dev` beside the repo, `tests/e2e/_world.py` copies the rehearsal pack instead. The pack gained a `ticket` workflow (build, wait for the merge, cleanup), the workers `builder` and `answerer`, and a `linear.status` effect that does nothing. Both workers are `live = false` in the pack, so a rehearsal instance never starts them and its questions pass the answerer by; the e2e tests switch them on in their own copy. No expectation of the 6 tests changed.
- **Skips:** `tests/leakcheck.py` lists every skipped test with its reason. With `--no-skips`, which the workflow passes, a skip fails the run.
- **The slow stop:** `ApiServer` takes an optional `stop_poll_s`. The default is the 0.2 s it had, so an instance behaves as before; the tests pass 0.01 s.
- **The two sleeps:** `test_leasing` waits until the second runner either waits for the lease lock or has read the ready jobs. `test_notify` waits until the Telegram sync has handled every event stored when the goal was done.

| Check | Result |
| --- | --- |
| `tests/api`, 159 tests, Python 3.15 | 25.4 s before, 4.8 to 5.0 s after |
| The whole suite with CI's command, in parts, Python 3.11 | 2,324 tests pass, 0 skipped |
| No tmux and `ROCI_SKIP_BROWSER` set, three modules | 17 skips listed; exit 0 without the flag, 1 with it |
| The lease lock taken out; `notify` made to announce | each is caught by its test |
| `test_leasing` and `test_notify`, 20 runs beside other suites | all pass |
| A mock home with a `packs/dev` (a renamed copy of the rehearsal pack with a `NorthAdapter`) | the 6 tests take that pack and pass |

Left open:

- Not run in CI, on Linux or on Python 3.13, which is not installed here. The first two boxes wait for CI; the second is covered by `tests/test_leakcheck.py`.
- Not run with a home's real dev pack. The overseer does that with the homes' pack suites.
- The 6 end-to-end tests add about 28 s to a CI run, more than the 20 s that `tests/api` saves. Why they take over 4 s each was not looked into.
- `ruff` is not installed here. Unused imports were checked with a small script.
- No CHANGELOG line: a home notices nothing.
