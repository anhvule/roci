# 08: Lease logic moved out of the API class

**What to build:** The rules that decide which jobs a runner is leased live in their own class instead of inside the large API class. The API class builds that class once, with the store, the pack registry, the quota tracker and the router, and the lease route calls it. Nothing a runner sees changes: the lease route keeps its path, its request shape and its responses.

This is a pure move. Do not change behaviour, and do not restructure the long lease function yet; that is the next ticket. A behaviour fix found on the way goes in its own pull request.

Shape agreed with the owner: a separate class with a narrow interface that the big class holds and calls. Not a mixin. Any method name that tests or packs call on the API class stays there as a thin forwarding method.

The existing tests reach leasing only through the HTTP route, so none of them should need to change.

**Blocked by:** 01 (CI runs the test suite), 03 (Lint check in CI)

**Status:** ready-for-agent

- [ ] Leasing lives in its own class in the API package, constructed by the API class
- [ ] The lease route's responses are identical for every existing test
- [ ] No existing test file is changed
- [ ] The new class has at least one direct test that builds it without starting a server
- [ ] Each home's pack suites pass against the change
- [ ] Lands as its own branch and pull request (the owner asked for a PR per ticket)
