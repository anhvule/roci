# 01: A rehearsal instance starts and stops

**What to build:** the base of the rehearsal in `spec.md`, part 1: a test module that builds a throwaway home in a temp folder, starts a rehearsal instance with the real `bin/start.sh`, and stops it with the real `bin/stop.sh`.

- A rehearsal pack under `tests/` (one workflow, one worker, no triggers, nothing that leaves the machine) and the home's config: tmux backend on a private socket, Telegram on the console bot, agents on the fake agent, free ports.
- A stub agent script that the worker's command points to. In this ticket it only has to start, read the job env and stay at rest.
- Helpers the later tickets use: wait for a stored event, read the event log through the API or `roci` CLI, read the stub's terminal.
- Checks 1 and 6 of the spec: both processes are up and `core.started` is stored; after the stop no process, tmux session, socket or temp file of the rehearsal is left, also when a test fails in between.

Rules:

- Standard library only. Skips with a clear reason where tmux is missing.
- Nothing outside the temp folder and the private tmux socket is read or written. A `ROCI_CONFIG`, `ROCI_MACHINE` or `HC` in the environment of the person running the tests does not leak in.
- If `bin/start.sh` or `bin/stop.sh` cannot run this way as they are, they may gain an optional env or argument; nothing is changed or removed. A bug found in them gets its own ticket.
- The whole module takes under 30 s.

**Blocked by:** nothing

**Status:** resolved

- [ ] The module passes 20 times in a row here and in CI on Python 3.11 and 3.13
- [x] With a deliberate failure between start and stop, nothing is left behind
- [x] `python3 -m tests.leakcheck discover -s tests -t .` passes
- [x] `tests/test_generic.py` passes
- [ ] Lands as its own branch and pull request

## Answer

`tests/rehearsal/` builds a throwaway home, starts it with the real `bin/start.sh` and stops it with the real `bin/stop.sh`. Neither script was changed, and nothing outside `tests/` and the docs was.

- **The scripts and tmux:** both scripts start and stop their terminals through `hc`, which CI and a plain checkout do not have. They already take `HC`, so the home sets it to `hc_tmux.py`: a small program that plays the five `hc` calls they make (`get`, `run`, `kill`, `wait`, `rm`) on the private tmux server. The workers' sessions use the real tmux backend on the same server.
- **The home (`_home.py`):** a temp folder with a copy of `bin/`, `roci/` and `packs/` as `core/`, its own config, `HOME`, `TMPDIR`, tmux socket and free port. The instance's env is built from nothing. The tests set a wrong `ROCI_CONFIG`, `ROCI_MACHINE`, `HC` and `ROCI_URL` around themselves to show that none leaks in.
- **Helpers for the later tickets:** `start`, `stop`, `start_goal`, `wait_event`, `events`, `until`, `roci` (the CLI), `screen`, `stub_screen`, `leftovers`. A wait that times out prints the last events, the terminals and the logs.
- **The pack:** one workflow `rehearsal`, one worker `stub` that runs `stub_agent.py`. The core's own agent turns run `fake_agent.py`, which answers with one note.
- **Clean-up:** `Home.close()` runs when the test ends, however it ends, and does not need `stop.sh`. It ends only processes that name the home or ran in its terminals, told apart by pid and start time.

| Check | Result |
| --- | --- |
| The module, 21 runs: 3 side by side, 7 in a row each, on Python 3.11, 3.12 and 3.15 | all pass, 12 to 15 s a run, no process or folder left |
| A test that fails between start and stop, with a worker's session open | nothing left |
| `stop.sh` that does not stop the core, or the runner; the person's env let through | each is caught |
| No tmux | 6 tests skip with the reason, 3 pass |
| The whole suite under `tests.leakcheck`, in parts | 2,319 tests pass, 6 skipped (`tests/e2e`, as before) |

Left open:

- Not run on Linux, in CI or on Python 3.13, which is not installed here. The first box waits for CI.
- `hc_tmux.py` is not `hc`: what the real `hc` does differently is not tested here.
- `bin/stop.sh` leaves workers' sessions running on purpose, so check 6 is made on an instance with no job. With a job open, the session and the tmux server stay until `Home.close()`.
- tmux leaves its socket file behind when its server ends. `hc_tmux.py` removes it with the last terminal; that part of check 6 is the stand-in's work, not `stop.sh`'s.
- No test makes the core run an agent turn yet, so `fake_agent.py` is tested only on its own.
- Older tests with a private tmux server leave their socket files in the shared tmux folder. Not touched here.
- No CHANGELOG line: a home notices nothing.
