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

**Status:** ready-for-agent

- [ ] The runner's events, log lines and backend calls are the same on main and on the branch over the scenario set ticket 10 used, apart from the named changes
- [ ] A test that a key is forgotten when its job ends
- [ ] No existing test is changed, or each change is listed with its reason
- [ ] The full test suite and the rehearsal pass
- [ ] Lands as its own branch and pull request
