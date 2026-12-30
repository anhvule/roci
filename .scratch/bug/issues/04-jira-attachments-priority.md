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

**Status:** ready-for-agent

- [ ] Without `priorities` the priority field is left alone and the band is a line of the text
- [ ] Scenario tests in `packs/bug/tests` cover what the list above names
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] `BUILD-WORKFLOWS.md`, `README-dev.md` and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request
