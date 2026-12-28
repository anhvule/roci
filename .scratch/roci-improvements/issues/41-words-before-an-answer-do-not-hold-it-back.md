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

**Status:** resolved

- [x] A unit test first, failing on main, on the fake backend with `rest_status = False`
- [x] The `expectedFailure` mark comes off the rehearsal test, and it passes
- [x] No existing test is changed, or each change is listed with its reason
- [x] The full test suite still passes
- [ ] Lands as its own branch and pull request

## Answer

On a backend without a rest status, an answer is typed at once although words queued before it still wait. **The words are typed after the answer, in the order they came**, each after a new report of the agent through the CLI. Words that may already be typed when the answer comes (the agent reported since they were queued) go in first, as before.

A job asks, the owner sends two messages and then answers (fake backend, `rest_status = False`):

| | Before | Now |
| --- | --- | --- |
| The answer | never typed | typed in the pass that queues it |
| The two messages | never typed | typed after it, one per report |

- **The choice:** `Runner._next_input` looks at the first item in line and, when that one may not be typed, at the first answer in line. `Runner.tend` types what it returns through `_type_input`, which is unchanged: `session.input.sent` is still stored first, and the outcomes and what the owner is told are the same.
- **A backend that shows rest:** nothing changes. There `_may_type` says the same for every item of a pass, so the first in line is typed or nothing is.
- **Which answers:** any answer to a question of the job, as the rule for an answer that is first in line already was. It is not checked that the job waits on just that question.
- No new event kind, field or config key.

5 of the 8 new tests (`tests/runner/test_answer_before_words.py`) fail on main; the other 3 guard what must stay. Each of 6 deliberate breaks of the fix is caught. The full suite passes (2,447 tests, 6 skipped, run by module with the leak check). `roci test` prints the same as on main for the three built-in packs.

One existing test file was changed: in `tests/rehearsal/test_job.py` the `expectedFailure` mark came off `test_words_sent_before_the_answer_do_not_hold_it_back`, and the class text and a comment say what is so now. No expectation was changed. The mark of ticket 42 stays.

Left open:

- Words that wait behind the answer still need a report. When the agent finishes with `roci result` and reports nothing before it, they are left in the inbox of a done job, which is ticket 42.
- The same choice is not made for a done job (`Runner._type_finished`): an answer that reaches one behind other words waits with them. Its agent waits for no answer; ticket 42 has that code.
- The 6 skipped tests are in `tests/e2e` and need a pack that is not in this repo. The homes' pack suites and `ruff` were not run. Unused names and imports were checked with a small script.
- Tested with the fake backend and the rehearsal's stub agent on a real tmux, not with live agents.
