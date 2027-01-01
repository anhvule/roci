"""What Autopilot's `status --json` can say, from Autopilot's own two fixtures (`tests/fixtures/autopilot_status/README.md`): every key
of `full.json` reaches the trigger or is named here, and `oldest.json`, which has none of the optional keys, still brings every card."""
import copy
import json
import os
import sys
import unittest

from .world import CORE, World

FIXTURES = os.path.join(CORE, "tests", "fixtures", "autopilot_status")
# What the trigger reads past. A key that Autopilot adds is in neither this nor the code, so the test fails until somebody decided.
UNREAD = {
    "looping": "each request says by itself whether it waits for a loop (`waits_for_loop`)",
    "tickets[].evidence": "the last line of a log, which a card leaves out (NOTES.md of the pack, \"What a card says\")",
    "requests[].asked_at": "Roci knows when it asked",
    "tickets[].question.verb": "what the button does stands in `label` and `means`",
    "tickets[].usage": "no card shows what a run has used",
    "tickets[].usage.seconds": "as `usage`",
    "tickets[].usage.tokens": "as `usage`",
    "tickets[].questions[].verb": "as `question.verb`",
    "tickets[].cap": "no card shows what a run has used, so none shows the most it may use. At the cap, `happened` and `means` say what matters",
    "tickets[].cap.from": "as `cap`",
    "tickets[].cap.hours": "as `cap`",
    "tickets[].cap.tokens": "as `cap`",
    "tickets[].warned": "the run was told in its window, and it asks nothing of the owner",
    "day": "Autopilot tells the owner itself when the day reaches its ceiling, and its answer to `start` says so on such a day",
    "day.ends_at": "as `day`",
    "day.reached": "as `day`",
    "day.token_ceiling": "as `day`",
    "day.uncounted_runs": "as `day`",
    "day.used": "as `day`",
    "day.used_by_reviews": "as `day`",
    "day.waiting": "as `day`. A ticket that somebody asked for never waits for the day to end",
}

# What becomes of the tickets of `full.json` that are over, whatever else the status says of them.
ENDS = {"APP-20": "done", "APP-21": "done", "APP-22": "done", "APP-23": "done", "APP-26": "done", "APP-24": "parked", "APP-25": "parked"}
OVER = ["APP-20 is delivered", "APP-21 is delivered", *(f"Autopilot is finished with APP-{n}" for n in (22, 23, 26))]


