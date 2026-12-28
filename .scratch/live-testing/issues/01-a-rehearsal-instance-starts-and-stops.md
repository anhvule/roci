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

**Status:** ready-for-agent

- [ ] The module passes 20 times in a row here and in CI on Python 3.11 and 3.13
- [ ] With a deliberate failure between start and stop, nothing is left behind
- [ ] `python3 -m tests.leakcheck discover -s tests -t .` passes
- [ ] `tests/test_generic.py` passes
- [ ] Lands as its own branch and pull request
