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

**Status:** claimed

- [ ] The owner is told once, with the words, when typing them into a done talk job or a done run job fails
- [ ] He is told nothing when the agent was seen to act on them
- [ ] Several messages with one failing, a runner restart in between, and failing workflow input are covered by tests
- [ ] No existing test is changed
- [ ] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [ ] Lands as its own branch and pull request (the owner asked for a PR per ticket)
