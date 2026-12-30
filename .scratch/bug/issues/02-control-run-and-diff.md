# 02: The control run on a good release and the reading of the diff

**What to build:** Spec: "The control run", user stories 6, 7.

- The choice of the good release for a crash and for a bug from the form; the form's field wins.
- The steps `control` and `diff`. The bug report names the control release, why it was chosen, and the suspect change with a confidence.
- A control run that reproduces: "also present on", no diff, no further walking back.

**Blocked by:** 01

**Status:** ready-for-agent

- [ ] A clean control run adds "absent on" and a suspect change to the bug report
- [ ] A control run that reproduces skips the diff and says so
- [ ] The control run reuses the build of its release
- [ ] Scenario tests in `packs/bug/tests` cover what the list above names
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] `BUILD-WORKFLOWS.md`, `README-dev.md` and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request
