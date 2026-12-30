# roci (core)

The generic orchestrator core: package `roci` (Python 3.11+, standard library only), the
`roci` CLI, the start/stop/restart scripts, and the built-in packs (`packs/core`,
`packs/news-digest`, `packs/jira`, `packs/feature`, `packs/bug`).

One core, several instances. Each instance is a **home** folder that holds this repo as `core/`
next to its own `instance/<name>.toml`, `packs/` and `bin/` wrappers. Today there are two:

- a **canary** home that holds a live clone of this repo at `core/` and runs `main` as it is;
- a **pinned** home that holds a copy at `core/` through `git subtree` and takes a new core only
  when its owner pulls one.

Which homes exist, where they live and how to test against their packs is written in the
CLAUDE.md of the home you started from (one folder up). This repo names no install: the test
`tests/test_generic.py` fails on any person, company, repo or ticket name here.

Code layout and how to add things to the core: `README-dev.md`. Setting up a new instance or
authoring your own packs and workflows: `BUILD-WORKFLOWS.md`. Changes: `CHANGELOG.md`.

## The compatibility rule

Every push to `main` must keep working with every instance home as it is today, and with a home
a step behind. A change here must not break:

1. **Packs outside this repo.** Each home's own packs. The pack format (`pack.toml`, workflows,
   workers, adapters, the adapter API) only grows: new fields are optional with a default;
   nothing is renamed or removed.
2. **Stored events.** A database written by an older core must fold the same way. Never change
   the meaning of an event kind or field; add a new kind or an optional field instead. Old events
   must still load (`store/fold.py`, rebuild).
3. **Instance configs.** New config keys are optional with a safe default. Never rename or drop a
   key; deprecate it by reading both.
4. **Interfaces people and packs call.** CLI commands and flags, HTTP routes, `bin/*.sh`
   arguments and env (`ROCI_CONFIG`, `ROCI_MACHINE`, `HC`), terminal names and labels: add, never
   change.
5. **No names.** Anything specific to one install lives in that home's pack or config.

If a change cannot follow the rule, stop and ask the owner before writing it. A breaking change
needs the owner's yes, a CHANGELOG entry marked **BREAKING** with the steps each home must take,
and those steps done for every home in the same session.

## Working here

- Run what CI runs (`.github/workflows/tests.yml`) before every commit:
  - the tests, where a leak or a skipped test fails the run:
    `python3 -W error::ResourceWarning -m tests.leakcheck --no-skips discover -s tests -t .`
    Without tmux or Chrome some tests skip: leave out `--no-skips` there.
    The short form, without these checks: `python3 -m unittest discover -s tests -t .`
  - the lint check: `uvx --with-requirements requirements-lint.txt ruff check .`
    (`uvx` comes with uv; it runs the pinned ruff without installing it for good).
- When you touch anything a pack can see (adapters, effects, config, events, CLI, HTTP), also run
  each home's pack suites against your change, as that home's CLAUDE.md says. Do not push a core
  change that fails them.
- Commit small, with a plain message, staging explicit paths. Add a dated line to `CHANGELOG.md`
  for anything a home would notice. Push to `origin main`; no PR unless the owner asks.
- The canary home picks up a push at its next restart. A pinned home gets it only when it pulls,
  so a push here never changes a pinned instance by itself.
- Never restart an instance unless the owner asks; each restarts itself at an idle moment
  (`roci restart`).
- Secrets never enter this repo: tokens come from the Keychain or env at run time.

## Agent skills

### Issue tracker

Issues and specs live as markdown files under `.scratch/<feature>/` in this repo. See `docs/agents/issue-tracker.md`.

### Triage labels

The five default roles, recorded as a `Status:` line in each issue file. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `CONTEXT.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.
