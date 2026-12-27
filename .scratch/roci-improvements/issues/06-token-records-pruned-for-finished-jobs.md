# 06: Token records pruned for finished jobs

**What to build:** A job that can never use its token again leaves no job-token records behind in the store. Today a token record is written each time a job is leased and is never removed, so the records grow for the life of the database.

Sweep, on a timer, the records of cancelled and cleaned jobs and of older attempts of a retried job. A job that is done, failed or lost keeps its records: its session may still be open and may still ask, hand off or upload a file. A late request with a removed token is still refused, but as an unknown token (401 `unauthorized`) instead of 403 `forbidden`. A token for a job that is still active keeps working, including across a core restart.

This touches something a pack can see (the HTTP interface), so the compatibility rule in the project instructions applies in full.

**Blocked by:** 01 (CI runs the test suite)

**Status:** claimed

- [ ] A test shows the token records of a job are gone after it is cancelled or cleaned, and those of an older attempt after a retry
- [ ] A test shows a late write with a removed token is refused with 401 `unauthorized`, and that done, failed and lost jobs answer as before the change
- [ ] A token for an active job still works after the pruning has run
- [ ] A database written by the older core, with old token records in it, still opens and works
- [ ] Each home's pack suites pass against the change
- [ ] A dated line is added to the changelog
- [ ] Lands as its own branch and pull request (the owner asked for a PR per ticket)

## Comments

- 2026-12-27: Reworded with the owner's yes. The first version asked for no records once a job reaches any final state, with late requests answered as before. Both cannot hold: the API needs the record to tell 403 from 401, and a done, failed or lost job still accepts `ask`, `handoff`, `delegate` and file uploads. The owner accepted 401 in place of 403 for cancelled and cleaned jobs and older attempts, and that a removed token can read another job's file, as a request with no token can.
