# 03 — The tests that need a real Autopilot have a place CI can live with

Status: resolved
Type: task
Blocked by: 02

Read `../spec.md` first: its rules hold here.

## The problem

Five tests of the source skip unless `AUTOPILOT_SRC`, `AUTOPILOT_PY` or `OLD_HARNESS_PACK` is set:
Autopilot's own checks of a created ticket, one read of a real `status`, and goals made by an older
pack. CI runs with `--no-skips`, so they cannot come into `tests/` as they are, and without them
nothing here notices when Autopilot changes what it says.

## What to build

- A fixture of `status --json` version 1 with every optional key up to Autopilot 0.7.110, copied
  from the Autopilot repo's `tests/fixtures/status-json-v1.json`, and a test that the trigger reads
  all of it. Beside the fixture, one line on where it comes from and that it is copied again when
  Autopilot adds a key.
- A second fixture of the oldest status the pack supports (version 1, none of the optional keys),
  and a test that every card still comes without them.
- The tests that run the real `autopilot.py` move to `tests/live/`, with the environment variable
  each needs in its docstring. They are not part of CI's run, as the other live tests are not.
- The test of goals made by an older pack keeps working from a stored fixture of those events, so it
  needs no checkout of any home.

## Done when

- No test of `packs/autopilot` skips in CI's run, and the run passes with `--no-skips`.
- With `AUTOPILOT_PY` set to a checkout of Autopilot 0.7.110, the live tests pass; the result is
  written into the ticket under `## Comments`.

## Answer

What Autopilot can say is now held by copies of its own fixtures, in CI's run, and the tests that need the program or its code are one
script in `tests/live/`. The pack's code did not change.

**Decided**

- **Two copies, in `tests/fixtures/autopilot_status/`.** `full.json` is Autopilot's `status-json-full.json` and `oldest.json` its
  `status-json-v1.json`. Only ticket ids, the repo name and two paths differ: they are example names, because `tests/test_generic.py` asks
  for it. The `README.md` beside them says where they come from, when to copy them again, and the command that does it.
- **"Reads all of it" is tested key by key.** Each key is taken out of `full.json`, and the trigger must then make something else of the
  answer. A key that changes nothing has to be named in `UNREAD` in `tests/autopilot/test_status_fixtures.py`, with the reason. So a new
  key fails the test after the next copy, until somebody decides what the pack does with it.
- **"Every card still comes"** is tested twice: on `oldest.json`, and on every ticket of `full.json` with the optional keys taken out,
  because `oldest.json` has only few states.
- **One variable for the live tests.** `AUTOPILOT_PY` is the `autopilot.py` in a checkout, and the checkout is found from it, so
  `AUTOPILOT_SRC` is gone. Without it the script ends with one sentence and exit 1. It skips nothing. `HOME` and `HARNESS_HOME` point
  into a temp folder, and nothing is written into the checkout.
- **The live tests also compare the fixtures.** They fail when the checkout's own fixtures have a key that the copies do not have.

**Differs from the ticket**

- The full fixture is not made from `status-json-v1.json`, which has none of the optional keys, but is the one that ticket 05 made, at
  0.7.111. That version added no key, so it is also all that 0.7.110 says.
- Three stores of older packs, and not one: the source had three such tests, each with a pack of another age. Each store was written by
  that pack itself (`6123883`, `53b4a1b` and `fd9d186` of the home's repo), with example names.
- Their goals are of the kind `autopilot-ticket`, for tickets that Autopilot had picked up. The source's tests asked for the ticket with
  `harness-build`, which stays in the home. For the loop this means: the ticket was reset and asked for again in a terminal.
- One test class of the source was not brought: it tests the builds of the one project that stays in the home.

**How it was shown**

- Without the fixtures all 8 new tests fail. A made-up key in `full.json`, and an adapter that ignores `blocking_question` or
  `waits_for_loop`, fail the tests that are meant to notice it. Each was tried and undone.
- CI's one command, with the leak check and `--no-skips`: all 3,854 tests pass, none skipped, in 14 minutes, and ruff finds nothing. The leak
  check names 214 stores left open by the simulator, as many as before.

**Left open**

- The pack suites of the homes, CI and the pull request were not done here.
- The pack does not show `tickets[].evidence`, the last line of the log at a Retry cap (Autopilot 0.7.109). The notes of the pack leave it
  out of the card on purpose, and Autopilot's list for programs says to show it apart from the sentence. It is named in `UNREAD`; whether
  a card should have it is the owner's to say. `tickets[].usage` is not shown either.
- The live tests run only `status --json`. `start` and `answer` of a real Autopilot were not run: they would need a ticket in Jira and a
  run that waits.

## Comments

2027-01-01, `AUTOPILOT_PY=<checkout>/autopilot/autopilot.py python3 tests/live/autopilot_contract.py`:

- Autopilot 0.7.110 (its commit `814d699`): `Ran 6 tests`, `OK`. That version has no `status-json-full.json` yet, so only the keys of its
  `status-json-v1.json` are compared there.
- Autopilot 0.7.111 (its commit `f0bb0f2`): `Ran 6 tests`, `OK`, with both fixtures compared.
