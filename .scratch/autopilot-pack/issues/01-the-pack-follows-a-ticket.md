# 01 — The pack `autopilot` asks for a ticket, follows it and carries the owner's answer

Status: resolved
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

## Answer

`packs/autopilot` asks Autopilot for a ticket, follows it until it is delivered, and carries the owner's taps and words. The source is
the pack `harness` of the home at `b8e0e2f`. How it works and its limits are in the pack's `NOTES.md`.

**Decided**

- **`autopilot-ticket` also asks.** In the source the workflow `harness-build` asked for every ticket, not only for the one project
  the spec names, and `autopilot-ticket` never ran `start`. Without `harness-build` nothing would have asked. So `autopilot-ticket` has its
  steps `asking` and `following` too, and an intake. The placeholder worker `autopilot` and the hook `hand_over` came along: a goal
  the owner asked for goes to `asking`, and one of the row `unfollowed` (it has `inputs.picked_up`) goes straight to `following`.
- **Who asked** is read from the goal's effects: a goal with an `autopilot.start` was asked for. So a stored `autopilot-ticket` goal, which
  never had one, is still one that Autopilot picked up, and a resume never starts it.
- **The old name.** `pack.toml` has a new optional key, `old_names = ["harness"]`, and the core reads `[pack.harness]` below
  `[pack.autopilot]`, key by key. A hook sees only the merged config, so the pack could not do this alone.
- **The check** is a new optional key too, `[doctor] check`. `[settings] check` stops the whole core from loading, and the spec wants a
  goal that parks with the sentence. The sentence is the same in `roci doctor`, in the parked goal and in the message to the owner.
- **A store of the home's pack** goes on. The trigger starts from the old cursor `trigger:harness:autopilot` when it has none of its
  own, so nothing is told twice and no change is lost, and it holds for a pause of either name.

**Differs from the ticket**

- The effect `autopilot.gate` is here and not in ticket 02. The workflow `autopilot-stop` names it, and a workflow whose effect no pack
  has does not load. Only `stop` is here. Any other argument is refused, so a pending `go` of an old store can never become a stop.
- The trigger already knows the goal kinds `autopilot-investigate` and `autopilot-fix`, because the stop depends on them. In the tests a
  small pack stands in for both.
- Two places outside the pack changed in the core, `roci/packs.py` with `roci/runtime/ctx.py`, and `roci/cli/doctor.py`, for the two keys
  above. Both are described in `BUILD-WORKFLOWS.md` and `README-dev.md`.
- The words "is not switched on: add it to `live`" and the sentence about the path come without invisible characters, so they can be copied.

**How it was shown**

- `roci test packs/autopilot --with packs/core`: 25/25 passed.
- `tests/fixtures/db_of_the_pack_harness.sql` was written by the source pack, with example names. `tests/autopilot/test_old_store.py` opens
  it with the built-in pack, compares goals, jobs, questions and effects with what the old pack had stored, rebuilds, and compares again.
  Then a poll tells nothing, and a tap and the next changes go through.
- All 3,764 tests pass with the leak check and `--no-skips`, and ruff finds nothing. The leak check names 202 stores left open by the
  simulator, 25 more than before: one for each new scenario.

**Left open**

- The pack suites of the homes, CI and the pull request were not done here.
- For ticket 02: `go` at the gate, and in `hooks.py` the step a resumed `autopilot-investigate` or `autopilot-fix` goes to
  (`_reopened`; the source had it in `_resumes_at`).
- For ticket 03, left out because they need a real Autopilot or an older pack: `Real.test_status`,
  `OnlyACommand.test_goals_of_the_pack_before_this_go_on`, `OwnersChoice.test_a_goal_of_the_pack_before_this_gets_the_card` and
  `NoLoop.test_a_goal_of_the_pack_before_this_is_told_too`. The source's tests and scenario of
  the project that `harness-build` builds were not copied.
- For ticket 04: an open `harness-build` goal still hears of its ticket from this pack's trigger, but its workflow and its hooks have to
  come from the small pack of the home, for its builds at Autopilot too and not only for the one project. An event that waits for a
  goal at the moment of the swap is let go without a message, so swap when nothing is paused. `roci pause autopilot` does not hold
  the taps of goals that carry the old name.
- "Start goal" on the board shows one text box for `autopilot-ticket` and no field for the ticket, as in the source. A form is one
  `fields` entry in the intake.
