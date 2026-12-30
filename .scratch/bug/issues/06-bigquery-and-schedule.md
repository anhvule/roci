# 06: The queryable crash source and daily reviews of a new release

**What to build:** Spec: "A release review" (`fetch`), user stories 15, 20.

- A script that queries the export through the vendor's command line and returns the fixed shape, with exact user counts across merged bugs.
- A trigger that notices a release's first appearance and, with `schedule = true`, starts a review each day of its first 7 days.
- With `source = "mcp"` and `schedule = true` the load stops and says why.

**Blocked by:** 03

**Status:** resolved

- [x] The script is tested with the command line faked
- [x] A release already seen starts no second series of reviews
- [ ] Scenario tests in `packs/bug/tests` cover what the list above names
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [x] `BUILD-WORKFLOWS.md`, `README-dev.md` and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request

## Answer

**Built**, all of it in `packs/bug`. The core is not changed, and with the defaults a review runs as before.

- **The script.** `adapters/export.py` queries the export through the vendor's command line `bq` and reports the fixed shape of ticket 03: the users of the release, the share that met no crash, and per fatal crash its users, its events, new, at startup, rising, its releases and OS versions. With `source = "bigquery"` the step `fetch` of a release review is a job of the script worker in place of the analyst (`route`), and what it reports goes through the same check (`review_numbers`).
- **Exact users of a merged bug.** Which crashes have one cause is known only after `judge`. So a new step `count` follows it, only with the export and only when something was merged: the script counts how many users met any crash of the group, each user once. The rank takes that number, the band comes from it, and the card says "each user counted once" in place of "between <the largest> and <the sum>".
- **Daily reviews.** A trigger `releases` asks the export of each repo once an hour which releases have fatal crashes. A release it had not seen gets the event `bug.release.day` on each of its first 7 days, and an `[[on_event]]` row starts a `release-review` for each. A release that was seen is kept for good, so it starts no second series.
- **The load.** `schedule = true` with `source = "mcp"` stops the load: `pack.bug.schedule: needs source = "bigquery". With "mcp" only an agent can see a new release, so no review starts by itself`.

**Decided here:**

- **Where the export is: a new optional key of a repo**, `export = { crashes = "<project>.<dataset>.<table>", sessions = "..." }`. The spec has `source` and no key for the tables, and each app has its own. Both are needed: the crash events alone do not say how many users ran the release. A name is checked at load, because it goes into a query between backticks. A review of a repo without them does not start, and says what to set.
- **What the numbers mean.** The export has no mark for "at startup" or "rising", and ticket 03 left both to the analyst's reading. In code they are: the users of the release are the installations with a session of it; crash-free is one minus the installations with a fatal crash, by those users (left out when that is more than the users); new means none of its fatal events is on a release with a lower number; at startup means half or more of its events came in the first 5 seconds of their session; rising means more users on each of the last three whole days than on the day before. All of it over the last 90 days. These are constants of the script, stated in the docs.
- **No new worker.** The script worker `bug-files` runs it: `files.py` loads `export.py` by its path for the tasks `numbers` and `count`. A new worker would be one more to switch live, and two tests of tickets 01 and 07 list the pack's workers.
- **The analyst still judges, with its tools.** The export gives numbers; the stack of a crash is read through `source_tools` as before. So a review still needs a tool there, also with `source = "bigquery"`.
- **A crash is named by the frame the crash source blames** (function, file and line), because the export has no title. It has no link.
- **A count that cannot be is refused**: fewer users than the largest crash of the group, or more than all of them together. That counts as a failed step: once more, then the owner is asked.
- **The release is a parameter of a query**, never part of its text, and so are the ids of crashes. Only counts are read out: no query selects an identifier of a user.
- **When a release is new.** It is new when the trigger sees it for the first time; its first day starts then, and a day is 24 hours. What the export holds at the first look of a repo is noted and starts nothing, as the core does with events from before. A day the core was down is not made up for.
- **One subject per day** for the event row, so a review that still waits for the owner holds back none. From the second day on a review raises only what is new or moved up a band, which ticket 03 built.
- **A query that fails is a failed poll** for the whole trigger: the cursor stays, `roci doctor` and the board show the vendor's words, and the next poll looks again.

