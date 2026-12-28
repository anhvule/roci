# 43: Words for another step are not moved to a talk job that starts an agent for nothing

**What to build:** found while ticket 36 was done (bead ro-moa), and made possible by it.

- `engine.talk.rehome` (`roci/engine/talk.py`) moves an unsent inbox item to a new talk job when its session is gone. It also moves an item with `only_at` although the goal is not at that step.
- The runner then withdraws that item in the talk job, because it is for another step. The talk job's agent has started with nothing to say: one agent start, and its quota, for nothing.
- How it comes about: words for another step reach a done job whose session is marked asleep, between the runner's typing pass and its sleep pass of one tick; the session closes, and the core steps before the runner's next tick. Before ticket 36 such words cancelled the sleep, so it did not happen.

Rules:

- `rehome` does not move an item whose `only_at` is not the goal's step. It is withdrawn there, or left for the step it names; say which in the answer, and what the owner is told, if anything.
- An item with no `only_at`, or one for the goal's step, is moved as today.
- What tickets 21, 23 and 36 built stays. No new event kind or field.

**Blocked by:** nothing

**Status:** resolved

- [x] Reproduced on main first, with the count of agent starts
- [x] Tests first, failing on main
- [x] No existing test is changed, or each change is listed with its reason
- [x] The full test suite still passes; `roci test` prints the same for the built-in packs
- [ ] Lands as its own branch and pull request

## Answer

The core no longer moves words for a step the goal is not at. It withdraws them where they wait, and no agent starts for them.

- **Withdrawn, not left:** `engine.talk.rehome` stores `session.input.withdrawn` with the reason the runner gives in an open session ("the goal left build (now review)"), under the key of the rehome pass. This is what happened to such words before, only later and in the talk job. Left in the inbox, they would keep the goal's sessions from being marked asleep, and could start an agent with old words when the goal comes back to that step.
- **The owner is told nothing:** the words are workflow input, and the runner tells nobody either. One message is gone: when no session could be started for such words (the worker is not live, say), he was told that his words were not delivered.
- **As before:** words with no `only_at` or for the goal's step move, in the same step as words that are withdrawn beside them. Words that could not move anyway (moved once already, the goal is over, their talk job failed or was lost) are withdrawn and told as they were, whatever their step.

Reproduced on main with the runner and the core together (fake backend). The words come between the typing pass and the sleep pass of one tick, and the core steps before the next tick. Agent starts after that: 1 on main, 0 now.

13 new tests (`tests/engine/test_rehome_step.py`, `tests/runner/test_step_words.py`); 7 fail on main, the others guard what must stay. No existing test was changed. All of 9 deliberate breaks of the fix are caught. The whole suite passes, run by module under `tests.leakcheck` (2,452 tests: 6 skipped, 2 expected failures). `roci test` prints the same as on main for the three built-in packs.

No new event kind or field. `roci/runner` was not touched.

Left open:

- The homes' pack suites, CI and the pull request. `ruff` is not installed here; unused names and imports were checked with a small script.
- Tested with the fake backend, not with live agents.
- When the goal leaves the step after the words were moved and before they are typed, the talk job's agent has started already. The runner then withdraws them, as before.
- Words for another step that moved once already, or whose goal is over, are still told to the owner as "your words were not delivered", although a workflow wrote them. It was so before.
