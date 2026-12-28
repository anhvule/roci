# 21: An answer to an earlier attempt's question is never typed

**What to build:** The answer to a job's question waits in the inbox, for example because the agent is busy. The job is lost and retried at once. The runner then types the old answer into the new session, whose agent never asked. An answer that was not queued yet is already dropped in this case, and the owner is told (ticket 17).

This replaces one rule of ticket 17: "When the workflow retries the job at once, it is typed as before and he is not told."

Rules:

- An answer to a question from before the job's current session is never typed, whether it was queued before the retry or not, and whoever gave it.
- The owner is told once when it was his own, with ticket 17's text. An answer of the manager or a worker is withdrawn with no message.
- It holds nothing back: words behind it are typed.
- It also holds when the retried job is done or its session is asleep.
- An answer to a question of the current session, and other words that wait for a retry, are typed as before.
- The compatibility rule holds: no new event kind or field, and no change to packs, config, CLI or HTTP. `roci test` and `roci replay` see no difference.

**Blocked by:** 20 (A queued key press is pressed, or the owner is told)

**Status:** resolved

- [x] Reproduced on main first
- [x] His answer, others' answers, words behind it, a second retry and a restart are covered by tests
- [x] A job that is done after the retry, and an older core, are covered by tests
- [x] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [x] Lands as its own branch and pull request (the owner asked for a PR per ticket)

## Answer

An answer is dropped when its question is older than the job's current session, also when it was queued before the retry. His own is told with ticket 17's text; an answer of the manager or a worker is withdrawn with no message.

- **Core:** `_never_typed` asks `_of_earlier_attempt` for queued answers too, on an active job and on one that is done after the retry. `undelivered` withdraws the stale answers that are not his.
- **Runner:** `_pending` leaves such answers out (`_without_stale_answers`), so it does not type one before the core has withdrawn it, and words behind it go on.

Seven of the 8 new cases fail on main. One existing test, `test_a_retry_before_the_core_step_types_it_as_before`, expected the old rule and was replaced. Six of 8 deliberate breaks are caught; the other two remove the check for a first attempt, which was there before. Pull request: #25.

Left open:

- The homes' pack suites were not run, because they are not in this repo.
- With an older core the runner does not type such an answer, but it stays in the inbox and nobody is told.
- When Roci closes a dialog because its card was answered in Roci, it queues a line with that answer (`Runner._dialog_close`, from `roci`). That line is not covered: if the job is retried first, it is still typed into the new session. Read in the code, not reproduced.
