# 07: The smoke check can pass on a home with errors of ended goals and with no tailnet route

**What to build:** found when the smoke check of ticket 05 was first run against a live instance. It fails there on two things that an update did not cause and cannot fix:

- `errors`: a `core:error:<goal>` key stays in the database when its goal is over (seen: three goals in state `dropped`, each with a template error from its first step). The check fails on every such key for ever.
- `doctor`: `roci doctor` fails its `tailnet route` check on a machine with no tailscale. The smoke check takes any failed doctor check as its own failure.

Rules:

- A `core:error:*` key whose goal is over (done, dropped, or whatever the model calls final) does not fail the check. It is printed as a note, with the goal's state. A key of a goal that is not over fails as today, and so does a key that names no goal the database knows.
- A new option names a doctor check that may fail on this home (repeatable, for example `--doctor-may-fail "tailnet route"`). Such a failure is printed as a note. Without the option the check is as today. A named check that passes is not an error.
- The script stays read-only without `--tell`. `roci doctor` itself does not change.
- The rehearsal covers both: an error key of an ended goal, and a doctor check that is allowed to fail.

**Blocked by:** nothing

**Status:** resolved

- [x] Tests first, failing on main
- [x] No existing test is changed, or each change is listed with its reason
- [x] The full test suite still passes with `--no-skips`
- [ ] Lands as its own branch and pull request

## Answer

Only `tests/live/instance_smoke.py` changed; `roci doctor` and the package did not.

- **Errors:** the script also reads each goal's state from the database. A `core:error:<goal>` key of a goal in a final state (`GOAL_FINAL` in `roci/model.py`: done, dropped) is in a line `note errors of ended goals: core:error:G-1 (goal dropped): …`. Every other key fails the `errors` line as before: a goal that is open, waits for the owner or is parked, and a key that names no goal (`core:error:keep`, say). A goal that the engine itself parked for its error is not over, so it fails until it is reopened and ends, or is stopped.
- **Doctor:** `--doctor-may-fail <check>` (repeat) takes the whole name of a check, as `roci doctor` prints it before the detail. Its failure is in a line `note doctor may fail: tailnet route: …`, and the `doctor` line is `ok` when nothing else failed. A failure that is not named fails as before. A named check that passes prints nothing.
- **`--tell`** sends only what failed, as before, so neither note is in the message.

| Check | Result |
| --- | --- |
| The four new tests on main | all fail: two on the old output or the unknown option, two because the rule functions do not exist |
| Rehearsal: the key of a done goal and of an open one | fails with the open goal's key only; the done goal's is a note. After `roci stop` of the open goal it passes, with both as notes |
| Rehearsal: `tailscale` fails | fails without the option and with another check named; passes with `--doctor-may-fail "tailnet route"` |
| Every goal state, no such goal, part of a check's name, a check name with colons | as the rules say (`RulesTest`) |
| The whole suite under `tests.leakcheck --no-skips`, per folder, 3 at a time | 2,484 tests pass, none skipped |
| `ruff check .` at the pinned version | no findings |

No existing test was changed.

Left open:

- Not run against a live instance.
- In the rehearsal the error keys are written into the database by the test, not by a real engine error.
- A name given to `--doctor-may-fail` that `roci doctor` has no check for is not reported. It lets nothing through.
- The core still never removes a `core:error:*` key. The key of a pass (`keep`, `rehome`, …) fails this check until someone deletes it; roci-improvements 38 is to clear those when the pass next succeeds.
