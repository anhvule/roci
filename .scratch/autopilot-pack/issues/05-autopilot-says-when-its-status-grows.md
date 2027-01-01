# 05 — Autopilot's own tests fail when its status grows without a note for the programs that read it

Status: resolved
Type: task

Read `../spec.md` first. This ticket is built in the **Autopilot repo**, not here, and on its own:
it waits for no other ticket. Ticket 03 then copies the fixture this one makes.

## The problem

The pack reads `autopilot status --json`. Autopilot only adds keys, so a pull never breaks the pack,
but nothing says when a key was added that the pack does not show yet. After live trial 1 the pack
was three tickets behind the status before anybody noticed.

## What to build, in the Autopilot repo

- **One fixture of everything the status can say**: `tests/fixtures/status-json-full.json`, a
  `status --json` answer in which every key the code can emit is present at least once (tickets in
  each state, a `question`, a `blocking_question` with choices, `verifying`, `requests`,
  `refusals`, `looping`, the keys of an investigation and its gate). It is made from fake state in a
  temporary `HARNESS_HOME`, never from the real one. `tests/fixtures/status-json-v1.json` stays as
  it is: it is what the oldest supported reader sees.
- **A list for the programs that read it**: `docs/status-for-programs.md`. One line per key path,
  newest first, with the version that added it and one sentence on what a reader does with it. It
  starts with every key of the full fixture; the keys of version 1 are one block marked as such.
- **Two tests** that hold the three together:
  1. every key path the status code can emit is in the full fixture. The test builds the answer for
     the same fake state and compares the key paths, so a new key without a fixture update fails
     with: "the status has a key the fixture does not: add it to status-json-full.json and to
     docs/status-for-programs.md";
  2. every key path of the full fixture has a line in `docs/status-for-programs.md`, and no line
     names a key that is gone. Nothing may be gone: a key path of `status-json-v1.json` that is
     missing from the full fixture fails the test too.
- **One sentence where people look**: in `skills/autopilot/SKILL.md`, where `status --json` is
  described, that a program reads `docs/status-for-programs.md` for what was added since it was
  written. If that file is one whose change puts Reviewer scores out of date, say so in the bead's
  notes and leave the scoring to the overseer.

## Not part of this

No key is added, renamed or removed, and the version stays 1. Nothing here knows Roci by name
beyond "a program that reads the status, such as Roci's pack".

## Done when

- Adding a key to the status in a scratch commit makes test 1 fail with that sentence; adding it to
  the fixture alone makes test 2 fail. Both tried, and written under `## Decided` in the ticket's
  copy in the Autopilot repo.
- `python3 selftest.py --jobs 4` passes.

## Answer

Built in the Autopilot repo and merged there on 2027-01-01 (its pull request 167, version 0.7.111):
`tests/fixtures/status-json-full.json`, `docs/status-for-programs.md` and `tests/test_status_for_programs.py`.
The ticket's copy with what was decided is there, as `.scratch/roci-pack-contract/issues/01-status-says-when-it-grows.md`.
Known limit: the first test sees a new key only in a ticket state its fake state builds.
