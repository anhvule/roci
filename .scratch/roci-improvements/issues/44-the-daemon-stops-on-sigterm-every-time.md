# 44: The daemon stops on SIGTERM every time

**What to build:** seen once in CI on Python 3.13 (2026-12-29), on a branch that changed no package code: `tests.runtime.test_daemon.SigtermTest.test_daemon_module_stops_on_sigterm` raised `TimeoutExpired`. The daemon (`python3 -m roci.daemon --no-services`) had written `core.started`, got SIGTERM, and was still running 15 s later. The same job passed on a rerun, and the other run of that commit passed.

A core that does not stop on SIGTERM matters outside the tests: `roci restart` and `bin/stop.sh` stop it that way.

- Find out why it can hang: reproduce it (many runs, also under load and on Python 3.13), or show from the code which thread or wait can outlive the signal. Say which it was. A signal that arrives while the daemon still starts is one place to look; the API server's stop poll (`stop_poll_s`, live-testing 03) is another.
- Fix the cause in the package if it is there. If the test is at fault (for example it sends the signal before the handler is installed), fix the test without loosening what it checks, and say why the product is right.
- Do not just raise the timeout.

**Blocked by:** nothing

**Status:** resolved

- [x] Reproduced, or the cause shown from the code, with the numbers (runs, failures)
- [x] A test that fails on main for the cause found, where one is possible
- [x] No existing test is changed, or each change is listed with its reason
- [ ] The full test suite still passes with `--no-skips`
- [ ] Lands as its own branch and pull request

## Answer

The fault was in the package, in the daemon's signal handler. Python runs a handler in the main thread, between any two steps of what that thread does. The handler wrote a log line and then called `stop.set()`; neither is safe there. Two ways to hang:

- **The stop was lost.** When the signal came while the main thread wrote a log line to stderr, the handler's own log call raised `RuntimeError: reentrant call`. `stop.set()` came after it and never ran. The logging module printed the error and the daemon went on as if there had been no signal.
- **The handler hung.** `Event.wait` holds the event's lock just before and just after it sleeps. When the signal came then, `stop.set()` waited for that lock, which its own thread held.

Now the handler only puts the signal number in a `queue.SimpleQueue`, whose `put` is made for this. A small thread (`roci-signals`) takes it, writes the same log line and sets the event. The main loop, the order of stopping and the exit code are as before.

The two places the ticket named are not it: the handler is installed before `core.started` is written, and the API server does not run with `--no-services`.

| Runs (macOS) | Hangs before | Hangs after |
| --- | --- | --- |
| The real daemon, Python 3.15, SIGTERM up to 0.4 ms after its "started" line | 11 of 744 | 0 of 528 |
| Only the wait loop and the handler, a wait of 10 µs, Python 3.11, 3.12 and 3.15 | 12 of 450 | 0 of 450 |

The stacks of 4 of the 11 were sorted by cause: all 4 were the lost stop. The second cause was seen in the small loop and in its test, not in a run of the real daemon.

2 new tests (`SigtermMomentTest` in `tests/runtime/test_daemon.py`), one for each cause. Each raises the signal at the exact moment, in a child process; both fail on main. No existing test was changed, and no timeout was raised.

The whole suite ran by module in three parts under `tests.leakcheck --no-skips` (2,486 tests, none skipped). One failed: `tests.e2e.test_talk_goal`, `test_a_kept_shell_is_closed_and_his_words_rehomed_and_delivered`, with a timeout while the parts ran side by side. Alone it passed 5 times of 5. It does not run `daemon.main()`, the only function changed.

Left open:

- Which of the two causes the CI run hit is not known: the ticket does not have its output, and I did not look it up. Both fit what the ticket says.
- Python 3.13 is not installed here, so it was not tried.
- `roci/runner/__init__.py` has the second cause too: its handler sets two events the main thread waits on. This ticket had to stay out of `roci/runner`; filed as ro-2c8.
- The box for the full suite is not ticked, because of the one failure above; CI runs it in one piece.
- CI and the pull request. `ruff` is not installed here; unused imports were checked with a small script.
