# 01: One investigation by reading, from the form to a drafted bug report

**What to build:** the pack `bug` with the goal kind `bug-investigation`, without an investigator. Spec: "A built-in pack", "The form of an investigation", "From a release to code", "The steps of an investigation", "The card and the bug report", user stories 1, 2, 4, 5, 7, 8, 9, 22, 24, 25.

- The pack, its config check, the form with its three sources, the role `analyst` with `live = false`.
- A release, a build number (`build_ref`), a branch or a commit as the build. The tag pattern, the question when no tag matches, the read-only copy of the tag.
- The steps `diagnose`, `agree`, `card`, `publish`. The diagnosis's fixed shape and its checker script. A crash gets a message with a Stop button; a bug that is not a crash, or one with no steps, gets the `agree` question.
- A tracker issue as the source: its text and attachments are evidence, read through `source_tools`.
- The card: Create the bug report, Drop, or words to change the text. Each verdict's own end. The report follows the pack's template and says "not verified". Jira is named only in `hooks.py`; without the Jira pack the report is a document.
- The spend limit, one retry of a failed step, then a question; reminders.

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] An investigation started with a crash link, with a tracker issue and with a description each ends in a drafted bug report and a tap for `jira.create`
- [ ] The checker refuses a diagnosis with no verdict, two verdicts or an uncited claim; `as-designed` creates no bug report
- [ ] A release with no matching tag asks once and keeps the answer
- [ ] The owner's checkout is unchanged apart from `git fetch`
- [ ] Scenario tests in `packs/bug/tests` cover what the list above names
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] `BUILD-WORKFLOWS.md`, `README-dev.md` and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request
