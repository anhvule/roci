# 36: Words that will never be typed do not cancel a sleep

**What to build:** `SessionSleeper.tend_sleep` (`roci/runner/sleeping.py:142`) asks `self.client.inbox(jid)` whether words wait, although the class is given `pending`. `Runner._pending` leaves out on purpose: answers to an earlier attempt (ticket 21), the line of a closed dialog meant for another session (ticket 23), and `only_at` words for another time. Those still cancel the sleep with "words wait for it", though they will never be typed into this session. The sleep mark is lost for that round, and two places disagree on what "words wait" means.

Rules:

- A sleep is cancelled only for words that would be typed into this session.
- `_pending` also writes `session.input.withdrawn` as it reads (`roci/runner/runner.py:1795-1831`). The sleep pass must not add writes it did not make before; if that needs a read-only form of `_pending`, add one and use it here only.
- The `only_at` withdrawal at `runner.py:1824` gets the same `ClientError` guard as the two beside it (1841-1846, 1886-1892).
- What tickets 18, 21, 23 and 25 built stays.

**Blocked by:** 32 (same file), live-testing 02

**Status:** ready-for-agent

- [ ] Tests first, failing on main: one for each kind of words left out
- [ ] No existing test is changed, or each change is listed with its reason
- [ ] The full test suite still passes
- [ ] Lands as its own branch and pull request
