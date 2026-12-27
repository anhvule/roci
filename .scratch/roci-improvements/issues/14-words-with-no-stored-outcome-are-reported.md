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

**Status:** claimed

- [ ] A runner that stops between storing and typing, and a core that does not take the failure or whose answer is lost, are covered for done and active run and talk jobs
- [ ] The owner is told nothing when the words did arrive
- [ ] Several messages with one lost, a second restart during the wait, a core that is down for minutes, and workflow input are covered by tests
- [ ] Events stored before this cause no message
- [ ] No existing test is changed
- [ ] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [ ] Lands as its own branch and pull request (the owner asked for a PR per ticket)
