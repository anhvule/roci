# 07: Every broad except logs

**What to build:** When the core or the runner catches an unexpected error and carries on, the error always appears in the log. Today the package has about 126 broad `except Exception` blocks. Most log what they caught, but a few go straight to `pass`, `continue` or `return`, so the error is lost. Known silent ones are in the runner's adapter lookup, in the API's wake-up callback and in the API's quota seeding at start-up; search for the rest.

Keep each catch. The pattern "one bad pass must not end the runner" is right and stays. Only add a log line that gives the exception type and message, in the style the surrounding code already uses. State the rule in the developer notes: a broad except must log.

**Blocked by:** 03 (Lint check in CI)

**Status:** ready-for-agent

- [ ] No broad `except Exception` block in the package goes to `pass`, `continue` or `return` without logging the exception type and message
- [ ] No catch was removed or narrowed, and no error that used to be swallowed now propagates
- [ ] The developer notes state the rule
- [ ] The full test suite still passes
- [ ] Lands as its own branch and pull request (the owner asked for a PR per ticket)
