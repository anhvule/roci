# 38: One way to log a thing once, and one wrapper for a pass that may fail

**What to build:** tickets 07 to 28 each added their own "log this once" set and their own try-and-carry-on block. A refactor with no behaviour change except where named below.

Log once, twelve places:

- Runner side: `Runner._log_once` / `_once_logged`, `SessionSleeper._log_once` / `_slept_logged`, `SessionSleeper._refused`, `_finished_said`, `_held_logged`, `_dialog_logged`, `_closing_logged` / `_log_dialog`, `_resumed_stored` / `_resumed_found`. Only `_slept_logged` and `_finished_said` are ever emptied.
- Core side: `Api._bad_times` (`roci/api/app.py:234, 750`), `CoreLoop._sleep_errors` (`roci/runtime/loop.py:44, 157`), `RestartService._wait_error` (`roci/runtime/restart.py:141, 193`), `TelegramService._log_once` (`roci/telegram/service.py:1268`), which shares the `_failed` set with unrelated keys.

Passes, six copies: `rehome`, `tell_unsure`, `key_presses`, `undelivered`, `closed_dialogs` and `keep` in `roci/engine/core.py:328-409` repeat the same try / `strict` / `_log.exception` / `kv_set("core:error:…")` block. `mark_answers` (line 444) has none.

Rules:

- One small helper, keyed, that forgets a key when its condition ends or its job is gone, so no set grows for the life of the process. The log lines and when they appear stay the same.
- One `_guarded(name, fn)` in the core. Named changes of behaviour, each with a test: the `core:error:<name>` key is cleared when the pass next succeeds (nothing reads these keys today, and none is ever cleared); a pass that fails on every step logs its traceback once while it fails, then one line when it recovers; `mark_answers` runs inside it.
- `_dialog_logged` means two things today: "a pick was refused or never seen" (`roci/runner/runner.py:2773, 2800`) and "never try to close this dialog" (2812, 2844). After a refused pick, a later close of the same question returns early while `_tend_dialogs` still reports a close, which hides the blocked question. Split it into two names. If the split changes what happens, stop and write that up as its own ticket with a failing test.
- `tell_undelivered` gates three unrelated passes (`core.py:297, 361, 371, 386`). Renaming a constructor argument breaks the rule; leave the name, and say in its comment what it gates.
- Stale comments found by the review are fixed here: `roci/runner/talking.py:22`, `_rest_guard` (`runner.py:1757-1760`), `roci/talk.py:508-510` and `:542`, the `Core.step` docstring (`core.py:6-17`), `roci/api/leasing.py:200`, `roci/api/tokens.py:45-46`.

**Blocked by:** 30, 31, 32, 34, 35, 36 (they change the same code), live-testing 06 (the live instance gets the fixes before the refactors)

**Status:** resolved

- [x] The runner's events, log lines and backend calls are the same on main and on the branch over the scenario set ticket 10 used, apart from the named changes
- [x] A test that a key is forgotten when its job ends
- [x] No existing test is changed, or each change is listed with its reason
- [x] The full test suite and the rehearsal pass
- [ ] Lands as its own branch and pull request

## Answer

**Log once.** `Once` (`roci/once.py`) holds what was said, by key. All twelve places use it. A key is forgotten when its condition ends: a read works again, a time can be read, a sync no longer meets the item. The runner's notes are by job, and `Runner._forget_gone` drops them at most once a minute, at the end of a pass. A job counts as gone when it is `done`, `cancelled` or `cleaned`, or its goal is over, and the runner no longer watches it. A `failed` or `lost` job is kept until then, because a retry runs under the same id and would log its lines again.

**One guarded pass.** `Core._guarded(name, fn)` runs `mark_answers`, `key_presses`, `closed_dialogs`, `rehome`, `undelivered` and `keep`. `tell_unsure` is no longer such a pass: since a later ticket it takes one event at a time (`Core._tell`), with its own retry. Its key and the one of `keys` stay while a notice is untold. The named changes have their tests in `tests/engine/test_guarded_passes.py`. A key that an older core left is removed too. The ticket says nothing reads these keys; today the smoke check does (`tests/live/instance_smoke.py`), and it now passes again once a pass has recovered.

**`_dialog_logged`** is now `_pick_logged` and `_dialog_left`. Asking only the second one in `_dialog_close` does change what happens, so `_dialog_close` still asks both. The bug is ticket 45, with a test that fails on main.

**Comments.** All the named ones are corrected. `leasing.py:200` has no comment today; I took it to mean the line there that checked a type `_load_caps` already guarantees, and removed that check.

**The comparison.** Ticket 10's scenarios are not in the repo, so I wrote new ones: every runner test (1,623 recordings, 26,494 passes) and 600 random scenarios (80,642 passes) with a core and a terminal program that fail or refuse for a while. Events, tables, log lines and backend calls were the same on main and on the branch. Not compared: ids and process numbers made at random, the `commit` in `runner.online`, and the reads `_forget_gone` itself makes, which the random scenarios never let fail. Those reads are new; when one fails, the notes are kept until the next try.

I broke the branch on purpose in 16 ways. 90 random scenarios caught 11 of them, and the unit tests caught 4 more. The last one, a dialog's unreadable screen logged on every try, was caught by neither, so `ScreenTest` in `tests/runner/test_log_once.py` was added for it.

No existing test is changed.

Left open:

- The homes' pack suites were not run. Run them before this is merged. ruff is not installed here; unused imports and names were checked with a small script.
- An error that comes back after it had ended is logged again. Before, the runner's config and adapter lines, the Telegram reads and the two times in the core were logged once for the life of the process.
- When `mark_answers` fails on the very first step, the step goes on and nobody is told of a lost answer until the cutover is stored. An answer typed in between is never told.
- `_start_fails`, `_ctx_checked`, `_usage_reported`, `_rl_checked`, the core watch's `_logged` and Telegram's `_update_fails` are not in the ticket's list and were left alone.
