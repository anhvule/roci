# 23: The line Roci queues when it closes a dialog stays in the session that had the dialog

**What to build:** A card is answered in Roci while its dialog is still open in the job's terminal. The runner presses esc (`Runner._dialog_close`). For a choice or result card it first queues one line for the agent (`session.input.queued`, `from = "roci"`, key `dialog:<job>:<ask>:closed`): the owner's answer and "Roci handles this result", or what Roci did with the write. When the job is started again before that line is typed, the runner types it into the new session, whose agent never had that dialog. Ticket 21 drops only input from `answer:<Q>`, so this line is not covered.

Reproduced on main with the fake backend, for both lines:

- A job reports a failed result with the card open. The card is answered in Roci, the dialog is closed and the line is queued. Nothing is typed into a failed job, so the line waits. The job is retried, and the line is the first thing typed into the new session.
- A lost job: only a job that holds a lease can be lost, and a card is settled only after a result of its job. So this needs a second attempt that has the dialog open while the result of the first attempt settles the card. The line is queued, the job is lost and retried before the agent is at rest, and the third session gets the line.

The owner left the choice to the session. Chosen: the line belongs to the job's newest session that was started before the line was queued. The runner types it only there, and the core withdraws it once that session can never take it. Over three others:

- A new field with the session in the line's body. It would be exact, but it is a change to a stored event, and lines stored before the update would not have it. The runner queues the line only for the session it is tending, which is the job's newest, so the stored events already say which one it was.
- Dropping the line in the runner only, as ticket 21 does for answers with an older core. The line would stay in the inbox for ever, which keeps its session from sleeping, and an older runner would still type it.
- Typing the line into the new session with other words. The new agent has no dialog and no card; "do not raise the card again" is wrong for it.

Rules:

- The line is never typed into a session that did not have the dialog: not after a retry, a second retry, or a move to another job. If the session is not known, it is not typed.
- In the session that had it, it is typed once, as today: into an active job, and into a done job whose session is open.
- It holds nothing back: words behind it are typed, and it does not stay in the inbox for ever. The core withdraws it when its job was started again, failed, was lost or cancelled, or is done with its session closed or gone. The runner withdraws it too when the job has a newer session, so an older core is enough.
- The owner is told nothing new. The line is a note to the agent that had the dialog. The answer on a choice card is the workflow's to read, and it has it; ticket 17 already says that such an answer is not told. An answer to a question that a worker asked is told by ticket 17 itself, once. So no message is added, and none can come twice.
- Lines stored before the update follow the same rules, because the session is read from events that were always stored.
- A copy of the line (queued again after a lost reply, ticket 19, or moved on by the core) is the same line.
- The compatibility rule holds: no new event kind or field, and no change to packs, config, CLI or HTTP. `roci test` and `roci replay` see no difference.

**Blocked by:** 21 (An answer to an earlier attempt's question is never typed)

**Status:** resolved

- [x] Reproduced on main first, for both lines, with a failed and with a lost job
- [x] A retry before and after the core step, a second retry, and a job that is done, failed, lost or cancelled are covered by tests
- [x] Words behind the line, a copy of the line, and lines stored before the update are covered by tests
- [x] A stop of the runner between queueing the line and pressing esc, and a lost reply, are covered by tests
- [x] An older runner with this core and the reverse are covered by tests
- [x] No message is sent, also together with tickets 12 to 22
- [x] No existing test is changed
- [x] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [x] Lands as its own branch and pull request (the owner asked for a PR per ticket)

## Answer

The line is typed only into the session that had the dialog. Once that session can never take it, the line is withdrawn, the words behind it go on, and nobody is told.

- **Which session:** the job's newest session started before the line was queued (`talk.session_before`). A copy of the line, queued again after a lost reply or moved on by the core, counts as the line (`talk.closed_dialog_line`).
- **Runner:** `_pending` leaves the line out when the job has a newer session or the line sits on another job, and withdraws it (`_without_other_sessions_lines`). When the core does not take the withdrawal, the line is left out all the same.
- **Core:** `engine.talk.closed_dialogs` withdraws it when its job was started again, failed, was lost, cancelled or cleaned, or is done with that session closed or gone. It runs before the rehome pass, so no talk job is started for such a line, and again after the workflow rounds, so a retry is seen in the same step. It is on in the daemon only, like ticket 17's pass.

| The job of the line | The line |
| --- | --- |
| Active, in the session that had the dialog | typed once, as before |
| Done, that session open | typed once, as before |
| Started again, once or more | withdrawn, never typed |
| Failed, lost, cancelled or cleaned | withdrawn; it was never typed there before either |
| Done, that session closed or gone | withdrawn; before, it stayed queued for ever |

Four things the ticket did not say:

- The usual way to this bug is a failed job, not a lost one. A failed job is never typed into, so the line waits there until the retry. A first attempt cannot be lost with such a line at all, because the card is settled only after its job's result, and then the job holds no lease.
- A line on a done job whose session fell asleep was sent on by the rehome pass, which starts a talk job for it. Reproduced in a test; the line is now withdrawn first.
- A line that waits keeps its session from sleeping (read in the code: `tend_sleep`, `runtime/sleep.py`), so one that stayed queued for ever could also keep a terminal open.
- No message was added. Every case was checked for a lost answer and none was found: the choice is stored and the workflow reads it, and the result line holds no answer. For a choice question that a worker asked itself, ticket 17 tells him once; a test checks that this stays one message.

27 of the 35 new test methods fail on main; the other 8 guard what must stay (the line is queued as before, is typed once in its own session, waits for a busy or blocked agent, and the simulator's core leaves it alone). No existing test was changed. 24 of 25 deliberate breaks of the fix are caught; the last one only removes a shortcut that changes no result. `roci test` prints the same as on main for the three built-in packs. Pull request: #27.

Left open:

- The homes' pack suites were not run, because they are not in this repo.
- Tested with the fake backend, not with live agents.
- With an older runner and this core, the line can still be typed if the new agent is at rest before the core's next step.
- When the runner stops, or the core's reply is lost, between queueing the line and pressing esc, esc is never pressed (it was like this before). The dialog stays open until the owner closes it; the line is then typed once. Nobody is told.
- If a runner on another machine starts the new session between this runner's look at the job and the storing of the line, the line counts for the new session. Not reproduced; it needs two machines and a few milliseconds.
- A fresh agent in the same session (after a crash, a full context, or a wake) still gets the line. It reloads the same run, so the line is true for it.
- On a failed job the agent that had the dialog never gets the line, as before. It only sees its dialog close.
- Read in the code, not reproduced: the card of a later attempt is settled by the result of an earlier one (this is how the lost job was reproduced), and the marker `dialog:<job>:<ask>:closed` has no attempt in it, so Roci closes a dialog for the same card file only once per job.
