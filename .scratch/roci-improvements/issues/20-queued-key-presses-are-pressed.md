# 20: A queued key press is pressed, or the owner is told

**What to build:** A key press for a job (y, enter, esc, ctrl-c) that the core cannot press itself is stored as `session.input.queued` with `keys` and a text. The runner never presses it. It types the text into an agent at rest, and into a blocked agent nothing goes at all, with the words behind it held back too, although the owner is told that it was sent or queued.

Also reproduced on main:

- A "y" that waits for a blocked agent is typed as words minutes later, once the dialog is closed, also into the new session of a retried job and into another session of the goal.
- When the direct press on the core's machine gets no answer in time, the key is queued as well, although it may have been pressed.
- A tap on the Telegram card of an older dialog is pressed into the dialog that is open now.

The owner left the choice to the session. Chosen: a key press is stored as an event kind of its own (`session.keys.queued`) with what the owner saw, and the runner presses it only while that still holds. Over two others: keeping it in the inbox with more fields, because an older runner would go on typing it and it would go on holding words back; and refusing every press that cannot be made directly, because then nobody can press a key on another machine.

Rules:

- A key is pressed at most once, and never when it may be meant for something else than what he saw. If unsure, it is not pressed.
- A key press is never typed as text, and never holds words back.
- All four keys go into the dialog he saw: same session, same turn, blocked ever since, and the screen on the card is still the screen. esc and ctrl-c also go into an agent that is still busy with the same turn. Nothing goes into an agent at rest, exited or asleep.
- A key press older than 60 s is not pressed.
- After a key was pressed, a press he made before it is not pressed.
- He is told at most once per key press, when it was not pressed or may not have been, also together with tickets 12 to 19. No false alarm.
- Key presses stored before the update, or by an older core, are neither pressed nor typed and cause no message.
- The compatibility rule holds. `roci test` and `roci replay` see no difference.

**Blocked by:** 19 (Words whose stored `sent` lost its answer are delivered)

**Status:** resolved

- [x] Reproduced on main first, for all four keys, on run and talk jobs
- [x] An agent that is blocked, busy, at rest, exited or asleep, and a dialog that changed or closed, are covered by tests
- [x] Old key presses, waiting words, several key presses, and a job that ends, is lost, is cancelled or is retried are covered by tests
- [x] The core's machine, another machine, and a direct press that may have worked are covered by tests
- [x] A lost reply, a failed press, a runner that stops before and after it, and a backend without keys are covered by tests
- [x] An older runner with this core and the reverse are covered by tests
- [x] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [x] Lands as its own branch and pull request (the owner asked for a PR per ticket)

## Answer

A key press is no input any more. `keypress.press` serves the board's route and Telegram: on the core's machine it presses at once, else it stores `session.keys.queued` with what the owner saw. The runner (`runner/presses.py`) presses it before any words, once, and only while that still holds. The core (`engine/presses.py`) gives up on a press that waits 60 s or whose job or session is over, and tells him once.

| The agent now | y, enter | esc, ctrl-c |
| --- | --- | --- |
| Blocked on the dialog he saw | pressed | pressed |
| Blocked on another dialog | not pressed, and the new dialog gets a card | the same |
| Still busy with the turn he saw | not pressed | pressed, unless it came from a card |
| At rest, exited, asleep, or in a new session | not pressed | not pressed |

- **At most once:** the runner stores a claim (`keys:<seq>:claim`) and presses only when the core confirms it as its own. The core gives up under the same key, so only one of the two can happen. After a lost answer the runner knows that it pressed nothing and tries again within the 60 s.
- **May have been pressed:** after a failed call or a stop in the middle, a session that moves on within 60 s counts as a sign. Without one he is told that the key may not have been pressed.
- **Several presses:** once one was pressed, those he made before it are dropped, and he is told for each.
- **Mixed versions:** main's runner with this core types nothing, and he is told after 60 s. This runner with main's core drops the press, and nobody is told, because that core does not know the new events.

Three things the ticket did not say:

- A press stored on main could also reach another session as words when its own session closed, and he could be told that his words "y" were lost. Old presses are now withdrawn before that.
- When one dialog followed another before the runner looked, the second got no card. With the new check he could then never answer it from a card, so a press that runs into such a dialog now raises its card.
- A stop between the claim and the press looks like one after it. He is then told that it may not have been pressed, although it was not.

63 of the 66 new tests fail on main; the other 3 guard what must stay. Six existing test methods expected the old storage and were changed: two in `test_audit_wave1_frontdoor_api.py`, one in `test_audit_wave2_board.py`, one in `test_run_unsure.py` and two in `test_untyped_words.py`. 40 of 41 deliberate breaks of the fix are caught; the other one only skips the rest of a pass after a press. Pull request: #24.

Left open:

- An answer that was queued before its job was lost and retried is typed into the new session. Reproduced on main after #23.
- On a done job, when the reply to `session.input.unsure` is lost, he is told only after the next runner restart. Reproduced on main after #23.
- The homes' pack suites were not run, because they are not in this repo.
- Tested with the fake backend and a stub `hc`, not with live agents. A dialog whose screen changes by itself (a clock, say) would never match its card: its keys are then not pressed, and he is told each time.
- The check and the press are two `hc` calls. A dialog that changes between them gets the key.
- A press from the board's Peek on the core's machine, for a job with no dialog card, goes in at once and unchecked, as before.
- A runner that stops in the middle of a press and never comes back leaves it unsettled, and he is not told.
