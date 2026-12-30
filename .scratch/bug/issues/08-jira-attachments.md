# 08: `jira.create` and `jira.comment` can attach files

**What to build:** an optional `attachments` on the two effects of the built-in Jira pack. Spec: "Jira (core)". Split from ticket 04 so it can be built before the `bug` pack exists; it touches `packs/jira` and its docs only.

- `attachments`: a list of file paths, on `jira.create` (per ticket of `tickets`, and at the top for one ticket) and on `jira.comment`. Each file is uploaded to the issue after it is created, or with the comment.
- A payload without `attachments` is sent exactly as today.
- The approval card (`describe`) names each file and its size. A path that does not exist, or is not a file, is refused before anything is sent, with the path in the message.
- A refused upload does not undo the issue or the comment: the result names what was created and which file failed, and a retry uploads only what is missing.
- Nothing is read from a path outside what the payload names; no file's content is logged.

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] The Jira adapter's tests, with Jira faked, cover: an upload on create, on comment, several files, a missing path, a refused upload and its retry, and a payload without attachments sent as before
- [ ] The card shows each file's name and size
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] `BUILD-WORKFLOWS.md`, `README-dev.md` ("The Jira pack") and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request
