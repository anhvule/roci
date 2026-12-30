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

**Status:** resolved

- [x] Scenario tests cover: three tickets through to done; a review sent back once; a dev job failing twice and Retry and Stop; a pull request closed unmerged; two features in one repo taking turns; two features in two repos building together
- [x] The trigger's tests fake the command line: merged, closed, still open, the command failing
- [x] No worktree is left after a merge, a stop or a drop
- [x] The dev and review jobs are not given the sources; a set model for either role is used
- [x] A finished feature's page shows usage per role
- [x] Scenario tests with a stand-in build workflow named in the config: the dev and review jobs do not run; each ticket's goal gets the mapped inputs; done, parked and dropped are followed; the merge is waited on after delivery
- [x] With a builder that reads Jira: each ticket gets the marker at its turn and not before; the update is a dry run when the effect is not live, and the feature then parks with that reason
- [x] With no builder named, the pack's own dev and review jobs build as before
- [x] The owner's own checkout of the repo is never changed
- [x] The rehearsal test of ticket 03 is extended to a finished feature with a fake code host
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [x] A dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request

## Answer

After the second approval a feature builds its tickets one by one, each as one pull request the owner merges. The goal is done when the last one is merged. Without a `builder` in the config the pack's own dev and reviewer build; with one, each ticket becomes a goal of that kind.

**Decided**

- The steps are `turn`, `build`, `review`, `ready`, `merge`, `stuck` and `aside`, and for a builder of the home `hand`, `mark` and `outside`. One function (`_next`) picks what comes next, after a merge and after a retry.
- One feature builds per repo. The features of a repo find each other through a link with the repo's name. A parked feature keeps its turn, so that two half-built features never mix in one repo; dropping it frees the repo.
- A failure is a failed or lost job, a dev job that names no pull request, or a review that says neither yes nor what is wrong. The first is tried again at the same step, the second asks. After Retry a ticket has two tries again.
- The review sends a pull request back once. A second review that does not pass asks the owner, with the findings.
- A pull request closed without a merge asks too. Retry starts a new branch and a new pull request. If the closed one was merged after all, Retry sees that and goes on.
- The dev's worktree is under the state folder and is used again for the second try. It is removed when the ticket is merged, or the feature is done or dropped. Its local branch goes with it only when the remote has the commits.
- The dev may run any command except `gh pr merge` and `gh pr ready`, and has no connectors and none of the owner's own settings. The skills of the config stay with the planning roles: the spec names them for grilling, spec and tickets, and they would bring the owner's settings along.
- The reviewer gets the change as one file and the ticket. It may open files of the worktree, and cannot search.
- Before a pull request is marked ready, the script checks that it is the one of this ticket's branch.
- For a builder of the home, nothing inside the build is copied here. Done needs a pull request in that goal's links; parked and dropped ask with its reason. Retry waits for a builder that works again, takes one that has delivered, and drops a parked one before it starts a new one.
- The marker for a builder that reads Jira is written when the ticket's turn comes, with the whole text of the issue, and the builder starts only after Jira has it. Not live or refused: the feature parks with that reason.

**What the core got, all of it optional**

- The command `SetLink` (event `goal.link`): a goal could get a link only at its start or from a job's output.
- `usage.roles` in `GET /v1/goals/<id>`, shown on the goal's page.
- The fact `progress`, one line of text: shown on the board, and in the last message in place of the last job's summary, which said "The pull request is ready" for a finished feature.

**What differs from the spec**

- The spec thought of telling the dev its worktree in the prompt. A worker adapter can choose the folder by now, so the job starts in it.

**How it was shown**

- Four new scenarios, and tests of the hooks with two and three features at once, of a stand-in builder with and without Jira, of the worktrees with a real git, and of the trigger with its command line faked.
- The rehearsal goes from the form to the last merge on a running instance: two tickets, one sent back by the review, a bare repo as the remote and a fake `gh` that knows no merge.
- All 2,826 tests pass with the leak check, none skipped, and ruff finds nothing.
- 32 deliberate breakages: 30 were caught. One showed a missing test (a feature parked while it waits is passed over), which is there now; one showed a check that was not needed, which is gone.
- Older scenarios that ended with the second approval now go on to the first build. That is the change this ticket asks for.

**For ticket 06**

- Skip this ticket and Change the plan lead to the step `aside`, which only parks. The option is in the newest answer of `stuck`.
- `tickets[].state` is `open`, `merged` or `closed`, and `tickets[].pr` the address. `build.at` is the step a retry goes to.

**Left open**

- No real agent, code host or builder was tried. A first run should check that the dev can push and that `gh` is logged in on the machines of the runner and the core.
- The dev's limits are rules on a command's words. An agent that wants to merge can find another way (`gh api`), so the default branch should be protected.
- Worktrees are swept on the core's machine every minute. On another machine that happens only when the next dev job starts there. The path of the ticket's file for a builder of the home is right only on the core's machine.
- Dropping a feature does not drop the goal of a builder that is still at work, and Stop leaves an open pull request open.
- When a parked builder is resumed and finishes, the question stays until the owner taps Retry, which then takes its pull request.
- What a builder of the home uses is counted on its own goals, not on the feature's page.
- Resuming a parked feature goes through the manager agent, as for every workflow. It may go to `turn`; it is not forced to.
- A build of more than an hour needs `[runner.headless] timeout_s`.
- The pack suites of the homes, CI and the pull request were not done here, so those boxes are not ticked. Neither is the box about the homes' packs and config: the packs in this repo load as before, those of the homes were not tried.
