# 07: After the pull request, limits and the end check (phase 2)

**What to build:** what keeps a feature moving and bounded once its pull requests are open. Spec: "After the pull request", "Limits and reminders", "The end check". Phase 2: tickets 01 to 06 deliver a feature from the form to its last merge without this.

- The pull request watcher also reports a review that asks for changes or leaves comments, failed checks, and a conflict with the base. On each, the pack's own builder is resumed on the same ticket and pull request with what happened and its kind: review, checks or conflict. An outside builder watches its own pull requests, so none of this runs for it. An approving review resumes nothing. A change that would alter what the ticket does is raised as a change request.
- Rounds: with the pack's own builder, at most 5 builder runs per ticket (a config key), then the failure ask. An outside builder keeps its own limits.
- Spend: an optional limit per feature from the quota ledger; when reached the feature parks and asks: raise the limit, or stop.
- Reminders: an ask or a pull request waiting on the owner is repeated after 1 day and 3 days (config keys). No timer answers or drops anything.
- The turn: after 7 days of waiting on the owner (a config key), with another feature waiting for the repo, the owner is asked: keep the turn, or let the next one go. No answer keeps it.
- The end check: after the last merge the scout reads the default branch against the spec's user stories and the design sources, a decider lists each story as met, partly met or not met, and the finish message carries the list with "Raise as a change request" when anything is not met.

**Blocked by:** 04, 06

**Status:** resolved

- [x] Scenario tests cover a resume of each kind with the pack's builder, and that nothing is resumed for an outside builder; an approving review; a change the builder refuses and raises
- [x] The round limit and the spend limit each park the feature with the right ask; raising the spend limit resumes it
- [x] Each reminder is sent once; an answered ask sends none
- [x] The turn question: keep, let go, and no answer; the feature let go resumes its build after the other's turn
- [x] The end check with every story met and with a gap; the gap opens a change request only on the owner's tap
- [x] The watcher's tests fake the command line for comments, failed checks and a conflict
- [x] Features started before this ticket go on unchanged; every new config key has the default above
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [x] A dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request

## Answer

**What was decided**

- The watcher says what is there now, not what is new. It writes the reviews, failed checks and conflict it finds into the fact `pr.found`, and the feature remembers the ids of what its dev came back for. A review that stays on the pull request brings the dev back once; a check that fails on a new commit is new. An event that comes twice, late, or together with a merge changes nothing.
- A review counts only from the owner, a member of the organisation or a collaborator of the repo (not each of them may write to it). Anyone may review a public pull request, and those words would start an agent. An approval settles what its author asked for before.
- The text of a review or a check is data. It goes into the prompts of the dev and the reviewer, never into a command, and never counts as the owner's words, so no link or path in it is opened as a source.
- A change the dev does not make starts a change request. What the dev did besides is reviewed first when you drop the request.
- When the owner merges or closes the pull request while the dev is back at it, the dev is stopped. Merged goes on with the next ticket, closed asks as before.
- The runs of a ticket are counted from its jobs, so nothing can miss one. Retry at the limit allows as many again; without that the button would do nothing. The same holds after the owner approved that the ticket is built again.
- The spend limit is in US dollars, the unit of the usage ledger. It is checked before an agent starts, in every phase of the feature. Raising adds the amount in the config again, as often as needed to be above what was used.
- A feature that lets its turn go stays at the question or the pull request it waits at. When it goes on, it waits for its turn first.
- The turn is free from the last merge on: the end check needs only a copy of the default branch.
- The end check has a role of its own, `checker`. When the check fails, or the spend limit is reached there, the feature is done and says that it was not checked. Its tickets are merged, and nothing should wait for a check.
- What is not met is asked with "Raise as a change request" and "Finish". The texts of such a request are not the owner's words.
- Only a feature that starts with this version gets any of this. It gets the fact `watched` before its first job. An older one has none and goes on as it did, to its last merge.

**What differs from the ticket**

- "The feature parks and asks": it waits at a question, as at every other one. The state `parked` would keep it from being looked at, and so from being reminded.
- A plain comment in the conversation of the pull request starts nothing; only a review does. There anyone can write, bots too.
- With everything met there is no extra message: the list is in the message that says the feature is done.

**In the core, all optional**

- The workflow key `always`, a hook called at every step, and `GoalView.spent`.

**How it was shown**

- 10 new scenarios (each kind, an approval, a refused change, the round limit, the reminders, the end check with a gap and what the owner taps), and tests of the hooks, the watcher with its command line faked, the prompts and the core. The spend limit and the question about the turn are tested with the simulator in `tests/feature/test_after.py`, not as scenario files: a scenario file has no usage ledger and only one feature.
- The rehearsal on a running instance: a review brings the dev back, one by a stranger does not, and the end check reads what was merged.
- Older features: each of the 44 scenarios from before this ticket was started with the old core and pack, and switched to this version after each of its events, 1,156 times in all. All go on with the same steps and commands. One differs where it should: a new feature that this version starts from a finished one has the end check.
- 30 deliberate breakages: 24 were caught at once. Five showed missing tests, which are there now. One changes nothing, because the core drops a repeated message by its key.
- All 3,098 tests pass with the leak check, none skipped, run as 169 modules in five processes at a time. Ruff finds nothing.

**Left open**

- No real agent and no real code host was tried. A first run should check that `gh pr view` gives the reviews and checks as expected for a repo with branch rules, and that the dev finds the comments at lines of the code.
- The dev is told not to answer on the pull request, and `gh pr comment` and `gh pr review` are refused. `gh api` could still write there: the rule is on the command's words, not a wall.
- A feature can go over its spend limit by one job. The ledger has the cost of a job only when it is over, and a job that runs is not cut off. The cost of a subscription is the ledger's estimate.
- Of an outside builder only the jobs of its own goal count, not those of goals that one starts.
- `watch_pull_requests = false` also switches off the return to the pull request, unless the home's own pack reports `found` in `github.pr.changed`.
- A feature that is parked, or waits at the manager, is not asked whether it keeps its turn. There a retry could go on building beside the next one.
- A worker of the home for the role `dev` needs `{happened}` in its prompt to know what it came back for.
- The pack suites of the homes, CI and the pull request were not done here, so those boxes are not ticked.

### After the review

A review found one bug and some small points:

- Two messages to a finished feature at the same moment started a feature that nothing of this ticket applied to: the second message was read before `always` was called, and the first job started without the fact `watched`. Such a feature now has the fact from the moment it is created. Has a test that failed first. (Calling `always` in that pass too is no way out: with a merge in the same pass it leaves the question about the pause open.)
- An entry of `found` without an id, from a home's own watcher, is left out. Before, it raised. Has a test that failed first.
- Whose review counts is said more exactly here, in the guide and in the CHANGELOG. A single comment at a line of the code, also the owner's own, counts as a review.
- Left as it is: the spend of a job that ran again under the same id is counted once, with its last run.
