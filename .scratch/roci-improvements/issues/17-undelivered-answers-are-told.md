# 17: Undelivered answers to a job's question are told

**What to build:** The owner answers a job's question, but the answer is never typed, and nobody tells him. It happens when the answer waits in the inbox and its job ends and the session closes, when the job fails, is lost or is cancelled, when he answers after the job is over (then nothing is queued at all), and when a retry drops an answer to a question from before it. He must get one Telegram message that says the answer did not reach the agent, with the question and his answer.

The owner chose this over two others: sending the answer to the goal's current session, which can hand it to the agent of the next job, which never asked, and sending it only to the agent that asked, which starts a finished agent again after its result.

Rules:

- He is told only. The answer is not sent on. An answer that waits for a busy agent, or on a done job whose session is open or asleep, is typed as before and causes no message.
- Before he is told, the answer is withdrawn, or claimed when it was never queued, so a late runner cannot type it. An answer whose typing may have started is ticket 16's case.
- He is told at most once per answer, also together with ticket 16's message.
- An answer queued on a failed or lost job is withdrawn when he is told, so a later retry does not type it. When the workflow retries the job at once, it is typed as before and he is not told.
- A retry still drops an answer to a question from before the new session. He is now told.
- On a failed or lost talk job his answer gets the new text, and the answers of others are no longer told as his words.
- Not told: an answer he did not give himself, a question tagged `blocked`, an answer given in the terminal's own dialog, and a question the core or a workflow asked, because the workflow reads that answer.
- The question and the answer must both be from after the first core step with this version. Older ones cause no message and no typing.
- The job's state, result, nudges and retries stay as they are. His other words and workflow input behave as before.
- The compatibility rule holds: no new event kind or field, and no change to packs, config, CLI or HTTP. The pack simulator has no runner and must not see undelivered answers.

**Blocked by:** 16 (Lost answers to a job's question are told)

**Status:** resolved

- [x] He is told once, with the question and his answer, for a job that is done, failed, lost or cancelled and for a goal that is over, whether the answer was queued or not
- [x] He is told when a retry drops his answer
- [x] He is told nothing while the answer can still be typed, or when he did not give it
- [x] Several answers, a restart of the core and of the runner, a late runner, and answers and questions from before the update are covered by tests
- [x] No existing test is changed (the owner had approved one)
- [x] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [x] Lands as its own branch and pull request (the owner asked for a PR per ticket)

## Answer

When the owner's answer to a job's question can never be typed, he now gets one Telegram message that says so, with the question and his answer. The answer is not sent on, and it is never typed after that. The job's state, result, nudges and retries are the same.

- **Core:** `engine.talk.undelivered` runs in `Core.step` after the workflow rounds. `_never_typed` decides from the stored state whether an answer can still be typed. If not, the answer is withdrawn and the message sent (key `answer:<Q>:undelivered:told`). One that was never queued is first claimed under the runner's own key `<Q>:typed`, in the same transaction, so a late runner cannot type it.
- **Cutover:** the first core step with this version stores kv `core:undelivered:cutover`. A question asked at or before it stays silent, also when he answers it later.
- **Daemon only:** `Core(…, tell_undelivered=True)` is set by the daemon. The pack simulator compares commands exactly and has no runner, so every answer would look undelivered there.
- **Runner:** the shell of an exited agent is closed when his answer waits for it, as for his other words. The core then tells him.

Four things the ticket did not say:

- A failed or lost job counts only once the workflow rounds have seen it end, because the workflow may retry it at once.
- An answer given just before a waiting job's session fell asleep was never queued either. The core queues it now, which wakes the session. The runner cannot do this, because it does not know the cutover and would type old answers. `format_answer` moved to `roci/talk.py` for this.
- When the goal is over, the message does not suggest to send the answer again, because such a goal takes no message.
- A done sub-job is never typed into, so an answer that waits there is told even while its session is open.

The tests for the gap failed on main first. No existing test was changed: the one the owner had approved builds a `Core` without the daemon. Of 31 deliberate breaks of the fix 30 are caught; the last only removes a shortcut that changes no result. Pull request: #21.

Left open:

- The homes' pack suites were not run, because they are not in this repo. Run them before this is merged.
- If a pack reads a worker's answer after the job ended, the owner is still told that the agent did not get it.
- When someone used the session of a done job, the runner holds a queued answer (`_used_since_result`). He is told only once that session closes.
- An answer that the manager or a worker gave and that is never typed is still not reported anywhere.
- A bug that was there before, not fixed here: when a waiting job is retried after its answer was queued, the old answer is typed into the new session (reproduced). `Runner._stale_question` drops only one that is not queued yet.
