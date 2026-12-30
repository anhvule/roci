# 05: A reviewer reads the bug report against the evidence

**What to build:** Spec: user story 21.

- The role `reviewer` and the step `review`: once, before the card, with the diagnosis, the investigator's result and the drafted report.
- What it finds is shown on the card. It changes no verdict and no result of the investigator.

**Blocked by:** 02

**Status:** resolved

- [x] A report that claims more than the evidence shows reaches the card with the finding
- [x] A reviewer that fails does not hold the card back; the card says it was not reviewed
- [x] Scenario tests in `packs/bug/tests` cover what the list above names
- [x] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [x] `BUILD-WORKFLOWS.md`, `README-dev.md` and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request

## Answer

**Built**, all of it in `packs/bug`, with tests and docs. The core and the other packs are not changed. With `reviewer = true` under `[pack.bug]` a second agent reads the drafted bug report against the evidence, once, before the card, and the card says what it found. All of it is added: one config key with a default, the role `reviewer` with the worker `bug-reviewer` (`live = false`), the job step `review` of the workflow, `ReviewerJob` in `adapters/jobs.py`, and a part of its own in `hooks.py` ("The reviewer of a bug report", every name starts with `reviewer_` or `REVIEWER_`). The functions that were there call into that part in one place each: `check_config`, `route`, `_card`, `look_after` and `reports_card`. Without the key no step, prompt, input, fact or card differs.

The scenarios: `reviewer_finds_more_than_the_evidence` (two findings on the card, and the bug report is created as the analyst wrote it), `reviewer_fails` and `reviewer_is_lost` (the card follows at once and says "Not reviewed", with why), `reviewer_after_the_investigator` (the review follows the investigator's result, and the card has both), `reviewer_finds_nothing`.

**Decided here:**

- **It is off until a home says `reviewer = true`.** This is the one thing the spec does not have: its config table has no such key, and it lists `review` as a step of every investigation. A step that is always there would hold every investigation of a home as it is today at `review`, because the new worker is not live, and that breaks the compatibility rule. It would also put a job between the check and the card of every scenario and test that is there. So the step is behind a key, as the investigator is. The key is a plain true or false, because a scenario test can set a config key and cannot make a worker live. **The owner's call:** whether the default becomes `true` once the pack's workers are live.
- **When it reads.** After whatever came last before the card: the check of the diagnosis, your agreement for a bug that is no crash, or the result of the investigator. `look_after` has the one way in (`reviewer_first`, from `card`, after `inv_first`), so no step before it has a second path. A verdict that ends without a card (`not-code`, `elsewhere`, `as-designed`) and a bug that an open bug report covers in an investigation with a parent are not reviewed: there is no report to show.
- **Once.** Not again after your words changed the report, and not after "Ask the investigator again". The fact `reviewed` keeps a short hash of the report that was read; a card whose report is another one says "before the report was changed", so an old finding is not read as one about the new text. A card that was shown before the home set the key stays as it is.
- **What it reads.** `report.md`, `diagnosis.md`, the documents under `evidence/`, `result.json` when an investigator ran, the files of the form and of the investigator, and a copy of the code of the build, to look up a cited line. It opens no source: `source_tools` is empty for it, so no connector starts. The adapter is the analyst's with one difference: it may run `roci doc list` and `roci doc get`, not `roci doc put`. So it cannot change what it judges.
- **What it reports**: `{"findings": ["..."]}` as the data of its job, each finding a sentence or two, and an empty list when the report holds. A hook reads no document, and no script is needed for a list of texts.
- **It changes nothing.** `reviewer_card` sets the facts `reviewed` and `card` and no other: not the diagnosis with its verdict, not the report, not the result of the investigator. What it found is on the card, above the report, and is not sent to the tracker. The card's options are the same; to have the report say less, you reply with words, as before.
- **A reviewer that fails** (a failed job, a lost one, no `findings`, or `findings` that is no list of texts) is not tried again and you are not asked: the card comes at once with "Not reviewed" and the reason. The pack's rule "once more, then the owner is asked" is not used for this step. A report that nobody read is never said to hold.
- **At the spend limit no reviewer starts, and you are not asked to raise the limit for it.** The card says "Not reviewed", with what was used and the limit. The ask "Raise the limit, or stop" before the card would hold the card back for a review, and "Stop" there would drop a drafted report you have not seen.
- **A bug list.** Its investigations show no card of their own, so each is reviewed before it ends, and the list's card with every drafted report has what the reviewer found under that report. A finding takes no tick away. This is one line in `reports_card`.
- **At most 10 findings are on the card**, each on one line and cut at 600 characters; the card says how many more there are.
- **The stand-in.** The scenarios need no pack of their own: the reviewer's job is scripted like any other. The rehearsal's `bug_agent.py` plays the reviewer through the real `roci doc get` and `roci result --data`.

**Differs from the ticket or the spec:**

- The key `reviewer`, above. With it off, user story 21 is not met; with it on, it is.
- "A failed step is retried once and then I am asked" (story 22) does not hold for `review`, and neither does "an investigation stops at its spend limit and asks": both by the ticket's second line, that a reviewer does not hold the card back.
- The reports of a bug list are reviewed too, which the ticket does not name.
- Two tests that were there list the pack's workers and now name three: `test_the_workers_are_not_live_and_name_no_model` (`tests/bug/test_bug_pack.py`) and `test_no_worker_is_new_and_none_is_live` (`tests/bug/test_bug_list.py`). No other test that was there is changed. `BugHome` of the rehearsals makes every worker of the pack live, also the new one, and its three tests pass as they were, because the key is off there.

**Tests.** 36 tests in `tests/bug/test_reviewer.py`, 5 scenarios (the pack has 70), and one rehearsal: a running instance with the fake agent, from the form to the tap, with the finding on the card and not in what goes to the tracker. The tests and the scenarios were committed before the code. Of the 33 tests of that commit, 27 failed because nothing was there and 6 passed, which hold what is true without the key. With the code, one expectation was corrected, a mistake of the test: the goal passes through `card` on its way to `review`, as it does on its way to the investigator. The five scenarios were made from two that are there, with the cards written out before the code, and none was corrected. 43 rules were broken on purpose, one at a time: 42 were noticed at once. For the last one (`spend_limit = 0` is no limit) a test was added. Two more tests were added and two made sharper while writing that list.

The whole suite ran under `tests.leakcheck --no-skips`, per test folder and the modules at the top of `tests` as one part, three at a time: 18 parts. `tests/live` holds no tests. One test failed, the second of the two above, and was brought up to date; the folder `tests/bug` then ran again, 370 tests. All passed, none was skipped and no leak was found. `ruff` finds nothing, and `roci test packs/bug --with packs/core` passes 70 of 70.

Left open:

- No real agent has run as the reviewer. The worker is `live = false`; the first live run should show whether it keeps to the shape, and whether what it finds is worth the reading.
- With `reviewer = true` and the worker not live, an investigation waits at `review`, as it waits at its first step with the analyst not live. The docs say so.
- What the reviewer found is not checked for an e-mail address or a device id. It is shown to you and not sent to the tracker; its prompt says to name no user.
- There is no way to ask for a second review, of a report you changed or after the investigator ran again. The card says that the report was changed since.
- The reviewer's job has the time limit of any job and no shorter one. One that runs long holds the card until it ends.
- The findings are on the card and in the fact `reviewed`, not in a document of the goal.
- A release review and a bug list are not told that a report was not reviewed: only the card of the investigation, and the list's card of reports, say so.
- The homes' pack suites, CI and the pull request.
