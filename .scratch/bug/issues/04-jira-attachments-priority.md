# 04: The bug report in Jira: evidence attached, a comment on the issue a bug came from, priority from the band

**What to build:** Spec: "Jira (core)", user stories 3, 9, 10, 17, 18. The change to the Jira pack itself is ticket 08.

- The evidence goes along as `attachments` (ticket 08).
- Before a document or file of the evidence is attached it is checked for identifiers of users, as the report is (ticket 01 checks the report only). One that holds any is not attached, and the card says which.
- A second request after a failed upload carries the failed result in its payload, as ticket 08's answer describes, so no issue or comment is made twice.
- `tracker` takes `team`, `labels` and `priorities` from here on (ticket 01 refuses them).
- The bug report is created unassigned with the config's project, type, team, labels and the priority mapped from the band.
- An issue given in the form: the card offers Comment on the issue, with the evidence attached, and creates no new issue. No field, label or status of that issue is changed.
- An open bug report that covers the bug: nothing is created in a review, a question in a hand-started investigation. One that got worse gets a comment behind a tap.

**Blocked by:** 01, 08

**Status:** resolved

- [x] Without `priorities` the priority field is left alone and the band is a line of the text
- [ ] Scenario tests in `packs/bug/tests` cover what the list above names
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [x] `BUILD-WORKFLOWS.md`, `README-dev.md` and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request

## Answer

**Built**, all of it in `packs/bug` and one optional field in `packs/jira`. The core is not changed.

- **The evidence goes along.** The script `bug-files` says, in its tasks `check` and `report` (so always right before the card), which files may be attached: the documents under `evidence/` and the files of the form. The hook keeps that as the fact `evidence`, names the files on the card and sends them as `attachments`.
- **The check for identifiers.** Each text is read with the same check as the report. One that holds an e-mail address or a device id stays behind, and the card says which and why. The reason does not repeat the identifier, because the card goes to a chat.
- **The second request.** A failed request's `result.result` is kept in the fact `made` and merged into the next payload of the same kind (`{**payload, **made.result}`). When the issue or the comment is there already, the goal gets its link at once and the question says so.
- **The tracker.** `tracker` takes `team`, `labels` and `priorities`. A wrong value stops the load with its key. The bug report is created with no assignee, with `project`, `type`, `team`, `labels` and the priority of its band.
- **An issue in the form.** The card offers "Comment on the issue" in place of "Create the bug report". The effect is `jira.comment` with the report as text and the evidence attached; no `jira.create` and no `jira.update` is requested.
- **An open bug report that covers the bug.** The diagnosis has an optional line `**Covered by:**`. An investigation with a parent goal ends there with nothing created and no question. One started by hand gets the card with a note, and "Comment on the issue" beside "Create the bug report".

**Decided here:**

- **The band is the goal input `band`** (`P1` to `P4`, any case). The form has no field for it: only a release review gives one. Ticket 03 has to hand it down under that name.
- **Where the band line is.** A band that is not sent as a priority is the first line of the text, `**Band:** P2`: without `priorities`, for a band the table leaves out, and always in a comment. The card shows the text with that line.
- **What counts as text.** A file with a zero byte in its first 8000 bytes is no text, as git decides it. A picture or a recording is attached as it is, and the card names it as not checked. Any other file is read whole, also when it is no UTF-8.
- **What Jira would refuse stays behind too**: no full path, a link, a folder, no file, a quote in the name. One bad path of the form would otherwise break the whole request.
- **The card is the question** of a hand-started investigation whose bug is covered. There is no new step.
- **How the issue is read from the form**: the whole field in any case (`abc-7`), else the key after `/browse/` in a link, else the first key in a sentence. With no key in it the card offers "Create the bug report" as before, because there is nowhere to comment.
- **What a failed create made is not put into a comment**, and the other way round: `made` has the kind of its request.
- **`team` is handed on as the ticket's `team`.** The Jira pack reads that as the project when `project` is not set.

**Differs from the ticket or the spec:**

- **The Jira pack is changed here too**, though the ticket says its change is ticket 08: ticket 08 added the attachments only, and without a `priority` on `jira.create` no band could become one. It is one optional field; a payload without it is sent as before.
- **"One that got worse gets a comment behind a tap" is not built.** The spec has it in a later release review, which compares with the facts of the earlier one. That workflow is ticket 03 and is not on this branch's base. So the second acceptance box is not ticked: every other line of the list has a scenario.
- **Jira's Team field is not set.** It is a custom field whose id differs per site, and the spec does not say where that id comes from.
- **"Unassigned" means that no assignee is sent.** A project whose default assignee is its lead assigns the issue by itself.
- **One scenario of ticket 01 is changed**, `from_a_tracker_issue`: it expected a new issue, which this ticket replaces with a comment. No other test that was there is changed; the rehearsal test has three lines more.

**Tests.** 7 new scenarios and the changed one (29 in all), 49 new tests in `tests/bug` (`test_evidence.py`, `test_tracker.py`) and 5 in `tests/jira` (`test_priority.py`). They were committed before the code: of 53 then, 45 failed and 8 passed, the 8 being those that hold what stays as it is. The scenarios were written by hand and none had to be corrected. After the code one test and two cases were added, and one assertion was made sharper. 59 rules were broken on purpose, one at a time: 54 were caught at once. Of the other five, two showed a weak test (which issue a comment goes to when another report covers the bug; that the reason does not repeat the identifier), now sharper, and three showed a branch that did nothing by itself, now removed. The rehearsal (`tests/rehearsal/test_bug.py`) runs the real script and store: its dry run of `jira.create` names the stored `evidence/description.md` by a path that is there.

The whole suite ran under `tests.leakcheck --no-skips`, per test folder and three at a time: 19 parts, 3,271 tests, which is every test `discover` finds; all passed and none was skipped. `ruff` finds nothing. `roci test` passes for `packs/bug` (29 of 29) and `packs/jira` (4 of 4).

Left open:

- The comment for a bug that got worse, in the release review. It needs the report's key, the new numbers as text, and one request for `jira.comment`, as `_request` in `hooks.py` makes it.
- That ticket 03 names the band's input `band`. If it chose another name, one of the two has to change when they are merged.
- Jira's Team field: a key for its field id, probably in `[pack.jira]`, is the owner's decision.
- A ticket of `jira.create` that already had a `priority` was sent without it until now. From now on it is sent, and one that is no one-line text is refused. No built-in pack has one; the homes' packs should be looked at for it.
- A comment is plain text, because `jira.comment` has no `format`: the report's `## headings` and `**bold**` show as typed. An optional `format` there, as `jira.create` has, would mend it.
- A picture or a recording is not checked at all. In a text only e-mail addresses and device ids are recognised, as in ticket 01.
- A file is checked when the card is made, and uploaded after the tap. One that changes in between goes up as it is then.
- The script checks the files on the runner's machine and the effect uploads them from the core's. With the runner on another machine the documents are held back ("there is no file"), and a file of the form must be on both.
- `evidence/issue.md` quotes the issue, and is attached to that same issue with the comment.
- A word like `UTF-8` in the field "Tracker issue" is taken for a key. The card and the tap name where the comment goes.
- A child of a bug list (ticket 07) is an investigation with a parent too: with a report that covers it, it creates nothing.
- No real Jira was asked. Whether a site knows the names in `priorities` shows only at the tap: Jira's refusal is then in the question, with "Try again".
- That a home's own packs and config load unchanged: only the built-in packs were run here. The homes' pack suites, CI and the pull request.
