# 18: Words that wake a sleeping session are typed once

**What to build:** Queued words that begin with the worker's resume text wake a sleeping, waiting job as the first message of its new terminal, and `session.input.sent` is stored only after that. When storing it or `session.woke` fails, when the start times out although the terminal started, or when the runner stops in between, the words stay in the inbox and a later pass types them again. They must be typed at most once.

The owner chose to start the terminal with nothing typed and let the normal path type the words, over two others: storing `session.input.sent` before the start, which loses the words when the runner stops before the start and can leave the job asleep, and typing the resume command first, which gives the agent that command twice.

Rules:

- If typing may have started, the words are never typed again. While it certainly did not start, they stay queued and are typed once.
- What is told about words that may be lost is what tickets 13 to 16 say, once per item. Nothing is told while words only wait.
- When the core stored `session.input.sent` but its answer is lost, the words are not typed (ticket 14). Ticket 19 is about changing that.
- Words that a runner of the version before gave to the terminal are not typed again and cause no message.
- Other words, sessions of done jobs and context rotation behave as before.
- The compatibility rule holds: one optional field, one new terminal label, and only the runner changes.

**Blocked by:** 14 (Words with no stored outcome are reported)

**Status:** resolved

- [x] Reproduced on main first, for wake `fresh` and by id
- [x] Every failed, lost or refused store, a stop before, during and after the start, and a failed or timed out start are covered by tests
- [x] Several items, an answer, workflow input, a job that ends, a restart and what a runner of another version left are covered by tests
- [x] Only the three tests the owner approved are changed
- [x] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [x] Lands as its own branch and pull request (the owner asked for a PR per ticket)

## Answer

A wake no longer hands queued words to the terminal. It starts with nothing typed when the words begin with the resume text, and `Runner._type_input` types them at rest, so `session.input.sent` is stored first and tickets 13 to 16 cover them.

- **Runner:** `SessionSleeper.tend_asleep` starts the terminal and stores no `session.input.sent` any more. A start that is repeated types nothing twice.
- **Address:** `_type_input` types where the terminal is now. When `session.resumed` was not stored, the session still had the address of the closed terminal, and the words were lost there.
- **Another version:** `session.woke` carries `typed: false` for such words, and a terminal that a wake starts has the label `roci.wake`. Without them an older runner had already typed the words: `tend_asleep` keeps that terminal, and `typed_before` stores `session.input.sent` without `tracked`.
- **Core:** unchanged.

Two things the ticket did not say:

- The bug was wider than ticket 14 says: also when `session.woke` fails or is refused, and when the start times out after it started.
- A backend with no rest status (tmux) still starts with the resume command, because it types words only once the worker reported something. The words follow as other words do.

Three existing tests expected the words as the first message and were changed: `test_words_that_start_with_the_resume_command_go_in_first`, `test_words_that_open_with_the_command_go_in_first` and `test_wake_from_sleep_preserves_input_when_backend_start_fails`.

Left open:

- The homes' pack suites were not run, because they are not in this repo. Run them before this is merged.
- Tested with the fake backend, not with live agents.
- When the words are lost while they are typed, a fresh agent has not been told to reload its run. The next words reach it without the resume command.
- When the older runner stops during a wake at the update itself, the words can still be typed twice if the terminal it started is gone by then, or if the backend gave it the address of the closed one.
- Two agents that name their own sessions, started with nothing typed in one folder, can stay without a session id.
- Other places type before they store, not changed here: a job's first message, the resume command after a crash and in a talk job, and "continue" after an agent error. Nudges, and quick keys sent straight to the terminal, are not stored at all.
- A bug that was there before, not fixed here: when workflow words to a sleeping done job are exactly the resume command, the agent gets it twice (reproduced).
