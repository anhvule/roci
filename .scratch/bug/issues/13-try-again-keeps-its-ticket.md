# 13: "Try it again" resumes the parked investigator with its ticket

**What to build:** Found in the first live trial of an investigator, 2026-12-31, and decided with the owner the same day. On a stuck investigation the owner tapped "Try it again". The pack dropped the parked investigator goal and created a new one, whose first step made a second tracker ticket while the first stayed open.

- "Try it again" resumes the parked investigator goal when there is one, so it keeps what it already has, its ticket included.
- A new investigator goal is created only when none is parked, or the parked one cannot be resumed; the card then says a new one was started.
- What an investigator does on resume is its home's pack's business: the bug pack only resumes and follows, as ADR 0002 says.

**Where it is today:** `packs/bug/hooks.py` `_stuck`, `inv_state`, `inv_follow` (drops the parked child and creates a new goal).

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] A scenario test: stuck, try again, the same investigator goal goes on and no second one exists
- [x] With no parked goal a new one is created as today
- [x] Nothing is renamed or removed; a home's existing packs and config load unchanged, and a database written by an older core folds the same way
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [x] A dated line in `CHANGELOG.md`; `BUILD-WORKFLOWS.md` where it describes this
- [ ] Lands on `main` as its own small commit; seen working live in the investigator's second trial

## Answer

"Try again" opens the parked goal of the investigator again, and the investigation follows it as before. The goal, its inputs
and all it made stay; `CreateGoal` is not sent. As before a new goal, the spend limit and the number of `investigators` are
looked at first: while it waits for its turn the goal stays parked.

- A new goal is created when the old one was dropped, or is parked and cannot be resumed. Then the message of the
  investigation and the card say "A new investigator was started, G-3: G-2 was dropped." or "... G-2 was parked and could not
  be resumed." The parked one is dropped then, as today, so two never work on one bug.
- "Cannot be resumed" is read before anything is opened (`inv_resumes` in `packs/bug/hooks.py`): the goal's workflow is not
  loaded any more, or the goal is at `end.parked` of a workflow with `manager = false`, which the core turns into dropped when
  it is opened. A workflow with a step that has `resume_on_decline` is tried, because a declined tap is shown again there.
- A resumed goal that is parked or dropped later is asked about again, with its new reason.
- "Ask the investigator again" on the card, and resuming an investigation whose result did not fit, start a new goal as
  before: the old goal is done there, not parked.

The scenarios are `investigator_resumed_by_try_again.json` and `investigator_cannot_be_resumed.json`. The fact `repro` has one
new optional key, `new`; no event kind and no config key is new, and an investigation of an older core that waits at the
question is resumed the same way.

**What a home must look at:** where its investigator parks. One that parks at `end.parked` with `manager = false` still gets a
new goal, and so a second ticket. It has to park at the step it should go on from (`SetGoalState` from a hook).
`BUILD-WORKFLOWS.md`, section 9, says so. No home's pack was opened or changed for this ticket.

**Differs from the ticket:** the test `test_an_investigator_that_is_parked_or_dropped_asks_with_its_reason` expected a second
goal after "Try again" on a parked one. It now expects the same goal there, and still a second one after a dropped one.

**Left open**

- The pack suites of the homes, CI and the pull request: the overseer does those.
- Whether the investigator of each home parks where it can be resumed: to be looked at in that home.
- To be seen live in the investigator's second trial.
