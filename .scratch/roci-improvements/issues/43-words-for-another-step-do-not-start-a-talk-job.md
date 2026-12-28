# 43: Words for another step are not moved to a talk job that starts an agent for nothing

**What to build:** found while ticket 36 was done (bead ro-moa), and made possible by it.

- `engine.talk.rehome` (`roci/engine/talk.py`) moves an unsent inbox item to a new talk job when its session is gone. It also moves an item with `only_at` although the goal is not at that step.
- The runner then withdraws that item in the talk job, because it is for another step. The talk job's agent has started with nothing to say: one agent start, and its quota, for nothing.
- How it comes about: words for another step reach a done job whose session is marked asleep, between the runner's typing pass and its sleep pass of one tick; the session closes, and the core steps before the runner's next tick. Before ticket 36 such words cancelled the sleep, so it did not happen.

Rules:

- `rehome` does not move an item whose `only_at` is not the goal's step. It is withdrawn there, or left for the step it names; say which in the answer, and what the owner is told, if anything.
- An item with no `only_at`, or one for the goal's step, is moved as today.
- What tickets 21, 23 and 36 built stays. No new event kind or field.

**Blocked by:** nothing

**Status:** ready-for-agent

- [ ] Reproduced on main first, with the count of agent starts
- [ ] Tests first, failing on main
- [ ] No existing test is changed, or each change is listed with its reason
- [ ] The full test suite still passes; `roci test` prints the same for the built-in packs
- [ ] Lands as its own branch and pull request
