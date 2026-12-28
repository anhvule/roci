# 16: Lost answers to a job's question are told

**What to build:** When the owner's answer to a job's question may not have reached the agent, he is told nothing. The runner stores `session.input.unsure` and `session.input.unconfirmed` as for his other words, but the core skips them, because the sender of an answer is `answer:<Q>` and not the owner. The job itself goes back to `running` when the answer is queued, so nothing shows that the agent still waits; an agent that asked in its first turn is not even nudged. He must get one Telegram message with the question and his answer, unless the agent was seen to act on it.

The owner chose this over two others: a mark the runner puts on the typed answer, which needs both the core and the runner on the new version and shows a new field to workflow hooks, and queueing his answers under his own name, which changes the meaning of a stored field and stops answers from being typed under tmux.

Rules:

- Only the core changes. It looks the question up and tells only about an answer the owner gave himself. An answer of the manager, a worker or a rule is not told, and neither is one Roci took from an earlier answer of his.
- Answers are typed at most once. They are never typed again when it is unsure whether they arrived.
- The core stores the newest event number at its first step with this version. An answer typed at or before it never causes a message.
- An active talk job already told him about any lost answer, as "a message" and without the question. His own now gets the new text; the answers of others are no longer told.
- The owner is told at most once per answer. The wait, the sign that an answer arrived, a restart, a nudge and a job that ends during the wait stay as in tickets 13 to 15.
- The job's state, result, nudges and retries stay as they are. His other words and workflow input behave as before.
- The compatibility rule holds: no change to stored events, packs, config, CLI or HTTP. A runner of the version before works with it.

**Blocked by:** 15 (Lost words to an active run job are told)

**Status:** resolved

- [x] The owner is told once, with the question and his answer, on active and done run jobs and on talk jobs
- [x] He is told nothing when the agent was seen to act on it, or when he did not give the answer
- [x] Several answers with one lost, a restart and a nudge during the wait, and a job that ends, is lost or is cancelled are covered by tests
- [x] Answers typed before this cause no message
- [x] Only the one test the owner approved is changed
- [x] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [x] Lands as its own branch and pull request (the owner asked for a PR per ticket)

## Answer

When the owner's answer to a job's question may not have arrived, he now gets one Telegram message with the question and his answer, on run and talk jobs, active or done, unless the agent was seen to act on it. Nothing is typed twice, and the job's state, result and nudges are the same.

- **Core:** `engine.talk.tell_unsure` looks up the question named in the sender (`answer:<Q>`). `_lost_answer` writes the message when the owner is the one who answered, else nothing is told. The key is the one of his other words, so it comes once.
- **Cutover:** the first core step with this version stores kv `core:answers:cutover` (`mark_answers`). An answer is told only when its `session.input.sent` is newer.
- **Runner:** unchanged. It already followed answers up like his other words.

Three things the ticket did not say:

- The cutover counts for talk jobs too. An answer typed into one before the update and lost is not told, although the version before would have told it.
- An answer queued before the update and typed after it is told, because it was lost after it.
- The message has the question and the answer on lines of their own, because a question may end without a full stop.

The tests for the gap failed on main first. One existing test was changed, as the owner approved: `test_workflow_input_and_an_answer_are_stored_but_not_told` used a question that did not exist; it now uses one the manager answered, and its name says so. 17 deliberate breaks of the fix are each caught. Pull request: #20.

Left open:

- The homes' pack suites were not run, because they are not in this repo. Run them before this is merged.
- A nudge can follow one pass (10 s by default) after the failed typing. When the agent's status is that slow, he is told although the answer arrived.
- Someone typing in the terminal during the wait looks like a sign that the answer arrived.
- Bugs that were there before, not fixed here:
  - When the session is gone before the answer is typed, the answer stays in the inbox and nobody is told. `rehome` moves only words whose sender is the owner (reproduced).
  - An answer given after the job is done is never queued or typed, and nobody is told: `_queue_answers` runs only for active jobs (reproduced).
  - The answer to a result card that is open as a dialog is queued with the sender `roci` (`Runner._dialog_close`), so nobody is told when it is lost (from reading the code).
