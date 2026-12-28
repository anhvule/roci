# 31: A wake whose terminal does not start is not tried on every pass for ever

**What to build:** ticket 25 made a wake whose terminal did not start get tried again. It set no limit. After `session.woke` is stored, a `BackendError` from the start sets `mem.resume_failed` and returns (`roci/runner/runner.py:3196-3207`, reached through `tend_asleep` in `roci/runner/sleeping.py:214` from `runner.py:2414-2417`). Nothing on this path reads `resume_failed` or `max_resumes`.

Scenario: the terminal backend is down for an hour. Every pass runs the adapter's `before_start` hook (`runner.py:3131-3136`), tries one start and writes one "resume (fresh) failed" line. The job never reaches `recovery.decide`, so it never goes lost and the manager is never asked.

Rules:

- Tries are spaced out (the wait grows up to a cap), not one per pass.
- After the limit that already applies to other resumes, the job goes the way a session that cannot be recovered goes today: `recovery.decide` sees it.
- The words that woke the session are kept and typed once if a later start works; if the job goes lost, the owner is told they were not typed, as for other untyped words.
- The log names the job and the terminal once while the failure lasts.
- What tickets 18, 25 and 27 built stays. No new event kind, config key, CLI flag or HTTP route. If a new config key is the only good way to set the limit, it is optional with today's resume limit as its default.

**Blocked by:** live-testing 02

**Status:** ready-for-agent

- [ ] Reproduced on main first with the fake backend: starts tried and hook calls over 60 passes
- [ ] Tests first, failing on main: the start fails for ever; fails three times then works; the runner restarts in between
- [ ] No existing test is changed, or each change is listed with its reason
- [ ] The full test suite still passes
- [ ] Lands as its own branch and pull request
