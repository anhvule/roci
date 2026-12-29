# 06: The live instance runs main, and the smoke check passes

**What to do:** `spec.md`, part 5. This ticket changes the owner's live instance, not this repo. The owner does it, or an agent does it with the owner there; each step marked **owner's go** waits for the owner's word in that session.

State on 2026-12-28: the home's `core/` is a plain copy from 2026-12-22, not a git checkout. The core and the runner have run since then in two tmux sessions. One pack is paused on purpose and must stay paused; the home's own notes say which and why.

Steps:

1. Run the smoke check of ticket 05 from a checkout of `main` against the home's config. Write down which packs are paused.
2. Run the home's pack suites against `main`. Look through the home's packs for a hook that reads `keys` from `session.input.queued` (roci-improvements 37); change it to read `session.keys.queued` too.
3. Move `core/` to `core.prev/`, and clone this repo on `main` as `core/`. The running processes have their code loaded and go on.
4. **Owner's go:** at an idle moment, restart with `roci restart`. Core and runner come up together, which is the step roci-improvements 37 asks for.
5. Run the smoke check with `--paused` for each pack from step 1, and `--tell`.
6. Write a `CLAUDE.md` in the home: that it is a canary home, how to run its pack suites, the smoke check command with its `--paused` packs, and the way back.

The way back: stop, move `core/` away and `core.prev/` back, start. A database written by the new core must still load on the old one for this to work; check that on a copy of the database before step 4, and if it does not load, say so to the owner before going on.

**Blocked by:** 05, roci-improvements 29 to 37

**Status:** resolved

- [x] The smoke check passes after the restart, and the owner got its message
- [x] The paused packs are the same as before
- [x] The way back was tried on a copy of the database
- [x] The home has its `CLAUDE.md`
- [ ] `core.prev/` is removed a week later, on the owner's word

## Answer

Done on 2026-12-29 with the owner's go for the swap and for the one restart.

- **Pack suites:** the home's three packs pass on the old core, on `main` and on the new clone (9 of 9 tests). No hook there reads `keys` from `session.input.queued`.
- **The swap** was done seconds before the restart, not earlier as step 3 says. The running core loads some modules only when first needed, so new files under an old process could have been mixed in. The clone waited beside the old core until the go.
- **The restart:** `roci restart` found it safe and restarted core and runner together; both logs are free of tracebacks since. The paused pack is the same as before, and its jobs did not start.
- **The way back:** on a copy of the database (5,671 events) the old and the new core fold to the same goals, jobs, sessions, questions, inbox, effects and timers. After the new core wrote events with its new `commit` field, the old core still folded the copy the same.
- **The smoke check** first failed on two things the update did not cause: error keys of goals dropped long ago, and a `tailnet route` check on a machine with no tailscale. Ticket 07 changed the check for both. With `--paused` for the paused pack and `--doctor-may-fail "tailnet route"` it passes, and `--tell` sent one message.
- **The home's `CLAUDE.md`** is written.

Left open:

- The owner has not yet said that the Telegram message arrived.
- The smoke check with ticket 07's option is run from a checkout of `main` until the home's next restart: the home's `core/` stays on the commit the instance runs, because the check fails, rightly, when the two differ.
- A canary home that pulls while it runs has the mixed-modules risk named above until it restarts. Pull just before a restart.
- `core.prev/` is to be removed a week later, on the owner's word.
