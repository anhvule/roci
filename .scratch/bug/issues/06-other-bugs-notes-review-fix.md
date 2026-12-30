# 06: Bugs that are not crashes, the notes, the reviewer and "Fix it"

**What to build:** Spec: user stories 3, 27, 28, 30.

- A description or tracker issue as the source: the analyst proposes an observation that leaves an artifact, the owner agrees it at `agree`, the judge checks the artifact.
- `notes.md` per repo: read first by every reproducer, additions proposed on the result card, written only on the owner's tap.
- The role `reviewer`: reads the bug report against the evidence once, after the judge, and cannot overrule it.
- `fixer`: with a goal kind set, the result card offers "Fix it" and the child gets the cause, the suspect change, the steps and the reproduction's script.

**Blocked by:** 04

**Status:** ready-for-agent

- [ ] A bug that is not a crash is never built before the owner agreed its observation
- [ ] Declined notes change nothing
- [ ] With no `fixer` the button is not offered
- [ ] Scenario tests in `packs/bug/tests` cover what the list above names
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] `BUILD-WORKFLOWS.md`, `README-dev.md` and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request
