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

**Status:** ready-for-agent

- [ ] The rehearsal tests above pass
- [ ] Run by hand against the owner's live instance as it is today, without `--tell`: the output is in the answer, and nothing was written
- [ ] The full test suite still passes
- [ ] Lands as its own branch and pull request
