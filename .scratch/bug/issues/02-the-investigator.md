# 02: A home's investigator reproduces the bug, and "Fix it" hands it on

**What to build:** Spec: "The investigator", ADR 0002, user stories 6, 19, 23.

- `investigator` and `fixer` in config, each a goal kind and inputs with the placeholders the spec lists.
- The step `reproduce`: a child goal, followed to its end; its `result.json` read and checked against the fixed shape; one that does not fit parks the investigation with the reason.
- The choice of the good release. A control run that failed: "also present on".
- The card gains Fix it (verdict `fix`, with a `fixer`) and Ask the investigator again (after `cannot-reproduce`). The report shows the reproduction, the control run, the suspect change and what was tried.
- `investigators`: so many child goals at once; the spend limit counts the child as far as the ledger has it.
- A stand-in investigator kind under `tests/fixtures`.

**Blocked by:** 01

**Status:** ready-for-agent

- [ ] With no `investigator` the step is skipped and nothing else changes
- [ ] Each value of `reproduction` and `control` reaches the report in a scenario
- [ ] With no `fixer` the button is not offered
- [ ] Scenario tests in `packs/bug/tests` cover what the list above names
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] `BUILD-WORKFLOWS.md`, `README-dev.md` and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request
