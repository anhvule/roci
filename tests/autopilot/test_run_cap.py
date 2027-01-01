"""A run that Autopilot stopped at its token cap, which one tap can answer in two ways since Autopilot 0.7.116, and a start on a
day that is over its Day ceiling (0.7.117)."""
import unittest

from roci.model import Event
from roci.telegram import html as H
from roci.telegram.render import render_question

from .bugs import Bugs
from .world import World, blocked, ticket

CLEAR = {"mark": "aaa111", "verb": "clear", "label": "Clear the wait", "means": "The run goes on past this cap. Its other cap still holds."}
RAISE = {"mark": "bbb222", "verb": "raise", "label": "Give it half as much again",
         "means": "The run goes on, and its token cap goes from 1,000,000 to 1,500,000. This works once for a run: at the new cap it is "
                  "stopped again."}
AGAIN = {**CLEAR, "mark": "ccc333"}             # the next stop is another wait
STOPPED = "The run reached its run cap for tokens, so it was told to stop"
USED = f"{STOPPED}. Its token cap was raised by half already, which works once for a run: `autopilot extend APP-7 --tokens <n>` gives it " \
       "a number of your own"
OVER = "The day is over its ceiling (5,100,000 of 5,000,000 tokens), and this is counted too"


def capped(*questions, at="1,010,000 of 1,000,000", happened=STOPPED, **more):
    """A ticket that waits at its token cap. Without `questions` as an Autopilot before 0.7.116 says it."""
    return blocked(questions[0] if questions else CLEAR, why=f"run cap: tokens · {at} tokens", happened=happened,
                   **({"questions": list(questions)} if questions else {}), **more)


def plain(text):
    return text.replace("\u2060", "")


