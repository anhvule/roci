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

**Status:** ready-for-agent

- [ ] A unit test first, failing on main, on the fake backend with `rest_status = False`
- [ ] The `expectedFailure` mark comes off the rehearsal test, and it passes
- [ ] No existing test is changed, or each change is listed with its reason
- [ ] The full test suite still passes
- [ ] Lands as its own branch and pull request
