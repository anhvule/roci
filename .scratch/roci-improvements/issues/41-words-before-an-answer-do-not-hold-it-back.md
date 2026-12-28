# 41: Words sent before an answer do not hold the answer back

**What to build:** found by the rehearsal (live-testing 02; bead ro-6rc). On a backend that cannot say whether the agent is at rest (`rest_status = False`: the tmux backend):

- A job asks a question with `roci ask` and waits.
- The owner sends words to the job or its goal, and then answers the question.
- The runner types only the first waiting item (`Runner.tend`, `_may_type` in `roci/runner/runner.py`). The words may be typed only after the agent has reported through the CLI since they were queued. The agent reports nothing, because it waits for the answer. The answer is behind the words.

So the answer is never typed, the job shows as running (`job.resumed` is stored), and nobody is told.

The failing test is there already, marked as an expected failure: `tests/rehearsal/test_job.py`, `TmuxDeliveryTest.test_words_sent_before_the_answer_do_not_hold_it_back`. The worker of live-testing 02 tried a fix in a copy that turned it green; it is not in the repo.

Rules:

- An answer to the question a job waits on is typed although words queued before it still wait. Say in the answer what happens to those words: typed after the answer in the order they came, or typed first when that is safe. Nothing is typed twice and nothing is lost.
- On a backend that does say when the agent is at rest, nothing changes.
- What tickets 12 to 23 built stays: `session.input.sent` before typing, the outcomes and what the owner is told.
- No new event kind or field unless the ticket cannot be done without one; then it is optional and named in the answer.

**Blocked by:** nothing in code; do it after 30 to 36 are slung or beside them, but not beside 32, 36 or 42 (the same code)

**Status:** ready-for-agent

- [ ] A unit test first, failing on main, on the fake backend with `rest_status = False`
- [ ] The `expectedFailure` mark comes off the rehearsal test, and it passes
- [ ] No existing test is changed, or each change is listed with its reason
- [ ] The full test suite still passes
- [ ] Lands as its own branch and pull request
