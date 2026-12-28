# 16: Lost answers to a job's question are told

**What to build:** When the owner's answer to a job's question may not have reached the agent, he is told nothing. The runner stores `session.input.unsure` and `session.input.unconfirmed` as for his other words, but the core skips them, because the sender of an answer is `answer:<Q>` and not the owner. The job itself goes back to `running` when the answer is queued, so nothing shows that the agent still waits; an agent that asked in its first turn is not even nudged. He must get one Telegram message with the question and his answer, unless the agent was seen to act on it.

The owner chose this over two others: a mark the runner puts on the typed answer, which needs both the core and the runner on the new version and shows a new field to workflow hooks, and queueing his answers under his own name, which changes the meaning of a stored field and stops answers from being typed under tmux.

Rules:

- Only the core changes. It looks the question up and tells only about an answer the owner gave himself. An answer of the manager, a worker or a rule is not told, and neither is one Roci took from an earlier answer of his.
- Answers are typed at most once. They are never typed again when it is unsure whether they arrived.
- The core stores the newest event number at its first step with this version. An answer typed at or before it never causes a message.
- An active talk job already told him about any lost answer, as "a message" and without the question. His own now gets the new text; the answers of others are no longer told.
- The owner is told at most once per answer. The wait, the sign that an answer arrived, a restart, a nudge and a job that ends during the wait stay as in tickets 13 to 15.
- The job's state, result, nudges and retries stay as they are. His other words and workflow input behave as before.
- The compatibility rule holds: no change to stored events, packs, config, CLI or HTTP. A runner of the version before works with it.

**Blocked by:** 15 (Lost words to an active run job are told)

**Status:** claimed

- [ ] The owner is told once, with the question and his answer, on active and done run jobs and on talk jobs
- [ ] He is told nothing when the agent was seen to act on it, or when he did not give the answer
- [ ] Several answers with one lost, a restart and a nudge during the wait, and a job that ends, is lost or is cancelled are covered by tests
- [ ] Answers typed before this cause no message
- [ ] Only the one test the owner approved is changed
- [ ] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [ ] Lands as its own branch and pull request (the owner asked for a PR per ticket)
