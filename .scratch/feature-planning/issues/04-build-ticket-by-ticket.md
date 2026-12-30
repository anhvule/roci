# 04: An approved feature is built one ticket at a time

**What to build:** after the second approval Roci builds each ticket as one pull request and waits for its merge. Spec: "Building one ticket", "One feature building per repo".

- The turn step: one feature builds per repo; the oldest waiting goes first.
- The build loop over the ticket list in blocking order: a dev job in a fresh worktree under the home's state folder (test-first, the repo's check command passes, a draft pull request), a review job that passes it or sends it back once, the pull request marked ready and a card with its link, then a wait for merged or closed.
- A trigger in the pack polls the open pull requests of building features through the code host's command line and emits the merged and closed events the board already knows; a config key turns it off.
- Merged: the worktree is removed, the next ticket starts from the new default branch. After the last one the owner is told and the goal is done.
- Two failures of a ticket, or a pull request closed unmerged: the goal asks Retry, Skip this ticket, Change the plan, Stop. In this ticket Skip and Change the plan park the goal with a note; ticket 06 gives them their flow.
- Tokens (spec: "Roles, models and tokens"): the dev job gets its ticket, the spec and the scout's report, not the sources. The dev and reviewer roles take their model from the pack's config like the others. The reviewer gets one diff and one ticket. The board's page of a feature shows usage per role from the quota ledger.
- The builder is the home's choice (spec section of that name): with a goal kind of the home named in the config, the feature starts one goal of that kind per ticket with the mapped inputs (the ticket's id, title, repo, file path) and follows its state. Done is delivered and reports the pull request; parked or dropped puts the failure ask with the builder's reason. The pack's dev and review jobs do not run, and nothing inside the build (review, verification, the watch for red checks, limits, questions) is copied here. After delivery the feature waits for the merge. Roci marks nothing ready for such a builder.
- A builder that reads Jira (spec: "Publishing tickets"): when a ticket's turn comes, Roci updates its Jira issue with the ready marker from the config and the owner as assignee, with no tap, and then starts the builder's goal with the ticket's key. No ticket carries the marker before its turn.
- No lock on the repo: each ticket starts from the default branch as it is then.
- The board shows which ticket the feature is on, out of how many.
- Roci requests no merge.

**Blocked by:** 03, 05

**Status:** ready-for-agent

- [ ] Scenario tests cover: three tickets through to done; a review sent back once; a dev job failing twice and Retry and Stop; a pull request closed unmerged; two features in one repo taking turns; two features in two repos building together
- [ ] The trigger's tests fake the command line: merged, closed, still open, the command failing
- [ ] No worktree is left after a merge, a stop or a drop
- [ ] The dev and review jobs are not given the sources; a set model for either role is used
- [ ] A finished feature's page shows usage per role
- [ ] Scenario tests with a stand-in build workflow named in the config: the dev and review jobs do not run; each ticket's goal gets the mapped inputs; done, parked and dropped are followed; the merge is waited on after delivery
- [ ] With a builder that reads Jira: each ticket gets the marker at its turn and not before; the update is a dry run when the effect is not live, and the feature then parks with that reason
- [ ] With no builder named, the pack's own dev and review jobs build as before
- [ ] The owner's own checkout of the repo is never changed
- [ ] The rehearsal test of ticket 03 is extended to a finished feature with a fake code host
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] A dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request
