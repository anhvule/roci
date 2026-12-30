# 08: `jira.create` and `jira.comment` can attach files

**What to build:** an optional `attachments` on the two effects of the built-in Jira pack. Spec: "Jira (core)". Split from ticket 04 so it can be built before the `bug` pack exists; it touches `packs/jira` and its docs only.

- `attachments`: a list of file paths, on `jira.create` (per ticket of `tickets`, and at the top for one ticket) and on `jira.comment`. Each file is uploaded to the issue after it is created, or with the comment.
- A payload without `attachments` is sent exactly as today.
- The approval card (`describe`) names each file and its size. A path that does not exist, or is not a file, is refused before anything is sent, with the path in the message.
- A refused upload does not undo the issue or the comment: the result names what was created and which file failed, and a retry uploads only what is missing.
- Nothing is read from a path outside what the payload names; no file's content is logged.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] The Jira adapter's tests, with Jira faked, cover: an upload on create, on comment, several files, a missing path, a refused upload and its retry, and a payload without attachments sent as before
- [x] The card shows each file's name and size
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [x] `BUILD-WORKFLOWS.md`, `README-dev.md` ("The Jira pack") and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request

## Answer

`attachments` is a list of full file paths, on each ticket of `jira.create` (or at the top for one ticket) and on `jira.comment`. All of it is in `packs/jira/adapters/jira.py`; the core is not changed.

**Order.** All issues of an effect are created first, then the files are uploaded, each to its own issue. A comment is posted first, then its files go to the issue.

**What is refused before anything is sent**, with the path in the message and on the card: no file at the path, a folder, a relative path, a file that may not be read, a symbolic link (it could lead to a file nobody named), and a name with a quote, a backslash or a control character. `attachments` beside `tickets` is refused too, because it would be dropped without a word.

**A failed upload** undoes nothing and holds no other file back. The effect fails; its result has what was made and `not_attached: [{ticket, file}]`, the error says why for each file.

- After a 429, a 5xx or a network error the effect worker tries again by itself. The new try reads the result of the last one, creates nothing again, and looks which files the issue has (same name and size) before it uploads. So a file whose answer was lost is not sent twice.
- After any other refusal (too big, not allowed) it is not tried again by itself.

**Not in the ticket:** the core has no way to repeat a failed effect, so a workflow has to request a new one, and that would have created the issue or the comment again. A new request may now carry the failed one's result in its payload (`{**payload, **result["result"]}`): `created` or `comment` say what is there, and only missing files go up. Its card says so. Both keys are read only when the payload has attachments. `find_existing` works with attachments as well.

**Tests.** `tests/jira/test_attachments.py`, 16 tests on a fake Jira that reads the uploads; 15 were committed before the code: 14 failed, and the one that holds what is sent without attachments passed. One of them was corrected with the code (its two cases shared one list of answers). No existing test is changed. 21 branches were broken on purpose, one at a time; two were not noticed at first (a relative path that exists, two files of one name and size), and a check for each was added.

The suite ran under `tests.leakcheck` in 17 parts, three at a time: 3,162 tests, all passed. The parts changed after that (`tests/jira`, now 70 tests, and the modules at the top of `tests`, with `test_generic`) ran again with `--no-skips` and passed. `ruff` finds nothing. The scenarios of `packs/jira` pass (4 of 4).

Left open:

- The card shows the sizes at the time it was made. A file that is changed between the card and the tap is uploaded as it is then.
- A file is read into memory as a whole, and an upload may take 120 s, in which no other effect is sent. Jira's own size limit is not asked for beforehand.
- A file is recognised by name and size. When a retried comment has a file of the same name and size as one that was on the issue before, it is not uploaded.
- The comment's text does not show or link the files; they are on the issue. The screenshots of a bug report are not shown inside its description either.
- Ticket 04 has to put the failed result into its second request, in the pack's hook.
- No upload was made to a real Jira.
- That a home's own packs and config load unchanged: only the built-in packs were run here. The homes' pack suites, CI and the pull request.
