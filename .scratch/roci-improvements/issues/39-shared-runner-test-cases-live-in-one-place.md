# 39: The runner tests share their cases through one helper module, not through each other

**What to build:** the runner test files of tickets 12 to 26 build on each other:

- Base classes inherit across test modules ten deep: `RetryCase` ← `LineCase` ← `UndeliveredCase` ← `AnswerCase` ← `RunCase` ← `OutcomeCase` ← `DoneCase` ← `UnsureCase` ← `TalkCase` ← `RunnerCase` (`tests/runner/test_dialog_retry.py:15`, `test_dialog_lines.py:12`, `test_answer_undelivered.py`, `test_answer_unsure.py:10`, `test_run_unsure.py:15`, `test_typing_outcome.py:11`, `test_done_unsure.py:13`, `test_talk_unsure.py:14`). Constants (`WORDS`, `SENT`, `UNSURE`, `Stopped`, …) are imported from one test module into another. A change to one ticket's tests can break eight files.
- 97 tests call `self.setUp()` by hand inside a `subTest` loop (15 in `test_dialog_retry.py`; 11 each in `test_run_unsure.py`, `test_key_presses.py`, `test_answer_undelivered.py`). Each call builds a new store and temp folder without closing the last, and a failure in one case leaves the later ones on shared state.

Rules:

- The shared cases, helpers and constants move to `tests/runner/_util.py` (or a module beside it). No test module imports from another test module.
- Each case of a `subTest` loop gets a world of its own that is closed when the case ends: separate tests, or one helper that builds and tears down a fresh world.
- The same test ids exist before and after, or each one that goes is listed with the test that covers it now. No assertion is weakened.
- Product code is not touched.
- Also here: `tests/test_key_press_direct.py:120, 193` drop `create=True` from the patch of `roci.keypress.DIRECT_TIMEOUT_S`, so a renamed constant fails the test instead of doing nothing.

Not in this ticket: `tests/api/test_lease_steps.py` tests private steps of the lease pass one by one. It stays as it is until leasing is changed again.

**Blocked by:** 35, 36 (they add tests to these files), live-testing 06

**Status:** ready-for-agent

- [ ] The list of test ids before and after, compared
- [ ] Each of five deliberate breaks of the product that these tests caught before is still caught
- [ ] `python3 -m tests.leakcheck discover -s tests -t .` passes; the runner tests are not slower
- [ ] Lands as its own branch and pull request
