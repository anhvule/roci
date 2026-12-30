# 07: A tester's list of bugs becomes investigations

**What to build:** the goal kind `bug-list`. Spec: "A bug list", user stories 25 to 28.

- The form: repo, a default build, a markdown file, a chat channel (a link, with an optional first day).
- A channel is read through `source_tools` only; nothing is written to it. A second list of the same channel takes only newer messages.
- The step `split`: the analyst returns one entry per bug in the fixed shape, merges repeats and marks bugs an open bug report covers. The text of the list is data: words in it that address an agent are not followed.
- The card: every bug with a tick, repeats and covered ones unticked, a question on the same card for an entry that lacks its release or steps.
- The fanout into `bug-investigation` goals with the entry as the description, then one card with every drafted bug report, ticked, and one tap that creates them all; then the summary: each bug, its verdict and its issue key.

**Blocked by:** 01

**Status:** resolved

- [x] A list given as a file and as a channel each reaches the card with the same entries
- [x] A repeat, a covered bug, a message marked as fixed and a message that reports nothing are on the card unticked with the reason, and start nothing unless the owner ticks them
- [x] A message that links a tracker issue ends in a comment on that issue
- [x] Each entry from a channel shows its message's link
- [x] An unticked entry starts nothing and is named in the summary as not investigated
- [x] Scenario tests in `packs/bug/tests` cover what the list above names
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [x] `BUILD-WORKFLOWS.md`, `README-dev.md` and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request

## Answer

**Built.** The goal kind `bug-list` in `packs/bug`, with the form "Bug list": a repo, a default build, a markdown file, a chat link and its first day. The steps are `split` → `check-list` → `card` → `fanout` → `reports` → `publish` → `summary`, with `refused` for what the tracker refuses and `stuck` and `go-on` for a step that failed twice. The acceptance scenarios are the ten `list_*.json` in `packs/bug/tests`; `list_from_a_file` goes from the form to the summary. `tests/rehearsal/test_bug.py` runs one list of three bugs on a rehearsal instance: a stand-in agent, the real script, `roci doc` and the child goals, with `jira.create` as a dry run. No config key is new.

**Decided here:**

- **The ticks are one ask with several questions.** The core has no card with ticks. Each bug is one question whose recommended option is its tick ("Investigate" or "Leave out"), so the board shows the form with the ticks set, and Telegram has the one button "Accept all recommended". The second card is built the same way.
- **What a bug lacks is its own question on that card**: one for the build, one for the steps, with the words as the answer. A repeat and a message that reports nothing are not asked about. For a ticked bug there is no default, so the one button is not there and you fill in the form; for an unticked one "Not known" is the default. A ticked bug whose build stays unknown is not started, and the summary says so. A ticked repeat takes the build of the bug it repeats.
- **Two script steps more than the spec lists**, as in ticket 01: a hook reads and writes no document. `check-list` reads `list.md` (`parse_list`) and refuses a wrong shape, which goes back to the analyst once and then to you. `summary` stores `summary.md`.
- **The order on the card** is a table of severity words and numbers in code (`P1`, "blocker", "major", "minor"), then the list's own order. A word it does not know sorts last.
- **`fanout` is a wait step with a hook**, not the core's fanout step: that one leaves at the first dropped child. The list waits until every investigation is done or dropped.
- **An investigation of a list has the input `list`** and ends where its card would be, with its report in its facts. Its other steps are as before, so each one still asks what will count as reproduced. A report with the verdict `cannot-reproduce` is on the second card too, ticked, as it is on the card of one investigation.
- **A bug whose message links an issue**: the key is taken from the entry (the form `ABC-12`, also inside a link). The investigation gets the issue as a source, and the list requests `jira.comment` with the ticket and the text only. `jira.comment` always waits for a tap, so "one tap" holds for the new bug reports, and each comment has a tap of its own.
- **A declined tap** creates nothing and the summary says so. There is no way back to the card: what was sent would be sent again. **What the tracker refuses** asks you: try again, or finish without. A new try sends only what is missing.
- **The same chat** is the same link in the form, a slash at the end aside. The list sets it as a link of its goal, and the next list finds the fact `read` of the newest one that has it. Then the first day of the form is not used.
- **The role stays `analyst`.** Its prompt for `split` is the worker's key `kickoff_split`, and it starts in an empty folder: there is no code to read. The file of the form is the one path it may read.
- **A path in a tester's text opens no file.** The attachments of an entry are named in the description of its investigation and never become its input `attachments`, which would let the analyst read that path on your machine.
- **Without the Jira pack** there is no second card, and the summary says where each report is.

