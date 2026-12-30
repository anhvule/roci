# 09: What tickets 03, 04 and 07 left between each other

**What to build:** Spec: "A release review", "A bug list", "The bug report". Tickets 03, 04 and 07 were built at the same time, each without the other two. Read their Answer sections first.

- **A review's band reaches the tracker.** One scenario from a release review to the bug report of one of its investigations: the band the review gave is the report's priority (or the first line of its text, as ticket 04 decided).
- **A bug that got worse gets a comment.** A later review of the same release finds a bug whose band is better than before and that has a bug report already (its investigation's link). It requests one `jira.comment` on that report with the new numbers as text, behind a tap, and starts no second investigation for it. Without the Jira pack the card says so and nothing is requested.
- **The reports of a bug list are made as those of one investigation.** A list's `jira.create` tickets carry `team`, `labels` and the evidence that passed the check, and its comments have the same text as the comment of one investigation. A list gives no band, so no priority.

**Blocked by:** 03, 04, 07

**Status:** ready-for-agent

- [ ] Each line of the list above has a scenario in `packs/bug/tests`
- [ ] No test of tickets 03, 04 and 07 is changed, except where this ticket replaces what it says
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] `BUILD-WORKFLOWS.md`, `README-dev.md` and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request
