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

**Status:** claimed

- [ ] The owner is told once, with the words, for a known failure, a runner that stops while typing and a core that does not answer
- [ ] He is told nothing when the agent was seen to act on them
- [ ] A nudge before and during the wait, several messages with one lost, a restart, and a job that ends, is lost or is cancelled are covered by tests
- [ ] Notes and typing stored before this, workflow input and key presses cause no message
- [ ] Only the seven tests the owner approved are changed
- [ ] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [ ] Lands as its own branch and pull request (the owner asked for a PR per ticket)
