# 02 — The pack `autopilot` is the investigator and the fixer of the pack `bug`

Status: ready-for-agent
Type: task
Blocked by: 01

Read `../spec.md` first: its rules hold here.

## What to build

- The workflows `autopilot-investigate` and `autopilot-fix`, the effects `autopilot.investigate` and
  `autopilot.gate`, the result worker and `adapters/investigate.py` and `adapters/result.py`, from
  the source.
- The config `[pack.autopilot.investigate.<repo>]` with `project`, `reality`, and the optional
  `type`, `labels`, `autopilot_repo`, as the source reads it under its old name. A repo without a
  table parks the goal with a sentence that names the table to add.
- The result passes `control` and `control_reason` through, and the investigator parks only at a
  step the pack `bug` can resume ("Try again" goes on with the same goal and ticket).
- It needs the pack `jira` beside it, as the source does: say so in `pack.toml` and in the pack
  check, and keep the scenarios that need it in a folder of their own.
- The scenarios and unit tests of the source for these workflows, with example names.
- `BUILD-WORKFLOWS.md`, "Your own investigator": one paragraph that the built-in pack is one, with
  the two tables an instance sets (`[pack.bug.investigator]`, `[pack.bug.fixer]`).

## Done when

- A scenario runs a bug of the pack `bug` through this pack's investigator to the gate and through
  its fixer to a delivered ticket, with the packs `core`, `jira`, `bug` and `autopilot` only.
- The checks of ticket 01 pass, and `CHANGELOG.md` has a dated line.
