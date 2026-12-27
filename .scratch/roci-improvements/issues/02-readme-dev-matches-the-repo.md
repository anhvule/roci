# 02: README-dev matches the repo

**What to build:** A developer who reads the "Layout and imports" section of the developer notes on a fresh clone finds that every path and command in it works as written. Today the section describes an older folder layout and lists only a handful of modules. It should give paths relative to the repo root, name every package in the core (agents, api, backends, board, cli, engine, runner, runtime, store, telegram) with one line on what each holds, and give the same test command as the project instructions.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] Every path named in the layout section exists in the repo
- [x] Every command in the section runs as written from the repo root of a fresh clone
- [x] Every package in the core is named with a one-line description
- [x] No other section of the developer notes is rewritten
- [x] The no-names test still passes
- [x] Lands as its own branch and pull request (the owner asked for a PR per ticket)

## Answer

The "Layout and imports" section of `README-dev.md` now gives every path from the repo root, describes all ten packages and the twelve single-file modules in one line each, and gives the one test command from `CLAUDE.md`. No other section changed.

The old section's three test commands all failed, because they pointed at a `roci/core/` or `core/` folder this repo does not have. Its advice to never import `tests.` by name is gone too: with the current command that import works, and three test files use it.

Checked with a throwaway script on a fresh clone: every path exists, every package has its line, and the test command passes. The same script fails on the old section. It is not in the repo, so nothing stops the section from going stale again.

Left open: the title and intro above the section, and some later sections, still use the older `roci/core` and `core/` paths. The ticket rules out rewriting them.
