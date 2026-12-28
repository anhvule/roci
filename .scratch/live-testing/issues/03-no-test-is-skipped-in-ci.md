# 03: No test is skipped in CI

**What to build:** `spec.md`, part 2.

- `tests/e2e/test_build_ticket.py:20` and `tests/e2e/test_talk_goal.py:18` skip unless `<repo>/../packs/dev` exists (`tests/e2e/_world.py:39`). They are the suite's 6 skips, here and in CI. Make them run on the rehearsal pack of ticket 01 when there is no dev pack; inside a home that has one they use it as today. If the rehearsal pack needs a second worker for them (a build worker and an answerer), add it.
- CI fails when any test is skipped: `tests/leakcheck.py:121` passes on a skip today. The check is on in CI through a flag or env; a local run without tmux or Chrome still passes and prints what it skipped.
- `ApiServer.stop()` costs about 0.24 s a test: `httpd.shutdown()` waits on `poll_interval=0.2` (`roci/api/server.py:201-211`, `tests/api/_util.py:48`), which makes `tests/api` take 26 s for 159 tests. Make the stop prompt for tests without changing how the server behaves for an instance.
- Three tests prove that something did not happen by sleeping, so they can pass wrongly under load: `tests/api/test_leasing.py:89`, `tests/runtime/test_notify.py:52` (and `tests/agents/test_service.py:76`, which roci-improvements 29 fixes). Give each a signal to wait for.

**Blocked by:** 01

**Status:** ready-for-agent

- [ ] CI reports 0 skipped on Python 3.11 and 3.13
- [ ] A test skipped on purpose fails CI
- [ ] `tests/api` time before and after, in the answer
- [ ] The full test suite still passes
- [ ] Lands as its own branch and pull request
