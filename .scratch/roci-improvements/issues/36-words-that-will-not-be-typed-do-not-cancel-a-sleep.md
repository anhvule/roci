# 36: Words that will never be typed do not cancel a sleep

**What to build:** `SessionSleeper.tend_sleep` (`roci/runner/sleeping.py:142`) asks `self.client.inbox(jid)` whether words wait, although the class is given `pending`. `Runner._pending` leaves out on purpose: answers to an earlier attempt (ticket 21), the line of a closed dialog meant for another session (ticket 23), and `only_at` words for another time. Those still cancel the sleep with "words wait for it", though they will never be typed into this session. The sleep mark is lost for that round, and two places disagree on what "words wait" means.

Rules:

- A sleep is cancelled only for words that would be typed into this session.
- `_pending` also writes `session.input.withdrawn` as it reads (`roci/runner/runner.py:1795-1831`). The sleep pass must not add writes it did not make before; if that needs a read-only form of `_pending`, add one and use it here only.
- The `only_at` withdrawal at `runner.py:1824` gets the same `ClientError` guard as the two beside it (1841-1846, 1886-1892).
- What tickets 18, 21, 23 and 25 built stays.

**Blocked by:** 32 (same file), live-testing 02

**Status:** resolved

- [x] Tests first, failing on main: one for each kind of words left out
- [x] No existing test is changed, or each change is listed with its reason
- [x] The full test suite still passes
- [ ] Lands as its own branch and pull request

## Answer

A sleep is cancelled only for words that `Runner._pending` would hand to the pass that types. The sleep pass asks the same function for a look only, so both places agree on what "words wait" means, and it stores nothing new.

| Words that wait for a session marked asleep | Before | Now |
| --- | --- | --- |
| An answer to an earlier attempt's question | sleep cancelled | sleeps |
| The line of a closed dialog that another session had | sleep cancelled | sleeps |
| A key press that an older core stored as input | sleep cancelled | sleeps |
| Words for a step the goal is not at (`only_at`) | sleep cancelled | sleeps |
| Any other words, also behind one of these | sleep cancelled, words typed | the same |

- **The look:** `_pending(job, withdraw=False)` leaves out the same words and withdraws none. Only `SessionSleeper.tend_sleep` uses it, as `would_type`. The words left out do not wake the session either; `tend_asleep` asked `_pending` before.
- **The guard:** the three withdrawals now go through one method, `Runner._withdraw`. When the core does not take one, the words are only left out, and the words behind them are typed.
- **A done job is looked at again:** with the guard alone, a done job whose withdrawal failed was dropped from the runner's list, and the words stayed in the inbox. This was so on main for the old key press and the line of a closed dialog, and the guard would have added `only_at`. The job now stays on the list until the withdrawal is stored, also when its session went to sleep meanwhile (`_not_withdrawn`).
- **The log:** a withdrawal that is not stored is logged once per input, not on every pass.

9 of the 11 new tests (`tests/runner/test_sleep_words.py`) fail on main; the other 2 guard what must stay. Each of 13 deliberate breaks of the fix is caught. `roci test` prints the same as on main for the three built-in packs. The full suite passes (2,415 tests, 6 skipped, run by module with the leak check).

One existing test file was changed: `test_sleeping.py` builds a `SessionSleeper` by hand, so its `setUp` passes the new argument `would_type`. No expectation was changed.

Left open:

- The 6 tests in `tests/e2e` skip here, because they need a pack that is not in this repo. The homes' pack suites and `ruff` were not run. Unused names and imports were checked with a small script.
- Tested with the fake backend, not with live agents or a live `hc`.
- Words for another step can now start an agent for nothing in one narrow case. They come to a done job between the runner's typing pass and its sleep pass of the same tick, the session closes, and the core steps before the runner's next tick. `engine.talk.rehome` then moves them to a new talk job, where the runner withdraws them. Reproduced; before, they cancelled the sleep. The fix belongs in `roci/engine`, which ticket 34 has; filed as bead ro-moa.
- The core still does not mark a session asleep while anything at all is unsent in its goal's inbox (`roci/sleep.py`, `due`). That matters only for words that nobody withdraws, such as an old answer with an older core.
- Workflow input that is held because someone used the session after the job's result (`_used_since_result`) still cancels a sleep. `_pending` does not leave it out.
