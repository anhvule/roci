# 30: An error while telling the owner about one event does not lose the notices after it

**What to build:** two passes of `Core.step` act only on the events of the batch being folded: `tell_unsure(events)` and `key_presses(now, events)` (`roci/engine/core.py:340-366`, called at 459-460). Each wrapper catches any exception, logs it and returns, and the cursor then moves past the batch (line 476). Neither `talk.tell_unsure` (`roci/engine/talk.py:493`) nor `presses.tell` (`roci/engine/presses.py:58`) keeps one event's failure from the next.

So when the work for one event raises (a locked database, a body in a shape nobody expected), every later "your words may not have arrived" and "your key was not pressed" notice in that batch is never sent. Only a log line and a `core:error:*` key remain. `undelivered` and `closed_dialogs` look at stored state on every step, so they recover; these two do not.

Rules:

- A failure for one event costs at most that event's notice in that step. The notices for the other events of the batch are sent.
- A notice that failed is sent on a later step when the cause has gone. The `…:told` keys already say what was told; nothing is told twice.
- An event whose body can never be handled is named once in the log and does not hold up the others.
- No new event kind or field unless the ticket cannot be done without one; then it is optional and named in the answer.

**Blocked by:** live-testing 02

**Status:** ready-for-agent

- [ ] Tests first, failing on main: the first of three events raises once, and all three notices arrive in the end, each once
- [ ] A test for an event that raises every time: the other two arrive, the log has it once
- [ ] No existing test is changed, or each change is listed with its reason
- [ ] The full test suite still passes; `roci test` prints the same for the built-in packs
- [ ] Lands as its own branch and pull request
