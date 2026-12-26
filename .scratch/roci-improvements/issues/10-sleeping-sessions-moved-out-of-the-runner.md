# 10: Sleeping sessions moved out of the runner

**What to build:** The runner's handling of sleeping sessions (deciding a session is asleep, closing its terminal, cancelling the sleep when the agent turns busy, waking it) lives in its own class instead of inside the large runner class. The runner holds that class and calls it from the same points in its pass as today.

This is a pure move with no behaviour change. Follow the shape used for the lease extraction: a separate class with a narrow interface, not a mixin. Any method name that tests or packs call on the runner stays there as a thin forwarding method. A behaviour fix found on the way goes in its own pull request.

Sleeping sessions already have their own runner test file. It should pass without edits.

**Blocked by:** 08 (Lease logic moved out of the API class)

**Status:** ready-for-agent

- [ ] Sleep handling lives in its own class in the runner package, held by the runner
- [ ] The existing sleeping-session runner tests pass unchanged
- [ ] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [ ] Lands as its own branch and pull request (the owner asked for a PR per ticket)
