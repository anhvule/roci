# 01: One investigation by reading, from the form to a drafted bug report

**What to build:** the pack `bug` with the goal kind `bug-investigation`, without an investigator. Spec: "A built-in pack", "The form of an investigation", "From a release to code", "The steps of an investigation", "The card and the bug report", user stories 1, 2, 4, 5, 7, 8, 9, 22, 24, 25.

- The pack, its config check, the form with its three sources, the role `analyst` with `live = false`.
- A release, a build number (`build_ref`), a branch or a commit as the build. The tag pattern, the question when no tag matches, the read-only copy of the tag.
- The steps `diagnose`, `agree`, `card`, `publish`. The diagnosis's fixed shape and its checker script. A crash gets a message with a Stop button; a bug that is not a crash, or one with no steps, gets the `agree` question.
- A tracker issue as the source: its text and attachments are evidence, read through `source_tools`.
- The card: Create the bug report, Drop, or words to change the text. Each verdict's own end. The report follows the pack's template and says "not verified". Jira is named only in `hooks.py`; without the Jira pack the report is a document.
- The spend limit, one retry of a failed step, then a question; reminders.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] An investigation started with a crash link, with a tracker issue and with a description each ends in a drafted bug report and a tap for `jira.create`
- [x] The checker refuses a diagnosis with no verdict, two verdicts or an uncited claim; `as-designed` creates no bug report
- [x] A release with no matching tag asks once and keeps the answer
- [x] The owner's checkout is unchanged apart from `git fetch`
- [x] Scenario tests in `packs/bug/tests` cover what the list above names
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [x] `BUILD-WORKFLOWS.md`, `README-dev.md` and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request

## Answer

**Built.** The pack `packs/bug` with the goal kind `bug-investigation`, off until listed. The steps are `locate` → `diagnose` → `check` → `agree` → `card` → `publish`, with `reword` → `check-report` for words to the card, `which-build` for a build that is not found, and `stuck`, `spend` and `go-on` for what waits for the owner. The first three acceptance scenarios are `from_a_crash_link`, `from_a_tracker_issue` and `from_a_description` in `packs/bug/tests`. `tests/rehearsal/test_bug.py` runs one description from the form to the tap on a rehearsal instance: a stand-in agent, the real script, `roci doc` and git, with `jira.create` as a dry run.

**Decided here:**

- **Two script steps more than the spec lists.** A hook reads no document and runs no git, so a script (`bug-files`) finds the commit before `diagnose` and checks the diagnosis after it. It also fills the report template, so "not verified" comes from code and not from a prompt.
- **What the checker asks for**, besides one verdict, the build and the citations: whether it is a crash, a confidence, what happens and the observation, and per verdict the part its end needs. It looks up each cited line and document.
- **A build number is digits only**, and only when the repo has a `build_ref`. A short number is never taken for a commit. From the form only the tag of the pattern counts; in the answer to the question the owner may name the tag itself.
- **A refused diagnosis counts as a failed step**: back once, then the question. The workflow has no manager.
- **The Stop button** stays under its message until the owner taps Create or the goal ends. It does not hold the goal and is not repeated. Without an investigator the card follows at once, so it matters only from ticket 02 on.
- **Endings.** `not-code`, `elsewhere` and `as-designed` end with the goal's last message. `cannot-reproduce` gets the card, with Create on it. A declined tap leads back to the card.
- **A start without a source** is dropped, with a message that says what is missing. So is one without a release or with a repo that is not in the config.
- `copy_tree`, `named_files` and the clean-up of old copies moved from the feature pack to `roci/runner/repo_copy.py`. The feature pack does the same as before; none of its tests is changed.

**Differs from the ticket or the spec:**

- User story 25 (a tester's list) is named in this ticket but belongs to ticket 07: nothing of it is built. The numbers seem to have moved when the spec was rewritten. Stories 29 and 30 are covered instead.
- Only the config keys that do something now are there. `tracker` takes `project` and `type`, and refuses `team`, `labels` and `priorities` until ticket 04 uses them. `source`, `investigator`, `fixer` and the keys of a release review come with their tickets, and so does `branch` of a repo.
- The last good release is on the form and told to the analyst. Nothing else uses it before ticket 02.

**Tests.** 22 scenarios, 53 tests in `tests/bug` and one rehearsal. The scenarios and the tests of `tests/bug` were committed before the code; the rehearsal and three tests for weak spots of the checker came with it. Some fixtures of the first commit were wrong and are corrected: an effect needs its approval before it is sent, and a dry run has another shape. 16 rules were broken on purpose, one at a time: 15 were caught at once, and the test for the last one (`main~1` is no branch) was made sharper until it was too. The whole suite ran by module in three parts under `tests.leakcheck --no-skips`: 172 modules, 3,201 tests, all passed, none skipped. `ruff` finds nothing.

Left open:

- No real agent and no real crash source or tracker has run. The workers are `live = false`; the first live run should show whether the analyst keeps to the shape.
- The answer to "which build" is kept for its own goal. Two investigations of the same release each ask; a release review (ticket 03) should ask once and hand the answer down.
- Only e-mail addresses and device ids (UUIDs) are recognised as identifiers. Names, phone numbers and account ids rest on the prompt and on the owner's reading.
- The documents under `evidence/` are not checked for identifiers. Ticket 04 attaches evidence to the bug report, so it has to check them first.
- The analyst starts without the owner's own agent settings, so an MCP server the owner set up themselves may be missing. The feature pack has `user_settings` for that; the spec has no such key here.
- After a failed create whose outcome is not sure, "Try again" could make a second issue: `find_existing` of `jira.create` needs a parent. The question shows Jira's words, which say to check first.
- An issue given in the form still gets a new bug report; the comment instead is ticket 04.
- The homes' pack suites, CI and the pull request.
