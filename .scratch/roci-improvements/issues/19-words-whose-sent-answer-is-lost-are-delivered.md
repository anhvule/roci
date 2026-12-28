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

**Status:** resolved

- [x] Reproduced on main first, on every kind of job, for his words, his answers and workflow input
- [x] A lost answer to the second queueing, a core that is down for minutes, and a stop before and after the second queueing are covered by tests
- [x] Several items and their order, `only_at` input, key presses, and a job that ends, is lost, is cancelled or is retried are covered by tests
- [x] He is told at most once, and nothing while words only wait
- [x] Only the seven tests the owner approved are changed
- [x] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [x] Lands as its own branch and pull request (the owner asked for a PR per ticket)

## Answer

When storing `session.input.sent` fails, the runner looks at once, and then before each pass, whether the core stored it after all. If so, it queues the words again as `inbox:<seq>:again` in their old place, and they are typed once.

- **Runner:** `_untyped` holds such input, `_queue_untyped` queues it again and `_held_back` keeps the job waiting until the core took that. `_told_when_over` decides what is told instead, when the job is cancelled, failed or lost by then. `_again` builds the body for this case and for a refused status check, and keeps every field.
- **Core:** `rehome` reads who first queued such input from its `order` (`_first_queued`), so a workflow's message to the goal still moves on when the session closes.

Four things the ticket did not say:

- The owner's own words could be lost with no message too: whatever the agent did next was taken for a sign that they had arrived.
- On an active talk job, lost workflow input was reported to him as his own message.
- The core can store `sent` minutes later. The runner now looks until the words are typed or withdrawn; before, it stopped after 60 s.
- A key press lost its `keys` field when the status check refused it, so it became ordinary words. It now keeps it.

68 of the 79 new tests fail on main; the other 11 guard what must stay. Seven existing test methods expected the words not to be typed and were changed, as the owner approved. All 26 deliberate breaks of the fix are caught. Pull request: #23.

Left open:

- The homes' pack suites were not run, because they are not in this repo. Run them before this is merged.
- Tested with the fake backend, not with live agents.
- When the runner stops before the second queueing, workflow input is still lost with no message.
- When the core stores the second queueing only after a runner restart, an active run job can type the words and still tell the owner that they may be lost.
