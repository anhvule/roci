# 26: A dialog answered in Roci is still closed when the first try to close it was cut short

**What to build:** When a card is answered in Roci while its dialog is open in the terminal, `Runner._dialog_close` (`roci/runner/runner.py`) stores a marker (key `dialog:<job>:<ask>:closed`) and then presses esc. The marker means "never again", so when esc was not pressed after it, it never is. Ticket 23 left this open.

Reproduced on main with the fake backend, for a result card and a choice card, 20 passes with core steps after it: the runner stops between the marker and the key; the core's reply to the marker is lost; the key press fails once (a timeout). Each time the session stays `blocked`, esc is never pressed, the line of ticket 23 waits for ever, and nobody is told.

Rules:

- The dialog is closed once the runner can: after a restart, a lost reply, or a failed key press.
- Esc never goes to anything but that dialog. A press that did arrive (its reply was lost, or the runner stopped after it) is not repeated into the agent at rest, into a later prompt or into another dialog. When that cannot be told, esc is not pressed. `_dialog_blocked` (`still`) and `only_if="blocked"` are the guards there today; check whether they are enough when the first press did arrive, and add to them if not.
- A key press that fails on every try does not go on for ever and does not fill the log.
- The line of a closed dialog is queued once and typed once, as in ticket 23, also when it is esc's second try that works. A question card still stores its progress note once.
- The owner closing the dialog himself, a retry of the job, and a job that is over behave as today.
- The owner gets no new message.
- The compatibility rule holds: no new event kind; the marker keeps its key and meaning; no change to packs, config, CLI or HTTP. If a new optional field on a stored event seems needed, stop and say so instead of adding it. Markers stored before the update, an older runner with this core and the reverse still work. `roci test` and `roci replay` see no difference.

**Blocked by:** 23

**Status:** ready-for-agent

- [ ] Tests first, failing on main: a stop, a lost reply and a failed key press, for a result, a choice and a question card
- [ ] A press that arrived although its reply was lost, followed by a new dialog or prompt, gets no second esc
- [ ] No existing test is changed, or each change is listed with its reason
- [ ] The full test suite still passes
- [ ] Each home's pack suites pass against the change
- [ ] Lands as its own branch and pull request
