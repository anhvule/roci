# 02: One ask carries several questions

**What to build:** the owner answers a round of questions on one form. Spec: "A question with several parts".

- An ask may carry an optional list of questions: id, text, options with at most one recommended, free text allowed or not. A workflow step may list them, and a hook may issue such an ask from a job's outputs.
- The answer is one event of the existing answered kind with an optional map from question id to the option or text. An ask without the list, and every stored event, behave as before.
- The board shows the ask as one form: recommended options preselected, an "other" box where allowed, one Submit.
- Telegram sends one message: how many questions, a link to the form on the board, and a button that answers every question with its recommended option (shown only when every question has one).
- The command line can show such an ask and answer it.
- The guides describe the new keys.

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] A several-part ask is answered in one submit and the workflow sees every answer in a hook and in templates
- [ ] "Accept all recommended" in Telegram answers the ask; without a recommendation on every question the button is absent
- [ ] A database written before this change folds to the same state (a test with stored old events)
- [ ] A one-question ask looks and works as before on the board, in Telegram and on the command line
- [ ] An answer that misses a question or names an unknown option is refused with a clear message
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] A dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request
