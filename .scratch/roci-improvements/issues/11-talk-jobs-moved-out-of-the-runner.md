# 11: Talk jobs moved out of the runner

**What to build:** The runner's handling of talk jobs (the owner's words sent to a goal: deciding the talk agent is ready for input, typing it, resuming or starting a session for it) lives in its own class instead of inside the large runner class. The runner holds that class and calls it from the same points in its pass as today.

This is a pure move with no behaviour change. Follow the shape used for the earlier extractions: a separate class with a narrow interface, not a mixin. Any method name that tests or packs call on the runner stays there as a thin forwarding method. A behaviour fix found on the way goes in its own pull request.

Talk jobs wake sleeping sessions, so this comes after the sleeping-sessions extraction and should call that class rather than reach into its internals.

Talk jobs already have their own runner test file. It should pass without edits.

**Blocked by:** 10 (Sleeping sessions moved out of the runner)

**Status:** ready-for-agent

- [ ] Talk handling lives in its own class in the runner package, held by the runner
- [ ] The existing talk-job runner tests pass unchanged
- [ ] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [ ] Lands as its own branch and pull request (the owner asked for a PR per ticket)