def text(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return f.read()


def paths(value, at=""):
    """Every key in `value`, as `tickets[].question.mark`."""
    if isinstance(value, list):
        return set().union(*(paths(v, at + "[]") for v in value))
    if not isinstance(value, dict):
        return set()
    here = {k: f"{at}.{k}" if at else k for k in value}
    return set(here.values()).union(*(paths(v, here[k]) for k, v in value.items()))


def without(value, gone, at=""):
    """A copy of `value` with no key whose path is in `gone`."""
    if isinstance(value, list):
        return [without(v, gone, at + "[]") for v in value]
    if not isinstance(value, dict):
        return copy.copy(value)
    here = {k: f"{at}.{k}" if at else k for k in value}
    return {k: without(v, gone, here[k]) for k, v in value.items() if here[k] not in gone}


class Status(unittest.TestCase):
    def setUp(self):
        self.w = World(self)
        self.w.poll(2)
        self.full, self.oldest = json.loads(text("full.json")), json.loads(text("oldest.json"))

    def say(self, data):
        self.w.say("status", out=json.dumps(data))

    def read(self, data):
        """What the trigger makes of an answer, or why it takes none."""
        slot, = self.w.triggers.slots
        adapter = sys.modules[type(slot.instance).__module__]
        self.say(data)
        try:
            return adapter.read_status(self.w.ctx.child("t", self.w.registry.pack("autopilot")))
        except adapter.Unusable as e:
            return str(e)

    def follow(self, data):
        """A goal for each ticket of `data`, as the owner asks for it, and then the status. `{ticket: goal}`."""
        goals = {t["id"]: self.w.ask(t["id"]) for part in ("tickets", "requests", "refusals") for t in data[part]}
        self.n = len(self.w.sent)
        self.say(data)
        self.w.poll(3)
        return goals

    def cards(self, goals):
        """`{ticket: (what the card asks, its buttons)}`, without the invisible characters that keep a word from being a link."""
        plain = lambda t: t.replace("\u2060", "")  # noqa: E731
        ticket = {g: t for t, g in goals.items()}
        return {ticket[q["goal"]]: (plain(q["text"]).splitlines()[0].removeprefix(f"{ticket[q['goal']]} needs you: "),
                                    [plain(o["label"]) for o in q["options"]]) for q in self.w.open()}

    def ends(self, goals):
        states = {t: self.w.goal(g)[0] for t, g in goals.items()}
        return {t: s for t, s in states.items() if s in ("done", "parked", "dropped")}

    # the newest status

    def test_every_key_is_read_or_named_here(self):
        """A key is read when the trigger makes something else of the same answer without it."""
        whole = self.read(self.full)
        self.assertIsInstance(whole, dict)
        self.assertEqual({p for p in paths(self.full) if self.read(without(self.full, {p})) == whole}, set(UNREAD),
                         "the pack reads past a key of Autopilot's status, or reads one that UNREAD names: see README.md beside the fixtures")

    def test_every_ticket_brings_its_card_or_message(self):
        goals = self.follow(self.full)
        self.assertEqual(self.cards(goals), {
            "APP-14": ("pick a colour", ["Clear the wait"]),
            "APP-15": ("The tests failed 3 times in a row (TEST_FAIL), so the run stopped", ["Allow one more try"]),
            "APP-16": ("Which release branch does the fix go to?", ["release/1.4", "release/1.5"]),
            "APP-17": ("forward-port conflict in greet.py: nothing to port, or bring it to main?", ["Nothing to port", "Bring it to main"]),
            "APP-27": ("The run reached its run cap for tokens, so it was told to stop", ["Clear the wait", "Give it half as much again"])})
        self.assertEqual(self.ends(goals), {**ENDS, "APP-30": "parked"})
        self.assertEqual(self.w.titles()[self.n:], [
            "APP-13 is being verified", *OVER, "APP-31 waits, and no Autopilot loop runs", "APP-32 waits, and no Autopilot loop runs"])
        self.w.tap(next(q for q in self.w.open() if q["goal"] == goals["APP-16"]), option="2")
        self.assertEqual(self.w.calls("answer"), [["answer", "APP-16", "--question", "4d48ead21257", "--via", "roci", "--choice", "2"]])
        self.w.tap(next(q for q in self.w.open() if q["goal"] == goals["APP-27"]), option="2")
        self.assertEqual(self.w.calls("answer")[1:], [["answer", "APP-27", "--question", "e8608441f6d6", "--via", "roci"]])

    # an Autopilot that has none of the optional keys

    def test_the_oldest_status_has_none_of_the_optional_keys(self):
        self.assertLess(paths(self.oldest), paths(self.full))
        self.assertEqual(paths(self.oldest) & {"looping", "day", "requests[].waits_for_loop", *(f"tickets[].{k}" for k in (
            "happened", "command", "evidence", "verifying", "blocking_question", "gate", "gate_mark", "result", "question.means", "questions", "cap", "warned"))}, set())

    def test_the_oldest_status_brings_every_card(self):
        goals = self.follow(self.oldest)
        self.assertEqual(self.cards(goals), {
            "APP-1": ("pick a colour", ["Clear the wait"]),
            "APP-2": ("TEST_FAIL 3 in a row. Last evidence: boom", ["Allow one more try"])})
        self.assertEqual(self.ends(goals), {"APP-3": "parked", "APP-4": "done", "APP-9": "parked"})
        self.assertIn("agent gone before a PR", self.w.reason(goals["APP-3"]))
        self.assertIn("no-repo", self.w.reason(goals["APP-9"]))
        self.assertEqual(self.w.titles()[self.n:], ["APP-4 is delivered"])
        self.assertIn("Verdict: not-code", self.w.sent[-1]["text"])
        self.assertIn("https://x/7", self.w.open()[0]["text"])
        for q in self.w.open():
            self.w.tap(q)
        self.assertEqual([c[1:4] for c in self.w.calls("answer")],
                         [["APP-1", "--question", "0190eb83c199"], ["APP-2", "--question", "135f08147306"]])

    def test_a_ticket_in_each_state_without_the_optional_keys(self):
        """`oldest.json` has few states, so this is every ticket of `full.json` as an Autopilot of that age says it. What only an
        optional key asks is told after ten minutes, because the status then looks as it does right after an answer."""
        goals = self.follow(without(self.full, paths(self.full) - paths(self.oldest)))
        self.assertEqual(self.cards(goals), {
            "APP-14": ("pick a colour", ["Clear the wait"]),
            "APP-15": ("TEST_FAIL 3 in a row. Last evidence: boom", ["Allow one more try"]),
            "APP-27": ("run cap: tokens · 1,010,000 of 1,000,000 tokens", ["Clear the wait"])})
        self.assertEqual(self.ends(goals), {**ENDS, "APP-30": "parked"})
        self.assertEqual(self.w.titles()[self.n:], OVER)
        n = len(self.w.sent)
        self.w.later(11)
        self.w.poll(3)
        self.assertEqual(self.w.titles()[n:], [f"APP-{i} is still blocked" for i in (16, 17, 18)])


if __name__ == "__main__":
    unittest.main()
