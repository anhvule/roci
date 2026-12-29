# 44: The daemon stops on SIGTERM every time

**What to build:** seen once in CI on Python 3.13 (2026-12-29), on a branch that changed no package code: `tests.runtime.test_daemon.SigtermTest.test_daemon_module_stops_on_sigterm` raised `TimeoutExpired`. The daemon (`python3 -m roci.daemon --no-services`) had written `core.started`, got SIGTERM, and was still running 15 s later. The same job passed on a rerun, and the other run of that commit passed.

A core that does not stop on SIGTERM matters outside the tests: `roci restart` and `bin/stop.sh` stop it that way.

- Find out why it can hang: reproduce it (many runs, also under load and on Python 3.13), or show from the code which thread or wait can outlive the signal. Say which it was. A signal that arrives while the daemon still starts is one place to look; the API server's stop poll (`stop_poll_s`, live-testing 03) is another.
- Fix the cause in the package if it is there. If the test is at fault (for example it sends the signal before the handler is installed), fix the test without loosening what it checks, and say why the product is right.
- Do not just raise the timeout.

**Blocked by:** nothing

**Status:** ready-for-agent

- [ ] Reproduced, or the cause shown from the code, with the numbers (runs, failures)
- [ ] A test that fails on main for the cause found, where one is possible
- [ ] No existing test is changed, or each change is listed with its reason
- [ ] The full test suite still passes with `--no-skips`
- [ ] Lands as its own branch and pull request
