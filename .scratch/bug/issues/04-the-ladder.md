# 04: The ladder for a bug the plain steps do not reproduce

**What to build:** Spec: "The ladder", user stories 8 to 11.

- Rungs 2 and 3 run by themselves within the spend limit: the conditions of the crash events, then sanitizers. The simulator choice and the note of a difference.
- Rungs 4 to 6 as options on a card, each with its cost: test-only code, the repeat loop, a bisect capped by `bisect_builds`.
- A build changed by a rung is not shared. A bug report made with test-only code says so.
- The card "not reproduced": Go further, Report without video, Drop. The report lists what was tried.

**Blocked by:** 02

**Status:** ready-for-agent

- [ ] Each rung is reached in a scenario and stops at the first reproduction
- [ ] No rung from 4 on starts without an answer
- [ ] A bisect stops at its cap and reports the range left
- [ ] Scenario tests in `packs/bug/tests` cover what the list above names
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] `BUILD-WORKFLOWS.md`, `README-dev.md` and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request
