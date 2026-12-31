# 10: A query of the export has a byte limit

**What to build:** Spec: "A release review" (`fetch`). Today a query that `packs/bug/adapters/export.py` sends through the vendor's command line has no limit on the bytes it may bill. One wrong table name or date range can cost a lot before anybody sees it.

- Every query the adapter sends carries the command line's own limit on the bytes it may bill, so the vendor refuses a query over it before it runs.
- A new optional key under `[pack.bug]` sets the limit, with a safe default. The load refuses a value that is no whole number of bytes or is below zero. Whether 0 can mean "no limit" is yours to settle; if it can, the docs say plainly that it takes the protection away.
- A query the vendor refuses for the limit ends as a failure that the owner can read: it names the key, the limit and what the query would have needed when the vendor says so. Nothing is retried with a higher limit, and no number is guessed.
- The limit holds for the script tasks `numbers` and `count`, and for the trigger's own query.

**Blocked by:** 06

**Status:** resolved

- [x] Every query carries the limit: tested with the command line faked, for each place that queries
- [x] A refused query is a failure with the key and the limit in its words, and nothing runs again
- [x] The new key is optional with a default; a config without it loads as before; a bad value stops the load with the key's name
- [x] Scenario tests in `packs/bug/tests` cover what the simulator can show of the above
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [x] `BUILD-WORKFLOWS.md`, `README-dev.md` and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request

## Answer

**Built**, all of it in `packs/bug`. The core is not changed.

- **The key.** `max_bytes_billed` under `[pack.bug]`: the most bytes one query of the export may bill, a whole number of bytes. Not set, it is `10_000_000_000` (10 GB). The load refuses anything that is no whole number (`1.5`, `10e9`, `"10GB"`, `true`, a list, a table) and anything below zero, with `pack.bug.max_bytes_billed: ` in the message.
- **Every query carries it**, as `--maximum_bytes_billed=<bytes>`, a flag of `bq query`. `command` and `query` in `adapters/export.py` take the limit as their last argument, and when it is left out it is the default: no caller sends a query without one by forgetting it. The three places that query get it in two ways: the hooks give it to the jobs `fetch` (task `numbers`) and `count` as the input `max_bytes_billed`, and the trigger `releases` reads it from the config.
- **A refused query.** The script knows the vendor's refusal by its words (`Query exceeded limit for bytes billed`, or the reason `bytesBilledLimitExceeded`) and raises `OverLimit`. Its words name the key, `[pack.bug]`, the limit, and what the query would have needed when the vendor's words hold `<n> or higher required`; they fit the 500 characters of a job's summary. The job fails with them and reports `{"over_limit": {key, limit, needs}}` as its data.
- **Nothing runs again.** The script sends no further query of that job: the second query of `numbers` is not sent, nor the count of a later group. And the review does not try the step once more, as it does after any other failure: it goes to the owner at once ("Try again" or "Stop"), because the same query with the same limit is refused again. No code path raises the limit or works one out.

**Decided here:**

