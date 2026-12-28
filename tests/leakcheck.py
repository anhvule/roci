"""Run the tests so that a leak fails the run. CI uses this; the arguments are unittest's own:

    python3 -W error::ResourceWarning -m tests.leakcheck discover -s tests -t .

The `-W` flag is not enough on its own. Python raises a ResourceWarning while it frees the object,
where no test can catch it, so it prints the error and unittest still exits 0. A forgotten `Store`
does not even print: `Store.__del__` closes it quietly, and Python 3.11 has no warning for an open
SQLite connection at all. So this fails the run for:

- every ResourceWarning Python could only print, and
- every `Store` still open when the test that opened it has ended.

It also lists every skipped test with its reason. With `--no-skips`, which CI passes, a skipped test
fails the run: `python3 -W error::ResourceWarning -m tests.leakcheck --no-skips discover -s tests -t .`
"""

import gc
import os
import sys
import unittest

from roci.store import Store

FLAG = "error::ResourceWarning"
NO_SKIPS = "--no-skips"
CORE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# These open a store that no caller can reach, so no test can close it. They are counted and
# printed, never failed. Drop the entry when the package closes its own store.
PACKAGE_OWNED = {(os.path.join("roci", "engine", "sim.py"), "run_test"),
                 (os.path.join("roci", "engine", "sim.py"), "replay")}

leaks = []              # one line each
_opened = []            # a record per Store that nobody has checked yet
_package_owned = [0]
_current = [None]       # the running test's id; None in setUpClass and between tests


def _opener():
    """(where the store was opened, does the package own it): the first frame outside `Store`."""
    frame, where, owned = sys._getframe(2), None, False
    while frame:
        path = os.path.relpath(frame.f_code.co_filename, CORE)
        if where is None and path != os.path.join("roci", "store", "__init__.py"):
            where = f"{path}:{frame.f_lineno}"
        owned = owned or (path, frame.f_code.co_name) in PACKAGE_OWNED
        frame = frame.f_back
    return where, owned


def _watch_stores():
    init, close = Store.__init__, Store.close

    def watched_init(self, *args, **kw):
        init(self, *args, **kw)
        where, owned = _opener()
        # The record must not hold the store: that would keep a leaked one alive.
        self._leakcheck = {"test": _current[0], "where": where, "owned": owned, "closed": False}
        _opened.append(self._leakcheck)

    def watched_close(self):
        close(self)
        self._leakcheck["closed"] = True

    Store.__init__, Store.close = watched_init, watched_close


def _check_stores(test=None):
    """Check the stores `test` opened, or with None all that are left."""
    mine = [r for r in _opened if test is None or r["test"] == test]
    _opened[:] = [r for r in _opened if r not in mine]
    for r in mine:
        if r["closed"]:
            continue
        if r["owned"]:
            _package_owned[0] += 1
        else:
            leaks.append(f"{r['test'] or 'outside a test'}: Store opened at {r['where']} was never closed")


def _watch_warnings():
    default = sys.unraisablehook

    def hook(unraisable):
        default(unraisable)
        if issubclass(unraisable.exc_type, ResourceWarning):
            leaks.append(f"{unraisable.exc_value} (freed during {_current[0] or 'no test'}, "
                         "which may not be the test that leaked it)")
    sys.unraisablehook = hook


class Result(unittest.TextTestResult):
    def startTest(self, test):
        _current[0] = test.id()
        super().startTest(test)

    def stopTest(self, test):       # runs after the test's cleanups
        super().stopTest(test)
        _check_stores(test.id())
        _current[0] = None


class Runner(unittest.TextTestRunner):
    resultclass = Result


def main() -> int:
    if FLAG not in sys.warnoptions:
        print(f"leakcheck: run it as `python3 -W {FLAG} -m tests.leakcheck ...`", file=sys.stderr)
        return 2
    argv = [a for a in sys.argv if a != NO_SKIPS]
    no_skips = len(argv) < len(sys.argv)
    _watch_stores()
    _watch_warnings()
    result = unittest.main(module=None, argv=argv, testRunner=Runner, exit=False).result
    _check_stores()
    # Free what sits in reference cycles now. At interpreter exit its warning would come too late
    # to change the exit code.
    gc.collect()
    if _package_owned[0]:
        print(f"leakcheck: {_package_owned[0]} stores left open inside the package, by "
              + " and ".join(sorted(f"{fn}() in {path}" for path, fn in PACKAGE_OWNED)), file=sys.stderr)
    for line in leaks:
        print(f"LEAK: {line}", file=sys.stderr)
    if leaks:
        print(f"FAILED (leaks={len(leaks)})", file=sys.stderr)
    for test, reason in result.skipped:
        print(f"SKIPPED: {test.id()}: {reason}", file=sys.stderr)
    skips_fail = no_skips and bool(result.skipped)
    if skips_fail:
        print(f"FAILED (skipped={len(result.skipped)}): no test may be skipped with {NO_SKIPS}", file=sys.stderr)
    return 0 if result.wasSuccessful() and result.testsRun and not leaks and not skips_fail else 1


if __name__ == "__main__":
    sys.exit(main())
