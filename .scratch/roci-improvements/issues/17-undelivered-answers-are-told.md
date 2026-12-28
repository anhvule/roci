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

**Status:** claimed

- [ ] He is told once, with the question and his answer, for a job that is done, failed, lost or cancelled and for a goal that is over, whether the answer was queued or not
- [ ] He is told when a retry drops his answer
- [ ] He is told nothing while the answer can still be typed, or when he did not give it
- [ ] Several answers, a restart of the core and of the runner, a late runner, and answers and questions from before the update are covered by tests
- [ ] Only the existing test the owner approved is changed, if any
- [ ] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [ ] Lands as its own branch and pull request (the owner asked for a PR per ticket)
