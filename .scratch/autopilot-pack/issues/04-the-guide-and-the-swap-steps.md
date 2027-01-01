# 04 — The guides name the built-in pack, and a home with the old pack has its swap steps

Status: resolved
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

## Answer

The guides name the built-in pack, a new home copies nothing, and a home with the old pack has its swap steps. The steps were followed on a
copy of a store that the old pack wrote, with two real processes and a stand-in for Autopilot. The pack's code did not change.

**Decided**

- **The full steps are in the pack's `NOTES.md`**, "The swap from a home's own pack", with the commands. `CHANGELOG.md` has them in short and
  points there, because an entry there is one line. They name no home.
- **The guides are tested.** `tests/autopilot/test_guides.py` reads the config and the test command out of `docs/setup-with-autopilot.md`
  and the minimal config of `BUILD-WORKFLOWS.md`, and uses them: the config loads with the built-in packs only, `roci doctor` has no
  failed check, and the pack's suite passes. A section, key, effect or built-in pack that the guides leave out fails a test.
- **The swap is tested.** `tests/autopilot/test_swap.py` opens a second store of the old pack,
  `tests/fixtures/db_of_the_pack_harness_in_flight.sql`, with the built-in pack and a small pack of a home (`tests/fixtures/pack_home_builds`).

**Differs from the ticket**

- **`[pack.harness]` may stay, but one key may be missing in it.** The old pack can hold the path to Autopilot in its own `pack.toml`, which is
  no longer read after the swap. Then the path has to go into the instance config. So such a home changes more than the one line the
  spec names. `roci doctor` says it when it was forgotten.
- **The small pack needs more than the workflow and its worker**: the old `hooks.py` too, and it must not bring the workers `autopilot` and
  `autopilot-result`. It is needed for every `harness-build` goal that is not over, also one for an ordinary ticket. Without it the core
  parks those goals.
- **The way back is more than the old path.** The small pack has to come out again, and goals made after the swap have to be stopped, because
  the old pack follows only its own.
- **The setup guide had three more faults** that made `roci doctor` fail on a new home: it ran before the core was started, the minimal config
  keeps the port of an instance named `roci`, and the guide did not say that the check `tailnet route` needs Tailscale. Step 5 and step 8 say it now.
- Section 10 of `BUILD-WORKFLOWS.md` is the new one. The checklist for AI agents became section 11.

**How it was shown**

- Before the guides were changed all 8 tests of `test_guides.py` failed or broke. The 5 tests of `test_swap.py` passed from the start, because
  tickets 01 and 02 had made the pack ready for it.
- What was tried by hand is under "Comments".
- CI's one command, run once, had 3 failures of 3,867 tests, all in `tests/backends/test_hc.py`: `test_guides.py` left the name of its instance
  set for the whole process. It resets the name now, and those tests pass when they run right after it. Then every test was run again
  with CI's flags, in 24 parts that together have the 3,867 tests CI finds: all pass, none skipped. CI's one command was not run a
  second time. Ruff finds nothing.

**Left open**

- The pack suites of the homes, CI and the pull request were not done here. Nothing was swapped in a real home.
- `roci restart` itself was not part of the trial: the two processes were stopped and started. A real Autopilot, Jira and Telegram were not
  asked.
- After a swap "Start goal" on the board and the front door offer both `autopilot-ticket` and the home's `harness-build`.

## Comments

2027-01-01, the swap, in a throwaway home with a clone of this branch as `core/` and a copy of the old pack. The store was
`db_of_the_pack_harness_in_flight.sql`: three `harness-build` goals (one works, one waits on a question with two choices, one on a command), an
investigation at Autopilot, a ticket Autopilot picked up that waits for a tap, and the bug investigation above the one at Autopilot.

- The old pack ran on it for 70 seconds, then core and runner were stopped. The small pack's suite passed, 1/1.
- With the path only in the old pack's `pack.toml`, `roci doctor` failed with the sentence that says what to set. With it under
  `[pack.harness]` the line was `ok`.
- After the start with the built-in pack and two or more polls, every row of the goals, questions, jobs and effects was the same, byte for
  byte. The smoke check passed. It was told that two checks may fail there: `tailnet route`, and the Jira trigger, which had no token.
- Three taps over the board's route: the choice went to Autopilot as `--choice 2`, the tap as its mark, and "I ran it, look again" brought
  the card again. When the four tickets were delivered, their goals ended. A new `autopilot-ticket` goal asked Autopilot and followed its ticket.
- The way back: the old pack started, and the goals from before the swap went on. Two tickets that were delivered meanwhile got one more
  goal each, which ended at once. The goal made after the swap was not followed. After `roci stop` the ticket's next change made a new
  goal with its card.
- Without the small pack, on the store from before the swap: the three `harness-build` goals were parked at the next change of their
  tickets ("workflow 'harness-build' is not loaded"), and the smoke check failed.
- A first run of the swap was void, because the old core had not been stopped. It was done again from the start in a new folder.

2027-01-01, a fresh home, its config made from the two guides as they are now, without a Telegram user:

- `roci doctor` after 100 seconds: one failed check, `tailnet route`, as this machine has no Tailscale. With a stand-in for the `tailscale`
  command that names a route: no failed check, exit 0. `--live` was left out, because it asks Telegram.
- `roci test` on the pack: 28/28 passed. The home's own `packs/` was empty.
