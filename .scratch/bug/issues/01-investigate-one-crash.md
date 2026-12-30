# 01: One investigation of a crash, from the form to a drafted bug report

**What to build:** the pack `bug` with the goal kind `bug`. Spec: "A built-in pack", "The form of an investigation", "From a release to code and a build", "The steps of an investigation", "The judge", user stories 1, 2, 4, 5, 12, 25, 26, 29, 31.

- The pack, its config check, the form, the roles `analyst` and `reproducer`, workers with `live = false`.
- The steps `analyse`, `build`, `reproduce`, `judge`, `card`, `publish`. The analysis goes out as a message with a Stop button.
- The tag pattern, the question when no tag matches, one worktree and one build per release under the state folder, shared and removed when unused.
- The judge script and its three reports. A different bug is offered as a new investigation.
- The card: Create the bug report, Record it again, No report, or words to change the text. The report follows the pack's template. Jira is named only in `hooks.py`; without the Jira pack the report is a document.
- The spend limit, one retry of a failed step, then a question; reminders.

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] An investigation started from the form with a crash link ends in a drafted bug report and a tap for `jira.create`
- [ ] The judge's report alone decides "reproduced"; unit tests cover inside, outside and other frames
- [ ] Two investigations of one release build once
- [ ] A release with no matching tag asks once and keeps the answer
- [ ] The owner's checkout is unchanged apart from `git fetch` and the added worktree
- [ ] Scenario tests in `packs/bug/tests` cover what the list above names
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] `BUILD-WORKFLOWS.md`, `README-dev.md` and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request
