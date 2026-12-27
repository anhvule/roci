"""`[[on_event]]` rows: goals from trigger events, keyed, capped, muted, ended (runtime/on_event.py)."""

import unittest

from roci.engine.core import Core, apply
from roci.model import Event, RequestEffect
from roci.packs import load_packs
from roci.runtime import on_event as OE

from ._util import CORE_PACK, Clock, store as new_store, tmpdir, write_pack

PACK = """
name = "watchers"
version = "1"
space = "shared"

[[on_event]]
name = "seen"
type = "thing.new"
goal_kind = "seen"
title = "{body.where}: {body.who}"
subject = "t:{body.thread}"
inputs = { link = "{body.link}", text = "{body.text}", missing = "{body.nope}" }
per_hour = 2
mute_hours = 24
bypass_mute = { kind = ["mention"] }
rest_minutes = 30
with_rules = true

[[on_event]]
name = "answered"
type = "thing.answered"
do = "end"
subject = "t:{body.thread}"
mute_hours = 24
"""
FLOW = """
name = "watch"
handles = ["seen"]
start = "ask"

[step.ask]
type = "ask"
text = "Do it?"
options = [{ id = "start", label = "Start" }, { id = "skip", label = "Skip" }]
on.start = "end.done"
on.skip = "end.done"
"""


def later(minutes):
    d, rest = divmod(minutes, 24 * 60)
    h, m = divmod(rest, 60)
    return f"2026-01-{1 + d:02d}T{h:02d}:{m:02d}:00Z"


