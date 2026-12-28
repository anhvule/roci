# 26: A dialog answered in Roci is still closed when the first try to close it was cut short

**What to build:** When a card is answered in Roci while its dialog is open in the terminal, `Runner._dialog_close` (`roci/runner/runner.py`) stores a marker (key `dialog:<job>:<ask>:closed`) and then presses esc. The marker means "never again", so when esc was not pressed after it, it never is. Ticket 23 left this open.

Reproduced on main with the fake backend, for a result card and a choice card, 20 passes with core steps after it: the runner stops between the marker and the key; the core's reply to the marker is lost; the key press fails once (a timeout). Each time the session stays `blocked`, esc is never pressed, the line of ticket 23 waits for ever, and nobody is told.

Rules:

- The dialog is closed once the runner can: after a restart, a lost reply, or a failed key press.
- Esc never goes to anything but that dialog. A press that did arrive (its reply was lost, or the runner stopped after it) is not repeated into the agent at rest, into a later prompt or into another dialog. When that cannot be told, esc is not pressed. `_dialog_blocked` (`still`) and `only_if="blocked"` are the guards there today; check whether they are enough when the first press did arrive, and add to them if not.
- A key press that fails on every try does not go on for ever and does not fill the log.
- The line of a closed dialog is queued once and typed once, as in ticket 23, also when it is esc's second try that works. A question card still stores its progress note once.
- The owner closing the dialog himself, a retry of the job, and a job that is over behave as today.
- The owner gets no new message.
- The compatibility rule holds: no new event kind; the marker keeps its key and meaning; no change to packs, config, CLI or HTTP. If a new optional field on a stored event seems needed, stop and say so instead of adding it. Markers stored before the update, an older runner with this core and the reverse still work. `roci test` and `roci replay` see no difference.

**Blocked by:** 23

**Status:** resolved

- [x] Tests first, failing on main: a stop, a lost reply and a failed key press, for a result, a choice and a question card
- [x] A press that arrived although its reply was lost, followed by a new dialog or prompt, gets no second esc
- [x] No existing test is changed, or each change is listed with its reason
- [x] The full test suite still passes
- [x] Each home's pack suites pass against the change
- [x] Lands as its own branch and pull request

## Answer

The dialog is closed once the runner can, and esc is pressed again only into that same dialog. When the runner cannot tell, it presses nothing and the dialog stays open, as before.

- **Were the guards enough?** No. `still` and `only_if="blocked"` see only the status. When the first press arrived and another dialog opened before the runner looked again, both say "blocked" and the new dialog would get the esc. The turn is not enough either, because one dialog can follow another in the same turn (ticket 20).
- **What was added:** before it stores the marker, the runner keeps the session, its turn and a hash of the screen (`roci/runner/closing.py`). A later try needs all three to be the same (`Runner._dialog_again`), on top of the two guards.
- **Where it is kept:** in a small file, `dialogs.json`, in the runner's state dir, because it has to outlive the runner. No event kind or field was added. This is the one new thing on disk; the owner may want to look at that choice. The other way was a new field on a stored event, which the ticket rules out.
- **How often:** 5 tries in all, also across restarts. A try that may have arrived gets 60 s first; after a lost reply nothing was pressed, so the next pass presses. The log gets one line at the first failure and one at the end.

| What happened | Before | Now |
| --- | --- | --- |
| The runner stopped before the key | open for ever | closed about 60 s after the restart |
| The reply to the marker was lost | open for ever | closed on the next pass |
| The key press failed | open for ever | tried again after 60 s, 5 times in all |
| The press arrived, and another dialog or prompt is open | not pressed again | the same |
| The terminal says it waits on something else than a question | not pressed again | the same |

Three things the ticket did not say:

- `repro26.py` shows its two `stop` rows as not closed under any fix. Its `restart()` starts the runner before the test's card adapter is there, so the new runner never sees a card. With the adapter there first, all six rows fail on main and pass now.
- When the screen cannot be read before the first press, or is empty, esc is pressed once as before and not again. Without the screen a later try could not be told apart, and waiting for it could keep the dialog open for ever.
- A runner that stops at every press would have gone on for ever; the stops count as tries.

15 of the 36 new test methods fail with main's runner; the other 21 guard what must stay. No existing test was changed. All 23 deliberate breaks of the fix are caught. The full suite passes (6 tests skip themselves), and `roci test` prints the same as on main for the three built-in packs. `roci replay` was not run: the change is only in the runner, which it does not use. The pull request is the overseer's to open.

Left open:

- The 6 tests in `tests/e2e` skip here, because they need a pack that is not in this repo. The home's pack suites were run against this branch: 9 of 9 pass, with the same output as on main.
- Tested with the fake backend, not with live agents.
- A dialog that a runner before this version left open is not closed: nothing says whether its press arrived. The same when `dialogs.json` is lost or could not be written before a restart.
- A dialog whose screen changes by itself (a clock, say), or in which the owner moved the cursor, does not match any more. It gets no second esc.
- Two dialogs that look exactly the same, in the same turn and with nothing seen in between, count as one: the second would get the esc. An empty screen never counts as the same.
- The look at the screen and the press are separate calls. A dialog that changes between them gets the key, as in ticket 20.
- After the 5th try the dialog stays open until the owner closes it, and nobody is told, as before.
- The first press has the guards it had. If he closes the dialog himself and another one opens between two looks of the runner, that one still gets the first esc. Read in the code, not reproduced.
