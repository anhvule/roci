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

**Status:** resolved

- [ ] A fresh checkout can run both commands from the docs as written
- [ ] The workflow is green on a pull request and on a manual run
- [ ] Lands as its own branch and pull request

## Answer

`CLAUDE.md` ("Working here") and `README-dev.md` give the two commands CI runs, and CI also runs on pull requests and by hand. No Python file was changed.

- **The tests:** the docs give the command with `--no-skips`, which ticket 03 added to CI after this ticket was written. It needs tmux and Chrome, so the docs say to leave the flag out where they are missing. The plain `unittest` command stays as the short form. `AGENTS.md` now points to "Working here" and keeps the short form.
- **The ruff version** is written only in the new `requirements-lint.txt`. The workflow installs from it, and the docs run `uvx --with-requirements requirements-lint.txt ruff check .`, so no version has to be copied into a command.
- **The workflow** has `pull_request` and `workflow_dispatch` beside `push`, which is as it was.
- **The rehearsal:** `README-dev.md` says what it is, that it needs tmux, and how to run it alone.

| Check | Result |
| --- | --- |
| The whole suite with CI's command, in 16 parts, in a fresh clone, Python 3.15 | 2,463 tests: 1 expected failure, 0 skipped, no leak, the rest pass |
| The rehearsal alone, with the command from the docs, in the fresh clone | 31 tests: 1 expected failure, the rest pass, 69 s |
| The `uvx` command with stand-in `ruff` packages 0.16.9 and 0.17.0, offline | takes 0.16.9, also with 0.17.0 installed as a uv tool; without the file it takes 0.17.0 |
| `pip install --dry-run -r requirements-lint.txt` with the same packages | takes 0.16.9 |

Left open:

- The real ruff was not run: it is not installed here and a worker installs nothing. The first box waits for one run of the `uvx` command on a machine that may download it.
- The suite was run in parts, not as the one command in the docs, because other workers share this machine.
- The second box waits for CI. GitHub offers the manual run only once the workflow with `workflow_dispatch` is on `main`.
- A push to a branch with an open pull request now runs the workflow twice: once for the branch, once for its merge with `main`. Pushes were to stay as they are, so this was not narrowed.
- No CHANGELOG line: a home notices nothing.
