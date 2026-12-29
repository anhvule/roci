# 46: A dialog whose pick was not taken is still closed when the card is answered in Roci

**What to build:** when the runner does not take a pick from the session's dialog (it names no option of the card, the core refused it, or the runner never saw that dialog open), it never closes that dialog later. You then answer the card in Telegram or on the board, the dialog stays open, the session stays blocked, and your answer is never typed. Nobody is told: `_tend_dialogs` reports that the dialog is being closed, so no question about a blocked session is asked either.

One set used to mean both "this pick is logged" and "never close this dialog". Ticket 38 gave them two names, `Runner._pick_logged` and `Runner._dialog_left`, and kept what happens: `_dialog_close` (`roci/runner/runner.py`) returns early for either. The fix is to ask only `_dialog_left` there.

Reproduced on main (3dfb45e): the test below fails there and on ticket 38's branch, and passes with that change. Add it to `tests/runner/test_dialogs.py`, class `QuestionInTwoPlaces`:

```python
    def test_a_dialog_whose_pick_was_not_taken_is_closed_once_the_card_is_answered(self):
        g, j, s = self.started()
        q = self.ask(j)
        self.cards.cards = [question_card()]
        self.block(s)
        self.cards.cards = [question_card({"option": "Z"})]     # no option of the card: not taken
        self.tick(5)
        self.cards.cards = [question_card()]                    # the same card, with no pick again
        self.record("you.tapped", {"ref": q, "option": "B", "via": "telegram"})
        self.tick(5)
        self.assertEqual(self.keys(), [("keys", self.term(s).address, ["esc"])])
        self.assertEqual(self.term(s).status, "done")
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["Owner chose B: v2"])
```

It needs a card that has a pick on one pass and none on a later one. Whether a home's adapter gives that is not known: look at its `dialogs` first. While the card still has the pick, `_tend_dialogs` does not close the dialog, whatever the sets say, and that part stays.

**Blocked by:** 38 (it splits the set)

**Status:** resolved

- [x] The test above, committed before the fix
- [x] The same for a pick the core refused and for a dialog the runner never saw open
- [x] A dialog the core refused to have closed (`_dialog_left`) still gets no key
- [x] The full test suite passes
- [ ] Lands as its own branch and pull request

## Answer

`Runner._dialog_close` now asks only `_dialog_left`. `_pick_logged` is for the log line alone, so a pick that was not taken no longer keeps the dialog open. When the card is answered in Roci and shows no pick any more, the dialog gets one `esc`, and the answer is typed once.

The tests are in `tests/runner/test_dialogs.py`, class `QuestionInTwoPlaces`. All four failed before the fix:

- a pick that names no option of the card (the test above);
- a pick the core refused, because the card was answered in Telegram just before the runner stored the pick;
- a pick on a dialog the runner had not seen open;
- a dialog the core refused to have closed gets no key. With no pick before it, this already passed. After a pick that was not taken it failed, because the runner never asked the core. It fails both ways when the check of `_dialog_left` is taken out.

No existing test is changed.

Left open:

- Whether a home's adapter ever gives a card that has a pick on one pass and none on a later one was not looked at: a worker may not touch the homes. No adapter in this repo has `dialogs`. The fix is right either way, but if no adapter does this, no home will see a difference.
- While the card still has the pick that was not taken, the dialog stays open, as the ticket says. What you are told in that time was not looked at.
- The homes' pack suites were not run. ruff was not run either, since it is not installed here; the change adds no import and no unused name.
