# 09: Lease pass split into named steps

**What to build:** The function that picks which ready jobs to lease, about 260 lines today, reads as a short sequence of named steps. Each step does one thing, for example: filter to the workers this runner serves, apply capacity and per-worker caps, order stacked jobs bottom-up and hold upper layers while an ancestor is busy, route by quota, then mint the lease. Each step has direct unit tests that need no server.

Behaviour does not change. The step names should use the words the project already uses for these ideas in its developer notes and changelog.

**Blocked by:** 08 (Lease logic moved out of the API class)

**Status:** resolved

- [x] No function in the lease class is longer than about 60 lines
- [x] Each named step has its own unit tests that run without a server
- [x] The lease route's responses are identical for every existing test
- [x] No existing test file is changed
- [ ] Each home's pack suites pass against the change
- [x] Lands as its own branch and pull request (the owner asked for a PR per ticket)

## Answer

`JobLeaser._lease_ready` (`roci/api/leasing.py`) went from 261 lines to 26, and calls these steps in order: `_count_held`, `_mark_busy_goals`, `_sort_bottom_up`, then for each job `_match_worker`, `_agent_off`, `_runner_has_agent`, the rules `_skip_reason`, `_hold_upper_layer`, `_at_max_active`, `_at_cap`, then `_route_by_quota` or `_check_fixed_agent`, and last `_mint_lease`. The longest function in the class is `lease`, 29 lines and unchanged.

`_Pass` holds what one pass counts (held, taken, active work, busy goals) and the quotas and machine list, read only when first needed. `_ReadyJob` holds one job. The names use the words of `README-dev.md` and `CHANGELOG.md`, except `_runner_has_agent` and `_check_fixed_agent`: the notes have no words for those two.

6,673 responses from a real server were byte-identical on main and on the branch, and so were all database tables and the order of store, quota and machine-list reads. So were the 170 lease responses of the existing tests, once values that change on every run were masked. The comparison noticed each of 40 ways the code was broken on purpose, and so do the 42 tests in `tests/api/test_lease_steps.py`. Pull request: #12.

Left open:

- The homes' pack suites were not run, because they are not in this repo. Run them before this is merged.
- The bug noted in ticket 08 (a `capacity` that is not a number gets a 400 after earlier jobs in the pass were leased) is still there, unchanged. No new bug was found.
