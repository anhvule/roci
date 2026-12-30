# 02: One ask carries several questions

**What to build:** the owner answers a round of questions on one form. Spec: "A question with several parts".

- An ask may carry an optional list of questions: id, text, options with at most one recommended, free text allowed or not. A workflow step may list them, and a hook may issue such an ask from a job's outputs.
- The answer is one event of the existing answered kind with an optional map from question id to the option or text. An ask without the list, and every stored event, behave as before.
- The board shows the ask as one form: recommended options preselected, an "other" box where allowed, one Submit.
- Telegram sends one message: how many questions, a link to the form on the board, and a button that answers every question with its recommended option (shown only when every question has one).
- The command line can show such an ask and answer it.
- The guides describe the new keys.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] A several-part ask is answered in one submit and the workflow sees every answer in a hook and in templates
- [x] "Accept all recommended" in Telegram answers the ask; without a recommendation on every question the button is absent
- [x] A database written before this change folds to the same state (a test with stored old events)
- [x] A one-question ask looks and works as before on the board, in Telegram and on the command line
- [x] An answer that misses a question or names an unknown option is refused with a clear message
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [x] A dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request

## Answer

One ask can carry `questions`, and one `question.answered` with the map `answers` answers all of them. The rules for both are in one pure module, `roci/asks.py`; the store, the API and Telegram use it.

**Decided**

- `questions` is a list of `{id, text, options?, allow_text?}`. Each needs options, `allow_text = true`, or both. An ask has `options` or `questions`, never both.
- An `ask` step takes `questions` as a list or as the name of a hook that makes the list from the goal, and has one outcome, `on.answered`. A `do` hook can also return such an `Ask`. A list that is not right parks the goal with the reason, because the store would refuse it and the goal would wait for ever.
- Later steps read `{answers.<step>.<question>.text}` or `.option`; hooks call `view.answers()`. Both give the newest answered round of the step.
- The answer event also has all answers as one text in `answer`, so a session, the event list and code that knows only `answer` can read it.
- Only the owner answers such an ask. It goes straight to the owner, and an agent does not answer or reword it. A reply in words to its Telegram message is refused, and the owner is told to use the form.
- The database has one new column, added at the first start.

**Differs from the ticket**

- Nothing is left out. The link to the form is in the text of the Telegram message and, when the board's address is https, also a button "Open the form". Without `board_url` the message says to answer on the board.

**How it was shown**

- Old events: `tests/fixtures/db_before_several_questions.sql` was written by the code before this change. A test opens it, compares every goal, job, question, session and timer with what the old code had stored, rebuilds, and compares again.
- All 2,624 tests pass with the leak check, none skipped, and ruff finds nothing. The form was also looked at in Chrome at phone and desktop width.

**Left open**

- The pack suites of the homes, CI and the pull request were not done here, so those boxes are not ticked. Neither is the box about the homes' packs and config: the packs in this repo load as before, those of the homes were not tried.
- While such an ask is stored, an older core shows it without its questions and cannot take an answer for it. The changelog says so.
- The old core stored any extra key a client sent with a question. A stored ask that by chance has a key `questions` would now be read as an ask with several questions, or be refused, when the database is rebuilt. No code in this repo ever sent one.
- `roci ask` in an agent's session has no option for several questions. The API takes them from a job (`POST /v1/jobs/<J>/ask`), and a workflow can make them from a job's outputs.
- The number of questions in one ask has no limit.
