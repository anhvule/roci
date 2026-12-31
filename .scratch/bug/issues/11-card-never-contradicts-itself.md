# 11: The result card and the report never say proven beside not run

**What to build:** Found in the first live trial of an investigator, 2026-12-31, and decided with the owner the same day. After the investigator proved the reproduction, the card showed "Reproduction: proven" and, beside it, the analyst's own sentence from the diagnosis that it "was not run or measured". The report is rebuilt from the unchanged diagnosis plus the result's words, and the pack only adds or leaves out its own not-verified sentence.

- Once an investigator's result is in, the card and the report state what was run, by whom and on which release, in one place. A sentence of the diagnosis that says nothing was run is shown as what the reading found before the run, under words that say so, or left out of the card.
- With no result, or a result that proves nothing, the wording stays as today: not verified.
- The diagnosis file itself is never rewritten; it is the analyst's record.

**Where it is today:** `packs/bug/hooks.py` `_card`, `_summary`, `inv_lines`, `inv_after_result`; `packs/bug/adapters/files.py` `NOT_VERIFIED`, `finish`, `check_job`, `result_words`; `packs/bug/templates/report.md`.

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] A scenario test with a diagnosis that says "not run" and a proven result: the card and the report do not contradict each other
- [ ] Without a result the card is as before
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged, and a database written by an older core folds the same way
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] A dated line in `CHANGELOG.md`; `BUILD-WORKFLOWS.md` where it describes this
- [ ] Lands on `main` as its own small commit; seen working live in the investigator's second trial
