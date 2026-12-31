# 12: A control run that is not applicable is read and worded as such

**What to build:** Found in the first live trial of an investigator, 2026-12-31, and decided with the owner the same day. The card said the control run "passed: the bug is not there" on a release that does not have the feature at all. `CONTEXT.md` now says a control run on such a release is not applicable: nothing was compared.

- The result's `control` accepts a third value for "not applicable", with a reason beside it. Fix the value and the key of the reason here; they are the shape an investigator writes to (ADR 0002), so document them where that shape is documented.
- The card and the report then say that the last good release does not have the feature, so it could not be compared, with the reason given. Never "passed", never "the bug is not there".
- The two old values read and are worded exactly as before. A value the pack does not know is shown as not verified with the raw word, and never as passed.
- The home's result adapter passes the new value and reason through; say in the answer what a home must change, if anything.

**Where it is today:** `packs/bug/adapters/files.py` `RESULT_WORDS`, `result_shape`, `result_words` ("passed on …: the bug is not there"), `result_job`; `packs/bug/hooks.py` `inv_lines`.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] Scenario tests: not applicable with a reason, each old value, an unknown value
- [x] The result shape's documentation names the value and the reason's key
- [x] A result file written before this change reads the same
- [x] Nothing is renamed or removed; a home's existing packs and config load unchanged, and a database written by an older core folds the same way
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [x] A dated line in `CHANGELOG.md`; `BUILD-WORKFLOWS.md` where it describes this
- [ ] Lands on `main` as its own small commit; seen working live in the investigator's second trial

## Answer

The value is `"control": "not-applicable"`, and its reason is the key `control_reason`, text beside it. Both are in the table
of the result shape in `BUILD-WORKFLOWS.md`, section 9, and in the shape in `spec.md`.

- The card says "Control run: not applicable: 4.1.0 (the tag before) does not have the feature, so it could not be compared:
  <reason>." The report says the same, with the tag of the good release. A template of a home without a place for the control
  run has it with the reproduction, as for the other values.
- Without a reason both say that the investigator gave none. The result is not refused for it: that would park the
  investigation and cost a second run for one sentence.
- A word that the pack does not know is kept as it was given and shown as not verified, with that word and the
  `control_reason` when there is one.
- With `passed`, `failed` and `not-run` the reason is not read, so such a result is kept and worded exactly as before.
- Not applicable is not failed: in a release review the band keeps its lift for "new".
- The word and the reason leave with the report, so they are checked for an identifier of a user like the notes.

No event kind and no config key is new. The fact `result` and the document `result.json` have `control_reason` only with
`not-applicable` or an unknown word; a fact of an older core has no such key and is read as before.

**What a home must change:** nothing to keep what it has. To use the value, its investigator has to write `control` and
`control_reason`, and an adapter of the home that builds the result from its own words has to pass both through: one that
copies only the keys it knows drops the reason, and one that turns an unknown word into `passed` hides the value. No home's
pack was opened or changed for this ticket.

**Differs from the ticket:** a control word that is not known was refused before, and parked the investigation. The ticket
asks to show it, so the unit test that expected the refusal of `"ok"` now expects that of a control that is no text or is
empty, and new tests cover the unknown words.

**Left open**

- The pack suites of the homes, CI and the pull request: the overseer does those.
- Whether the result adapter of each home passes the two through: to be looked at in that home.
- To be seen live in the investigator's second trial.
