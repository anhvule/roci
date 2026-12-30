# 03: A release review: fetch, drop rules, bands, one card, one investigation per kept bug

**What to build:** the goal kind `release-review`. Spec: "A release review", ADR 0002, user stories 11 to 16, 19.

- The fixed shape of the numbers per bug. With `source = "mcp"` the analyst reports it; the `bigquery` script comes with ticket 06.
- The analyst's judgement rules and merging by cause; the pure hook for the other drop rules, the floors, the bands and the lifts.
- The card with every bug, its numbers, band or drop reason, the top `review_cap` ticked, only P1 above the crash-free target.
- The fanout into `bug-investigation` goals; all are diagnosed before an investigator starts (`analysts`).
- A later review of the same release raises only what is new or moved up a band.

**Blocked by:** 01

**Status:** resolved

- [x] Unit tests of the rank hook cover each drop rule, band, lift and the floors at their edges
- [x] The same numbers always give the same card
- [x] Merged bugs use the largest user count and say so
- [x] Unticking a bug on the card starts nothing for it
- [x] Scenario tests in `packs/bug/tests` cover what the list above names
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [x] `BUILD-WORKFLOWS.md`, `README-dev.md` and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request

## Answer

**Built.** The goal kind `release-review` of the pack `bug`, with its own form (a repo and a release) and its own workflow. The steps are `locate` → `fetch` → `judge` → `write` → `card` → `fanout`, with `which-build` for a release that is not found and `stuck` and `go-on` for a step that failed twice. All of it is added: the workflow file, a part of its own at the end of `hooks.py` (every name starts with `review`), one task and one function in the script, one branch in the analyst's adapter, seven config keys with defaults and one optional key of a repo. An investigation runs as before; none of its tests is changed.

**Decided here:**

- **The numbers arrive as data of the job `fetch`**, not as a document: `roci result --data`, in the shape `review_numbers` checks. A script can take the analyst's place there and report the same (ticket 06). What the analyst judged arrives the same way and `review_marks` checks it. A refusal names the place (`bugs[2].users`) and counts as a failed step: back once, then the owner is asked.
- **The spec's step `rank` is no step.** `review_rank` is plain code, called by the hook that follows `judge`. It is tested on fixed numbers, and a shuffled input gives the same result and the same text.
- **The analyst judges only what the numbers leave.** A crash under the floors, on an old release or on an old OS is never read. The six rules still apply in the spec's order, so among the crashes that were judged the first rule that holds is the reason.
- **The bands.** The spec says "by share of users into four" and gives no shares. They are P1 from 1 %, P2 from 0.5 %, P3 from 0.1 %, P4 below: constants in `hooks.py` (`BAND_FROM`), stated on every card and in the docs. There is no config key, because a key can be added later and never taken away.
- **Above the target** means strictly above. A crash source that gives no crash-free share counts as not above, and the card says so.
- **A merged bug has the numbers of its crash with the most users**: its users, and whether it is at startup or rising. It is new only when every one of its crashes is. Its events are summed and shown only. So merging can lower a band and never lift one. The card says "between <the largest> and <the sum> users", with the cause.
- **The card is an ask with several questions**, one per ranked bug, "Investigate" or "Leave it". The tick is the recommended answer, so Telegram's "Accept all recommended" is the one tap, and the board's form the place to change ticks. Dropped crashes and those of an earlier review are in the text and have no tick.
- **`fanout` is a wait step that creates the goals itself.** The engine's fanout step leaves as soon as one child is dropped, and here a dropped investigation is an ordinary end.
- **The build is asked for once.** The review finds the commit, and each investigation starts at `diagnose` with it (ticket 01 left that open).
- **A later review** compares by the crash source's ids with every review of the same repo and release that was ranked before it, whichever started first. A bug whose band is not better than before is listed "as in an earlier review" and not asked about. One that was dropped before and has a band now counts as new.
- **The analyst's prompt.** The worker's own prompt is about one bug. The two tasks of a review bring theirs as the input `kickoff`, which the adapter renders instead. So there is still one worker for the role, with its model and its replacement, and the worker file is not changed.
- **Two copies for `judge`**: the release, and the repo's `branch` beside it, to see what is fixed there. `branch` is the new optional key of a repo, default `main`.
- `review.md` is stored by the script in a step of its own (`write`), because a hook writes no document.

**Differs from the ticket or the spec:**

- "All are diagnosed before an investigator starts": there is no investigator in the pack yet (ticket 02). What is built is the order, `analysts` (at most so many investigations whose diagnosis is not there yet), and the fact `diagnosed` of the review, true once every kept bug has its diagnosis or is over. Ticket 02's step `reproduce` has to wait for it; an investigation of a review has the input `review` with the review's goal.
- No key `source` yet: the analyst fetches, and a review without a tool in `source_tools` does not start. Ticket 06 adds the key with the script, and the exact count of users across merged crashes.
- The comment on an open bug report that got worse is ticket 04's. The review keeps the band and the users of every crash that has a band in the fact `seen`, and an investigation gets the input `band`, for the priority.
- `supported_releases` takes patterns too (`"4.*"`). "Not set" is `[]` and `""`.
- There is no spend limit for the two agent jobs of the review itself; the spec has one per bug.

**Tests.** 13 scenarios (`packs/bug/tests/review_*.json`; the pack has 35) and 51 tests in `tests/bug/test_review.py`: the rank on fixed numbers, the two shapes, the config, the flow in the simulator, the script and the analyst's two copies. They were committed before the code and failed because nothing was there. Corrected with the code, each a mistake of the fixture: the job numbers of investigations that run side by side, the order in which a merged bug names its crashes (largest first), one band that was counted wrong, and a tick of the clock where the review waits for a diagnosis. The text and the ticks of the card are pinned in five scenarios; they were taken from the code's output after reading them, so those five say that the card stays as it is, not that it was specified first. 68 rules were broken on purpose, one at a time: 66 were noticed at once. One was a floor that another lift let pass: a test was added. The other was which reviews count as earlier: the rule became "those ranked before" instead of "those with a lower goal number", with a test. The whole suite ran under `tests.leakcheck --no-skips` in 18 parts, three at a time: 3,267 tests, as many as one `discover` of `tests` found, all passed, none skipped, no leak. After that one test of the analyst's prompt was added and one sentence of that prompt changed; `tests/bug` (104 tests) and the modules at the top of `tests`, with `test_generic`, ran again the same way and passed. `ruff` finds nothing.

Left open:

- No real agent and no real crash source has run. Whether an analyst can list every crash of a large release in one run, and report it as one JSON, is not known. The numbers, the rank and the card are kept as facts of the goal, which grow with the list.
- The shares of the bands are the pack's. A home that wants its own needs a key.
- `rising` and `at startup` are what the analyst read from the crash source; nothing defines them more closely than the prompt.
- The analyst's worker has `cap = 2`, so with `analysts = 3` two run at once until that file says otherwise.
- The review hears of a new diagnosis at the next tick, so the next investigation starts up to a minute later.
- A dropped crash cannot be ticked. The owner starts an investigation of it from the form.
- A review has no Stop once its investigations run. Dropping it on the board leaves them; a parked investigation holds the review open.
- A later review does not show which investigation an earlier one started for a bug it lists.
- Two reviews of one release that run at the same time do not see each other until one is ranked.
- Ticket 02: `reproduce` waits for `diagnosed`. Ticket 04: the priority from `band`, the comment for a bug that got worse. Ticket 06: `source`, the script, exact users.
- The homes' pack suites, CI and the pull request.
