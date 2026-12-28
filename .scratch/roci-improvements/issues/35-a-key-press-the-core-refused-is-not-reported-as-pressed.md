# 35: A key press whose claim the core refused is not reported as pressed

**What to build:** in `KeyPresses` (`roci/runner/presses.py:98-101`) a refused `session.keys.sent` goes into `_unsure`, also when the claim was this runner's own (`by == self._by`), where it is certain nothing was pressed. `settle` (118-127) then stores `session.keys.pressed {seen: true}` if the session's status or turn moves on by itself, or `missed {unsure}` after the wait. So the owner can be told a key was pressed that never was. It needs the core to refuse a claim, so it is rare.

Also in this ticket, same class:

- `_watch` (74-79) is dropped only when the agent is no longer blocked. A job that stays on one dialog for hours after a press pays one read of all `question.asked` pages and one terminal read on every pass. Drop it when the press is settled as missed.
- `_waiting` entries of jobs the runner no longer holds are never removed (83-85).

Rules:

- A press this runner did not make is never stored as pressed or as unsure. The owner is told it was not pressed, once.
- A claim another runner holds is treated as today.
- What ticket 20 built stays. No new event kind or field.

**Blocked by:** live-testing 02

**Status:** ready-for-agent

- [ ] Tests first, failing on main: own claim refused, then the agent's turn ends by itself
- [ ] Tests for the two leaks: reads per pass after a missed press; entries after the job is gone
- [ ] No existing test is changed, or each change is listed with its reason
- [ ] The full test suite still passes
- [ ] Lands as its own branch and pull request
