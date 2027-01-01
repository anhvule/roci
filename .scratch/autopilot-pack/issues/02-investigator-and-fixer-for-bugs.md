# 02 — The pack `autopilot` is the investigator and the fixer of the pack `bug`

Status: resolved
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

## Answer

`packs/autopilot` is now the investigator and the fixer of the pack `bug`. The source is the pack `harness` of the home, the same commit
as in ticket 01. How it works, its tables and its limits are in the pack's `NOTES.md`, "Bugs".

**Decided**

- **The code is the source's.** `adapters/result.py` and the two workflows are copied as they are, but for one comment. In `hooks.py` and
  `adapters/investigate.py` only the names, the words "the instance config" and the points below differ.
- **The check for the pack `jira`** speaks only once a table `investigate` is set. Following tickets needs no Jira, so an instance without
  such a table is not told to add it. A goal that runs without the pack parks with the same advice, as in the source.
- **`[doctor] check` may take a second argument**, the names of the loaded packs. A check sees only its config otherwise and could not say
  this. A check with one argument is called as before.
- **`go` at the gate** takes the newest investigation beside it, of whatever pack. So "Fix it" also works for an investigation that the
  home's pack made before a swap. An argument that is neither `go` nor `stop` is still refused.
- **Without the path to Autopilot** both goals park with the sentence of ticket 01, and it can be copied as it is.

**Differs from the ticket**

- One more place outside the pack changed: `roci/cli/doctor.py`, for the second argument. `BUILD-WORKFLOWS.md` and `README-dev.md` have it.
- `[pack.harness.investigate.<repo>]` is read too, because ticket 01 reads the old name. `investigate` is one key, so when both names have
  one, only the tables under `[pack.autopilot]` count.
- The source's notes say that Autopilot's loop may build a ticket by itself when the goal parks after the assignment. That holds only
  before Autopilot 0.7.100: since then `- kind: investigate` keeps its loop away. The notes here say so.

**How it was shown**

- `WithTheBugPack.test_fix_it` in `tests/autopilot/test_investigate.py` runs a bug of the pack `bug` from its evidence through the
  investigator to the gate, to the card, and with "Fix it" to a delivered ticket. It checks that only `core`, `jira`, `bug` and `autopilot`
  are loaded. Autopilot and Jira are stand-ins, and no agent runs.
- `test_try_again_resumes_the_investigator_with_its_ticket` taps "Try again" after each way it parks: same goal, one ticket.
- The stop tests of ticket 01 used a small pack in place of the investigator and the fixer. They run on the real ones now, none left out.
- `roci test packs/autopilot --with packs/core`: 28/28 passed. The nine scenarios in `tests/with_jira/` pass in the core's test run.
- All 3,846 tests pass with the leak check and `--no-skips`, and ruff finds nothing. The run was split into 20 parts with CI's flags, side
  by side, which together have every test that CI's one command finds. The leak check names 214 stores left open by the simulator, 12 more
  than before: one for each new scenario.

**Left open**

- The pack suites of the homes, CI and the pull request were not done here.
- For ticket 03, left out because they need Autopilot's own code: the class `AutopilotsOwnChecks` of the source's `test_investigate.py`,
  with `test_as_created_only_the_assignee_is_missing_and_then_it_is_ok`, `test_the_table_is_checked_at_the_base` and
  `test_somebody_elses_token_is_refused`. They read the ticket this pack makes with Autopilot's start checks.
- For ticket 04: `docs/setup-with-autopilot.md` still tells a new home to copy the pack and names `[pack.harness.investigate.my-app]`.
- The reason of a goal that Autopilot refused with "not-assigned-to-owner" still warns that Autopilot may take the ticket as an ordinary
  build. Since 0.7.100 it does not. The words are the source's and were not changed.
- Nothing of this was tried on a real Autopilot or a real Jira.
