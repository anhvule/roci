# 04: Flaky PWA test diagnosed and fixed

**What to build:** The board test that checks "a stopped core still opens the app from the cache" passes every time, and the reason it used to fail is known.

The failure seen: after the core stops and the page reloads, the stale banner is visible but the page's stale flag is empty. The board sets the flag and shows the banner in one step, so something clears the flag between the test's two checks. Find what clears it while the core is down. The first thing to rule out is a response served from the service worker's cache being counted as a live answer from the core.

Diagnose before changing the test. If the board briefly treats cached data as live (which would also re-enable its buttons), that is a real bug: fix the board and keep the test as it is. If the board is right and the test reads the flag too early, make the test wait for the flag.

**Blocked by:** 01 (CI runs the test suite)

**Status:** resolved

- [x] The pull request states the cause of the failure and how it was confirmed
- [x] If the board showed cached data as live, the board is fixed and a test covers it
- [x] The test passes 50 runs in a row locally
- [x] The rest of the board's browser tests still pass
- [x] Lands as its own branch and pull request (the owner asked for a PR per ticket)

## Answer

The board was right; the test's stopped core was not really stopped. `ApiServer.stop()` closes only the listening socket, so its handler threads went on answering over connections Chrome kept open. Those live answers cleared the stale flag, and could also load the Events view where the test expected an error. The board tests' server now closes its open connections on `stop()`, as a core's process does when it exits. No cached data was shown as live, so the board is unchanged.
