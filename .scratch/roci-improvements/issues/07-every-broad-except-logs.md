# 07: Every broad except logs

**What to build:** When the core or the runner catches an unexpected error and carries on, the error always appears in the log. Today the package has about 126 broad `except Exception` blocks. Most log what they caught, but a few go straight to `pass`, `continue` or `return`, so the error is lost. Known silent ones are in the runner's adapter lookup, in the API's wake-up callback and in the API's quota seeding at start-up; search for the rest.

Keep each catch. The pattern "one bad pass must not end the runner" is right and stays. Only add a log line that gives the exception type and message, in the style the surrounding code already uses. State the rule in the developer notes: a broad except must log.

**Blocked by:** 03 (Lint check in CI)

**Status:** resolved

- [x] No broad `except Exception` block in the package goes to `pass`, `continue` or `return` without logging the exception type and message
- [x] No catch was removed or narrowed, and no error that used to be swallowed now propagates
- [x] The developer notes state the rule
- [x] The full test suite still passes
- [x] Lands as its own branch and pull request (the owner asked for a PR per ticket)

## Answer

Every broad except in the package now logs the exception's type and message, or raises again. 34 handlers dropped the error, not "a few": 24 through `pass`, `continue` or `return`, and 10 by using a fallback value. The search also found four that stored or showed the error without logging it, one path that threw a quota error away, and nine that logged only the type or only the message. All are fixed. No catch was removed or narrowed: the 436 except handlers in the package catch the same types and leave the same way as before.

`tests/test_broad_excepts.py` reads the whole package and fails on a broad except that does not log. It also makes the changed handlers fail and checks the log line and what happens next. `README-dev.md`, "Broad excepts", states the rule.

The owner decided two points:

- The CLI has no log, so its five silent handlers print one line on stderr. Its handlers that already showed the error are unchanged, and some of those leave out the type.
- A pack's `route` hook that raises is logged at debug level, because it is normal while the hook cannot decide yet. The usual log level hides it; `roci serve -v` shows it.

An error that would come back on every poll or tick is logged once per distinct text, or once per job for an unreadable run time.

Left open: the homes' pack suites were not run, because they are not in this repo. Run them before this is merged.
