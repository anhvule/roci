# 40: Delivery of the owner's words moved out of the runner class

**What to build:** tickets 10 and 11 moved sleeping sessions and talk jobs out of `Runner`. The code that types the owner's words and follows what became of them (tickets 12 to 19 and 22) stayed, and is the hardest part of `roci/runner/runner.py` (3,229 lines) to follow:

- About 240 lines in `runner.py:1895-2133`, over five parallel stores: `_open`, `_unsure`, `_untyped`, `_outbox`, `_no_sign` (209-215).
- Entries are lists read and changed by position (`item[2] = since` at 2058, `item[3]` at 1973, `item[0] == jid` at 1997 and 2990). `_unsure` holds tuples of another shape.
- The rules without state (`open_inputs`, `unsure_inputs`, `SENT`, `TYPED`, …) are in `roci/runner/talking.py:22-113`, though run jobs and done jobs use them too, and `runner.py:44` imports them back.
- `_tend_finished_inputs` also settles the open and unsure words of active jobs (2157-2158): an error from the core while it watches one finished job skips that for every active job on that pass, and the name hides it.

A move with no behaviour change, in the shape of tickets 08, 10 and 11:

- One class in the runner package owns the five stores and the code on them, with one small record type per input in place of the positional lists. The rules without state move beside it; `talking.py` keeps the old names as imports.
- Its interface to `Runner` is a short list of named methods, not a bundle of lambdas. For the two classes that exist, only the seams this move touches are narrowed: `TalkJobs` takes 24 callables and `SessionSleeper` 14 today (`runner.py:258-283`), `Runner._store_resumed` calls the private `sleeping._taken` (2516), and `Runner._resume` sets seven talk fields and calls back into `talking` (3199, 3216-3228).
- Settling the words of active jobs gets its own named step in the pass. That it no longer depends on the finished jobs is a change of behaviour: do it in a second pull request with its own test, after the move.
- Any name that a test or a pack calls on the runner stays as a thin forwarding method. Names that tickets 10 and 11 took off `roci.runner.runner` without an alias (`_tend_sleep`, `_asleep`, `_tend_asleep`, `_maybe_rotate_context`, `_start_talk`, `_tend_talk`, `_talk_tab`, `_fresh_note`, `_talk_retry`, `_talk_ready`, `_talk_over`, `TALK_DELIVERED`, `TALK_SILENT_S`, `TALK_START_TRIES`, `TALK_STARTS_PER_TICK`, `_hc_reported`) are checked against each home's packs and tests; one that is used gets its alias back here.

Left for later, not in this ticket: the full narrowing of the `Runner` seams and of `JobLeaser` to `Api` (five bound methods and a lazy `config`, `roci/api/app.py:228-232`); the long functions `_resume`, `Runner.tend`, `tend_sleep`, `maybe_rotate_context` and `tend_asleep`; the repeated event reads with no cache for one pass (`sleeping.py:67-71`, `runner.py:1901`); the key-press call site that exists twice with different rules for "this machine" (`app.py:1209-1226`, `roci/telegram/service.py:462-486`); the three walks of the `rehomed_from` chain; and `roci/keypress.py:128`, which compares the screen without the configured secrets scrubbed, unlike the runner.

**Blocked by:** 38, 39, live-testing 06

**Status:** resolved

- [x] Events, database tables, log lines and backend calls are byte-identical on main and on the branch over the scenario set of ticket 10, with scenarios added for each of tickets 12 to 19 and 22, and random faults
- [x] The comparison catches each of at least 30 deliberate breaks of the branch
- [x] The new class has a test file that needs no runner
- [x] The existing runner tests pass unchanged
- [x] The full test suite and the rehearsal pass
- [ ] Each home's pack suites pass against the change
- [ ] The move and the named change of behaviour land as two pull requests

## Answer

The delivery lives in `InputDelivery` (`roci/runner/delivery.py`), held as `runner.delivery`. It owns the five stores and the code on them. `open`, `unsure` and `untyped` hold one `Input(job, goal, since, error, again)` per input, `outbox` one `Outcome`; `no_sign` stays a set. The words of a job whose session did not wake (`Runner._unwoken`, from later tickets) moved too, as `untold`, because the same step of the pass handles them. The rules without state are in the same module, and `talking.py` still has their public names.

**The interface.** The runner calls `type_input`, `held_back`, `store_outcomes`, `settle`, `last_look`, `mark_no_sign`, `not_woken`, `woken` and `give_up`; `TalkJobs` calls `unsure_of` and `held_back`. The class gets the runner itself and uses only what the `Host` protocol names: six attributes, `clock` and `emit`. What is next in the inbox, and whether it may be typed now, stay on the runner.

**The seams it touches.** `TalkJobs` takes the delivery in place of two callables (23 arguments now). `Runner._resume` calls `talking.resumed(…)` and `talking.resume_failed(…)` and sets no talk field itself. `sleeping._taken` is `taken`. `SessionSleeper` still takes 14: this move touches none of them.

**The named step** is `Runner._settle_inputs`, at the same point of the pass as before. That it no longer depends on the finished jobs is ticket 48, with a test that fails on main.

**Kept on the runner:** `_type_input`, and `_open`, `_unsure`, `_untyped`, `_no_sign`, `_open_seeded` and `_seed_open`, which tests read or set. No test or pack in this repo uses a name that tickets 10 and 11 took off, so none got its alias back.

**The comparison.** Ticket 10's scenarios are not in the repo, so I wrote new ones: every runner test, which covers tickets 12 to 19 and 22, and 600 random scenarios with a core and a terminal program that fail (about 820,000 recorded lines). Events, tables, log lines, and calls to the core and the backend were the same on main and on the branch. Not compared: the six end-to-end tests, which run on the wall clock, and six runner tests whose records can also differ between two runs of main (process ids, times). All of them pass.

I broke the branch on purpose in 87 ways. The comparison caught 79, one of them only after I added a scenario for it: a nudge that fails while the core does not answer. 3 more show only in the runner's memory, and 3 only in `tests/runner/test_delivery.py`, which needs no runner. The last 2 change `talk_base` after a resume, which nothing reads then.

No existing test is changed.

Left open:

- The homes were not looked at, by the rules for this work. Before this is merged, run their pack suites and search their packs and tests for the names of tickets 10 and 11 listed above, and for what `roci.runner.runner` no longer has: `NO_OUTCOME`, `TYPED`, `UNSURE`, `UNCONFIRMED`, `open_inputs`, `unsure_inputs`, and the private methods that moved.
- The change of behaviour (ticket 48) is not made.
- The scripts of the comparison are not in the repo.
