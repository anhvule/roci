# 10: A query of the export has a byte limit

**What to build:** Spec: "A release review" (`fetch`). Today a query that `packs/bug/adapters/export.py` sends through the vendor's command line has no limit on the bytes it may bill. One wrong table name or date range can cost a lot before anybody sees it.

- Every query the adapter sends carries the command line's own limit on the bytes it may bill, so the vendor refuses a query over it before it runs.
- A new optional key under `[pack.bug]` sets the limit, with a safe default. The load refuses a value that is no whole number of bytes or is below zero. Whether 0 can mean "no limit" is yours to settle; if it can, the docs say plainly that it takes the protection away.
- A query the vendor refuses for the limit ends as a failure that the owner can read: it names the key, the limit and what the query would have needed when the vendor says so. Nothing is retried with a higher limit, and no number is guessed.
- The limit holds for the script tasks `numbers` and `count`, and for the trigger's own query.

**Blocked by:** 06

**Status:** needs-triage

- [ ] Every query carries the limit: tested with the command line faked, for each place that queries
- [ ] A refused query is a failure with the key and the limit in its words, and nothing runs again
- [ ] The new key is optional with a default; a config without it loads as before; a bad value stops the load with the key's name
- [ ] Scenario tests in `packs/bug/tests` cover what the simulator can show of the above
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] `BUILD-WORKFLOWS.md`, `README-dev.md` and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request
