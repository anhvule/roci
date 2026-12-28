# 27: A context rotation whose event is not stored ends, and the waiting words are typed

**What to build:** a session over `max_context_tokens` with words waiting is rotated (`SessionSleeper.maybe_rotate_context` in `roci/runner/sleeping.py`, `Runner._resume`): its terminal is stopped, a fresh one starts, and `session.resumed` is stored. When that event is not stored, the session row keeps the old agent id and the old terminal address. The next pass reads the old agent's transcript, is over the cap again, stops the old address (nothing is there) and starts a terminal whose name is taken. This repeats on every pass and the words are never typed. Ticket 25 left it open.

Reproduced on main with the fake backend, 61 passes each (`~/gt/tickets/repro27.py`):

| What went wrong once | Starts tried | Words typed |
| --- | --- | --- |
| nothing, or only the core's answer was lost | 1 | 1 |
| the core did not answer for `session.resumed` | 61 | 0 |
| the start timed out, but the terminal had started | 61 | 0 |
| the runner stopped before it stored `session.resumed` | 2 | 1 |

Rules:

- In each case the rotation ends and the words are typed exactly once. The terminal that did start is kept, not replaced, also after a runner restart, or at most one more is started. No start or stop is tried on every pass.
- No live terminal is left running that no session row knows, and no terminal of another job is stopped.
- The context of the agent before the rotation is never taken for the one of the new agent.
- A start that really failed (nothing runs) is tried again as today.
- The same stale address can make a context sleep or an idle sleep miss a terminal after a crash recovery whose `session.resumed` was lost: the session is closed while its terminal still runs. Reproduce it; fix it when it has the same cause, else list it as left open.
- A core that refuses `session.resumed` for ever does not lead to a start per pass.
- What tickets 10, 18, 20 and 25 built stays: words are typed once and `session.input.sent` is stored first; a wake's terminal is found by `found_started`; a crash is recovered as before.
- An older runner with this core and the reverse still work.
- The compatibility rule holds: no new event kind or field; no change to packs, config, CLI or HTTP. `roci test` and `roci replay` see no difference.

**Blocked by:** none (25 is merged)

**Status:** resolved

- [x] Tests first, failing on main: no answer once and for ever, refused, a lost reply, a start that timed out but started, and a runner restart before and after the start
- [x] A normal rotation, a rotation whose start really failed, and a crash recovery behave as before
- [x] No existing test is changed, or each change is listed with its reason
- [x] The full test suite still passes
- [x] Each home's pack suites pass against the change
- [x] Lands as its own branch and pull request

## Answer

A terminal that a rotation or a crash recovery starts now says which `session.resumed` belongs to it. While that event is not stored, the terminal is kept, not replaced.

- **The label:** `Runner._resume` puts `roci.resumed` (the key of the event) and `roci.agent_session` (the new agent's id, when known) on the terminal. The key is new for each terminal (`<session>:rotate:<attempt>:<token>`, `…:resume:…`), so it no longer depends on a count that starts again with the runner.
- **Kept and stored:** `Runner._store_resumed`, called by `tend`, finds a label whose event is not stored, stores it and keeps the terminal. This holds after a restart too, because the label is on the terminal.
- **While the core does not take it:** the pass goes on with the new agent's id from the label, so the words are typed once and the old agent's context is not read. A refusal is logged once, with the job and the terminal.
- **The stale address:** `Runner._locate` now returns a `ref` with the address the terminal has now. Every stop reaches the terminal. `_type_input` had its own workaround for this, which is removed.

The sleep that misses a terminal (crash recovery with a lost `session.resumed`) was reproduced and has the same cause: idle and context sleep both closed the session while its terminal ran. It is fixed by `_locate`.

| What went wrong once | Starts tried (was) | Words typed (was) |
| --- | --- | --- |
| The core did not answer for `session.resumed` | 1 (61) | 1 (0) |
| The start timed out, but the terminal had started | 1 (61) | 1 (0) |
| The runner stopped before it stored `session.resumed` | 1 (2) | 1 (1) |
| Nothing, or the answer was lost | 1 (1) | 1 (1) |

When the runner stops after it closed the old terminal and before the new one started, nothing runs: the agent from before is resumed by id and then rotated, as before.

10 of the 14 new tests (`tests/runner/test_unstored_resume.py`) fail on the base; the other 4 guard what must stay. 1,500 runs with random faults (no answer, lost answer, failed start, late start, runner stops and restarts) typed the words exactly once and left at most one terminal, none where the session was then closed for its context cap. Starts beyond one all came after a start that had failed or was cut short. `roci test` prints the same as on the base for the three built-in packs.

One existing test was changed: `test_recovery.py`, `test_no_terminal_new_terminal_same_labels`. The new terminal has the old labels and the two new ones.

Left open:

- The 6 tests in `tests/e2e` skip here, because they need a pack that is not in this repo. The home's pack suites were run against this branch: 9 of 9 pass, with the same output as on main.
- Tested with the fake backend, not with live agents or a live `hc`. The label values hold `:`, which was not tried with `hc`.
- A resume in place (into a kept shell) starts no terminal, so it gets no label. When its `session.resumed` is lost and it started a fresh agent, the row keeps the old id; a rotation then stops the right terminal and starts one more.
- The id of a kept terminal's fresh Codex agent is not looked up. Its context is not measured, and after a crash it starts fresh.
- A rotation found this way after no answer gets no "Rotated …" progress line.
- A rotation whose start timed out still counts as one of the three resumes of the attempt.
- When the core refuses `session.resumed` for ever, the row keeps the old agent id: if that terminal is lost later, the agent from before is resumed.
- A job that ends before the event is stored keeps the old row.
