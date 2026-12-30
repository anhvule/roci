# 02: A home's investigator reproduces the bug, and "Fix it" hands it on

**What to build:** Spec: "The investigator", ADR 0002, user stories 6, 19, 23.

- `investigator` and `fixer` in config, each a goal kind and inputs with the placeholders the spec lists.
- The step `reproduce`: a child goal, followed to its end; its `result.json` read and checked against the fixed shape; one that does not fit parks the investigation with the reason.
- The choice of the good release. A control run that failed: "also present on".
- The card gains Fix it (verdict `fix`, with a `fixer`) and Ask the investigator again (after `cannot-reproduce`). The report shows the reproduction, the control run, the suspect change and what was tried.
- `investigators`: so many child goals at once; the spend limit counts the child as far as the ledger has it.
- A stand-in investigator kind under `tests/fixtures`.

**Blocked by:** 01

**Status:** resolved

- [x] With no `investigator` the step is skipped and nothing else changes
- [x] Each value of `reproduction` and `control` reaches the report in a scenario
- [x] With no `fixer` the button is not offered
- [x] Scenario tests in `packs/bug/tests` cover what the list above names
- [x] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [x] `BUILD-WORKFLOWS.md`, `README-dev.md` and a dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request

## Answer

**Built.** With `[pack.bug.investigator]` an investigation has its bug reproduced by a goal of the kind the home names, and with `[pack.bug.fixer]` its card offers "Fix it". The pack still builds and runs nothing. All of it is added: three steps of the workflow (`reproduce`, `result`, `hand-on`), two options of the card, a part of its own in `hooks.py` ("The investigator and the fixer of a home", every name starts with `inv_` or `INV_`), one task of the script with its functions, three config keys with defaults, three names of the report template. The functions that were there call into that part in one place each. Without the two keys no step, prompt, input, fact or card differs: the tests of the pack from before pass unchanged.

**Decided here:**

- **When it runs.** After a diagnosis with the verdict `fix` or `cannot-reproduce`, before any card: for a crash with its steps at once, for any other bug after the owner agreed what counts as reproduced. The other verdicts, and a bug that an open bug report covers in an investigation with a parent, end as before. `look_after` has the one way in (`inv_first`, from `card`), so no step before it has a second path. Only a card that was never shown is passed by: an investigation from before the home named an investigator keeps its card.
- **The child is followed by its state.** `reproduce` is a wait step that creates the goal (`CreateGoal`, key `<goal>:investigator:<n>`, the title of the diagnosis) and waits: done, and its result is read; parked or dropped, and the owner is asked, with its reason. "Try again" starts a new goal and drops a parked one, or takes the result of the old one when the owner resumed it and it is done by then.
- **The result is read by the script, in a step of its own** (`result`, the worker `bug-files`), because a hook reads no document and no job of another goal. It asks the API for the child and takes its document `result.json`, else the data of its last job that reported some. So a kind may store a document or just report data. One that fits is kept as the investigation's own `result.json`, and `report.md` is made again with it.
- **The shape** is checked by `result_shape`, plain code: the three words are required, the rest may be left out, a key it does not know is not read. `proven` with `cannot-reproduce` is refused. The words of `suspect`, `tried` and `notes` are also checked for an e-mail address or a device id, whatever the template holds, because the card shows them.
- **A result that does not fit parks the investigation where it is**, at `reproduce`, with what is wrong and the child's id as the reason. Not `end.parked`: with `manager = false` a resumed goal leaves that for `end.dropped`. Resumed, the investigator is asked again with a new goal.
- **The verdict of the investigator is that of the investigation.** The fact `diagnosis` takes it and keeps the analyst's as `read_as` when the two differ; the card says so. `fix`: the card. `cannot-reproduce`: the card, with "Ask the investigator again". `not-code`, `elsewhere`: the investigation is done with a message of what the investigator found, and no bug report.
- **The good release is chosen by the script**, in the task `check`, which has the repo (`good_release`, plain code). The owner's comes first: a release, a branch or a commit, found by the rules of the build. One that is not in the repo gives no control run and is said, never a nearby one. Else, for a crash, what the analyst read from the crash source: one optional line of the diagnosis, `**Good release:**`, which the analyst is told about only with an investigator and when the owner named none. Else the newest tag of the repo's pattern in the history of the build, other than its own. The message under the diagnosis says which release it is and how it was chosen.
- **`{tag}`** is the tag of the build, or its full commit when the build is a branch, a commit or a build number. `{good_tag}` the same for the good release. `{diagnosis}` and `{result}` are full paths, which the script reports (`paths`). A value of `inputs` that is no text is passed on as it is.
- **Also present.** A control run that failed is said on the card and in the report. A release review hands down one more input, `band_not_new`: the band without the lift for "new". The investigation takes it once the control run failed, for the card and for the priority of the bug report, and the card says what the band was.
- **The report.** The template has `{control}`, `{suspect}` and `{notes}`; `{tried}` holds the analyst's items and then the investigator's. A template of a home that has no place for the control run or the suspect change gets them in the line of the reproduction. A proven report is not told "not verified", also after the owner's words changed it; one that is not proven still is.
- **`investigators`.** An investigation at `reproduce` holds a link, which makes them peers (`peers = "inv_peers"`). At most so many have a goal at work; of those that wait, the lowest goal number is next. In a release review none starts before the review's fact `diagnosed`.
- **The spend limit** asks before an investigator's goal starts, as before an agent's job; `view.spent` has the children already. A goal that works is not stopped.
- **Stop** under the message about a crash also drops the investigator's goal.
- **Fix it** is a wait step (`hand-on`): one goal of the fixer's kind under the investigation, with the title of the bug report; then the investigation is done, with a message that names that goal. Nothing is requested from the tracker. `{issue}` is the key of the form's issue, else of the open bug report that covers the bug, else empty. It is offered for the verdict `fix`, with or without an investigator, and not when no loaded pack has the kind.
- **A kind that no loaded pack has**: for the investigator the owner is asked, with its name; nothing is guessed.
- **The stand-in** is the pack `tests/fixtures/pack_investigator`: the kinds `stand-in-investigator` and `stand-in-fixer`, and a script worker with `live = false` that reports what its goal's input `says` holds, as data or as `result.json`. Scenario tests load it with `"packs": ["../tests/fixtures/pack_investigator"]`.

