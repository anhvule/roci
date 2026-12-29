"""One card in Telegram, the board and the job's own dialog (CONTRACTS § 11 "Dialogs")."""

from roci.model import Event

from ._util import KEY, OPTS, Cards, RunnerCase, question_card, result_card


class DialogCase(RunnerCase):
    def setUp(self):
        super().setUp()
        self.cards = Cards(self.registry.worker("agent"))
        self.runner.adapters["agent"] = self.cards

    def ask(self, j):
        q = self.record("question.asked", {"text": "Which API?", "options": OPTS, "allow_text": True},
                        job=j, actor="worker:agent", key=KEY).question
        self.record("question.routed", {"to": "you"}, question=q)
        return q

    def keys(self):
        return [c for c in self.backend.calls if c[0] == "keys"]

    def block(self, s):
        self.backend.set_status(s["terminal_name"], "blocked", turn=0)
        self.tick(5)


class QuestionInTwoPlaces(DialogCase):
    def closed_once(self, j, s):
        """The dialog got one esc, and then his answer (B) was typed once."""
        self.assertEqual(self.keys(), [("keys", self.term(s).address, ["esc"])])
        self.assertEqual(self.term(s).status, "done")
        for _ in range(3):
            self.tick(5)
        self.assertEqual(len(self.keys()), 1, "esc once")
        self.assertEqual(self.term(s).sent, ["Owner chose B: v2"])
        self.assertEqual(len(self.store.list_questions(job=j)), 1, "no question about a blocked session")

    def test_a_blocked_session_with_an_open_card_asks_no_second_question(self):
        g, j, s = self.started()
        self.cards.cards = [question_card()]
        q = self.ask(j)
        self.block(s)
        self.tick(5)
        self.assertEqual([x["id"] for x in self.store.list_questions(job=j)], [q])
        self.assertEqual(self.keys(), [], "an open card: no key is pressed")

    def test_without_a_card_a_blocked_session_still_asks(self):
        g, j, s = self.started()
        self.block(s)
        self.assertEqual(len(self.store.list_questions(job=j)), 1)

    def test_answered_in_telegram_closes_the_dialog_then_types_the_answer_once(self):
        g, j, s = self.started()
        self.cards.cards = [question_card()]
        q = self.ask(j)
        self.block(s)
        self.record("you.tapped", {"ref": q, "option": "B", "via": "telegram"})
        self.tick(5)
        self.assertEqual(self.keys(), [("keys", self.term(s).address, ["esc"])])
        self.assertEqual(self.term(s).status, "done")
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["Owner chose B: v2"])
        self.tick(5)
        self.tick(5)
        self.assertEqual(len(self.keys()), 1, "esc once")
        self.assertEqual(self.term(s).sent, ["Owner chose B: v2"])
        self.assertEqual(len(self.store.list_questions(job=j)), 1)

    def test_picked_in_the_terminal_answers_the_question_and_types_nothing_back(self):
        g, j, s = self.started()
        self.cards.cards = [question_card()]
        q = self.ask(j)
        self.block(s)
        self.cards.cards = [question_card({"option": "B"})]
        self.backend.set_status(s["terminal_name"], "working", turn=0)
        self.tick(5)
        row = self.store.get_question(q)
        self.assertEqual((row["state"], row["answered_by"], row["source"]), ("answered", "you", "terminal"))
        self.assertEqual(row["option"], "B")
        tap = self.store.events(type="you.tapped")[-1]
        self.assertEqual((tap.actor, tap.body["via"]), (self.runner.owner_actor, "terminal"))
        self.assertTrue(tap.source.startswith("runner:"))
        self.tick(5)
        self.assertEqual(self.store.get_job(j)["state"], "running")
        self.backend.set_status(s["terminal_name"], "done", turn=1)
        self.tick(5)
        self.assertEqual(self.keys(), [])
        self.assertNotIn("Owner chose B: v2", self.term(s).sent)
        self.assertEqual(len(self.store.events(type="you.tapped")), 1, "one tap, however many ticks")

    def test_his_own_words_in_the_terminal_answer_it(self):
        g, j, s = self.started()
        self.cards.cards = [question_card()]
        q = self.ask(j)
        self.block(s)
        self.cards.cards = [question_card({"text": "use v3"})]
        self.backend.set_status(s["terminal_name"], "working", turn=0)
        self.tick(5)
        row = self.store.get_question(q)
        self.assertEqual((row["state"], row["answer"], row["source"]), ("answered", "use v3", "terminal"))

    def test_a_pick_is_not_taken_when_the_dialog_was_never_seen_open(self):
        g, j, s = self.started()
        q = self.ask(j)
        self.cards.cards = [question_card({"option": "B"})]
        self.tick(5)
        self.tick(5)
        self.assertEqual(self.store.get_question(q)["state"], "open")
        self.assertEqual(self.store.events(type="you.tapped"), [])

    def test_a_pick_after_the_telegram_answer_changes_nothing(self):
        g, j, s = self.started()
        self.cards.cards = [question_card()]
        q = self.ask(j)
        self.block(s)
        self.record("you.tapped", {"ref": q, "option": "A", "via": "telegram"})
        self.cards.cards = [question_card({"option": "B"})]
        self.tick(5)
        self.assertEqual(self.store.get_question(q)["option"], "A")
        self.assertEqual(len(self.store.events(type="you.tapped")), 1)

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
        self.closed_once(j, s)

    def test_a_dialog_whose_pick_the_core_refused_is_closed(self):
        """He answered the card in Telegram just before the runner stored the pick."""
        g, j, s = self.started()
        q = self.ask(j)
        self.cards.cards = [question_card()]
        self.block(s)
        append = self.client.append

        def late(ev):
            if ev["type"] == "you.tapped":
                self.record("you.tapped", {"ref": q, "option": "B", "via": "telegram"})
            return append(ev)
        self.client.append = late
        self.cards.cards = [question_card({"option": "A"})]
        self.tick(5)
        self.client.append = append
        self.assertEqual([bool(e.rejected) for e in self.store.events(type="you.tapped")], [False, True])
        self.assertEqual(self.keys(), [], "the card still has the pick")
        self.cards.cards = [question_card()]
        self.tick(5)
        self.closed_once(j, s)

    def test_a_dialog_with_a_pick_from_before_it_was_seen_open_is_closed(self):
        g, j, s = self.started()
        q = self.ask(j)
        self.cards.cards = [question_card({"option": "A"})]
        self.tick(5)
        self.assertIn("never saw that dialog open", self.logs[-1])
        self.cards.cards = [question_card()]
        self.block(s)
        self.record("you.tapped", {"ref": q, "option": "B", "via": "telegram"})
        self.tick(5)
        self.closed_once(j, s)

    def test_a_dialog_the_core_refused_to_have_closed_gets_no_key(self):
        """Also when a pick on it was not taken before."""
        for pick in (None, {"option": "Z"}):
            with self.case(pick=pick):
                g, j, s = self.started()
                q = self.ask(j)
                self.cards.cards = [question_card()]
                self.block(s)
                self.cards.cards = [question_card(pick)]
                self.tick(5)
                self.cards.cards = [question_card()]
                self.record("you.tapped", {"ref": q, "option": "B", "via": "telegram"})
                append = self.client.append

                def refuse(ev):
                    if str(ev.get("key")).endswith(":closed"):
                        return {**ev, "body": {**ev["body"], "_rejected": "409 no"}}    # not stored
                    return append(ev)
                self.client.append = refuse
                self.tick(5)
                self.client.append = append
                self.assertEqual(len([x for x in self.logs if "left open: 409 no" in x]), 1, self.logs)
                self.tick(5)
                self.tick(5)
                self.assertEqual(self.keys(), [])

    def test_no_esc_on_a_later_prompt(self):
        """He closed the dialog himself and the agent went on; a later block is another prompt."""
        g, j, s = self.started()
        self.cards.cards = [question_card()]
        q = self.ask(j)
        self.block(s)
        self.backend.set_status(s["terminal_name"], "working", turn=0)
        self.tick(5)
        self.record("you.tapped", {"ref": q, "option": "B", "via": "telegram"})
        self.backend.set_status(s["terminal_name"], "blocked", turn=0)
        self.tick(5)
        self.tick(5)
        self.assertEqual(self.keys(), [])


