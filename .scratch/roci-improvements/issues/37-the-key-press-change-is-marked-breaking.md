# 37: The key-press change of ticket 20 is marked breaking in the changelog

**What to build:** ticket 20 moved a queued key press from `session.input.queued` with `keys` to the new kind `session.keys.queued` (`roci/api/app.py:1224`, `roci/telegram/service.py:483`, `roci/engine/presses.py:16-26`). The fold is the same and old databases load. Three things did change for a home a step behind:

- With an older runner, a queued press is no longer pressed; the owner gets a problem message after 60 s. Before, "y" arrived.
- A pack hook that reads `keys` in `session.input.queued` no longer sees presses.
- `withdraw_old` withdraws stored inbox rows that carry `keys`.

The changelog entry says this but is not marked **BREAKING**. The owner decided on 2026-12-28 to keep the change and mark it, not to add a path for older runners.

Rules:

- The dated entry for ticket 20 in `CHANGELOG.md` is marked **BREAKING** and gets the steps: update the core and every runner together; a pack that reads `keys` from `session.input.queued` reads `session.keys.queued` too.
- `CLAUDE.md` asks that the steps are done for every home in the same session. No home is changed by this ticket: live-testing 06 updates the live instance, core and runner from one `core/`, and checks its packs for the hook.
- No code changes.

**Blocked by:** nothing

**Status:** resolved

- [x] The entry is marked and has the steps
- [x] live-testing 06 names the pack check
- [ ] Lands as its own branch and pull request

## Answer

The entry for ticket 20 in `CHANGELOG.md` now begins with **BREAKING** and ends with the steps for each home, in place of "Nothing to do, unless ...":

1. Update the core and every runner together, and restart them together.
2. A pack that reads `keys` from `session.input.queued` takes `session.keys.queued` too. The entry also names wait steps (`for`, `on`), because a wait step that lists only the old kind is never woken by the new one.

The rest of the entry is as it was. It already said what happens with an older runner or an older core, and that key presses from before the update are dropped.

Live-testing 06 already names both: step 2 has the pack check, step 4 restarts core and runner together. It needed no change.

Left open:

- The steps are not done for any home. That is live-testing 06, for the live instance. A pinned home has to take them when it pulls this core.
- Ticket 20 itself says "The compatibility rule holds". It is left as it was written; this ticket and the changelog correct it.
- No built-in pack in `packs/` reads `keys` or `session.input.queued`. The homes' packs were not searched, because they are not in this repo.
