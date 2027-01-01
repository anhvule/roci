# 01 — The pack `autopilot` asks for a ticket, follows it and carries the owner's answer

Status: ready-for-agent
Type: task

Read `../spec.md` first: its rules hold here.

## What to build

`packs/autopilot` with what it takes to follow one ticket, and nothing of the bug workflows yet:

- `pack.toml`: the name `autopilot`, the config key `autopilot` (no default), the trigger
  `autopilot` (`adapters.autopilot.AutopilotStatus`), and the effects `autopilot.start`,
  `autopilot.answer` and `autopilot.look`, each `policy = "auto"`.
- The workflows `autopilot-ticket`, `autopilot-note` and `autopilot-stop`, with their worker.
- `hooks.py` and `adapters/autopilot.py`, with the cards as the source has them after live trial 1
  (the spec lists them).
- The config is read under `[pack.autopilot]` and, when that table is absent, under
  `[pack.harness]`. A key set in both: `[pack.autopilot]` wins.
- A pack check: without the path, or with a path that is no file, `roci doctor` fails with one
  sentence that says what to set and where.
- The scenarios and unit tests of the source that belong to these workflows, with example names,
  run by the core's own test run. Tests that need a real Autopilot checkout or the old pack are left
  for ticket 03.
- A `NOTES.md` in the pack: how it works and its limits, from the source's, without the home's
  history.

## Done when

- `roci test packs/autopilot --with packs/core` ends with "N/N passed".
- The full test run with the leak check and `--no-skips`, `tests/test_generic.py` and the lint
  check pass.
- A store written by the home's pack folds the same with this pack loaded under the new name: a test
  replays events of each kept kind and compares the goals and questions.
- Each home's pack suites pass against the change, unchanged.
- `CHANGELOG.md` has a dated line.
