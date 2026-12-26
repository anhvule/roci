# 03: Lint check in CI

**What to build:** CI also fails when the code has an undefined name, an unused import or variable, or a syntax error. The check is `ruff` limited to bug-finding rules: pyflakes (`F`) and syntax errors (`E9`). There is no formatter and no style enforcement, so no file is reformatted. Each existing finding is either fixed or marked `noqa` with a short reason.

`ruff` is a development tool only. The package never imports it.

**Blocked by:** 01 (CI runs the test suite)

**Status:** ready-for-agent

- [ ] `ruff check` passes on the whole repo with only the `F` and `E9` rule sets enabled
- [ ] The lint check runs in the CI workflow and fails the build on a finding
- [ ] No file was reformatted; the diff contains only real fixes and `noqa` comments with reasons
- [ ] The full test suite still passes
- [ ] Lands as its own branch and pull request (the owner asked for a PR per ticket)
