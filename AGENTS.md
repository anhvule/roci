# roci (core) — agent guide

- **Setting up a new instance or building custom workflows/packs on top of Roci:** read
  `BUILD-WORKFLOWS.md` first. Keep custom configs, packs, and secrets outside `core/`.
- **Modifying Roci core itself:** read `CLAUDE.md` first (it applies to every agent: Claude, Codex,
  or other). Every push to `main` must keep existing instances, their packs, their configs, and
  their stored events working (`CLAUDE.md` § The compatibility rule). Run the tests and the lint
  check before each commit (`CLAUDE.md` § Working here); the short form of the tests is
  `python3 -m unittest discover -s tests -t .`.
