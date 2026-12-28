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

**Status:** resolved

- [x] A test first that fails on main every time, not now and then (hold the `put` back until the loop has read the store)
- [x] `tests.agents.test_service` passes 200 times in a row beside a running full suite
- [x] `tests/agents/test_service.py:76` no longer proves "one turn" by sleeping 0.1 s
- [x] The full test suite still passes, also under `tests.leakcheck`
- [ ] Lands as its own branch and pull request

## Answer

The front-door thread now runs a turn it takes from the queue only while the turn's key (`agents:fd:<seq>`) is still stored. It is one condition in `AgentService._frontdoor_loop`. A turn that is done has removed its key, so the item that arrives late, or a second time, is dropped.

Why one check is enough:

- Every item on the queue has a stored key: `handle_said` stores the key before the `put`, and `start` queues from the stored keys.
- A turn removes its key when it ends, also when it fails. A turn put off after a network error keeps it, with its retry time, and is tried again from the store as before.
- Only the front-door thread runs these turns, and the check and the turn are in that thread, so nothing runs between them.

The tests (`tests/agents/test_service.py`), both with `2 != 1` agent calls on the base, 20 of 20 runs:

- `test_a_put_that_lands_after_the_loop_read_the_store_starts_no_second_turn`: the router's `put` is held back until the front-door thread has run the turn from the store, then it lands.
- `test_a_turn_queued_twice_by_a_stop_and_a_start_runs_once`: the service stops with the turn on its queue, and the next start queues it again from the store.

Neither sleeps to show "one turn". They wait until the front-door thread has taken everything from its queue, then stop the threads, which lets a turn that had begun end first. After that the counts are final.

One existing test was changed: `test_cursor_moves_with_the_queued_turn`. The `time.sleep(0.1)` is gone. It now stops the service and checks that nothing is left that could start a turn: no message to route, no stored turn, an empty queue. What it expects is the same.

With the fix, `tests.agents.test_service` passed 200 of 200 runs in a row. Beside it the full suite (2,312 tests, in two streams) ran again and again under `tests.leakcheck`, 108 part runs with no failure.

Left open:

- `test_threads_route_replies_and_run_front_door_turns` is as it was. It would catch this bug only now and then; the new test catches it every time.
- A turn that is cut off while the agent call runs (the core stops) still runs again after the restart, because the key is removed when the turn ends. That is the rule "a queued turn survives a restart"; the second call is paid.
- `stop` waits 5 s for each thread. A turn that takes longer still runs when `stop` returns, and a `start` in the same process after that would give two front-door threads. The daemon never starts a stopped service again, so this is not reached today.
- The queue now only wakes the front-door thread; the store decides what runs. The queue could be replaced by an event. Not done here: it is a refactor.
- The module text of `service.py` and `README-dev.md` say the service has two threads. It has three: the router, the front door and the other agent turns. Not changed here.
- Tested with the fake agent backend only, not in a live or rehearsal instance.
- The homes' pack suites were not run here.
