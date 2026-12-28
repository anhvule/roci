# 15: Lost words to an active run job are told

**What to build:** When the owner's words to an active run job may not have arrived, he gets only a progress note on the board, and the next progress text replaces it. He must get one Telegram message with the words, as for a done job (13, 14), unless the agent was seen to act on them. In two cases there is not even a note, because the agent's answer to a nudge is taken for a sign that the words arrived: the runner stops while it types them right after a nudge, and the core does not take the note just before one.

The owner chose this over two others: letting the core send the message when it sees the note, which is a false alarm when the words did arrive and gives a stored event a new meaning, and a mark on the note with only the second event of ticket 13, which makes each restart read every progress event.

Rules:

- Words are typed at most once. They are never typed again when it is unsure whether they arrived.
- An active run job takes the path of a done job: `session.input.unsure`, a wait of the start grace (60 s) for a sign, then `session.input.unconfirmed`, on which the core tells the owner. The core is not changed.
- Just before Roci nudges the agent it is decided at once, because what the agent does next is no sign. Words typed while a nudge is unanswered have no sign either. The nudge itself does not change.
- The progress note stays, with the same text and at the same time.
- A job that ends, is lost or is cancelled during the wait does not hide the words. A runner restart waits again, or decides before its first nudge.
- Notes and typing stored before this never cause a message on an active run job.
- Workflow input, and an answer to a question, is stored the same way but not told. A queued key press gets only the note: it has no words to quote.
- The owner is told at most once per message. The job's state, result, nudges and retries stay as they are. Talk jobs and done jobs behave as before.
- The compatibility rule holds: `session.input.sent` gets one optional field, and an older core already sends the message.

**Blocked by:** 14 (Words with no stored outcome are reported)

**Status:** resolved

- [x] The owner is told once, with the words, for a known failure, a runner that stops while typing and a core that does not answer
- [x] He is told nothing when the agent was seen to act on them
- [x] A nudge before and during the wait, several messages with one lost, a restart, and a job that ends, is lost or is cancelled are covered by tests
- [x] Notes and typing stored before this, workflow input and key presses cause no message
- [x] Only the seven tests the owner approved are changed
- [x] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [x] Lands as its own branch and pull request (the owner asked for a PR per ticket)

## Answer

When the owner's words to an active run job may not have arrived, he now gets the Telegram message of ticket 13, once per message, unless the agent was seen to act on them. The progress note stays as it was. Nothing is typed twice, and the job's state, result and nudges are the same.

- **Runner:** `_note_unsure` stores `session.input.unsure` beside the note, and `_settle_unsure` follows it up as for a done job. Just before a nudge both `_settle_open` and `_settle_unsure` decide at once (`last_look`). What the core did not take at that moment is kept in `_no_sign`, so the nudge's turn is not a sign for it. After a restart `_seed_unsure` now runs before anything is typed, because the first pass can nudge.
- **Pure:** `session.input.sent` into an active run job carries `nudged`. True means that a nudge on this turn is unanswered, so `talking.unsure_inputs` counts nothing as a sign. Its presence means that the note alone is no full outcome (`talking.open_inputs`), so a stop between the note and the event loses nothing.
- **Core:** unchanged but for comments. The core of the version before already sends the message.

Three things the ticket did not say:

- When a nudge is refused because the agent turned busy, nothing was typed, so the agent's turn still counts as a sign.
- When the runner stopped while typing, the note and the message come together after one wait, not two.
- `nudged` also tells typing stored by an older runner apart: without it there is only the note.

The tests for the gap failed on main first. Seven existing tests asserted that nothing is told and were changed, as the owner approved. Of 25 deliberate breaks of the fix 24 are caught; the last only removes a shortcut that changes no result. Pull request: #19.

Left open:

- The homes' pack suites were not run, because they are not in this repo. Run them before this is merged.
- The owner's answers to a job's question are stored but not told when they may be lost, on active and done jobs. That needs a change in the core and its own ticket.
- A nudge can follow one pass (10 s by default) after the failed typing. When the agent's status is that slow, he is told although the words arrived.
- When the core does not take the event just before a nudge and the runner then also restarts, the nudge's turn can still be taken for a sign.
- Someone typing in the terminal during the wait looks like a sign that the words arrived.
- Bugs that were there before, not fixed here:
  - On a done job, when the core stores `session.input.unsure` but its answer is lost, the owner is told only after the next runner restart (reproduced).
  - A key press queued for a session on another machine is typed as empty text or `y`. The runner never reads `keys`, so Esc is not pressed (from reading the code).
  - `SessionSleeper.tend_asleep` can type the same words again (ticket 14).
