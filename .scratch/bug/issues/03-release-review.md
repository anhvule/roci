# 03: A release review: fetch, drop rules, bands, one card, one investigation per kept bug

**What to build:** the goal kind `release-review`. Spec: "A release review", ADR 0002, user stories 11 to 16, 19.

- The fixed shape of the numbers per bug. With `source = "mcp"` the analyst reports it; the `bigquery` script comes with ticket 06.
- The analyst's judgement rules and merging by cause; the pure hook for the other drop rules, the floors, the bands and the lifts.
- The card with every bug, its numbers, band or drop reason, the top `review_cap` ticked, only P1 above the crash-free target.
- The fanout into `bug-investigation` goals; all are diagnosed before an investigator starts (`analysts`).
- A later review of the same release raises only what is new or moved up a band.

**Blocked by:** 01

**Status:** ready-for-agent

- [ ] Unit tests of the rank hook cover each drop rule, band, lift and the floors at their edges
- [ ] The same numbers always give the same card
- [ ] Merged bugs use the largest user count and say so
- [ ] Unticking a bug on the card starts nothing for it
- [ ] Scenario tests in `packs/bug/tests` cover what the list above names
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] `BUILD-WORKFLOWS.md`, `README-dev.md` and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request
