"""Dies at every point where it can, in every case of the ticket, and starts again on the same database."""
import unittest
from unittest import mock

from .world import OPEN_END, PORT, PR, Q1, Crash, Store, World, asks, blocked, request, ticket, unapproved


class Restarts(unittest.TestCase):
    """Each case runs once without a restart and then with one at every point where the process can die.
    The owner must get the same messages, and Autopilot the same calls. One thing may differ, as NOTES.md says: a command
    whose end was not noted runs once more, and a second `answer` is then too late."""

    CASES = {
        "started": [lambda w: w.status(ticket("running"))],
        "refused": [],
        "answered": [lambda w: w.status(blocked(Q1)), lambda w: w.tap(w.open()[0]), lambda w: w.status(ticket("running"))],
        "too late": [lambda w: w.status(blocked(Q1)), lambda w: w.tap(w.open()[0]), lambda w: w.status(ticket("running"))],
        "look again": [lambda w: w.status(unapproved()), lambda w: w.tap(w.open()[0]), lambda w: w.status(ticket("running"))],
        "own words": [lambda w: w.status(asks(OPEN_END)), lambda w: w.write(w.open()[0], "release/3.0"), lambda w: w.status(ticket("running"))],
        "words and a choice": [lambda w: w.status(asks(PORT)), lambda w: w.write(w.open()[0], "no such screen"),
                               lambda w: w.tap(w.open()[0], option="2"), lambda w: w.status(ticket("running"))],
        "no loop": [lambda w: w.status(requests=[request(waits_for_loop=True)], looping=False),
                    lambda w: w.status(requests=[request()], looping=True), lambda w: w.status(ticket("running"), looping=True)],
        "no button": [lambda w: w.status(blocked()), lambda w: w.later(11)],
        "delivered": [lambda w: w.status(ticket("delivered", pr=PR))],
        "failed": [lambda w: w.status(ticket("failed", detail="x"))],
        "red after delivery": [lambda w: w.status(ticket("delivered", pr=PR)),
                               lambda w: w.status(ticket("blocked", detail="APP-7 CI red: unit"))],
    }

    def play(self, name, crash=None):
        """`crash`: die at the n-th write of the kind, `(kind, n)`; then start again and go on."""
        w = World(self)
        w.poll(2)
        if name == "refused":
            w.say("start", err="APP-7: will not start [x]\n", code=1)
        if name == "too late":
            w.say("answer", err="APP-7: too late\n", code=3)
        left = [crash[1]] if crash else [0]

        def dying(method, when, after):
            real = getattr(Store, method)

            def f(store, *a, **k):
                if left[0] and when(*a, **k):
                    left[0] -= 1
                    if not left[0]:
                        if after:
                            real(store, *a, **k)
                        raise Crash
                return real(store, *a, **k)
            return mock.patch.object(Store, method, f)

        kind = crash[0] if crash else None
        points = {"before a command is noted": ("append", lambda e, *a, **k: str(e.type).startswith("effect.") and
                                                str(e.source).startswith("effect:autopilot"), False),
                  "after a command is noted": ("append", lambda e, *a, **k: str(e.type).startswith("effect."), True),
                  "before the cursor": ("cursor_set", lambda *a, **k: True, False),
                  "after a command of the engine": ("insert_command", lambda *a, **k: True, True),
                  "before the core's cursor": ("kv_set", lambda k, *a, **kw: k == "core:seq", False),
                  "before the row's cursor": ("kv_set", lambda k, *a, **kw: k == "on_event:cursor", False)}

        def go(fn):
            if kind is None:
                return fn()
            method, when, after = points[kind]
            try:
                with dying(method, when, after):
                    fn()
            except Crash:
                self.crashed = True
                w.restart()
                w.settle()

        go(w.ask)
        go(lambda: w.poll())
        for act in self.CASES[name]:
            go(lambda: act(w))
            go(lambda: w.poll())
            w.poll()
        w.poll(2)
        return w

    def outcome(self, w):
        return {"messages": w.titles(), "goals": [(g["kind"], g["state"], g["step"]) for g in w.store.list_goals()],
                "calls": w.calls("start") + w.calls("answer"),
                "questions": [q["state"] for q in w.store.list_questions()],
                "effects": [e["kind"] for e in w.store.list_effects()]}

    def check(self, name):
        want = self.outcome(self.play(name))
        ran = 0
        for kind in ("before a command is noted", "after a command is noted", "before the cursor",
                     "after a command of the engine", "before the core's cursor", "before the row's cursor"):
            for n in range(1, 40):
                self.crashed = False
                w = self.play(name, (kind, n))
                if not self.crashed:
                    break
                ran += 1
                with self.subTest(f"{kind} {n}"):
                    got, wanted = self.outcome(w), dict(want)
                    if kind == "before a command is noted":
                        i = next((i for i, c in enumerate(got["calls"]) if got["calls"][i + 1:i + 2] == [c]), None)
                        self.assertTrue(i is not None or name == "look again")      # a second look is no call that counts
                        if i is not None and got["calls"].pop(i)[0] == "answer":
                            wanted["messages"] = [t.replace("Your answer to APP-7 went through", "Too late for APP-7")
                                                  for t in wanted["messages"]]
                    self.assertEqual(got, wanted)
        self.assertGreater(ran, 5)


for _name in Restarts.CASES:
    setattr(Restarts, "test_" + _name.replace(" ", "_"), lambda self, _name=_name: self.check(_name))


if __name__ == "__main__":
    unittest.main()