class TokenCap(unittest.TestCase):
    def setUp(self):
        self.w = World(self)
        self.w.poll(2)
        self.g = self.w.ask()
        self.w.status(ticket("running"))
        self.w.poll()

    def card(self, *questions, **more):
        self.w.status(capped(*questions, **more))
        self.w.poll()
        q, = self.w.open()
        return q

    def buttons(self):
        q, = self.w.open()
        return [o["label"] for o in q["options"]]

    def marks(self):
        return [c[3] for c in self.w.calls("answer")]

    def test_two_buttons_then_the_raise_then_the_last_stop(self):
        q = self.card(CLEAR, RAISE)
        self.assertEqual([(o["id"], o["label"], o["effect"]) for o in q["options"]],
                         [(str(n), x["label"], x["means"]) for n, x in enumerate((CLEAR, RAISE), 1)])
        self.assertEqual((plain(q["text"]), q["allow_text"]), (f"APP-7 needs you: {STOPPED}", False))
        self.assertEqual(self.w.goal(self.g), ("waiting_you", "following"))
        self.w.tap(q, option="2")
        self.assertEqual(self.w.calls("answer"), [["answer", "APP-7", "--question", "bbb222", "--via", "roci"]])
        self.assertEqual(self.w.titles()[-1], "Your answer to APP-7 went through")
        n = len(self.w.sent)
        self.w.poll(3)                                      # the next pass has not run: no second card, and nothing false
        self.w.status(ticket("running", cap={"tokens": 1500000, "from": "extended"}))
        self.w.poll()
        self.assertEqual((self.w.open(), self.w.titles()[n:], self.w.goal(self.g)), ([], [], ("open", "following")))

        q = self.card(AGAIN, at="1,500,200 of 1,500,000", happened=USED)
        self.assertEqual([o["label"] for o in q["options"]], ["Clear the wait"])
        self.assertIn("'autopilot extend APP-7 --tokens <n>'", plain(q["text"]))
        self.w.tap(q)
        self.assertEqual(self.marks(), ["bbb222", "ccc333"])

    def test_the_first_button_clears_the_wait(self):
        self.w.tap(self.card(CLEAR, RAISE))
        self.assertEqual(self.marks(), ["aaa111"])
        self.w.poll(3)
        self.assertEqual(self.w.open(), [])

    def test_what_each_does_is_on_the_card(self):
        q = self.card(CLEAR, RAISE)
        view = render_question(q, self.w.store.get_goal(self.g))
        for x in (CLEAR, RAISE):
            self.assertIn(H.esc(x["means"]), plain(view.text))

    def test_with_one_entry_or_none_it_is_the_card_of_today(self):
        cards = []
        for questions in ((), (CLEAR,)):
            w = World(self)
            w.poll(2)
            w.ask()
            w.status(capped(*questions))
            w.poll()
            q, = w.open()
            cards.append({k: q[k] for k in ("text", "options", "allow_text", "tags")})
            w.tap(q)
            self.assertEqual(w.calls("answer"), [["answer", "APP-7", "--question", "aaa111", "--via", "roci"]])
            w.poll(3)
            self.assertEqual(w.open(), [])
        self.assertEqual(cards[0], cards[1])
        self.assertEqual(cards[0]["options"], [{"id": "1", "label": "Clear the wait", "mark": "aaa111", "effect": CLEAR["means"], "about": {
            "detail": "APP-7 needs you: run cap: tokens · 1,010,000 of 1,000,000 tokens", "pr": None, "happened": STOPPED,
            "question": {k: CLEAR[k] for k in ("mark", "label", "means")}}}])

    def test_a_card_after_a_restart_still_knows_both(self):
        q = self.card(CLEAR, RAISE)
        self.w.restart()
        self.w.tap(q, via="board", option="2")
        self.assertEqual(self.marks(), ["bbb222"])

    def test_the_open_card_has_the_buttons_that_are_there_now(self):
        """Autopilot was updated while the card was open, and then the run had used too much for the raise."""
        first = self.card()
        second = self.card(CLEAR, RAISE)
        self.assertEqual((self.w.store.get_question(first["id"])["state"], self.buttons()), ("withdrawn", [CLEAR["label"], RAISE["label"]]))
        self.w.poll(3)
        self.assertEqual([q["id"] for q in self.w.open()], [second["id"]])
        self.card(CLEAR, happened=USED)
        self.assertEqual((self.w.store.get_question(second["id"])["state"], self.buttons()), ("withdrawn", [CLEAR["label"]]))

    def test_a_raise_that_is_refused_brings_the_buttons_that_are_left(self):
        for polled in (False, True):                        # whether the status had lost the button before the refusal came
            with self.subTest(polled=polled):
                w = self.w = World(self)
                w.poll(2)
                w.ask()
                q = self.card(CLEAR, RAISE)
                w.say("answer", err="APP-7: It has used 1,600,000 tokens, so a cap of 1,500,000 would stop it again at once\n", code=1)
                if polled:
                    w.status(capped(CLEAR, happened=USED))
                    w.store.record(Event("you.tapped", {"ref": q["id"], "option": "2", "via": "telegram"}, source="telegram",
                                         actor="owner", ts=w.now))
                    w.core.step(w.now)                      # the tap is taken, and its command has not run
                    w.triggers.poll(w.triggers.slots[0], w.now)
                    w.settle()
                else:
                    w.tap(q, option="2")
                    w.status(capped(CLEAR, happened=USED))
                self.assertIn("Your answer to APP-7 was not taken", w.titles())
                w.poll(2)
                self.assertEqual(self.buttons(), ["Clear the wait"])
                w.say("answer", out="ok")
                w.tap(w.open()[0])
                self.assertEqual(self.marks(), ["bbb222", "aaa111"])

    def test_only_a_tap_of_the_owner_counts(self):
        q = self.card(CLEAR, RAISE)
        self.w.tap(q, via="cli", option="2")
        q, = self.w.open()
        self.assertIn("Only a tap on a button in Telegram", q["text"])
        self.w.write(q, "raise it", option="2")
        self.assertEqual((self.marks(), self.buttons()), ([], [CLEAR["label"], RAISE["label"]]))

    def test_an_investigation_has_both_too(self):
        w = Bugs(self)
        g = w.following()
        w.status(capped(CLEAR, RAISE))
        w.poll()
        w.tap(next(q for q in w.open() if q["goal"] == g), option="2")
        self.assertEqual(w.calls("answer"), [["answer", "APP-7", "--question", "bbb222", "--via", "roci"]])

    def test_a_list_that_cannot_be_read_is_said_and_not_guessed(self):
        for bad in ([CLEAR, {**RAISE, "mark": ""}], [CLEAR, {"mark": "bbb222"}], [CLEAR, "raise"], [CLEAR, {**RAISE, "means": 7}]):
            with self.subTest(str(bad[1])[:40]):
                w = World(self)
                w.poll(2)
                w.ask()
                w.status({**capped(CLEAR), "questions": bad})
                w.poll(2)
                self.assertEqual((w.open(), w.titles()[-1]), ([], "Roci cannot follow Autopilot"))

    def test_what_a_new_autopilot_adds_is_no_news_of_an_old_ticket(self):
        """A ticket from before the first poll has no goal. The second button, its cap and the warning make none."""
        for more in ({}, {"gate": "answered", "result": "/run/task/APP-7/result.json"}):         # a build, and a fix after its Diagnosis
            with self.subTest(more):
                w = World(self)
                w.status(capped(**more))
                w.poll(3)
                n = len(w.sent)
                w.status(capped(CLEAR, RAISE, cap={"tokens": 1000000, "from": "kind"}, warned=True, **more), day={"used": 1, "reached": False})
                w.poll(3)
                self.assertEqual((w.titles()[n:], w.store.list_goals(kind="autopilot-ticket")), ([], []))

    def test_a_cap_a_warning_and_the_day_say_nothing(self):
        n, seq = len(self.w.sent), len(self.w.store.events(type="autopilot.ticket"))
        self.w.status(ticket("running", cap={"tokens": 1000000, "from": "kind"}, warned=True),
                      day={"used": 5100000, "token_ceiling": 5000000, "reached": True, "waiting": ["APP-8"]})
        self.w.poll(3)
        self.assertEqual((self.w.titles()[n:], len(self.w.store.events(type="autopilot.ticket"))), ([], seq))


class DayOverItsCeiling(unittest.TestCase):
    """Autopilot tells the owner of the ceiling itself. Only the message that a ticket was taken says it too."""

    def test_the_message_that_it_was_taken_says_so(self):
        for said, title in ((f"asked for. A pass takes it within seconds. {OVER}", "Autopilot has APP-7"),
                            (f"asked for, and it waits: no `autopilot run` is looping. {OVER}", "APP-7 waits at Autopilot")):
            with self.subTest(title):
                w = World(self)
                w.poll(2)
                w.say("start", out=f"APP-7: {said}\n")
                g = w.ask()
                self.assertEqual((w.titles(), w.goal(g)), ([title], ("open", "following")))
                self.assertIn(OVER, w.sent[0]["text"])

    def test_an_investigation_says_so_too(self):
        w = Bugs(self)
        w.say("start", out=f"APP-7: asked for, as an investigation. A pass takes it within seconds. {OVER}\n")
        w.following()
        self.assertIn(OVER, next(p["text"] for p in w.sent if p["title"] == "Autopilot investigates APP-7"))

    def test_an_autopilot_that_does_not_say_it_gives_what_it_gave(self):
        w = World(self)
        w.poll(2)
        w.ask()
        self.assertEqual([(p["title"], p["text"]) for p in w.sent], [("Autopilot has APP-7", "asked for. A pass takes it within seconds")])


if __name__ == "__main__":
    unittest.main()
