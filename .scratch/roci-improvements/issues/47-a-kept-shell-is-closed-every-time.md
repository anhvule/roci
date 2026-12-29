# 47: A kept shell with waiting words is closed every time

**What to build:** `tests.e2e.test_talk_goal.TalkGoalE2E.test_a_kept_shell_is_closed_and_his_words_rehomed_and_delivered` timed out twice on 2026-12-29, on two branches that did not touch that code: once in CI on Python 3.11, once on a worker's machine while other suites ran beside it. Both times it waited for "the kept shell closed". The runner log of the CI run ends with `J-2: talk turn delivered; its session stays open`. Alone, the test passed 5 times of 5. It runs in CI only since live-testing 03.

In the test a talk job is done, its agent exits and leaves a shell (`kill_agent`), and the owner sends words. The runner must close that shell so that the words are moved to a new talk job. If the runner can miss this for good, the owner's words wait for ever on a live instance.

- Find out why the wait can time out: reproduce it (many runs, also under load), or show from the code what order of events leaves the shell open. Say whether the product can get stuck, or only be slow, or whether the test is at fault.
- Fix the cause where it is. If it is the test (for example a step that races the runner's pass), fix it without loosening what it checks.
- Do not just raise the timeout.

**Blocked by:** nothing

**Status:** ready-for-agent

- [ ] Reproduced, or the cause shown from the code, with the numbers (runs, failures)
- [ ] A test that fails on main for the cause found, where one is possible
- [ ] No existing test is changed, or each change is listed with its reason
- [ ] The full test suite still passes with `--no-skips`
- [ ] Lands as its own branch and pull request
