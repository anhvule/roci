# 07: The smoke check can pass on a home with errors of ended goals and with no tailnet route

**What to build:** found when the smoke check of ticket 05 was first run against a live instance. It fails there on two things that an update did not cause and cannot fix:

- `errors`: a `core:error:<goal>` key stays in the database when its goal is over (seen: three goals in state `dropped`, each with a template error from its first step). The check fails on every such key for ever.
- `doctor`: `roci doctor` fails its `tailnet route` check on a machine with no tailscale. The smoke check takes any failed doctor check as its own failure.

Rules:

- A `core:error:*` key whose goal is over (done, dropped, or whatever the model calls final) does not fail the check. It is printed as a note, with the goal's state. A key of a goal that is not over fails as today, and so does a key that names no goal the database knows.
- A new option names a doctor check that may fail on this home (repeatable, for example `--doctor-may-fail "tailnet route"`). Such a failure is printed as a note. Without the option the check is as today. A named check that passes is not an error.
- The script stays read-only without `--tell`. `roci doctor` itself does not change.
- The rehearsal covers both: an error key of an ended goal, and a doctor check that is allowed to fail.

**Blocked by:** nothing

**Status:** ready-for-agent

- [ ] Tests first, failing on main
- [ ] No existing test is changed, or each change is listed with its reason
- [ ] The full test suite still passes with `--no-skips`
- [ ] Lands as its own branch and pull request
