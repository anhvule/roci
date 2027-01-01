# 01 — The bridge pack to Autopilot becomes a built-in pack of the core

Status: needs-triage
Type: task

## The problem

A new project cannot set up Roci with Autopilot from the two repos alone. The pack that joins them
(it asks Autopilot with `start`, follows it with `status --json`, and answers it with `answer`)
exists only in one instance home, as that home's pack `harness`. The core's pack `bug` already
expects "your own investigator" and "your own fixer", and the only ones that exist are in that pack.

`docs/setup-with-autopilot.md` says today: copy the pack from a home that has one. That is the step
this ticket removes.

## What is wanted

A pack `packs/autopilot` in the core, opt-in like `bug` and `feature`: an instance lists it under
`[packs] paths` and sets `autopilot = "<path to autopilot.py>"` under `[pack.autopilot]`. With that
and the repo tables it has:

- a ticket is asked for at Autopilot, followed until it is delivered, and the owner's taps and words
  are carried to it (the workflows `autopilot-ticket`, `autopilot-note`, `autopilot-stop`);
- the pack `bug` can name `autopilot-investigate` as its investigator and `autopilot-fix` as its
  fixer, with no pack of the home in between;
- the cards are the ones the home's pack has after live trial 1: what happened, the command and its
  repo with "I ran it, look again", a Verification as one quiet line, no loop told once with the
  command that starts one, and a blocking question or Forward-port choice with a button per choice.

## What has to change on the way in

The home's pack is about 1,300 lines of hooks and adapters, 29 scenarios and 197 unit tests. It
cannot be moved as it is:

1. **Names.** `tests/test_generic.py` fails on a person, company, repo or ticket name. The pack's
   `pack.toml`, `hooks.py`, `NOTES.md` and most of its tests hold the home's path to Autopilot, its
   repos and its ticket ids. All of them become example names, and the path becomes a config key
   with no default: without it `roci doctor` says what to set, and the goal parks with that sentence.
2. **What stays in the home.** The workflow `harness-build` and its worker build one
   project of that home whose tickets Autopilot cannot read. They are not part of the built-in pack.
3. **The pack's name and its kinds.** The home's pack is `harness`, with effect kinds
   `autopilot.start`, `autopilot.answer`, `autopilot.look`, `autopilot.investigate`, `autopilot.gate`,
   the trigger `autopilot`, and goal kinds `autopilot-*`. Stored events of the home name all of them.
   The built-in pack keeps every effect kind, trigger name and goal kind as it is. Only the pack's
   own name may differ (`autopilot`), and then the config is read under both `[pack.autopilot]` and
   `[pack.harness]`.
4. **Tests that need the real Autopilot.** Five tests skip unless `AUTOPILOT_SRC`, `AUTOPILOT_PY` or
   `OLD_HARNESS_PACK` is set. CI runs with `--no-skips`. They either get a stand-in that CI can run,
   or move to `tests/live/`.
5. **The contract with Autopilot.** The pack reads `status --json` version 1 and the optional keys
   Autopilot added up to 0.7.110. The fixture `tests/fixtures/status-json-v1.json` of the Autopilot
   repo is the shape to test against; a copy here needs a word on how it is kept in step.
6. **The guide.** `BUILD-WORKFLOWS.md` gains a section for the pack, and
   `docs/setup-with-autopilot.md` loses step 6.

## The home that has the pack today

The compatibility rule holds for it: its stored events must fold the same way, and its goals in
flight must go on. The move is done when that home can list the built-in pack in place of its own,
keep `harness-build` in a small pack of its own, and pass its pack suites and the smoke check. That
swap is the owner's to ask for, with one restart, and is not part of this ticket.

## Decisions for the owner before this is ready for an agent

- **Is naming Autopilot in the core allowed?** The core says "no names" of one install. Autopilot is
  a separate tool, not an install, and `BUILD-WORKFLOWS.md` already speaks of "your own
  investigator". Recommended: yes, as an opt-in pack, the way `jira` names Jira.
- **The pack's name:** `autopilot` (recommended, it says what it talks to) or `harness` (no second
  config table to read).
- **Where the pack lives:** in this repo (recommended: one clone gives a new home everything), or in
  the Autopilot repo as `roci-pack/`, versioned with the `status --json` it reads.
- **One ticket or several.** Recommended split once the above is decided: (a) the pack and its
  scenarios with example names, ticket following only; (b) the investigator and fixer for the pack
  `bug`; (c) the tests that need the real Autopilot; (d) the guide and the home's swap steps.

## Done when

- A fresh home that lists `core/packs/autopilot`, sets the one path and follows
  `docs/setup-with-autopilot.md` has `roci doctor` pass and `roci test` on the pack end with
  "N/N passed", with nothing copied from another home.
- `tests/test_generic.py`, the leak check with `--no-skips` and the lint check pass.
- The existing home's pack suites pass against the change, unchanged.
- `CHANGELOG.md` has a dated line.
