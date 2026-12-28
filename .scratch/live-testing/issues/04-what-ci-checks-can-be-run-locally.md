# 04: What CI checks is written down and can be run locally

**What to build:** `spec.md`, part 3.

- `CLAUDE.md` ("Working here") and `README-dev.md` name the commands CI runs before a commit: `python3 -W error::ResourceWarning -m tests.leakcheck discover -s tests -t .`, and `ruff check .` at the version pinned in `.github/workflows/tests.yml`, with one way to run it without installing it for good (for example `uvx ruff@<version> check .`). The plain `unittest` command stays as the short form.
- The pinned ruff version is written in one place that the workflow and the docs both point to.
- The workflow also runs on `pull_request` and on `workflow_dispatch`. Pushes run as today.
- The docs say what the rehearsal is, that it needs tmux, and how to run it alone.

Rules:

- The package stays standard library only; ruff is a tool for the checkout, not a dependency.
- No home's `CLAUDE.md` is changed here.

**Blocked by:** 03 (the same workflow file)

**Status:** ready-for-agent

- [ ] A fresh checkout can run both commands from the docs as written
- [ ] The workflow is green on a pull request and on a manual run
- [ ] Lands as its own branch and pull request
