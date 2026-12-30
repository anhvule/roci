# 07: After the pull request, limits and the end check (phase 2)

**What to build:** what keeps a feature moving and bounded once its pull requests are open. Spec: "After the pull request", "Limits and reminders", "The end check". Phase 2: tickets 01 to 06 deliver a feature from the form to its last merge without this.

- The pull request watcher also reports a review that asks for changes or leaves comments, failed checks, and a conflict with the base. On each, the pack's own builder is resumed on the same ticket and pull request with what happened and its kind: review, checks or conflict. An outside builder watches its own pull requests, so none of this runs for it. An approving review resumes nothing. A change that would alter what the ticket does is raised as a change request.
- Rounds: with the pack's own builder, at most 5 builder runs per ticket (a config key), then the failure ask. An outside builder keeps its own limits.
- Spend: an optional limit per feature from the quota ledger; when reached the feature parks and asks: raise the limit, or stop.
- Reminders: an ask or a pull request waiting on the owner is repeated after 1 day and 3 days (config keys). No timer answers or drops anything.
- The turn: after 7 days of waiting on the owner (a config key), with another feature waiting for the repo, the owner is asked: keep the turn, or let the next one go. No answer keeps it.
- The end check: after the last merge the scout reads the default branch against the spec's user stories and the design sources, a decider lists each story as met, partly met or not met, and the finish message carries the list with "Raise as a change request" when anything is not met.

**Blocked by:** 04, 06

**Status:** ready-for-agent

- [ ] Scenario tests cover a resume of each kind with the pack's builder, and that nothing is resumed for an outside builder; an approving review; a change the builder refuses and raises
- [ ] The round limit and the spend limit each park the feature with the right ask; raising the spend limit resumes it
- [ ] Each reminder is sent once; an answered ask sends none
- [ ] The turn question: keep, let go, and no answer; the feature let go resumes its build after the other's turn
- [ ] The end check with every story met and with a gap; the gap opens a change request only on the owner's tap
- [ ] The watcher's tests fake the command line for comments, failed checks and a conflict
- [ ] Features started before this ticket go on unchanged; every new config key has the default above
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] A dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request
