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

**Status:** resolved

- [x] Each of the two reads: reproduced on main first, a test that fails on main, then the fix
- [x] Tests for the two branches; each fails when its branch is broken
- [x] The calls per pass while a list fails, before and after
- [x] No existing test is changed, or each change is listed with its reason
- [x] The full test suite still passes with `--no-skips`
- [ ] Lands as its own branch and pull request

## Answer

**The two reads of `Runner.start`** go through one small method now, `Runner._read_once`. A read that fails is kept in `_unread`, and each pass tries it again, after the finished jobs and before the session id lookups, until it was read. Any error counts, as in ticket 49: an unexpected one no longer ends the start of the runner.

- **Pause scopes** (`_read_scopes`). What is read late is added to the scopes this runner has opened itself. The pause is lifted by the next check that finds the problem fixed (every 30 s). A scope of a missing model that is read late also forgets what this runner noted about that agent's models: otherwise an unclear answer of the model check would have lifted the pause.
- **Session id lookups** (`_seed_lookups`). A second try goes on with the jobs that are not done yet (`_lookups_seen`), so while one job cannot be read, the other talk jobs are not read again on each pass.

**The listing of the finished jobs** (`_list_finished`):

- It remembers the jobs it has looked at (`_listed`) until all lists were read, and does not add them again. Words to a job that was looked at and dropped (its session is gone, say) are still followed up while a list fails, as before.
- Its error, and those of the two reads, are logged again every 10 minutes while they last (`SAY_AGAIN_S`, `_log_once(…, again_s=…)`).

**Calls to the core per pass while a list fails**, from the second pass on, with 100 finished jobs whose sessions are closed (80 done, 20 failed, goals open), counted in `_tend_finished_inputs`:

| list that fails | before | after |
| --- | --- | --- |
| done | 2 | 2 |
| failed | 323 | 3 |
| lost | 404 | 4 |

**Tests.** Ten are new; no existing test is changed. All were committed before the fix.

- Failing on main: three in `HostGate` (`test_hosts.py`: a stale scope is closed; one read late stays open while its check is unclear; asked on each pass until read), two in `CodexLookupTest` (`test_talk_runner.py`: looked up later; the other jobs are not read again), two in `ListedAgainTest` (`test_done_unreadable.py`: not looked at again; said again now and then).
- Passing on main, to hold what was there, in `ListedAgainTest`: an error that is not a `ClientError`; words to a watched done job are followed up; words to one whose session is gone are too.
- Each new branch was broken on purpose, one at a time (12 ways, among them `except ClientError` only, and each part of the `difference`); at least one test failed each time.

The suite ran by module, three at a time, under `tests.leakcheck --no-skips`: 147 modules, 2,581 tests, all passed, none skipped.

Left open:

- A problem that is still there when the scopes could not be read is told a second time at the start, as on main: the runner does not know yet that the core holds that pause.
- A talk session that is looked up late counts from the turn it has then, as after any restart: its id is found once someone types in it again.
- One talk job the core never answers for keeps the jobs after it in the list from being looked up. On main they were not looked up at all.
- An error whose text changes each time is logged on every pass, as before.
- Beads ro-pqw (the first report) can be closed when this lands.
- The homes' pack suites, CI and the pull request. `ruff` is not installed here; unused names and imports were checked by a script.
