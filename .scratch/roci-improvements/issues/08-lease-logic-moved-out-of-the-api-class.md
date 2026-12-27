# 08: Lease logic moved out of the API class

**What to build:** The rules that decide which jobs a runner is leased live in their own class instead of inside the large API class. The API class builds that class once, with the store, the pack registry, the quota tracker and the router, and the lease route calls it. Nothing a runner sees changes: the lease route keeps its path, its request shape and its responses.

This is a pure move. Do not change behaviour, and do not restructure the long lease function yet; that is the next ticket. A behaviour fix found on the way goes in its own pull request.

Shape agreed with the owner: a separate class with a narrow interface that the big class holds and calls. Not a mixin. Any method name that tests or packs call on the API class stays there as a thin forwarding method.

The existing tests reach leasing only through the HTTP route, so none of them should need to change.

**Blocked by:** 01 (CI runs the test suite), 03 (Lint check in CI)

**Status:** resolved

- [x] Leasing lives in its own class in the API package, constructed by the API class
- [x] The lease route's responses are identical for every existing test
- [x] No existing test file is changed
- [x] The new class has at least one direct test that builds it without starting a server
- [ ] Each home's pack suites pass against the change
- [x] Lands as its own branch and pull request (the owner asked for a PR per ticket)

## Answer

The lease rules live in `JobLeaser` (`roci/api/leasing.py`). `Api` builds one as `api.leasing`, and the lease route calls its one public method, `lease(…)`, which returns the response body. The route keeps the request checks, the runner's check-in, saving its capabilities and waking the listeners.

The moved methods keep their names and text. The one line added to them is an import of `bad` where it is raised, because `app.py` imports the new module. No forwarding method was needed: no test or pack in this repo calls a moved name.

Two things the ticket did not say:

- The class also needs the machine name, base URL, lease time and five helpers that stay on the API class because other routes use them (machine list, machine priority, saved capabilities, worker models, job view).
- It reads the config through a function. An existing test sets the config on a running API and then leases, so a copy taken when the class is built would be stale.

3,369 lease requests gave byte-identical responses and database tables on main and on the branch, and so did the 170 lease responses of the existing tests, once values that change on every run were masked. `tests/api/test_leasing.py` calls the class without a server; it failed for each of the 10 ways a rule was broken. Pull request: #11.

Left open:

- The homes' pack suites were not run, because they are not in this repo. Run them before this is merged.
- A bug that was there before, not fixed here: a lease request with a `capacity` that is not a number gets a 400, but jobs leased earlier in the same pass stay leased and the runner gets no token for them. Roci's own runner sends numbers.