- **0 means no limit.** Then no query carries the flag. `spend_limit` of the same table reads that way already ("0: no limit"), so an owner would expect it, and without it a limit of zero bytes would have no meaning the vendor's docs state. `BUILD-WORKFLOWS.md`, the comment in `pack.toml` and the CHANGELOG say plainly that it takes the protection away.
- **10 GB by default.** The queries read a few narrow columns of the last 90 days, so this is far above what a small or middle app needs and far below one wrong table of a whole project. An app whose export is larger gets the refusal with the number it needs, and raises the key once. I could not measure a real export: see "Left open".
- **The name is the vendor's**, shortened: `max_bytes_billed` for `--maximum_bytes_billed`, so an owner who knows the command line knows the key.
- **A refused query skips the second try.** The ticket says "nothing runs again"; a second try of the step would send the same query once more. `_review_failed` got an optional `final`, and only this failure sets it. The card then says "did not work", not "did not work, twice".
- **How the hook knows that it was the limit: the job's data, not its words.** `files.py` reports the `data` of the error with `roci result --failed --data -`, which the CLI takes already. Any other failure reports its words only, as before.
- **A job without the input gets the default limit**, not none: a job that an older core made and a newer script runs.
- **A refusal is blamed on the key only when the pack sent a limit.** With `max_bytes_billed = 0` the same words of the vendor (a limit of the project's own) are an ordinary failure with the vendor's words.

**Differs from the ticket:**

- "Nothing runs again" does not hold for the trigger, and cannot: a refused query is a failed poll, and the next poll, an hour later, sends the same query with the same limit. The vendor refuses it before it runs. `roci doctor` and the board show the words with the key and the limit until the owner changes something. To stop asking, the trigger would have to keep the refusal in its cursor, and a failed poll keeps no cursor.
- The owner's own "Try again" on the card sends the query again, with the limit the config has then. That is the owner's act, after raising the key or correcting a table.
- Three expectations that were there name the limit now, each still an exact comparison: the command line of a query (`test_the_command_line_gets_the_query_and_its_parameters_as_arguments`) and the inputs of the jobs `fetch` and `count` (`test_the_script_fetches_in_place_of_the_analyst`, `test_the_users_of_a_merged_bug_are_counted_before_the_rank`). The ticket changes what they pin. The rehearsal test that was there got one more line: each call carries the default limit. No test is removed, skipped or made to hold less.
- The two `moves` of the workflow that lead to `stuck` say in their words that a query over its byte limit leads there too. No step and no move is new.

**Boxes left unticked:** "Nothing is renamed or removed; a home's existing packs and config load unchanged": nothing is renamed or removed (the diff adds one config key, one job input, one optional argument of two functions and of one helper), and a config without the key loads as before (tested); what the homes' own packs do is the overseer's to run. "What CI runs passes": both ran here and passed, see below; CI itself did not run. The homes' pack suites and the pull request are the overseer's.

**Tests.** 20 new tests in `tests/bug/test_export.py`, two scenarios (`review_query_over_the_limit`, `review_count_over_your_limit`) and one rehearsal test (`tests/rehearsal/test_bug_export.py`: a running instance, the real script and CLI, and `fake_bq.py` refusing the query in the vendor's words) were committed before the code. 15 of the 20 failed because nothing was there, as did both scenarios, the rehearsal test and the changed expectations; the other five hold what stays as it is (no limit with 0, a value of the key is kept as it is written, another failure reports its words only, no limit for the analyst, once more for any other failure) and passed. With the code all pass. Then 27 rules were broken on purpose, one at a time (no flag, 0 sent as a limit, the input ignored, the trigger ignoring the config, a guessed number, a query asked again with twice the limit, each part of the load check, once more after a refusal, and so on): each was noticed.

The whole suite ran under `python3 -W error::ResourceWarning -m tests.leakcheck --no-skips`, per test folder and three at a time: 17 folders and the modules at the top of `tests`, 3,609 tests, as many as one `discover` of `tests` finds (`tests/live` and `tests/fixtures` hold no test); all passed, none was skipped, and there was no leak. After that only this file was changed, and `tests/test_generic.py` and the lint ran again. `ruff` finds nothing. The scenarios of `packs/bug` pass (75 of 75).

Left open:

- **No real export was queried, and `bq` is not on this machine.** The flag and the words of the refusal are from the vendor's reference and from a published example of the message (`Query exceeded limit for bytes billed: 100. 10485760 or higher required.`), not from a run. If the vendor words a refusal otherwise, the query still does not run: the job then fails with the vendor's own words, and is tried once more like any failure.
- Whether 10 GB fits a real export is not known. The first live review shows it: either it runs, or the refusal names what it needs.
- The vendor bills at least 10 MB for a table a query reads, by that example. A limit below that would refuse every query; the load does not refuse such a value, and the docs do not say it.
- A value above what the vendor's flag can hold (a 64-bit number) loads, and each query then fails with the vendor's words about the flag.
- The limit is per query, not per review or per day. A review sends two queries and one per merged bug; the schedule one per repo and hour.
- One limit for all repos. A repo with a much larger export than the others needs the key at the size of the largest.
- The trigger asks again each hour after a refusal, as said above.
- The config is read when the instance starts, so a raised key holds after a restart; "Try again" before that sends the old limit and is refused again.
- The homes' pack suites, CI and the pull request.
