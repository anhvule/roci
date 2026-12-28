# 33: A bad capacity value is refused before any job is leased

**What to build:** `JobLeaser._at_cap` (`roci/api/leasing.py:373-378`) raises HTTP 400 for a `capacity.<worker>` that is not a number, in the middle of a lease pass. Jobs earlier in the same pass already have `job.leased` stored and tokens made. The runner gets a 400, never learns of them, and they stay leased with no runner until the lease runs out (90 s). `_live_worker` (`leasing.py:445-449`) meets the same bad value and passes over it in silence, so the two places disagree. The behaviour was moved as it was in ticket 08.

Rules:

- `r_lease` (`roci/api/app.py:2311`) checks the whole `capacity` object before the pass starts. A bad value gets the same 400 as today, and nothing is leased.
- The lease rules no longer import `bad` from `app.py` (a circular import) or raise HTTP errors.
- A request that is good today gets the same answer. The route, its fields and the status codes stay.

**Blocked by:** live-testing 02

**Status:** ready-for-agent

- [ ] A test first, failing on main: two jobs ready, a bad capacity for the second one's worker; no `job.leased` is stored
- [ ] `tests/api/test_leasing.py` passes unchanged
- [ ] The full test suite still passes
- [ ] Lands as its own branch and pull request
