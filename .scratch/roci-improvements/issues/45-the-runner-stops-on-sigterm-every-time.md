# 45: The runner stops on SIGTERM every time

**What to build:** found while ticket 44 was done (bead ro-2c8). The runner's signal handler (`roci/runner/__init__.py`) does work that is not safe inside a handler: it sets events the main thread waits on. A handler runs in the main thread between any two of its steps, so when the signal comes while that thread holds an event's lock, setting the event waits for ever, and the runner does not stop. If the handler also logs, a log call inside another one can raise and lose the stop, as in the daemon.

- Give the runner the fix ticket 44 gave the daemon (`roci/daemon.py`): the handler only puts the signal number in a `queue.SimpleQueue`, and a small thread does the rest. Share the code between the two if that is simple; say what you chose.
- What the runner does on a signal, the order of stopping and its exit code stay as they are.

**Blocked by:** nothing

**Status:** ready-for-agent

- [ ] Reproduced on main first, with the numbers (runs, hangs)
- [ ] Tests first, failing on main, raising the signal at the exact moment as ticket 44's tests do
- [ ] No existing test is changed, or each change is listed with its reason
- [ ] The full test suite still passes with `--no-skips`
- [ ] Lands as its own branch and pull request
