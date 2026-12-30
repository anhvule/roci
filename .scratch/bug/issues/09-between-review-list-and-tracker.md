# 09: What tickets 03, 04 and 07 left between each other

**What to build:** Spec: "A release review", "A bug list", "The bug report". Tickets 03, 04 and 07 were built at the same time, each without the other two. Read their Answer sections first.

- **A review's band reaches the tracker.** One scenario from a release review to the bug report of one of its investigations: the band the review gave is the report's priority (or the first line of its text, as ticket 04 decided).
- **A bug that got worse gets a comment.** A later review of the same release finds a bug whose band is better than before and that has a bug report already (its investigation's link). It requests one `jira.comment` on that report with the new numbers as text, behind a tap, and starts no second investigation for it. Without the Jira pack the card says so and nothing is requested.
- **The reports of a bug list are made as those of one investigation.** A list's `jira.create` tickets carry `team`, `labels` and the evidence that passed the check, and its comments have the same text as the comment of one investigation. A list gives no band, so no priority.

**Blocked by:** 03, 04, 07

**Status:** resolved

- [x] Each line of the list above has a scenario in `packs/bug/tests`
- [x] No test of tickets 03, 04 and 07 is changed, except where this ticket replaces what it says
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [x] `BUILD-WORKFLOWS.md`, `README-dev.md` and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request

## Answer

**Built**, all of it in `packs/bug`: hooks, one step of the workflow `release-review`, tests and docs. The core and the Jira pack are not changed, and no config key is new.

- **A review's band reaches the tracker.** This worked already: ticket 03 hands the band down as the input `band`, which is the name ticket 04 reads. Nothing had shown the two together. The scenario `review_band_to_the_report` goes from a review to the bug reports of two of its investigations: P1 is in the table and becomes the priority, P2 is not and is the first line of the text.
- **A bug that got worse gets a comment.** A later review sets a bug apart when its band is better than in an earlier review and the investigation that a review started for it ended in a bug report. The review goes from `write` to the new wait step `comment`, requests one `jira.comment` on that report and waits for your tap. The bug has no question on the card, so no second investigation starts, and the ticks of the others are counted without it. The card lists it under "Worse than in an earlier review, with a bug report already", and after the tap says what became of the comment. Scenarios: `review_a_bug_got_worse`, and `review_got_worse_without_jira`, where the card says that no comment is posted and nothing is requested.
- **The reports of a bug list are made as those of one investigation.** A list's tickets carry `team`, `labels` and the evidence that passed the check. Its comment has the evidence too; its text was the same already, and a test now compares the two payloads for one bug. No priority is sent, also with `priorities` set. The second card names the files under each report. Scenario: `list_reports_as_one_investigation`.

**Decided here:**

- **How a later review finds the bug report.** An investigation that a review starts has the input `crashes` (the crash source's ids of its bug) and the link `review` of its release, the one the reviews share. So it is a peer of every later review, which reads its fact `bug`. For a crash with two such investigations the newest counts; for a merged bug, the report of its crash with the most users.
- **The comment waits before the card.** The review is held at `comment` until each comment is sent, declined or refused, then the card with the ticks follows. That way the card can say what became of the comment, and the review never ends with a tap still open. A comment that was declined or refused is not asked for again; the card has the tracker's words.
- **The text of the comment**: one line that names the release, the repo and the review, then the bug's line of the card: its numbers, where the band came from, the band it had and in which review, and the crash link.
- **The analyst's mark "covered" does not drop such a crash.** With a tool for the tracker the analyst of the later review finds the very bug report the first investigation made, and marks the crash as covered. That would drop it before it has a band, and nobody would hear that it got worse. The mark is set aside for a crash whose bug report the review knows; its other marks count as before.
- **A bug that no review ranked before gets no comment**, also when an investigation of it has a bug report: nothing says that it got worse.
- **A file the tracker did not take** (a list's upload that failed after the issue or the comment was made) is named in the summary. Before, the list went on to the summary without a word about it.
- **Names.** Every new name in `hooks.py` starts with `between`, in a part of its own at the end. The tick rule moved out of `review_rank` into `_between_tick`, because it is applied a second time when a bug leaves the ranked ones; `review_rank` returns what it did.

**Differs from the ticket or the spec:**

- **One thing more than the three lines: a drafted report of a list whose bug an open bug report covers is not ticked.** Ticket 04 ends such an investigation without creating anything when it has a parent, and wrote that a child of a list "creates nothing". But the list then put its report on the second card, ticked, and one tap would have made a second issue. It is now on that card without a tick, with the covering report named; you may still tick it. The issue the entry's own message links never counts as covering it.
- **Only the band counts as "worse".** The spec also names "three times the users". A bug with the same band is listed "as in an earlier review" as before, however its users grew. The fact `seen` keeps the users of each crash for that rule.
- **Whether the bug report is still open is not known.** The ticket takes the investigation's link as the bug report, and a hook reads no tracker. A report that was closed in the meantime gets the request too; the tap is where you decide.
- **The spec's "one tap"**: each comment has a tap of its own, because `jira.comment` always waits for one.
- No test that was there is changed. The suite of ticket 03 pins the card of a later review whose bug moved up without a bug report: it is asked about as before.

**Tests.** 4 scenarios (the pack has 56) and 36 tests in `tests/bug/test_between.py`. The scenarios and 31 of the tests were committed before the code: 22 tests and 3 scenarios failed because nothing was there, and 9 tests and the scenario of the band passed, which hold what worked already. The scenarios were written by hand and none was corrected. With the code 5 tests were added and one made sharper. 54 rules were broken on purpose, one at a time: 50 were noticed at once. For the other four a test was added each (an entry of `crashes` that is no text, another mark beside "covered" on the same crash, a tick of the clock while a comment waits for its tap, which report a merged bug takes). One check that could never fail was removed (the kind of the peer goal).

The whole suite ran under `tests.leakcheck --no-skips`, per test folder and the modules at the top of `tests` as one part, three at a time: 18 parts, 3,419 tests, which is every test one `discover` of `tests` finds; all passed, none was skipped and no leak was found. `ruff` finds nothing. The scenarios of `packs/bug` pass (56 of 56). After that only this ticket was written, and `tests/test_generic.py` and `ruff` ran again.

Left open:

- No real agent, crash source or tracker has run, as in the tickets before.
- **An investigation that an older core started is not found**: it has no `crashes` and no link. Its bug is asked about again in a later review, as before this ticket.
- An investigation that is still running, or that ended without a bug report (dropped, a comment on an issue, covered), gives the later review nothing: the bug is asked about again.
- "Three times the users", above. The owner's call whether a comment for the same band is wanted.
- A list has no new try for a file the tracker did not take; one investigation has ("Try again"). The summary names the file.
- The comment of a bug that got worse has no evidence attached and no link to the review's document.
- An approval that waits is not said again: the reminders cover questions only. A review at `comment` waits for the tap, as an investigation at `publish` does.
- A covered report on the list's second card offers "Create" only, not a comment on the covering report, as the card of one investigation does.
- Tickets 02 and 06 were built at the same time. What this one changed in shared files: in `hooks.py` a part of its own at the end and single lines in `reports_card`, `publish_list`, `_summary_text`, `review_rank` (its last four lines are now one call), `review_text`, `_review_ranked`, `review_after_write` and `_review_child`; in `workflows/release-review.toml` the step `comment`, one entry in the `moves` of `write` and two lines of the comment at the top.
- That a home's own packs and config load unchanged, the homes' pack suites, CI and the pull request.
