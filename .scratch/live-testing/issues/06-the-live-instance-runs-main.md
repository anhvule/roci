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

**Status:** ready-for-human

- [ ] The smoke check passes after the restart, and the owner got its message
- [ ] The paused packs are the same as before
- [ ] The way back was tried on a copy of the database
- [ ] The home has its `CLAUDE.md`
- [ ] `core.prev/` is removed a week later, on the owner's word
