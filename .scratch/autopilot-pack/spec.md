# The bridge pack to Autopilot becomes a built-in pack of the core

## The problem

A new project cannot set up Roci with Autopilot from the two repos alone. The pack that joins them
(it asks Autopilot with `start`, follows it with `status --json`, and answers it with `answer`)
exists only in one instance home, as that home's pack `harness`. The core's pack `bug` already
expects "your own investigator" and "your own fixer", and the only ones that exist are in that pack.

`docs/setup-with-autopilot.md` says today: copy the pack from a home that has one. This work
removes that step.

## Decided by the owner (2027-01-01)

- **Naming Autopilot in the core is allowed**, as an opt-in pack, the way the pack `jira` names
  Jira. Autopilot is a separate tool, not an install. The rule against names of one install (a
  person, company, repo or ticket) is unchanged, and `tests/test_generic.py` still holds.
- **The pack is called `autopilot`.** Its config is read under `[pack.autopilot]`, and under
  `[pack.harness]` too, so a home that has the old pack changes one line when it swaps.
- **It lives in this repo**, as `packs/autopilot`, so one clone gives a new home everything.
- **Four tickets**, in `issues/`, built in order.

## What is wanted

A pack `packs/autopilot`, opt-in like `bug` and `feature`: an instance lists it under
`[packs] paths` and sets `autopilot = "<path to autopilot.py>"` under `[pack.autopilot]`. Then:

- a ticket is asked for at Autopilot, followed until it is delivered, and the owner's taps and words
  are carried to it (the workflows `autopilot-ticket`, `autopilot-note`, `autopilot-stop`);
- the pack `bug` can name `autopilot-investigate` as its investigator and `autopilot-fix` as its
  fixer, with no pack of the home in between;
- the cards are the ones the home's pack has after live trial 1: what happened, the command and its
  repo with "I ran it, look again", a Verification as one quiet line, no loop told once with the
  command that starts one, and a blocking question or Forward-port choice with a button per choice.

## Rules for every ticket

- **The source** is the pack `harness` of the home that has it, at the commit its owner names when
  the ticket is claimed. It is about 1,300 lines of hooks and adapters, 29 scenarios and 197 unit
  tests. It is copied and then made generic; behaviour is not redesigned on the way.
- **Names.** Every path, repo and ticket id of that home becomes an example name (`my-app`, `APP-7`,
  `/path/to/autopilot.py`). The path to Autopilot is a config key with no default: without it
  `roci doctor` says what to set, and a goal parks with that sentence.
- **Kinds stay.** The effect kinds `autopilot.start`, `autopilot.answer`, `autopilot.look`,
  `autopilot.investigate`, `autopilot.gate`, the trigger `autopilot` and the goal kinds
  `autopilot-*` are kept to the letter. Stored events of the home name them, and must fold the same
  way. Only the pack's own name differs.
- **What stays in the home.** The workflow `harness-build` and its worker build one project of that
  home whose tickets Autopilot cannot read. They are not copied.
- **The contract with Autopilot** is `status --json` version 1 and the optional keys Autopilot added
  up to 0.7.110. Every key beyond version 1 is optional here: an older Autopilot must still work.
- **The compatibility rule** of `CLAUDE.md` holds. Before each commit: the tests with the leak check
  and `--no-skips`, the lint check, and each home's pack suites as that home's `CLAUDE.md` says.
- **No swap here.** Pointing the existing home at the built-in pack, and the restart it takes, is
  the owner's to ask for. Ticket 04 writes the steps and does not run them.
