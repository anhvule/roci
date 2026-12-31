# 13: "Try it again" resumes the parked investigator with its ticket

**What to build:** Found in the first live trial of an investigator, 2026-12-31, and decided with the owner the same day. On a stuck investigation the owner tapped "Try it again". The pack dropped the parked investigator goal and created a new one, whose first step made a second tracker ticket while the first stayed open.

- "Try it again" resumes the parked investigator goal when there is one, so it keeps what it already has, its ticket included.
- A new investigator goal is created only when none is parked, or the parked one cannot be resumed; the card then says a new one was started.
- What an investigator does on resume is its home's pack's business: the bug pack only resumes and follows, as ADR 0002 says.

**Where it is today:** `packs/bug/hooks.py` `_stuck`, `inv_state`, `inv_follow` (drops the parked child and creates a new goal).

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] A scenario test: stuck, try again, the same investigator goal goes on and no second one exists
- [ ] With no parked goal a new one is created as today
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged, and a database written by an older core folds the same way
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] A dated line in `CHANGELOG.md`; `BUILD-WORKFLOWS.md` where it describes this
- [ ] Lands on `main` as its own small commit; seen working live in the investigator's second trial
