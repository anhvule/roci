# 34: The core does not read every answered question and every key press on each step

**What to build:** two reads in `Core.step` return a set that only grows, on every step:

- `Store.unqueued_answers` (`roci/store/__init__.py:301-307`, used at `roci/engine/talk.py:407`) returns every answered job question since the cutover that has no `<Q>:typed` event. The runner never writes that key for `blocked` cards and picked answers (`roci/runner/runner.py:2664`), nor for manager and lookup answers whose job ended first. Those rows come back for ever. Each costs a `get_job` and `_typed_for_him`, which for rows that are not blocked reads the goal's `question.asked` events (`talk.py:324-334`).
- `Store.unclaimed_keys` (`store/__init__.py:309-315`) reads every `session.keys.queued` ever stored.

Rules:

- The cost of a step no longer grows with the number of answers and key presses that are settled. Filter in SQL, or keep a mark of how far the pass has looked; say which in the answer.
- What the owner is told, and when, is the same as today for every case tickets 16, 17 and 20 cover.
- A database written by an older core gives the same result. A new stored key is fine; a new event kind or field is not needed.

Left for later, not in this ticket: the runner's start-up reads of every input and key event (`runner.py:2034-2041`, `2109-2115`, `roci/runner/presses.py:43-56`), where `_seed_open` also counts a refused `session.input.typed` as an outcome and `open_inputs` does not; and token records of `done`, `failed` and `lost` jobs, which ticket 06 left unpruned, with a sweep that loads every job while it holds the store lock (`roci/api/tokens.py:59-78`).

**Blocked by:** 30 (same files), live-testing 02

**Status:** ready-for-agent

- [ ] Measured on main first: rows read per step with 1,000 settled answers and 1,000 settled key presses
- [ ] A test that fails on main: the rows each pass looks at stay flat while settled ones are added
- [ ] The tests of tickets 16, 17 and 20 pass unchanged
- [ ] The full test suite still passes; `roci test` and `roci replay` print the same
- [ ] Lands as its own branch and pull request
