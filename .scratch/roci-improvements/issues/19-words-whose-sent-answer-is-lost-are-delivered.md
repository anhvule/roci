# 19: Words whose stored `sent` lost its answer are delivered

**What to build:** When the core stores `session.input.sent` but its answer does not reach the runner, the runner types nothing. It treats the words as maybe lost: the owner is told about his own (ticket 14), and workflow input is lost with no message. A runner that is still running knows that it never typed them, so they must be typed, once.

The owner chose to queue them again as `inbox:<seq>:again`, over two others: keeping them in the runner's memory until the core confirms, which loses them in silence when the runner restarts or the session closes while the agent is busy, and asking the core once more before queueing, which is a second mechanism for the same case.

Rules:

- If typing may have started, the words are never typed again. If it certainly did not start, they are typed once, in their old place.
- A runner that stopped before it queued them again does not know that it typed nothing. Then ticket 14 stays: not typed, and the owner is told about his own.
- He is told at most once per item, also together with tickets 12 to 18, and nothing while words only wait.
- Until the core took the second queueing, nothing else is typed into that job, and it is neither nudged nor ended.
- When the job is cancelled, failed or lost by then, his own words wait the start grace (60 s) for a retry. Then he is told as in ticket 14. His answers are told as in ticket 17. Workflow input stays queued for a retry.
- Words from before the update are neither typed again nor told anew.
- The compatibility rule holds: no new event kind or field, and no change to packs, config, CLI or HTTP. `roci test` and `roci replay` see no difference.

**Blocked by:** 18 (Words that wake a sleeping session are typed once)

**Status:** claimed
