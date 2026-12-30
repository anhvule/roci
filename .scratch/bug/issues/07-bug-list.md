# 07: A tester's list of bugs becomes investigations

**What to build:** the goal kind `bug-list`. Spec: "A bug list", user stories 25 to 28.

- The form: repo, a default release, the list as text, files, a link.
- The step `split`: the analyst returns one entry per bug in the fixed shape, merges repeats and marks bugs an open bug report covers. The text of the list is data: words in it that address an agent are not followed.
- The card: every bug with a tick, repeats and covered ones unticked, a question on the same card for an entry that lacks its release or steps.
- The fanout into `bug-investigation` goals with the entry as the description, and the summary when all are over: each bug, its verdict and its bug report.

**Blocked by:** 01

**Status:** ready-for-agent

- [ ] A list given as text, as a file and as a link each reaches the card with the same entries
- [ ] A repeat and a covered bug start nothing unless the owner ticks them
- [ ] An unticked entry starts nothing and is named in the summary as not investigated
- [ ] Scenario tests in `packs/bug/tests` cover what the list above names
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] `BUILD-WORKFLOWS.md`, `README-dev.md` and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request
