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

**Status:** ready-for-agent

- [ ] Reproduced on main first, for all four keys, on run and talk jobs
- [ ] An agent that is blocked, busy, at rest, exited or asleep, and a dialog that changed or closed, are covered by tests
- [ ] Old key presses, waiting words, several key presses, and a job that ends, is lost, is cancelled or is retried are covered by tests
- [ ] The core's machine, another machine, and a direct press that may have worked are covered by tests
- [ ] A lost reply, a failed press, a runner that stops before and after it, and a backend without keys are covered by tests
- [ ] An older runner with this core and the reverse are covered by tests
- [ ] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [ ] Lands as its own branch and pull request (the owner asked for a PR per ticket)
