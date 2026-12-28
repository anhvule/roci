# 05: A smoke check for a live instance

**What to build:** `spec.md`, part 4: one script beside the hand-run checks in `tests/live/`, run as `python3 tests/live/instance_smoke.py --config <instance toml>` from a home's `core/`.

It reads only, and checks:

- The core and the runner of that config are running.
- Both were started from the commit now in `core/`. Find how to know that; if nothing stored says it, `core.started` and the runner's start may gain an optional `commit` field (empty when `core/` is not a git checkout). Then the check for a home whose core is a plain copy says "unknown", not "failed".
- `roci doctor` is clean.
- The API answers on the configured address.
- The paused packs are those named with `--paused <pack>` (may be given more than once); with no `--paused`, it prints which are paused and does not judge.
- No `core:error:*` key is set, and the core's and runner's logs have no traceback since their start.

With `--tell` it sends one message to the owner through the instance's own Telegram: passed, or what failed.

Rules:

- It never starts a goal or a job, types into a terminal, restarts anything or spends agent quota. Without `--tell` it writes nothing at all.
- It exits 0 when every check passes, non-zero otherwise, and prints one line per check.
- Tokens come from where the instance takes them; none is printed.
- The rehearsal of ticket 01 runs it against the rehearsal instance: it passes there, and fails with the right line when the runner is stopped, when a `core:error:*` key is set, and when a pack that should be paused is not.

**Blocked by:** 01

**Status:** resolved

- [x] The rehearsal tests above pass
- [ ] Run by hand against the owner's live instance as it is today, without `--tell`: the output is in the answer, and nothing was written
- [x] The full test suite still passes
- [ ] Lands as its own branch and pull request

## Answer

`tests/live/instance_smoke.py` prints one line per check (`ok`, `FAIL`, or `note` for what it cannot know or does not judge), then `PASSED` or `FAILED`. It exits 0, 1 when a check failed, 2 when the config cannot be read.

- **Running:** it looks in the process list for a `roci serve` and a `roci runner` of this config. The API alone would not do: it still shows a runner as seen for a while after it stopped.
- **Commit:** nothing stored said it. `core.started`, and the `runner.online` a runner stores at its start, now have an optional `commit` (`roci/commit.py`), read once per process. It is empty unless `core/` is a git checkout of its own: in a home that holds the core as a copy inside its own repo, HEAD says nothing about the core. `core/` is the one beside the config's folder, so the script also works from another checkout.
- **Unknown or failed:** a plain copy says "unknown". When `core/` is a checkout and the running process stored no commit although that core stores one, it was not restarted since: that fails.
- **Paused:** exactly the packs named with `--paused`. A paused goal, worker or machine is listed, not judged; a pause of everything counts as a pack named `all`.
- **Logs:** entries since the process started, also in the rotated files. The line shows the last one.
- **`--tell`:** one plain message through `make_bot`, straight to Telegram, so no goal is started. When the config has a user id and the token cannot be read, that is a failed check.
- **Writes nothing:** no `__pycache__`, and the database is opened read-only. On a stopped instance even a read-only connection leaves `-wal` and `-shm` files, so there it is read as a fixed file, and `roci doctor`, which would leave them, is not run (it counts as failed).

`tests/rehearsal/test_instance_smoke.py` runs it on a rehearsal instance whose `core/` is a git checkout:

| Check | Result |
| --- | --- |
| As started | passes; no file outside `state/` and no event is new |
| Runner stopped; a `core:error:*` key; a named pack not paused; a paused pack not named | each fails with its own line only |
| `core/` one commit further; a traceback in the core's log | each fails with its own line only |
| `core/` a plain copy | passes, both commits "unknown" |
| Instance stopped | fails, and no file in the whole home changed |
| `--tell`, passed and failed | one message each, on the console bot |
| The module, 12 runs: 3 side by side, on Python 3.11, 3.12 and 3.15 | all pass, 10 to 14 s a run |
| The whole suite under `tests.leakcheck`, in parts | 2,334 tests pass, 6 of them skipped (`tests/e2e`, as before) |

**After the merge with ticket 02 (ro-e9t):** 8 tests of `test_instance_smoke.py` failed on the doctor line, and doctor was right. Ticket 02 gave the rehearsal instance the hc backend, and with it `roci doctor` checks the login of each agent that a live worker names. The core pack's `brief` and `smoke-agent` name `claude`, `codex` and `agy`; the home has none of them and did not say so. Its config now does, with `[packs] agents_off`, in place of the line that turned `smoke-agent` off on the runner. The script, its tests and `roci doctor` are unchanged. The core's own agent turns still run on the fake agent.

| Check after the merge | Result |
| --- | --- |
| `tests/rehearsal`, 5 runs under `tests.leakcheck`, its modules side by side | all pass; the 2 expected failures of ticket 02 each time |
| The whole suite under `tests.leakcheck`, in parts, 3 at a time | 2,342 tests: 2 expected failures, 6 skipped (`tests/e2e`, as before), the rest pass |

**In any time zone (ro-y31):** CI, in UTC, failed `test_only_tracebacks_since_the_start_count_also_in_rotated_files`. The script was right: it reads the core's log as local time and the runner's as UTC. Two tests were wrong, and passed only in a zone some hours east of UTC or in the machine's own:

- The runner's part of that test, with fixed UTC times, still had the core's rotated file of the first part beside it, with local times. In UTC and west of it that old entry was later than the fixed start. The runner's part now has its own file, and the test runs in UTC, Asia/Singapore and America/Los_Angeles, whatever the machine's zone. A new test checks the time of one line of each log against a known epoch in the three.
- With `TZ` set, `test_a_traceback_in_a_log_since_the_start_fails` wrote its log line in that zone, while the rehearsal instance ran in the machine's. The rehearsal home now passes `TZ` on, and nothing else of the person's environment.

| Check | Result |
| --- | --- |
| The script changed to read the core's log as UTC | both tests of the log times fail in Singapore and Los Angeles |
| `tests/rehearsal` under `tests.leakcheck`, with `TZ=UTC`, no `TZ` (UTC+8) and `TZ=America/Los_Angeles`, side by side | all pass; the 2 expected failures of ticket 02 each time |
| The whole suite under `tests.leakcheck`, in parts | 2,362 tests: 2 expected failures, 6 skipped (`tests/e2e`, as before), the rest pass |

Left open:

- Not run against a live instance; that box is the overseer's. No Telegram message was sent, so the live bot path of `--tell` is not tested.
- `roci doctor` wants a tailnet route to the API's port. The rehearsal has a stand-in for `tailscale` for that. A home without a route fails the doctor line, as it fails `roci doctor`.
- Nothing in the core ever removes a `core:error:*` key. A goal's old engine error fails this check until someone deletes the key, and the key has no time. Not changed here.
- Uncommitted changes in `core/` are not seen: only the commit is compared.
- It checks the core's machine only, not a runner on another machine.
- The runner's log holds errors as one line without a traceback, so for the runner that check finds little.
- Not run on Linux or in CI. `ruff` is not installed here; unused imports were checked with a small script.
- `roci doctor` does not look at `[runner.workers] <worker> = { enabled = false }`: it asks for the login of an agent that only a worker turned off on this machine uses. The runner does not. Not changed here.
- The script takes its own time zone for the core's. Run with another `TZ` than the core was started with, it reads the core's log some hours off. The core's log lines do not name their zone.
- In the hour that a clock change repeats, a time in the core's log is ambiguous, so an entry can be taken for one an hour earlier or later.
