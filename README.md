# roci

A small orchestrator: you say what you want (Telegram, a web board, or the `roci` command); it
turns that into a **goal**, runs the goal's **workflow** (a TOML step graph from a **pack**),
starts agent **sessions** in terminals through a **runner**, routes their questions, and writes
to the outside only as **effects** under a policy. Every fact is an event in one SQLite file.

Python 3.11+, standard library only, no install step.

## Layout

```
roci/              the package (engine, store, runner, board, telegram, cli)
bin/roci           the CLI;  bin/start.sh · stop.sh · restart.sh · roci_env.py · name_space.py
packs/core         built-in: daily brief, notify, smoke
packs/news-digest  built-in, off by default
packs/feature      built-in, opt-in: plans a big feature with you, from its sources to a plan, a spec and tickets, and builds them one pull request at a time
packs/bug          built-in, opt-in: reads the evidence of a bug and the code of its build, and drafts a bug report for you to approve
packs/autopilot    built-in, opt-in: has Autopilot (a separate tool) build a ticket into a draft pull request, follows it and carries your answers; can investigate and fix for packs/bug
packs/jira         built-in, opt-in: watches linked Jira issues, creates issues and comments, changes issues, drafts replies to mentions
tests/             python3 -m unittest discover -s tests -t .
BUILD-WORKFLOWS.md guide for setting up an instance and authoring packs/workflows
```

## An instance

An instance is a home folder that holds this repo as `core/`:

```
<home>/core/                 this repo
<home>/instance/<name>.toml  the config: state dir, port, backends, packs, optional Telegram
<home>/packs/                the instance's own packs (optional)
<home>/bin/                  wrappers that exec core/bin/*.sh (optional, for Herdr)
```

- **Without Herdr (`tmux` or `headless`):** set `[runner] backends = ["tmux", "headless"]` (or
  `["headless"]`) and run `ROCI_CONFIG=<home>/instance/<name>.toml python3 <home>/core/bin/roci serve`
  and `... roci runner`.
- **With Herdr (`hc`):** `ROCI_CONFIG=<home>/instance/<name>.toml <home>/core/bin/start.sh`.
- **Check:** `ROCI_CONFIG=… python3 <home>/core/bin/roci doctor` (add `--live` to check Telegram).
  `[instance] name` keeps two instances on one machine apart (terminals, labels, spaces, port, state
  dir, bot).

## Guides

- **Build your own workflows & instance:** `BUILD-WORKFLOWS.md` (schemas, runnable example pack,
  hooks/adapters, simulator tests, and agent checklist).
- **Set up a new project with Autopilot:** `docs/setup-with-autopilot.md` (the steps in order, for a
  repo whose tickets Autopilot builds and Roci follows).
- **Modify the core safely:** `CLAUDE.md` and `README-dev.md`.
