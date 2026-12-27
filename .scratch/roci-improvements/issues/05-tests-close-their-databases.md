# 05: Tests close their databases

**What to build:** The test suite runs without any "unclosed database" resource warning. Today some tests open a store and never close it, so the run prints warnings that hide real ones. Each test that opens a store closes it when the test ends, and CI treats a resource warning as a failure so the leak cannot come back.

Only test code changes. The store itself is not modified.

**Blocked by:** 01 (CI runs the test suite)

**Status:** resolved

- [x] The full suite passes when Python is told to raise resource warnings as errors
- [x] CI runs the suite with resource warnings raised as errors
- [x] No file in the package itself is changed
- [x] Lands as its own branch and pull request (the owner asked for a PR per ticket)

## Answer

632 stores in 557 tests were never closed, plus one socket. Only 24 stores warned, because `Store.__del__` closes a forgotten store quietly. The shared test helpers and the tests that open a store themselves now close it when the test ends.

CI runs the suite through `tests/leakcheck.py` with resource warnings as errors. The flag alone lets a leak pass, because Python can only print a warning raised while it frees an object. The check fails the run on each of those, and on each store still open when its test has ended. A throwaway branch with two passing tests that leak turned both test jobs red.

Left open: `run_test()` and `replay()` in `roci/engine/sim.py` never close the store they open. That is package code, so it is not changed here. The check counts and prints these stores instead of failing on them.
