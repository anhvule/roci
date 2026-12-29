# 45: The runner stops on SIGTERM every time

**What to build:** found while ticket 44 was done (bead ro-2c8). The runner's signal handler (`roci/runner/__init__.py`) does work that is not safe inside a handler: it sets events the main thread waits on. A handler runs in the main thread between any two of its steps, so when the signal comes while that thread holds an event's lock, setting the event waits for ever, and the runner does not stop. If the handler also logs, a log call inside another one can raise and lose the stop, as in the daemon.

- Give the runner the fix ticket 44 gave the daemon (`roci/daemon.py`): the handler only puts the signal number in a `queue.SimpleQueue`, and a small thread does the rest. Share the code between the two if that is simple; say what you chose.
- What the runner does on a signal, the order of stopping and its exit code stay as they are.

**Blocked by:** nothing

**Status:** resolved

- [x] Reproduced on main first, with the numbers (runs, hangs)
- [x] Tests first, failing on main, raising the signal at the exact moment as ticket 44's tests do
- [x] No existing test is changed, or each change is listed with its reason
- [x] The full test suite still passes with `--no-skips`
- [ ] Lands as its own branch and pull request

## Answer

The fault is the one the ticket names. The handler called `stop.set()` and `runner.wake.set()` in the main thread. `Event.wait` holds the event's lock just before and just after it sleeps; when the signal came then, the `set()` waited for a lock its own thread held. The runner has three such waits: `stop.wait` in `_start` while the core does not answer, and `wake.wait` and `stop.wait` in `run_forever`. The handler did not log, so the daemon's other cause (a lost stop) was not here.

Now the handler only puts the signal number in a `queue.SimpleQueue`, and the thread `roci-signals` sets the two events, in the same order as before.

**The code is shared.** `on_stop_signal(act)` in the new `roci/signals.py` is a `with` block that holds the handler, the queue and the thread; the daemon and the runner each give it what to do on a signal. In `roci/runner` only `__init__.py` changed. One thing is new for the daemon: the end of the block waits for the thread to finish. The runner needs that: a start that fails right after a signal exits 0, and without the wait the stop might not be set yet when the exit code is chosen.

The real `main()` of the runner in a child process, with the fake backend, on macOS, Python 3.11 and 3.15 (300 runs each per row). A run that had not ended 6 s after SIGTERM counts as a hang:

| Runs | Hangs before | Hangs after |
| --- | --- | --- |
| Core down, SIGTERM up to 0.4 ms after the "trying again" line | 14 of 600 | 0 of 600 |
| Core up (a store in memory), waits of 10 µs, SIGTERM at a random moment | 8 of 600 | 0 of 600 |

The waits of the second row are far shorter than real ones (10 s), to hit the moment often; with the default config it is much rarer.

4 new tests in `tests/runner/test_sigterm.py`. Three raise SIGTERM at the exact moment, one for each wait; they fail on main. The fourth holds the exit code 0 of a start that fails right after the signal; it passes on main too. No existing test was changed.

The whole suite ran by folder and module in three parts under `tests.leakcheck --no-skips`: 2,490 tests, all passed, none skipped.

Left open:

- The suite was not run in one piece; CI does that.
- Python 3.13 is not installed here, so it was not tried.
- The homes' pack suites, CI and the pull request. `ruff` is not installed here; unused imports were checked with a small script.
