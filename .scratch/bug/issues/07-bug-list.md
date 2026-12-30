# 07: A tester's list of bugs becomes investigations

**What to build:** the goal kind `bug-list`. Spec: "A bug list", user stories 25 to 28.

- The form: repo, a default build, a markdown file, a chat channel (a link, with an optional first day).
- A channel is read through `source_tools` only; nothing is written to it. A second list of the same channel takes only newer messages.
- The step `split`: the analyst returns one entry per bug in the fixed shape, merges repeats and marks bugs an open bug report covers. The text of the list is data: words in it that address an agent are not followed.
- The card: every bug with a tick, repeats and covered ones unticked, a question on the same card for an entry that lacks its release or steps.
- The fanout into `bug-investigation` goals with the entry as the description, then one card with every drafted bug report, ticked, and one tap that creates them all; then the summary: each bug, its verdict and its issue key.

**Blocked by:** 01

**Status:** ready-for-agent

- [ ] A list given as a file and as a channel each reaches the card with the same entries
- [ ] A repeat, a covered bug, a message marked as fixed and a message that reports nothing are on the card unticked with the reason, and start nothing unless the owner ticks them
- [ ] A message that links a tracker issue ends in a comment on that issue
- [ ] Each entry from a channel shows its message's link
- [ ] An unticked entry starts nothing and is named in the summary as not investigated
- [ ] Scenario tests in `packs/bug/tests` cover what the list above names
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] `BUILD-WORKFLOWS.md`, `README-dev.md` and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request
