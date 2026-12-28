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

**Status:** ready-for-agent

- [ ] Tests first, failing on main: no answer once and for ever, refused, a lost reply, a start that timed out but started, and a runner restart before and after the start
- [ ] A normal rotation, a rotation whose start really failed, and a crash recovery behave as before
- [ ] No existing test is changed, or each change is listed with its reason
- [ ] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [ ] Lands as its own branch and pull request