class OnEventTest(unittest.TestCase):
    def setUp(self):
        root = write_pack(tmpdir(self) + "/watchers", {"pack.toml": PACK, "workflows/watch.toml": FLOW})
        self.reg = load_packs([CORE_PACK, root])
        self.store = new_store(self)
        self.clock = Clock(later(0))
        self.core = Core(self.store, self.reg)
        self.rules = ["never alert on #random"]
        self.oe = OE.OnEvent(self.store, self.reg, rules=lambda: list(self.rules), clock=self.clock)
        self.oe.run(self.clock())          # first start: sets the cursor
        self.n = 0

    def seen(self, thread="T1", kind="thread", **body):
        self.n += 1
        b = {"thread": thread, "kind": kind, "where": "general", "who": "pat", "link": f"https://x/{thread}",
             "text": "the app crashes", **body}
        return self.store.record(Event("thing.new", b, source="trigger:t", key=f"seen:{thread}:{self.n}",
                                       ts=self.clock()))

    def go(self, minutes=None):
        if minutes is not None:
            self.clock.now = later(minutes)
        n = self.oe.run(self.clock())
        self.core.step(self.clock())
        return n

    def goals(self):
        return self.store.list_goals(kind="seen")

    def test_history_starts_nothing(self):
        st = new_store(self)
        st.record(Event("thing.new", {"thread": "T9"}, source="t", key="old", ts=later(0)))
        oe = OE.OnEvent(st, self.reg, clock=self.clock)
        self.assertEqual(oe.run(later(0)), 0)
        self.assertEqual(st.list_goals(), [])

    def test_an_event_starts_one_goal_with_subject_inputs_and_rules(self):
        ev = self.seen()
        self.assertEqual(self.go(), 1)
        [g] = self.goals()
        self.assertEqual(g["title"], "general: pat")
        self.assertEqual(g["links"], {"subject": "t:T1"})
        self.assertEqual(g["inputs"], {"link": "https://x/T1", "text": "the app crashes",
                                       "rules": ["never alert on #random"]})
        made = self.store.event_by_key(f"on_event:watchers:seen:{ev.seq}")
        self.assertEqual(made.goal, g["id"])
        self.assertEqual(self.go(), 0, "a handled event is never handled again")
        self.oe.handle(self.oe.rows[0], ev, self.clock())
        self.assertEqual(len(self.goals()), 1, "the CreateGoal key holds on a replay")

    def test_no_goal_while_one_works_on_the_subject(self):
        self.seen()
        self.go()
        self.seen()                       # the same thread, a new message
        self.seen(thread="T2")
        self.assertEqual(self.go(1), 1)
        self.assertEqual(sorted(g["links"]["subject"] for g in self.goals()), ["t:T1", "t:T2"])

    def test_a_child_of_a_subject_goal_counts_as_working_on_it(self):
        self.seen()
        self.go()
        [g] = self.goals()
        self.store.record(Event("goal.state", {"state": "done", "reason": "x"}, source="t", goal=g["id"], ts=self.clock()))
        from roci.engine.core import goal_created_event
        self.store.record(goal_created_event(self.reg, "seen", "child", parent=g["id"], ts=self.clock()))
        self.seen()
        self.assertEqual(self.go(120), 0)

    def test_rest_after_a_goal_ended(self):
        self.seen()
        self.go()
        [g] = self.goals()
        self.store.record(Event("goal.state", {"state": "done", "reason": "silence"}, source="t", goal=g["id"],
                                ts=self.clock()))
        self.seen()
        self.assertEqual(self.go(10), 0, "within rest_minutes")
        self.seen()
        self.assertEqual(self.go(45), 1)

    def test_the_hourly_cap_defers_and_starts_later_in_order(self):
        for t in ("A", "B", "C", "D"):
            self.seen(thread=t)
        self.assertEqual(self.go(), 2)
        self.assertEqual(self.go(30), 0, "still capped")
        self.assertEqual(self.go(61), 2)
        self.assertEqual([g["links"]["subject"] for g in self.goals()], ["t:A", "t:B", "t:C", "t:D"])
        self.assertIsNone(self.store.kv_get("on_event:defer:watchers:seen"))

    def test_a_deferred_event_is_let_go_after_defer_hours(self):
        for t in ("A", "B", "C"):
            self.seen(thread=t)
        self.go()
        self.assertEqual(self.go(7 * 60), 0)
        self.assertEqual(len(self.goals()), 2)
        [told] = [e for e in self.store.list_effects(kind="telegram.send") if e["payload"].get("kind") == "problem"]
        self.assertIn("let go of 1 outside event", told["payload"]["text"])
        self.assertIn("https://x/C", told["payload"]["text"])
        self.go(8 * 60)
        self.assertEqual(len(self.store.list_effects(kind="telegram.send")), 1, "told once")

    def test_deferred_behind_open_goal_coalesces_and_expires_quietly(self):
        self.oe.rows[0].while_open = "defer"
        self.seen(thread="T1")
        self.assertEqual(self.go(), 1)
        # Two follow-up replies on the same thread while its goal is still open
        self.seen(thread="T1")
        self.seen(thread="T1")
        self.assertEqual(self.go(1), 0)
        q = self.oe._kv_json("on_event:defer", [])
        self.assertEqual(len(q), 1, "coalesced to the latest reply for T1")
        # After defer_hours with the goal still open, expire quietly — no false cap/pause problem alert
        self.assertEqual(self.go(7 * 60), 0)
        self.assertEqual(self.oe._kv_json("on_event:defer", []), [])
        self.assertEqual(self.store.list_effects(kind="telegram.send"), [])

    def test_one_hourly_cap_for_every_row(self):
        from roci.runtime.on_event import Row
        other = Row(pack="watchers", name="other", type="thing.other", goal_kind="seen", subject="o:{body.thread}",
                    per_hour=2)
        self.oe.rows.append(other)
        self.oe.by_type["thing.other"] = [other]
        self.seen(thread="A")
        self.seen(thread="B")
        self.store.record(Event("thing.other", {"thread": "Z"}, source="t", key="o1", ts=self.clock()))
        self.assertEqual(self.go(), 2)
        self.assertEqual(len(self.goals()), 2, "the third waits: the cap counts both rows")

    def test_pause_defers_and_resume_starts(self):
        self.store.record(Event("core.paused", {"scope": "watchers"}, source="t", ts=self.clock()))
        self.seen()
        self.assertEqual(self.go(), 0)
        self.store.record(Event("core.resumed", {"scope": "watchers"}, source="t", ts=self.clock()))
        self.assertEqual(self.go(1), 1)

    def test_his_skip_mutes_the_subject_but_a_mention_gets_through(self):
        self.seen()
        self.go()
        [g] = self.goals()
        [q] = self.store.list_questions(goal=g["id"])
        self.store.record(Event("you.tapped", {"ref": q["id"], "option": "skip", "via": "telegram"}, source="telegram",
                                actor="owner", ts=self.clock()))
        self.go(1)
        self.assertEqual(self.store.get_goal(g["id"])["state"], "done")
        self.seen()
        self.assertEqual(self.go(120), 0, "muted for 24 h")
        self.seen(kind="mention")
        self.assertEqual(self.go(121), 1, "a mention bypasses the mute")
        self.assertTrue(self.store.kv_get("on_event:mute:watchers:t:T1") > later(121))

    def test_a_start_tap_does_not_mute(self):
        self.seen()
        self.go()
        [g] = self.goals()
        [q] = self.store.list_questions(goal=g["id"])
        self.store.record(Event("you.tapped", {"ref": q["id"], "option": "start", "via": "telegram"},
                                source="telegram", actor="owner", ts=self.clock()))
        self.go(1)
        self.assertIsNone(self.store.kv_get("on_event:mute:watchers:t:T1"))

    def test_his_own_answer_ends_the_goal_and_mutes(self):
        self.seen()
        self.go()
        [g] = self.goals()
        apply(self.store, [RequestEffect(key="fx", goal=g["id"], kind="telegram.send", policy="tap",
                                         payload={"text": "draft"})], self.clock(), self.reg)
        self.store.record(Event("thing.answered", {"thread": "T1"}, source="trigger:t", key="ans1", ts=self.clock()))
        self.go(2)
        self.assertEqual(self.store.get_goal(g["id"])["state"], "done")
        self.assertEqual([q["state"] for q in self.store.list_questions(goal=g["id"])], ["withdrawn"])
        self.assertEqual([e["state"] for e in self.store.list_effects(goal=g["id"])], ["declined"])
        self.seen()
        self.assertEqual(self.go(100), 0, "muted after his answer")

    def test_his_answer_never_ends_a_goal_he_approved_or_one_it_did_not_start(self):
        from roci.engine.core import goal_created_event
        self.seen()
        self.go()
        [g] = self.goals()
        child = self.store.record(goal_created_event(self.reg, "seen", "approved bug", parent=g["id"],
                                                     by="you", ts=self.clock())).goal
        other = self.store.record(goal_created_event(self.reg, "seen", "a goal that links it",
                                                     links={"ticket": "t:T1"}, ts=self.clock())).goal
        self.store.record(Event("thing.answered", {"thread": "T1"}, source="trigger:t", key="ans2", ts=self.clock()))
        self.go(2)
        self.assertEqual(self.store.get_goal(g["id"])["state"], "done")
        self.assertIn(self.store.get_goal(child)["state"], ("open", "waiting_you"), "the approved child survives")
        self.assertIn(self.store.get_goal(other)["state"], ("open", "waiting_you"))

    def test_render_leaves_missing_values_empty(self):
        ctx = {"body": {"a": "x", "n": 3}}
        self.assertEqual(OE.render("{body.a} {body.zz}!", ctx), "x !")
        self.assertEqual(OE.render("{body.n}", ctx), 3)
        self.assertEqual(OE.render({"k": "{body.zz}"}, ctx), {"k": ""})

    def test_bad_rows_are_refused(self):
        class P:
            name = "p"

            def __init__(self, rows):
                self.raw = {"on_event": rows}
        for rows, word in (([{"name": "a", "type": "x"}], "subject"),
                           ([{"name": "a", "type": "x", "subject": "s"}], "goal_kind"),
                           ([{"name": "a", "type": "x", "subject": "s", "do": "maybe"}], "do"),
                           ([{"name": "a", "type": "x", "subject": "s", "goal_kind": "k", "per_hour": -1}], "per_hour"),
                           ([{"name": "a", "type": "x", "subject": "s", "do": "end"}] * 2, "twice")):
            with self.assertRaises(ValueError) as cm:
                OE.parse_rows(P(rows))
            self.assertIn(word, str(cm.exception))

        class R:
            packs = {"p": P([{"name": "a", "type": "x", "subject": "s", "goal_kind": "nope"}])}

            def workflow_for_kind(self, k):
                return None
        with self.assertRaises(ValueError):
            OE.load_rows(R())


