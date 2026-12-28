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

**Status:** resolved

- [x] Tests first, failing on main: refused, no answer for ever, no answer once, and a lost reply, for both events; a runner restart between the event and the terminal
- [x] A failed terminal start after a stored wake is covered: it is tried again and the words are typed once
- [x] No existing test is changed, or each change is listed with its reason
- [x] The full test suite still passes
- [x] Each home's pack suites pass against the change
- [x] Lands as its own branch and pull request

## Answer

Each event is stored first and the terminal changes after it. An event that the core does not take costs no terminal.

- **Wake:** `Runner._resume` stores `session.woke` right before it starts the terminal, not after. When the core refuses it or does not answer, nothing was started and the session stays asleep. The next pass tries the event again.
- **A wake whose terminal did not start:** `SessionSleeper.waking` finds it in the stored events: the session was opened again, and nothing is stored about its terminal since. The next pass starts it as the same wake, also after a restart, so the words are typed once and get no second resume command.
- **A terminal that did start, although its start failed or the runner stopped:** it is kept (`found_started`), and `session.resumed` is stored for it.
- **Context cap:** `session.slept` is stored, then the terminal is stopped, then `session.closed` is stored. When the runner stops in between, `tend_sleep` closes the session. A session marked asleep whose terminal is gone is not taken for a crash any more, unless its agent was at work when the terminal went (its last stored status is not at rest, or words were typed after it): then the mark is cancelled and it is recovered as before.
- **The log:** a refusal is named once, with the job and the terminal.

| The core and the event | Wake: terminals started | Context cap |
| --- | --- | --- |
| Refuses it, or never answers | 0 (was one per pass) | the terminal stays, nothing starts (was stopped and started again) |
| Does not answer once | 1 (was 2) | closed on a later pass, nothing starts |
| Stores it, but the answer is lost | 1 | closed, nothing starts |

Four things the ticket did not say:

- The same restart at the context cap came when `session.closed` was not stored after the stop. It is fixed with it.
- `session.resumed` of a wake had a key that starts again with the runner. After a restart, the second wake of a session was therefore not stored, and the row kept the id of the agent before the sleep. The context cap then read the wrong agent. Each wake now has its own key.
- A refused cancel of a sleep (`session.woke` when the agent is busy) dropped the mark in the runner although the core still had the session asleep. The mark is now kept, and the session closes once it is at rest.
- When words wait for a session marked asleep whose terminal is gone already, it is closed and then woken by them, instead of cancelling the sleep.

23 of the 32 new tests (`tests/runner/test_sleep_wake_order.py`) fail on the base; the other 9 guard what must stay. Each of 17 deliberate breaks of the fix is caught. In 3,000 runs with random faults at these events, starts and stops (none during a context rotation, see below), all words were typed exactly once. `roci test` prints the same as on the base for the three built-in packs.

Four existing tests expected the terminal to change before the event is stored, and were changed:

- `test_wake_words.py`, `test_other_words_first_still_start_with_the_command`: the resume command arrives once, not twice, because no first terminal is started and replaced.
- `test_wake_words.py`, `test_words_that_come_first_only_after_this_version_started_the_terminal`: the runner now stops at `session.resumed`. At `session.woke` no terminal has started yet; a new test covers that.
- `test_audit_wave1_runner.py`, `test_wake_from_sleep_preserves_input_when_backend_start_fails`: after a failed start the wake is stored and the session is open. That the words are kept and typed once is checked as before.
- `test_audit_wave1_runner.py`, `test_context_sleep_does_not_mark_asleep_when_stop_fails`: when the stop fails, the session is already marked asleep. It still stays open and is closed on the next try. Renamed to `test_context_sleep_does_not_close_session_when_stop_fails_and_retries`.

Left open:

- The 6 tests in `tests/e2e` skip here, because they need a pack that is not in this repo. The home's pack suites were run against this branch: 9 of 9 pass, with the same output as on main.
- Tested with the fake backend, not with live agents.
- A context rotation with words waiting has a similar bug, not fixed here: when its `session.resumed` is not stored, every later pass fails with "name is taken" and the words are never typed. Reproduced on the base; filed as bead ro-7su.
- A start that fails is tried again on every pass without a limit, as before.
- For a terminal that is kept, the id of a fresh agent is not known. Its context is then not measured until the next wake, and after a crash it starts fresh.
- When the words are withdrawn between the wake and the start, the session stays open with no terminal until the next words.
- A session that `tend_sleep` closes for the context cap has the reason `sleep`, not `context_limit`, and no progress line.
- An older runner that takes over between the wake and the start treats it as a crash: the agent gets the resume command, then the words. They are typed once.
- Wakes count towards the three resumes of an attempt after a runner restart, as before.
- `test_threads_route_replies_and_run_front_door_turns` fails now and then, also on the base (6 of 25 runs); filed as a bead.
