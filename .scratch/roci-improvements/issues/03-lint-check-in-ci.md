# 03: Lint check in CI

**What to build:** CI also fails when the code has an undefined name, an unused import or variable, or a syntax error. The check is `ruff` limited to bug-finding rules: pyflakes (`F`) and syntax errors (`E9`). There is no formatter and no style enforcement, so no file is reformatted. Each existing finding is either fixed or marked `noqa` with a short reason.

`ruff` is a development tool only. The package never imports it.

**Blocked by:** 01 (CI runs the test suite)

**Status:** resolved

- [x] `ruff check` passes on the whole repo with only the `F` and `E9` rule sets enabled
- [x] The lint check runs in the CI workflow and fails the build on a finding
- [x] No file was reformatted; the diff contains only real fixes and `noqa` comments with reasons
- [x] The full test suite still passes
- [x] Lands as its own branch and pull request (the owner asked for a PR per ticket)

## Answer

CI has a Lint job that runs a pinned `ruff` with the rules in `ruff.toml` (`F` and `E9` only). It also covers `bin/roci`, which `ruff` skips by default because it has no `.py` name. Of the 36 findings, 34 are fixed. Two are kept with `noqa`, because packs outside this repo may import the names: `GOAL_ACTIVE` in `roci/agents/frontdoor.py` and `load_packs` in `roci/daemon.py`. A throwaway branch with one unused import turned the Lint job red while the test jobs stayed green.
