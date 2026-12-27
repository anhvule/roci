# 12: Untyped talk words are not reported as delivered

**What to build:** When typing the owner's words into a talk job's terminal fails with anything but a status mismatch, nobody knows whether they arrived. Today the job still ends `ok` with "talk turn delivered", and only a progress note says otherwise. The job must end `ok` only when its words were typed, or when the agent was seen to act on them. Otherwise it ends `partial`, and the owner gets one Telegram message per unsure message with the words in it.

The owner chose this over two others: the honest result without the Telegram message, and ending the job `lost` or `failed`. A lost job makes the next words open a new terminal and close the old one, even while its agent works on words that did arrive.

Rules:

- Words are typed at most once. They are never typed again after an unsure failure.
- After such a failure the job waits up to the start grace (60 s) for a sign that the words arrived: the agent gets busy, or its turn moves on, before anything else is typed.
- When several messages wait, the others are typed as today. The answer to one is no sign that another arrived.
- A runner restart in between changes nothing: what is unsure is read from the stored events, and the wait starts again.
- Run jobs and finished jobs behave as before.
- The compatibility rule holds: an older core ignores the new optional field in `job.result`, and an older runner never sends it.

**Blocked by:** 11 (Talk jobs moved out of the runner)

**Status:** claimed

- [ ] A talk job whose words may not have arrived never ends `ok`
- [ ] It ends `ok` when the agent was seen to act on them
- [ ] Several messages with one failing, and a runner restart in between, are covered by tests
- [ ] The owner is told once per unsure message, with the words
- [ ] No existing test is changed
- [ ] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [ ] Lands as its own branch and pull request (the owner asked for a PR per ticket)
