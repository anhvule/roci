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

**Status:** resolved

- [x] A talk job whose words may not have arrived never ends `ok`
- [x] It ends `ok` when the agent was seen to act on them
- [x] Several messages with one failing, and a runner restart in between, are covered by tests
- [x] The owner is told once per unsure message, with the words
- [x] No existing test is changed
- [x] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [x] Lands as its own branch and pull request (the owner asked for a PR per ticket)

## Answer

A talk job now ends `ok` only when its words were typed or the agent was seen to act on them. Otherwise it ends `partial`, with a summary such as "1 of 2 messages may not have reached the agent; not typed again" and the new optional field `unsure_inputs` (the seqs) in its `job.result`. For each seq the core sends one Telegram message that quotes the words and asks the owner to look at the session. Nothing is typed twice.

- **Runner:** `talking.unsure_inputs` (pure) reads from the goal's stored events which inputs are unsure and whether a sign came since. `TalkJobs._end` waits and picks the verdict. `Runner._type_input` and `Runner.memory` are unchanged.
- **Core:** `engine.talk.tell_unsure`, called for each new batch of events in `Core.step`, key `inbox:<seq>:unsure:told`.

Three things the ticket did not say:

- The wait counts from the first tick after the failure, not from the failure's own time. `hc send` may take 120 s, longer than the wait itself.
- When an earlier message is still unanswered, a busy agent is no sign for the later one. When the terminal was started again, nothing it does is a sign.
- `partial` keeps the job `done`, so the session stays the goal's open one and the next words go there.

The tests for the bug failed on main first. 14 deliberate breaks of the fix are each caught. Pull request: #16.

Left open:

- The homes' pack suites were not run, because they are not in this repo. Run them before this is merged.
- Someone typing in the terminal during the wait looks like a sign that the words arrived.
- A job that ends `lost` or is cancelled after such a failure still has only the progress note.
- Two bugs that were there before, not fixed here:
  - When typing fails on a talk job that is already `done`, the "may not have reached the agent" note is refused, because the job is over. Only the runner's log has it.
  - When the runner stops between storing `session.input.sent` and typing, there is no note, and the job still ends `ok`.
