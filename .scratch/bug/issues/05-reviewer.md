# 05: A reviewer reads the bug report against the evidence

**What to build:** Spec: user story 21.

- The role `reviewer` and the step `review`: once, before the card, with the diagnosis, the investigator's result and the drafted report.
- What it finds is shown on the card. It changes no verdict and no result of the investigator.

**Blocked by:** 02

**Status:** ready-for-agent

- [ ] A report that claims more than the evidence shows reaches the card with the finding
- [ ] A reviewer that fails does not hold the card back; the card says it was not reviewed
- [ ] Scenario tests in `packs/bug/tests` cover what the list above names
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] `BUILD-WORKFLOWS.md`, `README-dev.md` and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request
