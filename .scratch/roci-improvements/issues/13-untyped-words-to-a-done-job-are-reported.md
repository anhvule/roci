# 13: Untyped words to a done job are reported

**What to build:** Later words to a goal are typed into the open session of its newest done run or talk job. When that typing fails with anything but a status mismatch, nobody knows whether they arrived, and the owner is told nothing: the progress note about it is refused, because the job is over, and a done job sends no new result that could name them. The owner must get one Telegram message with the words, unless the agent was seen to act on them.

The owner chose this over two others: telling at once, which is a false alarm when the words did arrive, and letting the core read the refused note, which gives a refused event a meaning and is a false alarm while the runner is down.

Rules:

- Words are typed at most once. They are never typed again after an unsure failure.
- The runner stores the failure as a new event, waits the start grace (60 s) for a sign that the words arrived, and without one stores a second new event. The core tells the owner on the second.
- When several messages wait, the others are typed as today. The answer to one is no sign that another arrived.
- A runner restart in between changes nothing: what is unsure is read from the stored events, and the wait starts again.
- Workflow input that fails is stored the same way, but the owner gets no message about it: he did not write it.
- The owner is told at most once per message.
- Active run jobs and active talk jobs behave as before. A done job keeps its state and result.
- The compatibility rule holds: an older core stores the new event kinds and ignores them, and an older runner never sends them.

**Blocked by:** 12 (Untyped talk words are not reported as delivered)

**Status:** resolved

- [x] The owner is told once, with the words, when typing them into a done talk job or a done run job fails
- [x] He is told nothing when the agent was seen to act on them
- [x] Several messages with one failing, a runner restart in between, and failing workflow input are covered by tests
- [x] No existing test is changed
- [x] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [x] Lands as its own branch and pull request (the owner asked for a PR per ticket)

## Answer

When typing words into the session of a done talk or run job fails, the runner stores `session.input.unsure`. Once the start grace has passed it stores `session.input.unconfirmed`, unless the stored events show that the agent got busy or moved to a later turn. On the second event the core sends the owner one Telegram message with the words, using the text and key of ticket 12. Nothing is typed twice, and the job keeps its state and result.

- **Runner:** `Runner._note_unsure` stores the failure, `_settle_unsure` decides after the wait, and `_seed_unsure` reads open failures of this machine back from the events after a restart. `talking.unsure_inputs` decides what is a sign, as for talk jobs.
- **Core:** `engine.talk.tell_unsure` also takes `session.input.unconfirmed`, only for words the owner wrote.
- **Board:** the two event kinds have plain words.

Three things the ticket did not say:

- The refused note was not only in the runner's log. It is stored as a refused event and the board shows it as "Rejected". The new events take its place.
- A run job can end while the words are being typed. That note was refused too, so this case is handled the same way.
- The wait counts from the end of the failed call, because `hc send` may take 120 s, longer than the wait itself.

The tests for the bug failed on main first. 17 deliberate breaks of the fix are each caught. Pull request: #17.

Left open:

- The homes' pack suites were not run, because they are not in this repo. Run them before this is merged.
- Someone typing in the terminal during the wait looks like a sign that the words arrived.
- Failed workflow input is only in the events: a workflow that waits for it can still wait with no alert. The same goes for a failed answer to a question.
- Two bugs that were there before, not fixed here:
  - When the runner stops between storing `session.input.sent` and typing, the words are lost and nobody is told. Ticket 12 has this for talk jobs; it was reproduced for a done run job.
  - When the core does not answer while the runner stores the failure, the failure is not stored and nobody is told.
