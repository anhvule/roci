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

**Status:** resolved

- [x] Scenario tests cover a change request in each state: during grilling of a later round (refused before the first approval), between tickets, while a dev job runs (finish, pause), with a pull request open (left alone, redo), after the last merge
- [x] A worker-raised change request reaches the owner with the worker's reason
- [x] Skip rewrites the tickets that were blocked by the skipped one, and the owner approves the difference
- [x] Dropping the request resumes the build where it stopped
- [x] A small change request reaches the approval card with no grilling; one with an open question asks exactly one round, then reaches the card
- [x] A change request to a finished feature starts a goal that has the old documents, adds tickets only, and builds them
- [x] A change request to a dropped or stopped feature is refused with a clear message
- [x] Scenario tests cover a start from a plan and a spec, a plan only, a spec only, and an incomplete spec
- [x] Scenario tests cover documents behind the code at a change request, at a reopening and at a start from existing documents, with each of the three kinds of difference
- [x] A change request's scan covers only what changed since the last report; with nothing changed and no new source, no scout job runs
- [x] The code is never changed back to match an older document
- [x] Features started before this ticket, at any step, go on unchanged
- [x] With Jira: new issues created, changed ones updated, dropped ones commented, in one tap, with no doubles on retry
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [x] A dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request

## Answer

From the first approval on the owner can write to a feature what should be different, and a dev that cannot build its ticket can do the same. The documents and the open tickets are changed after one approval, and the build goes on. A feature can also start from the owner's own plan or spec.

**Decided**

- The owner's words always go to the workflow, never into an agent's session. What becomes of them depends on where the feature is: refused before the first approval, given to the writer while the tickets are written, taken as the answer while an approval or a "stuck" question is open, and a change request after that.
- While an agent is at work the owner is asked: let it finish, or pause it. It goes on until the answer comes. "Finish" means until the ticket's pull request is the owner's to merge. More messages before the answer add to the same request, with one question.
- A paused ticket keeps its branch, also when its text changes. A new branch is made only when it is built again or when its pull request was already the owner's.
- The replan job writes drafts, and the approval makes them the documents. So dropping a request has nothing to undo, and "Redo the open ticket" closes the pull request only after the approval. If that pull request was merged meanwhile, the request starts again: merged work stays.
- A ticket the replan job calls unchanged must be unchanged, and a new or changed one needs its draft. Otherwise the report goes back to it.
- Differences that a dropped request had settled are open again for the next one, because no document names them yet.
- "Skip this ticket" and "Change the plan" start a change request. When it is dropped, the feature is back at the question.
- A finished feature stays done. Words to it start a new goal with its documents, which waits for the repo's turn. While that goal is at work, words to the old one are refused with its number. Dropped features, and done ones with tickets that were not merged, are refused.
- With Jira: one tap creates what is new. Changed titles and texts and the comments on dropped tickets follow by themselves, or the approval is the tap when nothing is new. A declined tap leads back to the card. After a failure only what is left is sent.
- An issue belongs to the ticket's id. A ticket that was rewritten after its issue was made keeps the issue, which gets the new title and text (the note from 05).
- A ticket that a builder reading Jira has already is not rewritten. It can be left as it is or dropped.
- The owner's own spec is compared with the code too (the note from 03): the scout does it while it copies the documents.

**What the core got, all of it optional**

- The workflow key `said` with the event `goal.said`, `offer` on an `ask` step, `step` and `facts` on `CreateGoal` and `goal.created`.
- `title` and `comment` on `jira.update`, and `roci doc list|get --goal`.
- The goal's page has the box, or says why it takes no words now.
- The board looked for a workflow's main path by trying every way through it. With the steps of this ticket the page of a feature hung. It now finds the same path at once.

**How it was shown**

- 19 new scenarios, one for each state, start and kind of difference in the list above, and tests of the hooks, the script with a real git, the board in a browser, and the core.
- The rehearsal on a running instance: a start from the owner's own plan and spec, a change while a pull request waits, and one after the last merge.
- Older features: each of the 25 scenarios from before this ticket was started with the old core and pack, and switched to this version after each of its events, 585 times in all. Each ended at the same step with the same jobs, questions and messages. Only the pack's own notes about Jira differ.
- 52 deliberate breakages: 42 were caught at once. Nine showed missing tests, which are there now. One showed a check that was not needed, which is gone.
- All 2,996 tests pass with the leak check, none skipped, and ruff finds nothing.

**Left open**

- No real agent, Jira or code host was tried. A first run should check that the replanner keeps the text of tickets it does not change.
- A change to a Jira issue, with its comment, is sent without a tap of its own: the approval on the card is the yes. That is what the ticket asks for, but it is the first comment Roci posts without one.
- A new source is found only when the owner names it as a link or a file path. (Corrected after the review: before, links and paths in a dev's reason and in a ticket's title counted too.)
- Pausing a builder of the home parks its goal. An agent of that goal that is running is not stopped.
- Roci closes no Jira issue: that of a dropped ticket gets a comment and stays open.
- A feature that an older version had put aside after Skip or Change stays parked until the owner writes to it or resumes it.
- The pack suites of the homes, CI and the pull request were not done here, so those boxes are not ticked. The packs in this repo load as before; those of the homes were not tried.

### After the review

A review found ten things on this branch. Each has a test that failed first, and is fixed:

1. An older "Pause it" no longer answers a later question. The feature notes which question it waits for (fact `busy`), and only that one counts, once it is answered.
2. Only the owner's own words open a source. A request keeps them apart (`own`) from what a dev or Roci wrote. The claim above that the scout finds sources "in the owner's words" was wrong before this.
3. A commit is taken from a report only when it is a hex id. Every git call of the pack that gets a revision or a branch from a fact or an input has `--end-of-options` before it, which also covers features that have another text there already.
4. When several messages wait, the core evaluates the goal once for each, in order. That is in the core and not in the hook, because the first message may move the goal, and the next one has to be read at the step it is at then. It also holds for messages that came during a pause.
5. A second quick message to a finished feature goes into the new goal's request. With 4 the hook sees that goal; no fixed key was needed, and after a dropped request the feature can still be taken up again.
6. `roci doc --goal` reads only the parent of the job's goal, for `list` and `get`.
7. The change card and the card of the second approval name the issues that get a new title and text, and those a comment is posted on, with its words. The button of the second approval says "Approve and update Jira" then. It is an option of its own (`update`), because a label cannot change; `jira` is there as before.
8. Words taken just before the last merge was seen are words to the finished feature: they start the new goal.
9. The step `jira` has a timer and looks again every minute, as `mark` does. A feature that waits there already goes on too.
10. An answer when no question is open is refused, with the advice to write again. A `take` hook that fails refuses the words and is logged, so the goal's page and Telegram go on.

The review's probes were run again on this version. The check with the 25 older scenarios was repeated: each still ends at the same step with the same jobs, questions and messages.

All 3,014 tests pass with the leak check, none skipped, and ruff finds nothing.

A second review looked at these fixes and found two gaps, each fixed with a test that failed first:

- The card of the second approval also names the issues a comment is posted on when no ticket of the new list has an issue. Before, a second rewrite left that line out.
- Words taken just before a feature is dropped are answered: a dropped feature is not taken up again. Before, nobody was told.
