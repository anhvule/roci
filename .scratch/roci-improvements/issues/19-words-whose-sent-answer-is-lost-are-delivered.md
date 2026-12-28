# 19: Words whose stored `sent` lost its answer are delivered

**What to build:** When the core stores `session.input.sent` but its answer does not reach the runner, the runner types nothing. It treats the words as maybe lost: the owner is told about his own (ticket 14), and workflow input is lost with no message. A runner that is still running knows that it never typed them, so they could be queued again and typed once.

Open points:

- This changes the normal path and what ticket 14 decided, and at least the test `test_a_lost_answer_to_the_stored_words`.
- After a restart the runner no longer knows whether it typed them. Then ticket 14 must stay.
- The words need a new queued event (`inbox:<seq>:again`), as after a refused status check, because a stored `session.input.sent` cannot be taken back.

**Blocked by:** 18 (Words that wake a sleeping session are typed once)

**Status:** needs-triage
