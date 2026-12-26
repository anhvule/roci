# 06: Token records pruned for finished jobs

**What to build:** A job that has finished leaves no job-token records behind in the store. Today a token record is written each time a job is leased and is never removed, so the records grow for the life of the database.

Remove a job's token records once the job reaches a final state, or sweep them on a timer; pick whichever is simpler to prove correct. Behaviour seen from outside must not change: a request that arrives late with the token of a finished job is refused with the same status and error kind as today, and a token for a job that is still active keeps working, including across a core restart.

This touches something a pack can see (the HTTP interface), so the compatibility rule in the project instructions applies in full.

**Blocked by:** 01 (CI runs the test suite)

**Status:** ready-for-agent

- [ ] A test shows the token records of a job are gone after the job finishes
- [ ] A test shows a late request with the old token gets the same status code and error kind as before the change
- [ ] A token for an active job still works after the pruning has run
- [ ] A database written by the older core, with old token records in it, still opens and works
- [ ] Each home's pack suites pass against the change
- [ ] A dated line is added to the changelog
- [ ] Lands as its own branch and pull request (the owner asked for a PR per ticket)
