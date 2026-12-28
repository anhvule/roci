# 25: A sleep or wake event the core does not take does not restart the terminal again and again

**What to build:** `SessionSleeper` (`roci/runner/sleeping.py`) changes a terminal before the core has stored the event that says so. Ticket 10 left two cases open.

Reproduced on main with the fake backend, 10 passes each:

- **Wake** (`tend_asleep`, `Runner._resume` with `before_emit`): the new terminal starts first, then `session.woke` is stored. When the core refuses it, the terminal is stopped and the next pass starts another: 10 starts, 10 stops, and the queued words are never typed. When the core does not answer for that event, it is the same: 10 starts. Each start is a new agent that uses quota.
- **Context cap** (`maybe_rotate_context`, a quiet wait): the terminal is stopped first, then `session.slept` is stored. When the core refuses it or does not answer, the session stays open with no terminal, and the next pass treats that as a crash and starts a new terminal, although the job only waits.

Rules:

- No terminal is started for a wake the core does not take, or at most one, and never one per pass. Once the core takes the event, the words are typed once, as today.
- At the context cap no terminal is stopped before the core has taken `session.slept`. If the runner stops between the two, the session is still closed later.
- A lost reply (the core stored the event, the runner got an error) ends like a stored event: nothing is started twice, no words are lost or typed twice.
- What ticket 18 built stays: words that wake a session are typed once, `session.input.sent` is stored before typing, `typed: false` and the wake label keep their meaning, and a wake by an older runner is still recognised.
- An older runner with this core and the reverse still work.
- The compatibility rule holds: no new event kind or field; no change to packs, config, CLI or HTTP. `roci test` and `roci replay` see no difference.

**Blocked by:** 24 (it changes the same file)

**Status:** ready-for-agent

- [ ] Tests first, failing on main: refused, no answer for ever, no answer once, and a lost reply, for both events; a runner restart between the event and the terminal
- [ ] A failed terminal start after a stored wake is covered: it is tried again and the words are typed once
- [ ] No existing test is changed, or each change is listed with its reason
- [ ] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [ ] Lands as its own branch and pull request
