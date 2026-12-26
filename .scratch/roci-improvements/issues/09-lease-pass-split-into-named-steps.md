# 09: Lease pass split into named steps

**What to build:** The function that picks which ready jobs to lease, about 260 lines today, reads as a short sequence of named steps. Each step does one thing, for example: filter to the workers this runner serves, apply capacity and per-worker caps, order stacked jobs bottom-up and hold upper layers while an ancestor is busy, route by quota, then mint the lease. Each step has direct unit tests that need no server.

Behaviour does not change. The step names should use the words the project already uses for these ideas in its developer notes and changelog.

**Blocked by:** 08 (Lease logic moved out of the API class)

**Status:** ready-for-agent

- [ ] No function in the lease class is longer than about 60 lines
- [ ] Each named step has its own unit tests that run without a server
- [ ] The lease route's responses are identical for every existing test
- [ ] No existing test file is changed
- [ ] Each home's pack suites pass against the change
- [ ] Lands as its own branch and pull request (the owner asked for a PR per ticket)
