# 29: A front-door turn runs once for one message

**What to build:** one message from the owner can start two front-door turns. This is why `tests.agents.test_service.ThreadTest.test_threads_route_replies_and_run_front_door_turns` fails now and then (`2 != 1` calls, 7 of 25 runs beside a full suite). The test is right; the product is wrong. The code is older than tickets 01 to 28.

How it happens (`roci/agents/service.py`):

- `handle_said` stores the queued turn (its `FD_KV` key) and the cursor in one transaction, then puts the item on the in-memory queue after it (lines 165-168).
- `_frontdoor_loop` (617-633) calls `pending_frontdoor()` whenever its queue read times out. That reads the same key from the store and runs the turn.
- The `put` then lands, and the loop runs `frontdoor_turn` for the same message again. Neither path checks that the key is still there.

It was reproduced on demand by delaying only the `put` by 0.2 s: two agent calls, two turns. In a live instance the loop waits 1.0 s, not 0.02 s, so it is rarer, but each hit is a second paid agent turn. The action keys (`said:<seq>:<type>:<index>`) drop a second answer that is the same; a different one could add actions.

Rules:

- One stored message gives one front-door turn, whichever of the two paths sees it first, also when the service restarts between them.
- A queued turn still survives a restart, as `test_a_queued_front_door_turn_survives_a_restart` checks.
- No stored event, config key, CLI flag or HTTP route changes.

**Blocked by:** nothing

**Status:** ready-for-agent

- [ ] A test first that fails on main every time, not now and then (hold the `put` back until the loop has read the store)
- [ ] `tests.agents.test_service` passes 200 times in a row beside a running full suite
- [ ] `tests/agents/test_service.py:76` no longer proves "one turn" by sleeping 0.1 s
- [ ] The full test suite still passes, also under `tests.leakcheck`
- [ ] Lands as its own branch and pull request
