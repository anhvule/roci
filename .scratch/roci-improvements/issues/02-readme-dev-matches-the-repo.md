# 02: README-dev matches the repo

**What to build:** A developer who reads the "Layout and imports" section of the developer notes on a fresh clone finds that every path and command in it works as written. Today the section describes an older folder layout and lists only a handful of modules. It should give paths relative to the repo root, name every package in the core (agents, api, backends, board, cli, engine, runner, runtime, store, telegram) with one line on what each holds, and give the same test command as the project instructions.

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] Every path named in the layout section exists in the repo
- [ ] Every command in the section runs as written from the repo root of a fresh clone
- [ ] Every package in the core is named with a one-line description
- [ ] No other section of the developer notes is rewritten
- [ ] The no-names test still passes
- [ ] Lands as its own branch and pull request (the owner asked for a PR per ticket)
