# 30: An error while telling the owner about one event does not lose the notices after it

**What to build:** two passes of `Core.step` act only on the events of the batch being folded: `tell_unsure(events)` and `key_presses(now, events)` (`roci/engine/core.py:340-366`, called at 459-460). Each wrapper catches any exception, logs it and returns, and the cursor then moves past the batch (line 476). Neither `talk.tell_unsure` (`roci/engine/talk.py:493`) nor `presses.tell` (`roci/engine/presses.py:58`) keeps one event's failure from the next.

So when the work for one event raises (a locked database, a body in a shape nobody expected), every later "your words may not have arrived" and "your key was not pressed" notice in that batch is never sent. Only a log line and a `core:error:*` key remain. `undelivered` and `closed_dialogs` look at stored state on every step, so they recover; these two do not.

Rules:

- A failure for one event costs at most that event's notice in that step. The notices for the other events of the batch are sent.
- A notice that failed is sent on a later step when the cause has gone. The `…:told` keys already say what was told; nothing is told twice.
- An event whose body can never be handled is named once in the log and does not hold up the others.
- No new event kind or field unless the ticket cannot be done without one; then it is optional and named in the answer.

**Blocked by:** live-testing 02

**Status:** resolved

- [x] Tests first, failing on main: the first of three events raises once, and all three notices arrive in the end, each once
- [x] A test for an event that raises every time: the other two arrive, the log has it once
- [x] No existing test is changed, or each change is listed with its reason
- [x] The full test suite still passes; `roci test` prints the same for the built-in packs
- [ ] Lands as its own branch and pull request

## Answer

An error while the owner is told about one event now costs only that event's notice, and only until the cause has gone. The other notices of the batch are sent in the same step. The one that failed is sent on a later step, and nothing is sent twice.

- **One event at a time:** `Core._tell` gives `talk.tell_unsure` and `presses.tell` each event of the batch on its own. An event that raises is kept in kv `core:untold:<unsure|keys>:<seq>`, with the error as its value. The `core:error:unsure` and `core:error:keys` keys are set as before.
- **Again on each later step:** `Core.tell_again` runs before the rounds and tries each kept event. When it works the key is removed. The `…:told` keys keep a notice from being sent twice.
- **Once in the log:** the traceback is logged when an event is first kept. Later failures of it are debug lines, which the core shows only with verbose logging.
- **Several messages in one result:** a talk job's result can name many messages in `unsure_inputs`. `tell_unsure` now goes on after one that raises and raises the error at the end, so a message that always fails does not hold up the others of its event. The text of a notice moved to `_unsure_text`; the words are the same.
- **A database that stays locked:** then the event cannot be kept either. The step raises before the cursor moves, and the next step reads the whole batch again.

No new event kind or field. The kv keys are new; an older core ignores them.

`tests/engine/test_notice_errors.py` has 19 tests, 13 of which fail on main; the others guard what must stay. No existing test was changed. The event that raises every time is a real one: a seq too large for the store to look up. All of 10 deliberate breaks of the fix are caught. A trial with a second connection that held the lock gave no notice while it was locked and all three after. The whole suite passes in parts under `tests.leakcheck` (2,348 tests: 6 skipped in `tests/e2e`, 2 expected failures in `tests/rehearsal`). `roci test` prints the same as on main for the three built-in packs.

Left open:

- The homes' pack suites, CI and the pull request.
- An event that fails every time is tried again on every step, with no limit. That is one cheap try per step, and its key stays in kv.
- Notices that were lost before this change are not sent now: nothing recorded which they were.
- `core:error:unsure` and `core:error:keys` are still never cleared. Ticket 38 does that. It should keep `core:untold:…` as it is.
