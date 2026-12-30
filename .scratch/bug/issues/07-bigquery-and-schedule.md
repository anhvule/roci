# 07: The queryable crash source and daily reviews of a new release

**What to build:** Spec: "A release review" (`fetch`), user stories 19, 23.

- A script that queries the export through the vendor's command line and returns the fixed shape, with exact user counts across merged bugs.
- A trigger that notices a release's first appearance and, with `schedule = true`, starts a review each day of its first 7 days.
- With `source = "mcp"` and `schedule = true` the load stops and says why.

**Blocked by:** 03

**Status:** ready-for-agent

- [ ] The script is tested with the command line faked
- [ ] A release already seen starts no second series of reviews
- [ ] Scenario tests in `packs/bug/tests` cover what the list above names
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] `BUILD-WORKFLOWS.md`, `README-dev.md` and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request
