# 05: Jira: the video attached, priority from the band, a comment when a bug got worse

**What to build:** Spec: "Jira (core)", user stories 12, 13, 14, 21, 22. This ticket changes the built-in Jira pack.

- An optional `attachments` list on `jira.create` and `jira.comment`. The card names each file and its size. A payload without it is sent as before.
- The bug report is created unassigned with the config's project, type, team, labels and the priority mapped from the band.
- An issue given in the form gets a comment with the video instead of a new issue.
- An open bug report that covers the bug: nothing is created in a review, a question in a hand-started investigation. One that got worse gets a comment behind a tap.

**Blocked by:** 03

**Status:** ready-for-agent

- [ ] The Jira adapter's tests cover an upload, a refused upload and a payload without attachments
- [ ] Without `priorities` the priority field is left alone and the band is a line of the text
- [ ] Scenario tests in `packs/bug/tests` cover what the list above names
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] `BUILD-WORKFLOWS.md`, `README-dev.md` and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request
