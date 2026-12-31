# 11: The result card and the report never say proven beside not run

**What to build:** Found in the first live trial of an investigator, 2026-12-31, and decided with the owner the same day. After the investigator proved the reproduction, the card showed "Reproduction: proven" and, beside it, the analyst's own sentence from the diagnosis that it "was not run or measured". The report is rebuilt from the unchanged diagnosis plus the result's words, and the pack only adds or leaves out its own not-verified sentence.

- Once an investigator's result is in, the card and the report state what was run, by whom and on which release, in one place. A sentence of the diagnosis that says nothing was run is shown as what the reading found before the run, under words that say so, or left out of the card.
- With no result, or a result that proves nothing, the wording stays as today: not verified.
- The diagnosis file itself is never rewritten; it is the analyst's record.

**Where it is today:** `packs/bug/hooks.py` `_card`, `_summary`, `inv_lines`, `inv_after_result`; `packs/bug/adapters/files.py` `NOT_VERIFIED`, `finish`, `check_job`, `result_words`; `packs/bug/templates/report.md`.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] A scenario test with a diagnosis that says "not run" and a proven result: the card and the report do not contradict each other
- [x] Without a result the card is as before
- [x] Nothing is renamed or removed; a home's existing packs and config load unchanged, and a database written by an older core folds the same way
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [x] A dated line in `CHANGELOG.md`; `BUILD-WORKFLOWS.md` where it describes this
- [ ] Lands on `main` as its own small commit; seen working live in the investigator's second trial

## Answer

The words are placed by structure, not by looking for sentences that say "not run": the analyst can write that in many ways,
and a search would miss one.

- The report of a proven result says it in its line "Reproduction": a check that captures the bug failed on this build, run by
  the investigator. The control run and the suspect change stay under it.
- One line goes over the first part of that report (`READ_BEFORE`, `read_before` in `adapters/files.py`): what comes from the
  diagnosis is what the reading found before the investigator's run, also where it says that nothing was run. The sentences of
  the diagnosis stay as they are, under that line. It is put into the finished text and is no name of the template, so a
  `report_template` of a home gets it too: over its first `##` heading, or under its title when it has none.
- Under "What was tried" a proven report keeps "By reading, before the run" and "By the investigator" apart. When the analyst
  tried nothing, the part is as before.
- The card, and the last message of a proven `not-code` or `elsewhere`, start the investigator's lines with "Run by the
  investigator G-2, after the diagnosis was written:" (`inv_lines`). The goal is the one whose result was read.
- When the owner's words change a proven report, the analyst is told to keep that line.
- Without a result, or with one that proves nothing, nothing differs. `diagnosis.md` is only read.

No event, fact, key or input is new. The scenario `investigator_proves_what_was_not_run` has a diagnosis that says it in three
parts; a test checks that the report in it is the one the script makes from that diagnosis.

**Differs from the ticket:** the expected card text of four existing scenarios has the new first line, because the ticket asks
for "by whom". Nothing else in them changed.

**Left open**

- The pack suites of the homes, CI and the pull request: the overseer does those.
- To be seen live in the investigator's second trial.
- A card that is shown already, and a report made before this, keep their text until the report is made again.
- The line stays in a report that the owner's words changed only because the analyst is told to keep it; the script does not
  put it back.