**Differs from the ticket or the spec:**

- "A script that ... returns the fixed shape, with exact user counts across merged bugs": these are two tasks of the script at two steps, because the merging comes between them.
- User story 15 says that merging never lifts a band by counting users twice. With the export a merged bug can now have a better band than its largest crash, because each user is counted once. Without the export nothing changes.
- The third box is not ticked. The three new scenarios (`review_from_the_export`, `review_count_refused`, `review_without_its_export`) cover the script's place in a review. A trigger and a refused load are no steps of a workflow, so a scenario cannot hold them: they are in `tests/bug/test_export.py`.
- `repos[].export` is a key the spec does not list.

**Tests.** `tests/bug/test_export.py` (45 tests) and the three scenarios were committed before the code and failed because nothing was there; the tests that hold what stays as it is passed. With the code came `tests/rehearsal/test_bug_export.py`: a running instance, the real script as a job, and `fake_bq.py` on the PATH in place of `bq`. No test that was there is changed. 52 rules were broken on purpose, one at a time: 46 were noticed at once. Of the other six, four showed a weak test, each now sharper (a count of users with a crash that also took crashes the app survived; a command line that cannot be run; `schedule = 1`; a third key of `export`), and two came from one check in "new" that did nothing and hid another: it is removed. All that are left are noticed.

The whole suite ran under `tests.leakcheck --no-skips`, per test folder and three at a time: 17 folders and the modules at the top of `tests`, 3,429 tests, as many as one `discover` of `tests` finds (`tests/live` holds no test: its scripts are run by hand); all passed, none was skipped, and there was no leak. After that only this file was changed, and `tests/test_generic.py` ran again. `ruff` finds nothing. The scenarios of `packs/bug` pass (55 of 55).

Left open:

- **No real export was queried.** The four queries were written from the vendor's published schema and have never run. The first live run has to show that they are right, and what they cost: no query has a limit on the bytes it may bill.
- "At startup" rests on the session id of a crash event being the id of its session. The vendor's page does not say so outright. If they differ, no crash is "at startup": a lift is lost, none is given wrongly.
- What new, at startup and rising mean, and the 90 days, are the pack's. A home that wants its own needs keys.
- A crash from the export has no link, so the card has none and an investigation is told "the crash <id> in the crash source". A pattern per repo could make one.
- A home with the export and no tool for its crash source cannot run a review: the analyst has no stack to read. The script could store the stacks as a document of the review.
- Every release that shows in the export starts a series, a test build too. There is no key that says which releases count.
- The 7 days count from the first fatal crash the trigger sees, not from the day the release went out.
- The batch table of an export is a day behind; the owner chooses which table to name.
- A release that left the export before the trigger's first look, and has a crash again later, counts as new.
- With two repos, a query that fails for one stops the events of the other until it works again.
- `bq` has to be installed and signed in on the runner's machine, and for the schedule on the core's too. Nothing checks that before the first query.
- The event row shares the core's cap of 12 started goals an hour with every other row.
- Tickets 02 and 09 were built at the same time. What this one changed in shared files: in `hooks.py` one line each in `route`, `check_config`, `review_rank`, `_met`, `_review_line`, `_review_no_start`, two in `_one_bug` and `review_after_judge`, and a section at the end where every name starts with `export` or `_export`; in `adapters/files.py` one function before `run`, two lines in it and one `DONE.update`; in `pack.toml` two config keys, one `[[trigger]]` and one `[[on_event]]`; in `release-review.toml` the step `count`, the hook of `fetch`, and two `moves`.
- The homes' pack suites, CI and the pull request.
