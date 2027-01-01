# 06 — The pack shows the second button at a Run cap, and says when the day is over its ceiling

Status: resolved
Type: task
Blocked by: tickets 05 and 06 of the set `run-cap-and-day-ceiling` in the Autopilot repo

Read `../spec.md` first: its rules hold here. This is ticket 07 of the set `.scratch/run-cap-and-day-ceiling` in the Autopilot repo,
built here in the pack `autopilot`. "Tickets 05 and 06" below are tickets of that set; its spec and its ADR 0010 say what a Run
cap and a Day ceiling are.

**What to build:** what tickets 05 and 06 add to `status --json` reaches the owner.

- **Two buttons at a token cap.** A ticket whose status has `questions` with two entries gets a card with a button for each, labelled as Autopilot labels them, each with its `means`. A tap answers with that entry's mark. With one entry, or an Autopilot that has no `questions`, the card is the one of today.
- **The Day ceiling.** Autopilot tells the owner itself when the ceiling is reached, so the pack says nothing then. When a goal asked for a ticket and the answer says the day is over its ceiling, the message that the ticket was taken says so too.
- The keys `day`, `cap` and `warned` that the pack does not show are named in the pack's list of keys it reads past, with the reason.
- Every key is optional: an older Autopilot brings the cards of today.
- The status fixtures under `tests/fixtures/autopilot_status/` are copied again from Autopilot, as their README says.

**Done when**

- [x] A scenario: a run stopped at a token cap shows two buttons; the second raises it and the card closes; at the next stop the card has one button and names `autopilot extend`.
- [x] A scenario with an Autopilot that has no `questions`: the card of today, and its tap clears the wait.
- [ ] The Roci repo's full test run, lint, and each home's pack suites pass.

## Answer

A ticket that waits at its token cap has a card with a button for each thing Autopilot takes, and a tap gives the mark of its own button. The
pack's code for the Day ceiling did not have to change: what `start` says was in that message already, and tests hold it now.

**Decided**

- **One entry is no list.** The trigger passes `questions` on only with two entries. With one the event, the card and what is stored with it are
  those of today, to the letter, so an update of Autopilot alone makes no event for a ticket that has only the one.
- **The wait is still known by the mark of the first button**, which is the `question` of today. Cards that are stored already need nothing.
- **An open card always has the buttons Autopilot takes now.** When the second comes (Autopilot was updated) or goes (the owner used `extend`,
  or the run has used too much) while the wait stays, the old card is withdrawn and a new one comes. An answered card brings no second one.
- **A raise that Autopilot refuses** brings the card again, as any refused answer does, and the trigger tells the ticket's state once more. So the
  new card loses the second button when the status had lost it before the refusal came.
- **No news of an old ticket**: a ticket without a goal gets none because `questions` was added to what its status says.
- **A `questions` that cannot be read** (no mark or no label) is treated as such a `question` is: "Roci cannot follow Autopilot".
- **The keys read past** are in `UNREAD` in `tests/autopilot/test_status_fixtures.py`, each with its reason: `day`, `cap` and `warned` with what
  is in them, and the `verb` of each entry. `NOTES.md` says it for the owner.
- "Only a tap on the button …" says "a button" on a card with two. The card of today keeps its words.

**Differs from the ticket**

- The fixtures are of 0.7.117, and `oldest.json` came out the same as before.
- What `start` says stands in the text of the message, in Autopilot's words with its numbers, and not in the title. The message stays quiet.
  The one for an investigation (`autopilot-investigate`) says it too.

**How it was shown**

- The scenarios `token-cap-raised.json` and `token-cap-old-autopilot.json` in `packs/autopilot/tests/`, and `tests/autopilot/test_run_cap.py` on the
  core's real parts with the stand-in for Autopilot. The tests of the second button failed before the code was written. Those of the Day
  ceiling and of an Autopilot without `questions` passed from the start, and hold what must not change.
- CI's one command, with the leak check and `--no-skips`, run once: 3,882 tests, all pass, none skipped, exit 0. It names 216 stores left open by
  `replay()` and `run_test()` in `roci/engine/sim.py`, which it allows. Ruff finds nothing. While it ran,
  this ticket and one sentence of `NOTES.md` were changed; `test_generic` and `test_guides` pass after that.

**Left open**

- The homes' pack suites, CI and the pull request were not done here.
- No real Autopilot was asked and no real message was sent. `tests/live/autopilot_contract.py` was run only for its comparison of the fixtures' keys with 0.7.117.
- After a step back to a core from before this change, a tap on the second button of a card that is still open would clear the wait, because
  that core reads only the first mark. `NOTES.md` names it under "Limits".