class ResultCardInTwoPlaces(DialogCase):
    def finished(self):
        g, j, s = self.started()
        self.cards.cards = [result_card()]
        self.block(s)
        self.record("job.result", {"verdict": "ok", "summary": "one ticket"}, job=j, actor="worker:agent")
        self.assertEqual(self.store.get_job(j)["state"], "done")
        e = self.record("effect.requested", {"kind": "linear.create", "policy": "tap"}, goal=g).body["effect"]
        self.tick(5)
        return g, j, s, e

    def test_tapped_in_telegram_closes_the_dialog_and_says_so_once(self):
        g, j, s, e = self.finished()
        self.assertEqual(self.keys(), [], "the write still waits on him: the dialog stays")
        self.record("you.tapped", {"ref": e, "option": "send", "via": "telegram"})
        self.record("effect.sent", {"effect": e, "result": {}}, goal=g)
        self.tick(5)
        self.assertEqual(len(self.keys()), 1)
        self.tick(5)
        self.tick(5)
        self.assertEqual(len(self.keys()), 1)
        sent = self.term(s).sent
        self.assertEqual(len(sent), 1, sent)
        self.assertIn("Roci made the write", sent[0])
        self.assertIn("Write nothing", sent[0])

    def test_picking_the_write_in_the_terminal_approves_the_effect_once(self):
        g, j, s, e = self.finished()
        self.cards.cards = [result_card({"option": "create"})]
        self.backend.set_status(s["terminal_name"], "done", turn=1)
        self.tick(5)
        self.assertEqual(self.store.get_effect(e)["state"], "pending")
        tap = self.store.events(type="you.tapped")[-1]
        self.assertEqual((tap.body["ref"], tap.body["option"], tap.body["via"]), (e, "send", "terminal"))
        self.tick(5)
        self.tick(5)
        self.assertEqual(len(self.store.events(type="you.tapped")), 1)
        self.assertEqual(self.keys(), [])
        self.assertEqual(self.term(s).sent, [])

    def test_picking_hold_in_the_terminal_declines_the_effect(self):
        g, j, s, e = self.finished()
        self.cards.cards = [result_card({"option": "hold"})]
        self.backend.set_status(s["terminal_name"], "done", turn=1)
        self.tick(5)
        self.assertEqual(self.store.get_effect(e)["state"], "declined")

    def test_his_own_words_on_a_result_card_approve_nothing(self):
        g, j, s, e = self.finished()
        self.cards.cards = [result_card({"text": "change the title"})]
        self.backend.set_status(s["terminal_name"], "done", turn=1)
        self.tick(5)
        self.assertEqual(self.store.get_effect(e)["state"], "waiting_tap")

    def test_a_later_tap_effect_is_not_the_cards_write(self):
        g, j, s, e = self.finished()
        self.record("you.tapped", {"ref": e, "option": "skip", "via": "telegram"})
        e2 = self.record("effect.requested", {"kind": "slack.reply", "policy": "tap"}, goal=g).body["effect"]
        self.cards.cards = [result_card({"option": "create"})]
        self.backend.set_status(s["terminal_name"], "done", turn=1)
        self.tick(5)
        self.assertEqual(self.store.get_effect(e2)["state"], "waiting_tap")


