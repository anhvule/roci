# 05: Tests close their databases

**What to build:** The test suite runs without any "unclosed database" resource warning. Today some tests open a store and never close it, so the run prints warnings that hide real ones. Each test that opens a store closes it when the test ends, and CI treats a resource warning as a failure so the leak cannot come back.

Only test code changes. The store itself is not modified.

**Blocked by:** 01 (CI runs the test suite)

**Status:** ready-for-agent

- [ ] The full suite passes when Python is told to raise resource warnings as errors
- [ ] CI runs the suite with resource warnings raised as errors
- [ ] No file in the package itself is changed
- [ ] Lands as its own branch and pull request (the owner asked for a PR per ticket)