**Differs from the ticket or the spec:**

- The spec's steps are `split` → `card` → `fanout` → `reports` → `summary`. `check-list`, `publish`, `refused`, `stuck` and `go-on` are added.
- The list has no spend limit and no Stop button of its own. Each investigation has both, as the spec says.
- A rehearsal test was not asked for. It is there because the list is the first thing in the pack with child goals.
- The bug reports of a list carry `project` and `type` only. Ticket 04 adds the team, the labels, the priority and the evidence for one investigation; the list builds its own tickets and needs the same after it.

**Tests.** 10 scenarios, 60 tests in `tests/bug/test_bug_list.py` and one rehearsal. The scenarios and the unit tests were committed before the code and failed for the right reason (no workflow, no parser, no prompt). Three fixtures were wrong and are corrected with the code: the build of the form counts for an entry that names none, and one line of the analyst's input has four more words. One test read a key that only the view has. 39 rules were broken on purpose, one at a time: 36 were caught at once. Of the other three, one was a check that could never fail and is removed, and a test for each of the other two was made sharper.

The whole suite ran by module in three parts under `tests.leakcheck --no-skips`, once with the code and once more after the docs: 174 modules, 3,278 tests, all passed, none skipped. `ruff` finds nothing. The scenarios of `packs/bug` pass (32 of 32). After that only this paragraph was added, and `tests/test_generic.py` ran again.

Left open:

- No real agent, chat or tracker has run. The workers are `live = false`; the first live run should show whether the analyst keeps to the shape of `list.md`, and whether it reads a chat through the tools of the home.
- A list of fifteen bugs asks fifteen times what will count as reproduced, once per investigation, before the one card. Without an investigator that question could be left out for a list; that is the owner's call.
- A drafted report cannot be changed in words on the second card. Only the agreement of its investigation takes words.
- Two lists of the same chat that are split at the same time both read the same messages: the second finds nothing to read on from yet.
- A link to a thread and a link to its channel are two chats here. How far a chat was read is the analyst's own words (a time and a link), and nothing checks them.
- Pictures beside a markdown file are not opened. Attachments of a chat are links, which the analyst of the investigation opens only through `source_tools`.
- An issue link that holds no key of the form `ABC-12` counts as no issue: the bug gets a new bug report, which names the link as its source.
- The comment is the report's markdown, which `jira.comment` sends as plain paragraphs. Ticket 04 writes the comment of one investigation; the list should use the same text.
- "Try again" after a refusal whose outcome is not sure could make a second issue, as in ticket 01. The question says to look in the tracker first.
- An investigation that is parked holds its list until you resume or drop it. A list you drop leaves its investigations running.
- The table of severity words is short and English.
- Tickets 03 and 04 were built at the same time. What this one changed in shared files: in `hooks.py` the import line, one call in `look_after` and a section at the end; in `adapters/files.py` a section before `run` and two tasks in it; in `adapters/jobs.py` the folder and the prompt of a job without a commit; one `[[intake]]` at the end of `pack.toml`; one key at the end of `bug-analyst.toml`.
- That a home's own packs and config load unchanged, the homes' pack suites, CI and the pull request.
