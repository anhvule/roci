# 06: A change request adapts the plan, and a feature can start from existing documents

**What to build:** the owner or a worker changes a feature after its plan was approved. Spec: "Change requests".

- From the owner: words sent to the feature's goal past the first approval, and a board button that opens the same box. From a worker: a job result that says the ticket cannot be built as written.
- No new ticket starts. If a job is running, the owner chooses: let it finish, or pause it.
- The replan job gets the request, the documents and each ticket's state, rewrites the plan, the spec and the tickets not started, and reports the new list and the difference. Merged tickets are never rewritten. A ticket with an open pull request is left alone.
- The approval card shows what was added, changed and dropped, and offers: Approve, Approve and update Jira (only with Jira keys), Redo the open ticket (closes its pull request), Change, Drop the request.
- With Jira: one tap creates new issues and updates changed ones; a dropped ticket's issue gets a comment.
- Skip this ticket and Change the plan, from the failure ask of ticket 04, both enter this flow.
- The ticket cap counts tickets not yet merged.
- A change request adapts the documents: the sources are not read again and the feature is not grilled from the start.
- One grilling round: the replan job may return questions instead of a ticket list. They are asked as one several-part ask, and with the answers the replan job must finish. What is still open becomes an assumption in the plan, named on the approval card.
- A finished feature: words sent to a feature whose last ticket is merged start a new goal that takes over its documents, repo, Jira link and ticket states and links back to it. The replan can only add tickets, and the new goal waits for the repo's turn. A dropped or stopped feature is not reopened.
- Documents behind the code (spec: "When the documents are behind the code"): the check of ticket 03 also runs at every change request, at a reopening and at a start from existing documents, so changes made outside Roci are seen. "Built differently" is asked in the change request's one grilling round.
- Tokens (spec: "Roles, models and tokens"): at a change request or a reopening the scout looks only at what changed in the repo since the commit in its report, and at any new source the request names, and updates the report. The replan job decides from the report and does not explore.
- Starting from existing documents (spec: "Starting from existing documents"): two optional fields on the start form, a plan and a spec, as a file path or a link. The scout copies them into the document store and reports whether each is complete. Plan and spec: only the tickets are written and approved. Plan only: spec and tickets. Spec only: a plan is written from it without a grilling. Gaps in a document become the first grilling round. The owner's own files are never changed.

**Blocked by:** 04, 05

**Status:** ready-for-agent

- [ ] Scenario tests cover a change request in each state: during grilling of a later round (refused before the first approval), between tickets, while a dev job runs (finish, pause), with a pull request open (left alone, redo), after the last merge
- [ ] A worker-raised change request reaches the owner with the worker's reason
- [ ] Skip rewrites the tickets that were blocked by the skipped one, and the owner approves the difference
- [ ] Dropping the request resumes the build where it stopped
- [ ] A small change request reaches the approval card with no grilling; one with an open question asks exactly one round, then reaches the card
- [ ] A change request to a finished feature starts a goal that has the old documents, adds tickets only, and builds them
- [ ] A change request to a dropped or stopped feature is refused with a clear message
- [ ] Scenario tests cover a start from a plan and a spec, a plan only, a spec only, and an incomplete spec
- [ ] Scenario tests cover documents behind the code at a change request, at a reopening and at a start from existing documents, with each of the three kinds of difference
- [ ] A change request's scan covers only what changed since the last report; with nothing changed and no new source, no scout job runs
- [ ] The code is never changed back to match an older document
- [ ] Features started before this ticket, at any step, go on unchanged
- [ ] With Jira: new issues created, changed ones updated, dropped ones commented, in one tap, with no doubles on retry
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] A dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request
