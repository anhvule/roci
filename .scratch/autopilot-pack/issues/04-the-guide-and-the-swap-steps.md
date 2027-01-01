# 04 — The guides name the built-in pack, and a home with the old pack has its swap steps

Status: ready-for-agent
Type: task
Blocked by: 03

Read `../spec.md` first: its rules hold here.

## What to build

- `docs/setup-with-autopilot.md`: step 6 becomes "list `../core/packs/autopilot` and set the path
  under `[pack.autopilot]`"; the copy from another home and the table's last row about a pack "in
  your Roci home" go. The config examples use `[pack.autopilot…]`.
- `BUILD-WORKFLOWS.md`: a section "Building tickets with Autopilot (the built-in pack `autopilot`)"
  after the section on bugs: what it does, its config keys, its effects and which go under `live`,
  what the owner still runs in a terminal, and its limits from the pack's `NOTES.md`.
- `README.md`: the pack in the list of built-in packs.
- `CHANGELOG.md`: a dated entry for a home that has its own copy of the pack, with the swap steps.
  It is not marked BREAKING: a home that changes nothing keeps working.
- The swap steps, written and tried on a copy of a store, not on a running instance:
  1. the pack suites of the home pass against the new core;
  2. in the instance config, the old pack's path under `[packs] paths` becomes
     `../core/packs/autopilot`; `[pack.harness]` may stay as it is;
  3. what the home alone needs (the workflow `harness-build` and its worker) stays in a small pack
     of the home, under a name of its own;
  4. one restart at a safe moment, then the smoke check;
  5. the way back: the old path again, and a restart.

## Done when

- On a copy of a store that the old pack wrote, with goals in flight, the core starts with the
  built-in pack in place of the old one, every open goal and question is as before, and a poll and a
  tap go through. What was tried and what came of it is in the ticket under `## Comments`.
- A fresh home that follows `docs/setup-with-autopilot.md` has `roci doctor` pass and `roci test` on
  the pack end with "N/N passed", with nothing copied from another home.
- The checks of ticket 01 pass.