**Differs from the ticket or the spec:**

- "Its `result.json` read": also the data of its last job counts, and the reading is a step of its own.
- "The newest release with no event of it" is what the analyst read, in a line of the diagnosis. No script asks a crash source yet (ticket 06).
- "Parks the investigation": in place, not at `end.parked`.
- An investigation of a bug list is reproduced too, after its own question about what counts as reproduced, and shows no card of its own, as before.
- "Ask the investigator again" is offered after the investigator's `cannot-reproduce`, not after the analyst's alone: without a result the investigator runs anyway.
- The band without "new" needs the review's part: `_review_child` hands down `band_not_new`, one line in the review's hooks.

**Tests.** 85 tests in `tests/bug/test_investigator.py`, 9 scenarios (`investigator_*.json`, `fix_it*.json`; the pack has 61), and one rehearsal: a running instance with the fake agent and the stand-in kind, from the form to the tap on the bug report, with the result as a document that the script fetched over the API. The tests and the scenarios were committed before the code and failed because nothing was there. Corrected with the code, each a mistake of the fixture: the card after an investigator is the second visit of its step, so its key ends in `:2`; the expected ticket of one scenario was a part of a list, and lists are compared whole; the two crashes of the review fixture had 1.2 % of the users, which is P1 with or without "new", and have 0.6 % now; the list of steps of one test named the start step, which has no event. The whole text of the card is pinned in four scenarios; it was taken from the code's output after reading it, so those say that the card stays as it is, not that it was specified first. Added with the code: the test of a card that was shown before the home named an investigator (it failed first: the card was taken away), the test of the words that no template holds, and the rehearsal. The whole suite ran under `tests.leakcheck --no-skips` in 18 parts, three at a time: 3,468 tests, all passed, none skipped, no leak. After that the card that stays was added and mended; `tests/bug` (298 tests), the rehearsals of the bug pack and the modules at the top of `tests`, with `test_generic`, ran again the same way and passed. One `discover` of `tests` finds 3,469 tests, as many as the parts ran. `roci test packs/bug --with packs/core`: 61 of 61. `ruff` finds nothing.

Left open:

- No real investigator and no real fixer has run: only the stand-in. Whether the nine placeholders are what a kind that builds an app needs is not known.
- The investigator's goal has no time limit here. One that never ends holds its investigation and one of the `investigators`.
- The fixer's goal is not followed. What it did is on its own page.
- Stop drops the investigator's goal. Dropping the investigation on the board leaves it.
- An investigation that a result parked holds its bug list or its release review open until it is resumed or dropped.
- An investigation that waits for an investigator hears of a free one at the next tick, within a minute.
- "Also present" changes the band of the investigation's card and the priority of its bug report. The card of the review and its fact `seen` keep the band the numbers gave.
- The good release of a crash is what the analyst read. Ticket 06's script could give it from the numbers.
- `evidence` of a result are full paths on the machine of the core, where the script reads them.
- With `investigators` above 1 the cap of the home's own worker still counts.
- The homes' pack suites, CI and the pull request.
