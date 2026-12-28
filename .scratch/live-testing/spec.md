# Live testing: a rehearsal instance in CI and a smoke check for the live instance

Agreed with the owner on 2026-12-28. Words in bold are defined in `CONTEXT.md`.

## Why

- No test starts a real `roci serve` and a real `roci runner` as processes. The suite (2,310 tests) runs the daemon and the runner inside the test process, on a backend that lives in memory.
- The only full end-to-end tests (`tests/e2e/`, 6 tests) skip unless a `packs/dev` folder exists one level above the repo. They never run in CI or in a plain checkout, and CI does not flag a skip.
- `bin/start.sh` and `bin/stop.sh` have no test at all.
- CI also runs `ruff` and `tests.leakcheck`, but `CLAUDE.md` and `README-dev.md` name only the plain `unittest` command. One red run on `main` was a lint finding nobody could see locally.
- The owner's **live instance** runs a core copied by hand a week before tickets 01 to 28. Nothing says which core is live, and nothing checks an instance after an update.

## What is built

### 1. A rehearsal instance

A **rehearsal instance** is started by a test from a throwaway **home** in a temp folder:

- The real `bin/start.sh` and `bin/stop.sh`, the real `roci serve` and `roci runner` as separate processes, the real `roci` CLI.
- The tmux backend on a private tmux server (its own socket, as `tests/runtime/test_restart_tmux.py` does), so no session of the owner is touched.
- A stub agent: a small script the worker's command points to in place of the agent. It reads the job env (`ROCI_JOB`, `ROCI_TOKEN`, `ROCI_URL`), follows a script file the test wrote (ask a question, wait for words, show a dialog, give a result), and uses the real `roci ask` and `roci result`.
- A rehearsal pack kept under `tests/`: one workflow with one worker, no triggers, no effects that leave the machine.
- Telegram on the console bot, agents on the fake agent. Nothing leaves the machine and no quota is spent.
- Standard library only. It skips where tmux is missing; CI installs tmux.

It checks six things, each as its own test:

1. `bin/start.sh` brings up both processes and `core.started` is stored.
2. A goal runs to done, with one question to the owner that is answered.
3. Words sent to a done job are typed once.
4. A key press on a dialog is pressed.
5. `roci restart` in the middle of a job runs nothing twice.
6. `bin/stop.sh` leaves no process, tmux session, socket or temp file behind.

### 2. The skipped end-to-end tests run everywhere

`tests/e2e/` uses the rehearsal pack when no `packs/dev` is beside the repo, so its 6 tests run in CI and in a plain checkout. Inside a home with a dev pack they still use that pack. CI fails when any test is skipped.

### 3. CI's checks are documented and can be run locally

`CLAUDE.md` and `README-dev.md` give the commands CI runs: the suite under `tests.leakcheck` with resource warnings as errors, and `ruff` at the pinned version. CI also runs on pull requests and can be started by hand.

### 4. A smoke check for a live instance

One script, run against a home's config after an update. It only reads:

- both processes are up, and were started from the commit now in `core/`;
- `roci doctor` is clean;
- the API answers;
- the packs that were paused before are still paused;
- no `core:error:*` key is set, and the logs have no traceback since the start.

With `--tell` it also sends one message to the owner through the instance's own Telegram. It never starts a job and spends no agent quota. It exits non-zero and names what failed.

### 5. The live instance is updated

The owner's **live instance** becomes a **canary home**: `core/` is a git clone of this repo on `main`. The copy from before is kept beside it for a way back. One restart, at an idle moment, only on the owner's word. Then the smoke check.

## Order

1. roci-improvements 29 (the front-door race, today's red test) and 37 (changelog).
2. Tickets 01 to 04 here.
3. roci-improvements 30 to 36 (the other bugs), each behind the rehearsal.
4. Tickets 05 and 06 here: the live instance gets the fixes.
5. roci-improvements 38 to 40 (the refactors).

The live instance is updated before the refactors, so a mistake in the large runner refactor cannot reach it in the same update.

## Who

Gas Town workers take the tickets, with a review of every pull request, as for tickets 24 to 28. Ticket 06 needs the owner.

## Rules for every ticket

- The compatibility rule in `CLAUDE.md` holds. Everything here adds; nothing is renamed or removed.
- No name of a person, company, repo or install enters this repo (`tests/test_generic.py`). What is specific to the owner's home goes into that home.
- Bugs get a failing test first. Refactors change no behaviour and no test's expectation.
- No instance is restarted unless the owner asks.

## Not built

- A second backend that another process can drive. The tmux backend with a stub agent covers it.
- A rehearsal on macOS in CI, or on more Python versions.
- Speeding up the board tests (86 s of the suite's 175 s). Only the API server's slow stop is fixed, in ticket 03, because the rehearsal adds time.
- Running the homes' pack suites in CI. They are outside this repo.
