"""The stop at a Diagnosis gate, and what the trigger says of a ticket an investigation of ours has. The investigator, the
fixer and the bug investigation above them are stand-ins here: a small pack whose goals of those kinds only wait."""
import importlib.util
import os
import shutil
import tempfile
import types
import unittest

from roci import ids
from roci.engine.core import goal_created_event
from roci.model import Event

from .world import LIVE, PACK, PORT, PR, Q1, World, asks, blocked, ticket, unapproved

WITH_GATE = LIVE.replace("]", ', "autopilot.gate"]')
WAITS = '''name = "{0}"
handles = ["{0}"]
start = "{1}"
manager = false
announce = false
[step.{1}]
type = "wait"
for = ["goal.said"]
on."goal.said" = "end.done"
'''


def adapter():
    spec = importlib.util.spec_from_file_location("new_autopilot", os.path.join(PACK, "adapters", "autopilot.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def gate(mark="ccc333", status="blocked", **more):
    """An investigation at its Diagnosis gate."""
    return ticket(status, **{"detail": "APP-7 needs you: diagnosis", "gate": "waiting", "gate_mark": mark, "verdict": "fix",
                             "result": "/run/task/APP-7/result.json", **more})


class Bugs(World):
    def __init__(self, test, live=WITH_GATE):
        folder = tempfile.mkdtemp()
        test.addCleanup(shutil.rmtree, folder)
        os.mkdir(os.path.join(folder, "workflows"))
        with open(os.path.join(folder, "pack.toml"), "w", encoding="utf-8") as f:
            f.write('name = "bugs"\n')
        for kind, step in (("bug-investigation", "fixing"), ("autopilot-investigate", "following"), ("autopilot-fix", "following")):
            with open(os.path.join(folder, "workflows", kind + ".toml"), "w", encoding="utf-8") as f:
                f.write(WAITS.format(kind, step))
        super().__init__(test, live=live, packs=[folder])
        self.poll(2)

    def make(self, kind, parent=None, facts=None, **inputs):
        gid = self.store.record(goal_created_event(self.registry, kind, kind, inputs=inputs, parent=parent, facts=facts, source="test",
                                                   ts=self.now)).goal
        self.settle()
        return gid

    def state(self, gid, state):
        self.store.record(Event("goal.state", {"state": state, "reason": "test"}, source="cli", actor="owner", goal=gid, ts=self.now))
        self.settle()

    def at_gate(self, ticket="APP-7", asked=True, parent=None):
        """An investigation has reported, and Autopilot's run waits at its gate."""
        self.parent = parent or self.make("bug-investigation")
        goal = self.make("autopilot-investigate", self.parent, {"ticket": ticket, **({"asked": True} if asked else {})})
        self.status(gate())
        self.poll()
        self.state(goal, "done")
        return goal


class TheStop(unittest.TestCase):
    def setUp(self):
        self.w = Bugs(self)

    def test_it_is_sent_once_when_the_parent_ends_without_a_fixer(self):
        for end in ("done", "dropped"):
            with self.subTest(end):
                w = Bugs(self)
                w.at_gate()
                n = len(w.sent)
                w.poll(3)
                self.assertEqual(w.calls("answer"), [])
                w.state(w.parent, end)
                w.poll(3)
                call, = w.calls("answer")
                self.assertEqual(call[:-1], ["answer", "APP-7", "--question", "ccc333", "--via", "roci", "--gate", "stop", "--words"])
                self.assertIn(w.parent, call[-1])
                g, = w.goals("autopilot-stop")
                self.assertEqual(g["state"], "done")
                w.later(30)
                w.status(ticket("delivered", verdict="fix", gate="answered", result="/run/task/APP-7/result.json"))
                w.poll(3)
                w.restart()
                w.poll(3)
                self.assertEqual((len(w.calls("answer")), w.goals("autopilot-ticket"), w.titles()[n:]), (1, [], []))

    def test_never_while_the_parent_is_open_or_parked(self):
        self.w.at_gate()
        self.w.state(self.w.parent, "parked")
        self.w.poll(3)
        self.w.later(60)
        self.w.resume(self.w.parent)
        self.w.poll(3)
        self.assertEqual((self.w.calls("answer"), self.w.goals("autopilot-stop")), ([], []))

    def test_never_when_a_fixer_exists(self):
        self.w.at_gate()
        g = self.w.make("autopilot-fix", self.w.parent)
        self.w.state(self.w.parent, "done")
        self.w.poll(3)
        self.w.state(g, "dropped")
        self.w.poll(3)
        self.assertEqual((self.w.calls("answer"), self.w.goals("autopilot-stop")), ([], []))

    def test_a_fixer_that_comes_before_the_command_holds_it(self):
        self.w.at_gate()
        self.w.pause("autopilot")
        g = self.w.make("autopilot-stop", ticket="APP-7", mark="ccc333", investigation=self.w.parent)
        self.w.make("autopilot-fix", self.w.parent)
        self.w.state(self.w.parent, "done")
        self.w.pause("autopilot", False)
        self.assertEqual((self.w.goal(g)[0], self.w.calls("answer")), ("done", []))

    def test_never_for_a_ticket_no_investigation_of_ours_started(self):
        bug = self.w.make("bug-investigation")
        self.w.status(gate())
        self.w.poll(2)
        self.w.state(bug, "done")
        self.w.poll(3)
        self.assertEqual(self.w.calls("answer"), [])
        self.w.status()
        self.w.at_gate(asked=False)                         # Autopilot refused it, and then the owner started it by hand
        self.w.state(self.w.parent, "dropped")
        self.w.poll(3)
        self.assertEqual((self.w.calls("answer"), self.w.goals("autopilot-stop")), ([], []))

    def test_a_ticket_the_owner_has_built_by_roci_is_not_stopped(self):
        self.w.at_gate()
        self.w.ask()
        self.w.state(self.w.parent, "done")
        self.w.poll(3)
        self.assertEqual(self.w.calls("answer"), [])

    def test_another_diagnosis_is_stopped_too(self):
        self.w.at_gate()
        self.w.state(self.w.parent, "done")
        self.w.poll(2)
        self.w.status(gate(mark="ddd444"))
        self.w.poll(3)
        self.assertEqual([c[3] for c in self.w.calls("answer")], ["ccc333", "ddd444"])

    def test_each_gate_of_the_investigation_is_stopped(self):
        self.w.at_gate()
        self.w.at_gate("APP-8", parent=self.w.parent)
        self.w.status(gate(), gate(mark="eee555", id="APP-8"))
        self.w.poll()
        self.w.state(self.w.parent, "done")
        self.w.poll(3)
        self.assertEqual(sorted(c[1:4:2] for c in self.w.calls("answer")), [["APP-7", "ccc333"], ["APP-8", "eee555"]])

    def test_a_stop_that_fails_is_told_once(self):
        for canned in (dict(err="APP-7: not answered: x y\n", code=1), dict(err="usage\n", code=2)):
            with self.subTest(canned):
                w = Bugs(self)
                w.at_gate()
                w.say("answer", **canned)
                n = len(w.sent)
                w.state(w.parent, "done")
                w.poll(3)
                w.later(60)
                self.assertEqual((w.titles()[n:], len(w.calls("answer"))), (["APP-7 still waits at Autopilot"], 1))
                self.assertFalse(w.sent[-1]["quiet"])
                self.assertIn('`harness owner-token APP-7 stop "no fix"` and then `harness owner APP-7 stop`', w.sent[-1]["text"])
                w.status(ticket("delivered", verdict="fix", gate="answered"))      # by the owner's own stop
                w.poll(2)
                self.assertEqual(w.titles()[-1], "APP-7 is delivered")

    def test_a_stop_that_is_not_switched_on_is_told_once(self):
        w = Bugs(self, live=LIVE)
        w.at_gate()
        n = len(w.sent)
        w.state(w.parent, "done")
        w.poll(3)
        self.assertEqual((w.titles()[n:], w.calls("answer")), (["APP-7 still waits at Autopilot"], []))
        self.assertIn("autopilot.gate is not switched on", w.sent[-1]["text"])

    def test_an_answer_that_was_there_first_is_no_failure(self):
        self.w.at_gate()
        n = len(self.w.sent)
        self.w.say("answer", err="APP-7: too late\n", code=3)
        self.w.state(self.w.parent, "done")
        self.w.poll(2)
        self.assertEqual((self.w.titles()[n:], len(self.w.calls("answer"))), ([], 1))

    def test_nothing_is_sent_while_the_pack_is_paused(self):
        self.w.at_gate()
        self.w.pause("autopilot")
        self.w.state(self.w.parent, "done")
        self.w.poll(3)
        self.assertEqual(self.w.calls("answer"), [])
        self.w.pause("autopilot", False)
        self.w.poll(2)
        self.assertEqual(len(self.w.calls("answer")), 1)

    def test_a_restart_between_the_event_and_the_command_sends_one(self):
        self.w.at_gate()
        self.w.state(self.w.parent, "done")
        slot, = self.w.triggers.slots
        self.w.triggers.poll(slot, self.w.now)
        self.w.restart()
        self.w.settle()
        self.w.poll(3)
        self.assertEqual(len(self.w.calls("answer")), 1)

    def test_the_gate_takes_nothing_but_a_stop(self):
        """A `go` of a fix that an older pack left pending must never become a stop."""
        sends = self.w.registry.load_class("adapters.investigate.AutopilotGate", "autopilot")()
        self.w.at_gate()
        self.w.state(self.w.parent, "done")
        goal = self.w.make("autopilot-fix", ticket="APP-7", mark="ccc333", investigation=self.w.parent)
        ctx = self.w.ctx.child("effect", self.w.registry.pack("autopilot"))
        self.assertEqual(sends.send({"goal": goal, "arg": "go"}, ctx)["outcome"], "broken")
        self.assertEqual(self.w.calls("answer"), [])


class OtherTickets(unittest.TestCase):
    """What the trigger says of a ticket at our gate, and of every other one."""

    def test_no_goal_of_its_own_at_our_gate(self):
        w = Bugs(self)
        w.at_gate()
        n = len(w.sent)
        w.poll(3)
        w.later(30)
        w.now = ids.add_seconds(w.now, 2 * 86400)
        w.poll(3)
        self.assertEqual((w.goals("autopilot-ticket"), w.titles()[n:]), ([], []))
        self.assertEqual(w.store.events(type="autopilot.unfollowed"), [])

    def test_a_run_that_is_lost_at_our_gate_is_told(self):
        w = Bugs(self)
        w.at_gate()
        w.status(gate(status="lost", detail="agent gone"))
        w.poll(2)
        self.assertEqual(len(w.by_itself()), 1)

    def test_who_follows_a_ticket(self):
        hooks, event = World(self).registry.pack("autopilot").hooks, types.SimpleNamespace(body={"ticket": "APP-7"})
        for kind, step, may in (("autopilot-stop", "send", True), ("autopilot-fix", "asking", False), ("autopilot-investigate", "ticket", False),
                                ("autopilot-ticket", "run", False), ("harness-build", "following", False), ("harness-build", "run", True),
                                ("bug-investigation", "fixing", True)):
            with self.subTest(kind, step=step):
                rows = [{"kind": kind, "workflow": kind, "step": step, "inputs": {}, "facts": {"ticket": "APP-7"}}]
                store = types.SimpleNamespace(list_goals=lambda rows=rows, **kw: rows)
                self.assertEqual(hooks.nobody_follows(event, store, None), may)

    def test_while_the_goal_works_there_is_no_other(self):
        w = Bugs(self)
        w.make("autopilot-investigate", facts={"ticket": "APP-7", "asked": True})
        for s in (ticket("claimed"), ticket("running"), blocked(Q1), ticket("running"), gate()):
            w.status(s)
            w.poll()
        self.assertEqual(w.goals("autopilot-ticket"), [])
        self.assertEqual(len(w.store.events(type="autopilot.ticket")), 5)

    def test_an_investigation_the_owner_started_is_told_as_before(self):
        w = Bugs(self)
        w.status(gate())
        w.poll(2)
        w.later(11)
        w.poll(2)
        self.assertEqual(w.titles(), ["APP-7 is still blocked"])

    # What the pack printed when it was the pack `harness` of a home. A stored cursor holds such prints, so another one would
    # tell every old ticket again.
    PRINTS = [(ticket("running", usage={"tokens": 1}), "276fa79aee70"), (blocked(Q1, pr=PR), "2a19a307529b"), (blocked(), "fa4518bbf233"),
              (ticket("delivered", pr=PR, verdict="no-change"), "2a780f583eb7"), (ticket("lost", detail="x"), "b3771d0ebc13"), (unapproved(), "d7269a3ca1c6"),
              (asks(PORT), "9b77575db23f")]

    def test_the_prints_are_as_before(self):
        new = adapter()
        for row, was in self.PRINTS:
            with self.subTest(was):
                self.assertEqual(new.print_of(new.parse({"tickets": [row], "refusals": []})["APP-7"]), was)

    def test_the_events_of_an_ordinary_ticket_are_as_before(self):
        w = World(self)
        w.poll(2)
        g = w.ask()
        w.status(ticket("running"))
        w.poll()
        w.status(ticket("delivered", pr=PR, verdict="no-change"))
        w.poll()
        found = [(e.key, e.goal, e.body) for e in w.store.events(type="autopilot.ticket")]
        self.assertEqual(found, [
            ("autopilot:APP-7:1:276fa79aee70", g, {"state": "running", "title": "Add a greeting", "ticket": "APP-7", "to": f"{g}.0"}),
            ("autopilot:APP-7:2:2a780f583eb7", g, {"state": "delivered", "title": "Add a greeting", "pr": PR, "verdict": "no-change",
                                         "ticket": "APP-7", "to": f"{g}.0"})])

    def test_an_old_investigation_is_no_news_when_the_pack_first_reads_its_new_keys(self):
        w = World(self)
        w.poll(2)
        w.status(ticket("delivered", verdict="fix"))
        w.poll(2)
        self.assertEqual([g["state"] for g in w.by_itself()], ["done"])
        w.status(ticket("delivered", verdict="fix", gate="answered", result="/r/result.json"))
        w.poll(3)
        self.assertEqual(len(w.by_itself()), 1)
        self.assertEqual(len(w.store.events(type="autopilot.unfollowed")), 1)

    def test_the_keys_of_an_investigation_pass_through_as_text(self):
        new = adapter()
        got = new.parse({"tickets": [gate()], "refusals": []})["APP-7"]
        self.assertEqual((got["gate"], got["gate_mark"], got["result"]), ("waiting", "ccc333", "/run/task/APP-7/result.json"))
        for key in ("gate", "gate_mark", "result"):
            with self.assertRaises(TypeError):
                new.parse({"tickets": [{**gate(), key: 7}], "refusals": []})