PACK_JUDGED = PACK.replace("""per_hour = 2
mute_hours = 24
bypass_mute = { kind = ["mention"] }
rest_minutes = 30
with_rules = true
""", """per_hour = 2
with_rules = true
with_history = true
blocked_by = "own"
while_open = "defer"
""").replace("""subject = "t:{body.thread}"
mute_hours = 24
""", """subject = "t:{body.thread}"
""")


class JudgedTest(unittest.TestCase):
    """No time mutes: every new message starts a goal that carries the subject's history; one
    the mechanism started holds new messages back until it ends; work started from it does not."""

    def setUp(self):
        root = write_pack(tmpdir(self) + "/watchers", {"pack.toml": PACK_JUDGED, "workflows/watch.toml": FLOW})
        self.reg = load_packs([CORE_PACK, root])
        self.store = new_store(self)
        self.clock = Clock(later(0))
        self.core = Core(self.store, self.reg)
        self.rules = []
        self.oe = OE.OnEvent(self.store, self.reg, rules=lambda: list(self.rules), clock=self.clock)
        self.oe.run(self.clock())
        self.n = 0

    seen, go, goals = OnEventTest.seen, OnEventTest.go, OnEventTest.goals

    def skip(self, g):
        [q] = self.store.list_questions(goal=g["id"])
        self.store.record(Event("you.tapped", {"ref": q["id"], "option": "skip", "via": "telegram"},
                                source="telegram", actor="owner", ts=self.clock()))

    def test_his_answer_and_his_skip_mute_nothing_and_history_carries_them(self):
        self.seen()
        self.go()
        [g] = self.goals()
        self.assertEqual(g["inputs"]["history"], [])
        self.skip(g)
        self.go(1)
        self.store.record(Event("thing.answered", {"thread": "T1"}, source="trigger:t", key="a1", ts=self.clock()))
        self.go(2)
        self.seen(text="a new ask")
        self.assertEqual(self.go(3), 1, "a new message right after his reply and Skip is judged")
        new = [x for x in self.goals() if x["id"] != g["id"]][0]
        [h] = new["inputs"]["history"]
        self.assertEqual((h["goal"], h["state"], h["owner_answered"]), (g["id"], "done", ["skip"]))
        self.assertIsNone(self.store.kv_get("on_event:mute:watchers:t:T1"))

    def test_a_message_waits_while_its_triage_goal_is_open_then_starts(self):
        self.seen()
        self.go()
        [g] = self.goals()
        self.seen(text="one more thing")
        self.assertEqual(self.go(1), 0, "deferred, not dropped")
        self.skip(g)
        self.go(2)
        self.assertEqual(self.go(3), 1, "starts once the open goal ended")

    def test_work_started_from_it_does_not_block(self):
        self.seen()
        self.go()
        [g] = self.goals()
        from roci.engine.core import goal_created_event
        self.store.record(goal_created_event(self.reg, "seen", "child", parent=g["id"], ts=self.clock()))
        self.store.record(Event("goal.state", {"state": "done", "reason": "x"}, source="t", goal=g["id"], ts=self.clock()))
        self.seen()
        self.assertEqual(self.go(1), 1)
        newest = max(self.goals(), key=lambda x: int(x["id"].split("-")[1]))
        self.assertIn("child", [h["title"] for h in newest["inputs"]["history"]])


if __name__ == "__main__":
    unittest.main()
