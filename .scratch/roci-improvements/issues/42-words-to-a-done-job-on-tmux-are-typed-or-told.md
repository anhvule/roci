# 42: Words to a done job on the tmux backend are typed, or the owner is told

**What to build:** found by the rehearsal (live-testing 02; bead ro-msa). On a backend that cannot say whether the agent is at rest (`rest_status = False`: the tmux backend):

- A goal is open and its job is done, with its session still open.
- `POST /v1/goals/<G>/message` answers `plan.how = live`: "I will type this into the open agent session ... when it is at rest".
- The runner types such words only after the agent reports through the CLI once more (`Runner._may_type`). The agent of a done job has no reason to report again.

So the words stay in the inbox: no `session.input.sent`, and no message to the owner (seen for 75 s on a rehearsal instance). The promise in the reply is not kept and nobody is told.

The failing test is there already, marked as an expected failure: `tests/rehearsal/test_job.py`, `TmuxDeliveryTest.test_words_to_a_done_job_are_typed_or_the_owner_is_told`.

Rules:

- Words for a done job on such a backend are either typed once, or the owner is told once that they were not typed and why. Which of the two, and after how long, is this ticket's choice; say it in the answer. If they cannot be typed safely, the reply to the owner's message should not promise it.
- On a backend that does say when the agent is at rest, nothing changes. What tickets 13, 19, 22 and 28 built stays.
- No new event kind or field unless the ticket cannot be done without one; then it is optional and named in the answer.

**Blocked by:** 41 (the same code)

**Status:** resolved

- [x] A unit test first, failing on main, on the fake backend with `rest_status = False`
- [x] The `expectedFailure` mark comes off the rehearsal test, and it passes
- [x] No existing test is changed, or each change is listed with its reason
- [x] The full test suite still passes
- [ ] Lands as its own branch and pull request

## Answer

Both, depending on what the agent did last. On a backend without a rest status:

- **The first words to a done job are typed at once, once.** The agent's own result is now the report that lets them in, also when it is older than the words.
- **Later words need a new report of the agent.** What was typed since may have led it into a dialog that Roci cannot see there, and the Enter after typed words would answer it. If no report comes within 60 s (the start grace, counted from the words and from the last input), the owner's words are withdrawn, and Telegram tells him once that they were not delivered and why, with the words.

A job is done, the owner sends two messages, the agent reports nothing (fake backend, `rest_status = False`):

| | Before | Now |
| --- | --- | --- |
| The first message | never typed, nobody told | typed in the next pass |
| The second message | never typed, nobody told | not typed; told once after 60 s |

- **The choice:** `Runner._may_type` has the rule for a done job. `Runner._give_up_words` names the words that waited too long, and `_tell_unwoken` (ticket 31) withdraws them and stores `session.input.unconfirmed`, also when the core does not answer at first. `engine.talk.tell_unsure` takes the reason from the withdrawal.
- **What is a report:** `roci progress`, `ask` and `handoff` as before, and the agent's `roci result`. `roci progress` of a done job is refused by the core but counts. A result that the owner or the adapter's `observe()` gave does not count.
- **The reply** to a message for such a session no longer promises the typing: "... unless it reported nothing since its last input: on tmux Roci cannot see whether it is at rest. You are told if it is not typed." `plan.how` is still `live`.
- **Workflow input** for a done job is typed by the same rule. What gets no report goes on waiting, as before, and nobody is told. His words behind it are told after the 60 s.
- **An answer** that waits behind other input of a done job is typed before it (`_next_input`), which ticket 41 left open.
- **A backend that shows rest:** nothing changes.
- No new event kind, field or config key.

The new tests are `tests/runner/test_done_no_rest.py` (16) and one in `tests/test_talk.py`. On main 12 of them fail; the others guard what must stay. Each of 10 deliberate breaks of the fix is caught. The full suite passes (2,477 tests, 6 skipped, in three parts with the leak check).

One existing test file was changed: in `tests/rehearsal/test_job.py` the `expectedFailure` mark came off `test_words_to_a_done_job_are_typed_or_the_owner_is_told`, with the import it needed, and the comments say what is so now. No expectation was changed. A comment in the rehearsal pack's `stub-hc.toml` changed too.

Left open:

- On tmux a conversation with a done job stops after one message unless the agent runs `roci progress`. A second `roci result` does not help: the core takes it for a duplicate and stores nothing. Typing later words after a quiet time instead would be more handy, but could answer a dialog nobody saw.
- Words that wait from before this version are typed (the first) or told at the first passes after the restart, however old they are.
- A runner that stops between the withdrawal and `session.input.unconfirmed` leaves the words withdrawn and not told. It is a moment, and the same for the words of ticket 31.
- When the agent exited and workflow input is first in line, his words behind it wait and he is not told. That is so on every backend.
- The reply for a job that still works on tmux says "your words wait until it is at rest", which tmux never shows. Not touched.
- With an older core the message says only that the words may not have arrived.
- The 6 skipped tests are in `tests/e2e` and need a pack that is not in this repo. The homes' pack suites and `ruff` were not run. Unused names and imports were checked with a small script.
- Tested with the fake backend and the rehearsal's stub agent on a real tmux, not with live agents.
