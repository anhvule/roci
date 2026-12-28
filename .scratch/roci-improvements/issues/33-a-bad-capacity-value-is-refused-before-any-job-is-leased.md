# 33: A bad capacity value is refused before any job is leased

**What to build:** `JobLeaser._at_cap` (`roci/api/leasing.py:373-378`) raises HTTP 400 for a `capacity.<worker>` that is not a number, in the middle of a lease pass. Jobs earlier in the same pass already have `job.leased` stored and tokens made. The runner gets a 400, never learns of them, and they stay leased with no runner until the lease runs out (90 s). `_live_worker` (`leasing.py:445-449`) meets the same bad value and passes over it in silence, so the two places disagree. The behaviour was moved as it was in ticket 08.

Rules:

- `r_lease` (`roci/api/app.py:2311`) checks the whole `capacity` object before the pass starts. A bad value gets the same 400 as today, and nothing is leased.
- The lease rules no longer import `bad` from `app.py` (a circular import) or raise HTTP errors.
- A request that is good today gets the same answer. The route, its fields and the status codes stay.

**Blocked by:** live-testing 02

**Status:** resolved

- [x] A test first, failing on main: two jobs ready, a bad capacity for the second one's worker; no `job.leased` is stored
- [x] `tests/api/test_leasing.py` passes unchanged
- [x] The full test suite still passes
- [ ] Lands as its own branch and pull request

## Answer

A lease request with a bad `capacity` value now gets its 400 before anything happens: no job is leased, no token is made, and no lease the runner asked to keep is renewed.

- **The check:** `r_lease` turns every value of `capacity` into a whole number with `_whole_capacity` (`roci/api/app.py`), next to its other checks. The first value that is not a number gives the same 400 with the same words, `capacity.<worker> must be a number`.
- **The lease rules:** `_at_cap` and `_live_worker` use the numbers as they are, so they can no longer disagree. `leasing.py` does not import `bad` from `app.py` any more and raises no HTTP error.
- **What was good stays good:** what `int()` took before still counts the same: `"1"` is 1, `1.9` is 1, `true` is 1. No `capacity`, or `null`, still means the worker's own cap.

Three requests get another answer than before; none of them was a good one:

- A bad value for a worker with no ready job, or one the runner does not serve, was passed over with a 200. It is a 400 now, because the whole object is checked.
- `Infinity` was a 500 (`OverflowError`) and is a 400 now.
- The refused request no longer counts as a sign of life of the runner, and what it says about itself is not saved. The other 400s of this route already worked like that.

`tests/api/test_lease_capacity.py` has 7 tests, 4 of which fail on main; the others guard what must stay. All of 6 deliberate breaks of the fix are caught. `tests/api/test_leasing.py` is unchanged. In `tests/api/test_lease_steps.py`, which calls the steps with no route, these changed because the check moved to the route:

- `test_a_capacity_that_is_not_a_number_is_a_400` and the `"1"` line of the test above it are gone; the new file tests both over HTTP.
- `test_a_bad_capacity_matters_only_for_a_worker_with_a_ready_job` is gone: it held the old behaviour, and the new file tests the opposite.
- `test_a_machine_that_is_not_in_the_list_is_added` no longer passes `"x"` as a capacity; what it expects is the same.

The whole suite passes in three parts under `tests.leakcheck` (2,353 tests: 6 skipped, 2 expected failures). `roci test` prints the same as on main for the three built-in packs.

Left open:

- The homes' pack suites, CI and the pull request.
- A runner that is not Roci's own and sends a bad value for an idle worker worked by luck before and gets a 400 now. Roci's own runner has always sent whole numbers.
