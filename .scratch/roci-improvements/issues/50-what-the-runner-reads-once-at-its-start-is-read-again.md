# 50: What the runner reads once at its start is read again when the core did not answer

**What to build:** follow-ups of ticket 49, from its answer (bead ro-pqw) and its review. All in `roci/runner`; all are rare, because the core has to fail in the moment the runner starts.

Two more reads in `Runner.start` are never tried again when they fail (one log line only):

- **The pause scopes the core holds** (`_open_scopes`). A pause for this machine from before the restart is then never lifted, although the problem is fixed. It stops no work, but the board, `/now` and Telegram show it until the same scope pauses and resumes again, or until the next restart. Do this one first.
- **The session id lookups** (`_seed_lookups`). A talk session with no agent session id is not looked up again. If its terminal is lost later, it starts fresh instead of resuming.

Loose ends of `Runner._list_finished`:

- While one list keeps failing, every pass adds each done job that ever had a session again, and `_watch_finished` drops it again after two or three calls. With many done jobs that is hundreds of calls a pass. Do not add again what was dropped.
- An error that never ends is one log line, then silence. Say it again now and then while it lasts.
- Two branches have no test: an error that is not a `ClientError`, and leaving out the jobs that are watched already (`difference(self.held, self._finished)`).

**Blocked by:** nothing

**Status:** ready-for-agent

- [ ] Each of the two reads: reproduced on main first, a test that fails on main, then the fix
- [ ] Tests for the two branches; each fails when its branch is broken
- [ ] The calls per pass while a list fails, before and after
- [ ] No existing test is changed, or each change is listed with its reason
- [ ] The full test suite still passes with `--no-skips`
- [ ] Lands as its own branch and pull request
