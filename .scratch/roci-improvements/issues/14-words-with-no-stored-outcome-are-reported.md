# 14: Words with no stored outcome are reported

**What to build:** The runner stores `session.input.sent` and then types the words. Nothing stored says whether the typing finished. When the runner stops in between, or the core does not answer when the runner stores that the typing failed, the words are gone: they are never typed again, the inbox looks empty, no failure is stored, and an active talk job still ends `ok`. The same happens when the core stores `session.input.sent` but its answer is lost: then the words are not typed at all. The owner must hear of such words as of any others that may not have arrived.

The owner chose this over two others: a marker on `session.input.sent` with no event for a success, which can report words that did arrive, and a local file on the runner's machine, which the core and the board cannot see.

Rules:

- Words are typed at most once. They are never typed again when it is unsure whether they arrived.
- The runner marks each `session.input.sent` it stores and stores a new event, `session.input.typed`, once the typing worked. A marked one with no outcome is unsure.
- An outcome the core did not take is kept and stored once it answers. When the runner stops before that, the marker still shows it.
- Unsure words are followed up as in tickets 12 and 13: a wait of the start grace (60 s) for a sign that they arrived, and one Telegram message with the words when none came.
- An active talk job ends `partial` instead of `ok`, as in ticket 12. An active run job gets the progress note of a known failure, and no Telegram message: telling the owner there too is left for its own ticket.
- A `session.input.sent` without the marker (every one stored before this) never causes a message.
- Workflow input is stored the same way, but the owner gets no message about it.
- The owner is told at most once per message. A done job keeps its state and result.
- The compatibility rule holds: an older core stores the new field and the new event kind and ignores them, and an older runner never sends them.

**Blocked by:** 13 (Untyped words to a done job are reported)

**Status:** resolved

- [x] A runner that stops between storing and typing, and a core that does not take the failure or whose answer is lost, are covered for done and active run and talk jobs
- [x] The owner is told nothing when the words did arrive
- [x] Several messages with one lost, a second restart during the wait, a core that is down for minutes, and workflow input are covered by tests
- [x] Events stored before this cause no message
- [x] No existing test is changed
- [x] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [x] Lands as its own branch and pull request (the owner asked for a PR per ticket)

## Answer

Each `session.input.sent` now carries `tracked: true`, and `session.input.typed` follows once the typing worked. A tracked one with no outcome may not have arrived. The owner gets the Telegram message of ticket 13 for it, once, unless the agent was seen to act on the words. Nothing is typed twice.

- **Pure:** `talking.open_inputs` finds the inputs with no outcome, and `talking.unsure_inputs` counts them as unsure. So an active talk job ends `partial` with no other change.
- **Runner:** `_outcome` and `_store_outcomes` keep what the core did not take and store it later. `_seed_open` finds this machine's open inputs after a restart, and `_settle_open` gives each one an outcome.
- **Core:** unchanged. A core of the version before already sends the message.
- **Board:** the new event kind has plain words, and `session.input.unsure` no longer says that the typing failed, because that is not always known.

Five things the ticket did not say:

- Words the status check refused are queued again. When the core did not take that, they were lost the same way. That is stored later too.
- A run job at rest is nudged in the first pass after a restart. The agent's next turn is then no sign, so the note comes just before the nudge and not after 60 s.
- When a job is lost or cancelled while the words are typed and the typing fails, the note is refused. The owner is now told then too, because nothing else would be stored.
- When the agent was seen to act on the words, the runner stores `session.input.typed` with `seen: true`, so they are not looked at again.
- An error that a backend should not raise is followed up like a failed typing.

The tests for the bug failed on main first. Of 24 deliberate breaks of the fix 23 are caught; the last only removes a shortcut that changes no result. Pull request: #18.

Left open:

- The homes' pack suites were not run, because they are not in this repo. Run them before this is merged.
- On an active run job the owner has only the progress note, which the next progress text replaces. Telling him on Telegram changes what ticket 13 kept and needs its own ticket.
- Someone typing in the terminal during the wait looks like a sign that the words arrived.
- Words lost by the runner of the version before, during the update itself, are not reported.
- A bug that was there before, not fixed here: when words wake a sleeping session, they are typed first and `session.input.sent` is stored after (`SessionSleeper.tend_asleep`). When storing it fails, the same words are typed again.
