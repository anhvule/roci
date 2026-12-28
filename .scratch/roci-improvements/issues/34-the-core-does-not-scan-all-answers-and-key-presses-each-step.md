# 34: The core does not read every answered question and every key press on each step

**What to build:** two reads in `Core.step` return a set that only grows, on every step:

- `Store.unqueued_answers` (`roci/store/__init__.py:301-307`, used at `roci/engine/talk.py:407`) returns every answered job question since the cutover that has no `<Q>:typed` event. The runner never writes that key for `blocked` cards and picked answers (`roci/runner/runner.py:2664`), nor for manager and lookup answers whose job ended first. Those rows come back for ever. Each costs a `get_job` and `_typed_for_him`, which for rows that are not blocked reads the goal's `question.asked` events (`talk.py:324-334`).
- `Store.unclaimed_keys` (`store/__init__.py:309-315`) reads every `session.keys.queued` ever stored.

Rules:

- The cost of a step no longer grows with the number of answers and key presses that are settled. Filter in SQL, or keep a mark of how far the pass has looked; say which in the answer.
- What the owner is told, and when, is the same as today for every case tickets 16, 17 and 20 cover.
- A database written by an older core gives the same result. A new stored key is fine; a new event kind or field is not needed.

Left for later, not in this ticket: the runner's start-up reads of every input and key event (`runner.py:2034-2041`, `2109-2115`, `roci/runner/presses.py:43-56`), where `_seed_open` also counts a refused `session.input.typed` as an outcome and `open_inputs` does not; and token records of `done`, `failed` and `lost` jobs, which ticket 06 left unpruned, with a sweep that loads every job while it holds the store lock (`roci/api/tokens.py:59-78`).

**Blocked by:** 30 (same files), live-testing 02

**Status:** resolved

- [x] Measured on main first: rows read per step with 1,000 settled answers and 1,000 settled key presses
- [x] A test that fails on main: the rows each pass looks at stay flat while settled ones are added
- [x] The tests of tickets 16, 17 and 20 pass unchanged
- [x] The full test suite still passes; `roci test` and `roci replay` print the same
- [ ] Lands as its own branch and pull request

## Answer

A step no longer reads the answers and key presses that are settled. Each of the two passes keeps a mark of how far it has looked, and reads only the events after it. The filter is not in SQL: a `NOT EXISTS` on the `:typed` key still walks every row.

- **Answers:** kv `core:settled:answers` holds the newest `question.answered` or `you.tapped` event that was looked at, and the questions whose answer still waited then (`talk._unqueued`, `Store.answered_after`). The waiting ones are looked at on each step until they are typed or told. All others are settled for good, because an answer never changes. It also holds the owner's actor name: another name in the config makes other answers his, so then all are looked at once more.
- **Key presses:** kv `core:settled:keys` holds the event up to which every press is claimed or given up. A press that still waits holds the mark back, for 60 s at most.
- **Typed answers:** each leaves a sent row in `inbox`, and a step read that whole table five times. The new partial index `inbox_unsent` ends that. It is one line in the DDL, and an older core works with it.
- **After an error:** the mark moves only at the end of a pass, so a pass that fails is done again.
- **An older database:** it has no marks, so the first step looks at everything once. `Store.rebuild` drops them for the same reason.

Measured with 1,000 settled answers and 1,000 settled presses; an instruction is one step of SQLite's own program, so it also counts rows that are skipped:

| | main | now | now, with none |
| --- | --- | --- | --- |
| answers pass: rows read / queries / instructions | 2,000 / 1,003 / 72,038 | 0 / 5 / 83 | 0 / 5 / 83 |
| key press pass: instructions | 16,010 | 27 | 24 |
| whole step: instructions | 88,370 | 464 | 445 |
| whole step with 1,000 typed answers instead: instructions | 39,370 | 445 | 445 |

`tests/engine/test_settled_reads.py` has 15 tests. 5 fail on main (the cost of each pass and of a whole step); the others guard what must stay, two of them the results of the two kept `Store` methods. No existing test was changed. All of 13 deliberate breaks of the fix are caught. 400 random histories (answers, taps, presses, ends, retries, sleeps, core restarts, rebuilds, another owner actor) gave the same events, messages and inbox on main and here. The whole suite passes in parts under `tests.leakcheck` (2,403 tests: 6 skipped in `tests/e2e`, 2 expected failures in `tests/rehearsal`). `roci test` prints the same as on main for the three built-in packs, and so does `roci replay` for a goal with an answer and a key press.

No new event kind or field. `Store.unqueued_answers` and `Store.unclaimed_keys` stay as they were, because a home's pack may call them; the core calls neither any more. It uses two new methods, `Store.answered_after` and `Store.unclaimed_keys_after`, which take a start and also return how far they looked.

Left open:

- The homes' pack suites, CI and the pull request.
- While an answer of his waits in the inbox, each step still reads the `question.asked` events of that one goal (`_typed_for_him`). It ends when the answer is typed or withdrawn.
- An answer whose pass raises on every step still stops the ones after it, as before.
- The two reads the ticket leaves for later: the runner's start-up, and the token records.
