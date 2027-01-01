# 03 — The tests that need a real Autopilot have a place CI can live with

Status: ready-for-agent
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
