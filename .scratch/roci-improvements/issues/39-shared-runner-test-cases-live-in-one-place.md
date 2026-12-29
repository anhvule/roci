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

**Status:** resolved

- [x] The list of test ids before and after, compared
- [x] Each of five deliberate breaks of the product that these tests caught before is still caught
- [x] `python3 -m tests.leakcheck discover -s tests -t .` passes; the runner tests are not slower
- [ ] Lands as its own branch and pull request

## Answer

The shared cases are in three helper modules, and no runner test module imports from another one. No product file changed.

| Module in `tests/runner/` | What it holds |
| --- | --- |
| `_util.py` | `RunnerCase` as before, the shared words and event names, `Stopped`, the dialog cards, and `Worlds.case` |
| `_words.py` | words typed into a session: `TalkCase` ← `TypingCase` ← `CoreCase` ← `ClosingCase` |
| `_sleep.py` | sessions that sleep and wake: `SleepRunnerCase` ← `WakeCase` ← `RotationCase`, `UnreadableCase`; `SleeperCase` for a sleeper alone |

- **The chain:** the longest one was ten classes over nine test modules. It is now `RetryCase` ← `ClosingCase` ← `CoreCase` ← `TypingCase` ← `TalkCase` ← `RunnerCase`, and only the first is in a test module. A helper that one test module uses stays in that module. The bodies were moved by a script and not retyped.
- **A world per case:** `with self.case(how=how):` is a `subTest` whose world `setUp` builds and whose cleanups run when the case ends, also by a failure. It then takes everything the case set off `self`, so a later case cannot use a closed store. No runner test calls `setUp()` by hand any more (103 calls before), and `OrderCase.each`, which did the same in 29 loops, is gone. Four loops that shared one world without calling `setUp` have one per case too (`test_talk_unsure.py`, `test_talking.py`, two in `test_sleeping.py`).
- **`tests/test_key_press_direct.py`:** `create=True` is gone from both patches. With the constant renamed in a copy, the 3 cases that patch it fail. The file takes `TgWorld` and `tap` from `tests/telegram/_util.py`, where they are defined, and not from another test module.
- `README-dev.md` says where the helpers are and how to loop over cases.

Checked:

- **Test ids:** 2,484 before, and the same 2,484 after. Two are new: `tests/runner/test_case_worlds.py` tests `case` itself.
- **Five breaks of the product**, each in a copy with the old tests and in one with the new. The same tests fail, with the same number of failed cases:

| Break | Tests that fail, before and after |
| --- | --- |
| `session.input.sent` is stored without `tracked` | 56 |
| The line of a closed dialog is typed into any session | 15 |
| `session.input.unconfirmed` is not stored after the wait | 102 |
| The sleep pass ignores waiting words | 5 |
| A refused claim of a key press is taken for a claim | 4 |

- **The full suite** passes with the leak check: 2,486 tests, none skipped, run by module in 3 parts.
- **Time:** the runner tests take 20.5 to 21.4 s, and 20.6 to 21.1 s on main, run side by side twice.

One case is set up differently: the second case of `test_typed_once_whoever_sent_them` (`test_untyped_words.py`) called `begin()` after a `setUp()` that had begun already, so it had a second job beside the one it looked at. It now starts like the first case. Its assertions are the same.

Left open:

- `ruff` was not run, because it is not installed here. Unused names and imports were checked with a small script.
- Test modules outside `tests/runner` still import from each other: 7 in `tests/engine` (mostly `Base` of `test_talk_core.py`), 2 in `tests/board`, 1 each in `tests/jira` and `tests/api`.
- Three loops outside `tests/runner` still call `tearDown()` and `setUp()` by hand: two in `tests/api/test_token_prune.py`, one in `tests/test_key_press_direct.py`. They close the world before, but only when the next case begins.
- `tests/runner/test_audit_wave1_runner.py` has its own copies of the sleeping worker, `WORDS` and `CLAUDE_ID`. It imports from no test module, so it was left as it is.