class ResultLandsMidTick(DialogCase):
    """G-99: the result landed while the runner tended the job. Roci closed the result card's
    dialog, then also asked a "blocked" question about the same screen."""

    def test_a_closed_result_dialog_asks_no_blocked_question(self):
        g, j, s = self.started()
        self.cards.cards = [result_card()]
        self.backend.set_status(s["terminal_name"], "blocked", turn=0)
        stale = dict(self.store.get_job(j))
        self.record("job.result", {"verdict": "ok", "summary": "nothing to file"}, job=j, actor="worker:agent")
        self.record("goal.state", {"state": "done", "reason": "the result names no ticket to file"}, goal=g)
        real = self.runner.client.get_job
        calls = []

        def get_job(jid):
            calls.append(jid)
            return stale if len(calls) == 1 else real(jid)

        self.runner.client.get_job = get_job
        self.runner.tend(j)
        self.assertEqual([q for q in self.store.list_questions(job=j) if "blocked" in (q.get("tags") or [])], [])
        self.assertEqual(self.keys(), [("keys", self.term(s).address, ["esc"])], "the dialog is still closed")


class ResultChoice(DialogCase):
    def open_choice(self):
        g, j, s = self.started()
        prefix = f"{g}:choose:ask:"
        self.cards.cards = [{**result_card(), "kind": "choice", "key": prefix}]
        # A question from an earlier visit and a tap effect must never stand in for this choice.
        old = self.record("question.asked", {"text": "Earlier choice?", "options": OPTS},
                          goal=g, key=prefix + "1").question
        self.record("you.tapped", {"ref": old, "option": "B", "via": "telegram"})
        self.block(s)
        self.record("job.result", {"verdict": "ok", "summary": "one choice", "choice": {"options": OPTS}},
                    job=j, actor="worker:agent")
        effect = self.record("effect.requested", {"kind": "linear.create", "policy": "tap"}, goal=g).body["effect"]
        q = self.record("question.asked", {"text": "Which option?", "options": OPTS},
                        goal=g, key=prefix + "2").question
        self.record("question.routed", {"to": "you"}, question=q)
        self.tick(5)
        self.assertEqual(self.keys(), [])
        return j, s, q, effect

    def test_first_terminal_pick_answers_the_choice_and_rejects_a_late_board_tap(self):
        j, s, q, e = self.open_choice()
        self.cards.cards[0]["pick"] = {"option": "A"}
        self.backend.set_status(s["terminal_name"], "done", turn=1)
        self.tick(5)
        self.assertEqual(self.store.get_question(q)["source"], "terminal")
        late = self.record("you.tapped", {"ref": q, "option": "B", "via": "board"})
        self.assertTrue(late.rejected)
        self.assertEqual(self.store.get_question(q)["option"], "A")
        self.assertEqual(self.store.get_effect(e)["state"], "waiting_tap")
        self.assertEqual(self.keys(), [])
        self.assertEqual(self.term(s).sent, [])

    def test_board_answer_closes_the_choice_without_waiting_for_another_effect(self):
        j, s, q, e = self.open_choice()
        self.record("you.tapped", {"ref": q, "option": "B", "via": "board"})
        self.tick(5)
        self.tick(5)
        self.assertEqual(self.keys(), [("keys", self.term(s).address, ["esc"])])
        self.assertIn("Owner chose B: v2", self.term(s).sent[0])
        self.assertEqual(self.store.get_effect(e)["state"], "waiting_tap")


class TerminalPickRule(RunnerCase):
    def test_only_the_runner_may_report_a_terminal_pick_on_an_effect(self):
        g = self.goal()
        e = self.record("effect.requested", {"kind": "linear.create", "policy": "tap"}, goal=g).body["effect"]
        bad = self.store.record(Event("you.tapped", {"ref": e, "option": "send", "via": "terminal"},
                                      source="api", actor="owner", ts=self.clock()))
        self.assertIn("_rejected", bad.body)
        self.assertEqual(self.store.get_effect(e)["state"], "waiting_tap")
        ok = self.store.record(Event("you.tapped", {"ref": e, "option": "send", "via": "terminal"},
                                     source="runner:m1", actor="owner", ts=self.clock()))
        self.assertNotIn("_rejected", ok.body)
        self.assertEqual(self.store.get_effect(e)["state"], "pending")
