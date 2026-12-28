# 22: Words on a done job are followed up when the reply to `unsure` is lost

**What to build:** Typing the owner's words into the open session of a done job fails, and the runner stores `session.input.unsure`. The core stores it, but its reply does not reach the runner. The runner then finds the outcome stored and forgets the words, so nobody waits for a sign that they arrived. The owner is told only after the next runner restart. A run job that still works has no such gap (ticket 15).

Rules:

- He is told once, one start grace (60 s) after the runner could ask the core again, unless the agent was seen to act on the words.
- It holds for done run and talk jobs, and for a job that ended during the typing.
- The words are never typed again, and he is told at most once, also after a restart.
- The compatibility rule holds: no new event kind or field, and no change to packs, config, CLI or HTTP. `roci test` and `roci replay` see no difference.

**Blocked by:** 21 (An answer to an earlier attempt's question is never typed)

**Status:** resolved

- [x] Reproduced on main first, on done run and talk jobs
- [x] Words that arrived, a restart, a core that is down longer, and a lost reply to the follow-up are covered by tests
- [x] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [x] Lands as its own branch and pull request (the owner asked for a PR per ticket)

## Answer

`Runner._settle_open` already picked such words up again, but only those typed into a run job that was still active (`nudged` in their `session.input.sent`). That condition is gone, so words on a done job, and on a job that ended during the typing, get the usual wait and the usual one message.

Three of the 7 new test methods fail on main; the others guard words that arrived, a restart, and words that another process settled. No existing test was changed. All 3 deliberate breaks are caught. Pull request: #26.

Left open:

- The homes' pack suites were not run, because they are not in this repo.
- Tested with the fake backend, not with live agents.
