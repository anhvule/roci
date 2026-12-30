"""The owner's words to a goal whose workflow takes them (`[said]` in a workflow file, event `goal.said`), a goal
that starts at another step with facts of an older one, and an ask step whose hook says which options it offers."""

import unittest
from unittest import mock

from roci.engine import apply, talk
from roci.model import Advance, CreateGoal, Event, MessageGoal, SetFact, WithdrawQuestion
from roci.packs import LoadError
from roci.store import Store

from ._util import job_flow, registry, run, sim_for

DONE = ("job.result", {"verdict": "ok", "summary": "s"})
ENDS = {"ok": "end.done", "partial": "end.done", "failed": "end.parked", "lost": "manager"}


def take(view, text):
    if view.state == "dropped":
        return "refuse", "It was dropped."
    if view.step == "ask":
        return "answer", "That answers the question."
    return "take", f"Taken at {view.step}."


def on_said(view, event, now):
    text = event.body["text"]
    if view.state == "done":
        return [CreateGoal(kind=view.kind, title=view.goal["title"], parent=view.id, words=text, step="change",
                           facts={"text": text, "tickets": view.facts.get("tickets")})]
    out = [SetFact(goal=view.id, name="text", value=text)]
    if view.step in ("build", "wait"):
        return out                                      # its job goes on; a later hook sees the fact
    out += [WithdrawQuestion(question=q["id"]) for q in view.questions if q["state"] == "open"]
    return out + [Advance(goal=view.id, to="change", reason="you asked for a change", key=view.key("goto"))]


def then(view, job, now):
    return [Advance(goal=view.id, to="change", reason="a change waits", key=view.key("goto"))] if view.facts.get("text") else []


FLOW = {"name": "flow", "handles": ["thing"], "start": "build", "said": {"take": "take", "do": "on_said", "label": "Change"},
        "step": {"build": {"type": "job", "worker": "w", "then": "then", "on": ENDS},
                 "ask": {"type": "ask", "text": "?", "allow_text": True, "options": [{"id": "a", "label": "A"}],
                         "on": {"a": "end.done", "text": "change"}},
                 "fixed": {"type": "ask", "text": "?", "options": [{"id": "a", "label": "A"}], "on": {"a": "end.done"}},
                 "wait": {"type": "wait", "for": ["thing.ready"], "do": "ready"},
                 "change": {"type": "job", "worker": "w2", "on": ENDS}}}


def ready(view, event, now):
    return then(view, None, now)


def reg(**flow):
    return registry({**FLOW, **flow}, hooks={"take": take, "on_said": on_said, "then": then, "ready": ready})


class SaidTest(unittest.TestCase):
    def setUp(self):
        self.reg = reg()
        self.sim = sim_for(self, self.reg)[0]

    def say(self, text="Make it blue.", gid="G-1", key="k1"):
        got = talk.message(self.sim.store, self.reg, gid, f"Pat (via Roci): {text}", sender="pat", key=key, now=self.sim.now)
        self.sim.step()
        return got

    def to(self, step):
        self.sim.feed({"type": "goal.step", "goal": "G-1", "body": {"to": step}})

    def events(self, type_="goal.said"):
        return [e for e in self.sim.store.events(type=type_) if not e.rejected]

    def test_the_words_reach_the_workflow_and_no_session(self):
        self.to("fixed")
        plan, job, ev = self.say()
        self.assertEqual((plan.how, plan.text, job, ev.type), ("flow", "Taken at fixed.", None, "goal.said"))
        self.assertEqual(ev.body["text"], "Make it blue.", "the words, without who said them")
        self.assertEqual((self.sim.goal()["step"], self.sim.goal()["facts"]), ("change", {"text": "Make it blue."}))
        self.assertEqual(self.sim.store.list_questions(state="open"), [])
        self.assertEqual(self.sim.goal()["state"], "open")
        self.assertEqual([j["mode"] for j in self.sim.store.list_jobs(goal="G-1")], ["run", "run"])

    def test_the_same_message_twice_counts_once(self):
        a, b = self.say(), self.say()
        self.assertEqual(a[2].seq, b[2].seq)
        self.assertEqual(len(self.events()), 1)
        self.sim.feed({"type": "goal.state", "goal": "G-1", "actor": "you", "body": {"state": "dropped"}})
        self.assertEqual(self.say()[0].how, "flow", "it was taken, and that stays so")
        self.assertEqual(self.say(key="k2")[0].how, "refuse")

    def send(self, text, key):
        """A message that is stored; the core has not run yet."""
        return talk.message(self.sim.store, self.reg, "G-1", f"Pat (via Roci): {text}", sender="pat", key=key, now=self.sim.now)[0]

    def heard(self):
        return [c["value"] for c in self.sim.commands if c["type"] == "SetFact"]

    def test_two_messages_before_the_core_runs_both_reach_it_in_order(self):
        """The first moves the goal on. The second is for the step it is at then."""
        self.to("fixed")
        self.assertEqual([self.send(x, x).how for x in ("One.", "Two.", "Three.")], ["flow"] * 3)
        self.sim.step()
        self.assertEqual(self.heard(), ["One.", "Two.", "Three."])
        self.assertEqual(self.sim.goal()["step"], "change")

    def test_messages_to_a_paused_goal_all_reach_it_when_it_goes_on(self):
        self.to("fixed")
        self.sim.feed({"type": "core.paused", "body": {"scope": "G-1"}})
        for x in ("One.", "Two."):
            self.send(x, x)
            self.sim.step()
        self.assertEqual(self.heard(), [])
        self.sim.feed({"type": "core.resumed", "body": {"scope": "G-1"}})
        self.assertEqual(self.heard(), ["One.", "Two."])

    def test_words_that_were_taken_just_before_the_end(self):
        """The engine had decided on the end already when they came: they are words to a goal that is done."""
        self.to("fixed")
        st, record, plans = self.sim.store, self.sim.store.record, []

        def late(ev, *a, **k):
            if ev.type == "goal.step" and ev.body["to"] == "end.done" and not plans:
                plans.append(self.send("Make it blue.", "late"))
            return record(ev, *a, **k)
        q = st.list_questions(goal="G-1", state="open")[0]["id"]
        with mock.patch.object(st, "record", late):
            self.sim.feed({"type": "question.answered", "question": q, "actor": "you", "body": {"by": "you", "option": "a", "answer": "a"}})
        self.assertEqual((plans[0].how, self.sim.goal()["state"], self.sim.goal("G-2")["words"]), ("flow", "done", "Make it blue."))
        self.assertIsNone(self.sim.goal("G-3"))

    def test_an_answer_when_no_question_is_open_is_refused(self):
        self.to("ask")
        self.assertEqual(self.send("One.", "k1").how, "flow")
        p = self.send("Two.", "k2")
        self.assertEqual(p.how, "refuse")
        self.assertIn("answered already", p.text)

    def test_a_hook_that_fails_refuses_the_words(self):
        for broken in (lambda view, text: 1 / 0, lambda view, text: ("maybe", "x"), lambda view, text: None):
            r = registry(FLOW, hooks={"take": broken, "on_said": on_said, "then": then, "ready": ready})
            sim = sim_for(self, r)[0]
            with self.assertLogs("roci.engine.talk", "ERROR"):
                p, job, ev = talk.message(sim.store, r, "G-1", "Pat (via Roci): Hi", sender="pat", key="k", now=sim.now)
            self.assertEqual((p.how, job, ev), ("refuse", None, None))
            self.assertIn("G-1", p.text)

    def test_a_job_that_ends_with_the_message_already_sees_it(self):
        """Both events in one batch: what the message noted is there for the hook of the job."""
        sim = self.sim
        sim.feed({"type": "job.leased", "job": "J-1", "body": {"runner": "r", "until": "2026-01-01T00:09:00Z"}})
        sim.feed({"type": "job.started", "job": "J-1", "body": {"session": "S-1"}})
        sim.store.record(Event("goal.said", {"text": "Now."}, source="test", goal="G-1", ts=sim.now))
        sim.feed({"type": "job.result", "job": "J-1", "body": {"verdict": "ok", "summary": "s"}})
        self.assertEqual(sim.goal()["step"], "change")
        self.assertEqual([e.body["to"] for e in self.events("goal.step")], ["change"])

    def test_a_wait_step_sees_it_too(self):
        self.to("wait")
        self.sim.store.record(Event("goal.said", {"text": "Now."}, source="test", goal="G-1", ts=self.sim.now))
        self.sim.feed({"type": "thing.ready", "goal": "G-1", "body": {}})
        self.assertEqual(self.sim.goal()["step"], "change")

    def test_an_open_question_that_takes_words_is_answered(self):
        self.to("ask")
        plan, _, ev = self.say()
        self.assertEqual((plan.how, plan.text, ev.type), ("flow", "That answers the question.", "question.answered"))
        self.assertEqual(self.events(), [])
        q = self.sim.store.list_questions(goal="G-1")[0]
        self.assertEqual((q["answer"], q["answered_by"], self.sim.goal()["step"]), ("Make it blue.", "you", "change"))

    def test_refused_says_why_and_leaves_no_trace(self):
        self.sim.feed({"type": "goal.state", "goal": "G-1", "body": {"state": "dropped"}})
        plan, job, ev = self.say()
        self.assertEqual((plan.how, plan.text, job, ev), ("refuse", "It was dropped.", None, None))
        self.assertEqual(self.events(), [])

    def test_a_parked_goal_opens_again(self):
        run(self.sim, "J-1", ("job.result", {"verdict": "failed", "summary": "s"}))
        self.assertEqual(self.sim.goal()["state"], "parked")
        self.say()
        self.assertEqual((self.sim.goal()["state"], self.sim.goal()["step"]), ("open", "change"))

    def test_a_goal_parked_while_it_waited_does_not_hear_the_words_twice(self):
        self.to("wait")
        self.say("One.")
        self.sim.feed({"type": "goal.state", "goal": "G-1", "body": {"state": "parked"}})
        self.say("Two.", key="k2")
        self.assertEqual([c["value"] for c in self.sim.commands if c["type"] == "SetFact"], ["One.", "Two."])

    def test_a_done_goal_starts_another_with_its_facts(self):
        self.sim.feed({"type": "goal.fact", "goal": "G-1", "body": {"name": "tickets", "value": ["01"]}})
        run(self.sim, "J-1", DONE)
        self.assertEqual(self.sim.goal()["state"], "done")
        self.say()
        g = self.sim.goal("G-2")
        self.assertEqual((g["parent"], g["step"], g["facts"], g["words"]),
                         ("G-1", "change", {"text": "Make it blue.", "tickets": ["01"]}, "Make it blue."))
        self.assertEqual(self.sim.store.list_jobs(goal="G-2")[0]["step"], "change")
        self.assertEqual(self.sim.goal()["state"], "done")
        self.sim.store.rebuild()
        self.assertEqual(self.sim.goal("G-2")["facts"]["tickets"], ["01"])

    def test_opening_a_session_is_no_message(self):
        plan, _, _ = talk.message(self.sim.store, self.reg, "G-1", None, sender="pat", key="o", now=self.sim.now, reason="open")
        self.assertNotEqual(plan.how, "flow")

    def test_the_front_doors_message_goes_the_same_way_and_a_refusal_is_told(self):
        apply(self.sim.store, [MessageGoal(key="m1", goal="G-1", text="Pat (via Roci): Hello.", sender="pat")], self.sim.now, self.reg)
        self.assertEqual([e.body["text"] for e in self.events()], ["Hello."])
        self.sim.feed({"type": "goal.state", "goal": "G-1", "body": {"state": "dropped"}})
        apply(self.sim.store, [MessageGoal(key="m2", goal="G-1", text="Pat (via Roci): Hello?", sender="pat")], self.sim.now, self.reg)
        [e] = self.sim.store.list_effects(goal="G-1", kind="telegram.send")
        self.assertIn("It was dropped.", e["payload"]["text"])

    def test_a_workflow_without_it_is_as_before(self):
        sim = sim_for(self, registry(job_flow()))[0]
        plan, job, _ = talk.message(sim.store, sim.registry, "G-1", "Pat (via Roci): Hi", sender="pat", key="k", now=sim.now)
        self.assertNotEqual(plan.how, "flow")
        sim.feed({"type": "goal.said", "goal": "G-1", "body": {"text": "Hi"}})
        self.assertEqual(sim.goal()["step"], "build")

    def test_the_event_needs_a_goal_and_words(self):
        for goal, body in (("G-1", {}), ("G-1", {"text": " "}), ("G-9", {"text": "x"})):
            self.sim.feed({"type": "goal.said", "goal": goal, "body": body})
            self.assertTrue(self.sim.store.events(type="goal.said")[-1].rejected, body)

    def test_a_table_that_is_not_right_fails_the_load(self):
        for said, what in (("take", "said"), ({"take": "take"}, "said.do"), ({"take": "take", "do": "nope"}, "said.do"),
                           ({"take": "nope", "do": "on_said"}, "said.take"),
                           ({"take": "take", "do": "on_said", "x": 1}, "said.x")):
            with self.subTest(said=said), self.assertRaises(LoadError) as cm:
                reg(said=said)
            self.assertIn(what, str(cm.exception))


class NewGoalTest(unittest.TestCase):
    def setUp(self):
        self.reg = reg()
        self.sim = sim_for(self, self.reg)[0]

    def create(self, **kw):
        apply(self.sim.store, [CreateGoal(key="c", kind="thing", title="T", **kw)], self.sim.now, self.reg)
        self.sim.step()
        return self.sim.goal("G-2")

    def test_without_them_a_goal_starts_as_before(self):
        g = self.create()
        self.assertEqual((g["step"], g["facts"]), ("build", {}))
        self.assertLessEqual({"step", "facts"} & set(self.sim.store.events(type="goal.created")[-1].body), {"step"})

    def test_an_event_of_an_older_core_folds_as_before(self):
        store = Store.open(":memory:")
        self.addCleanup(store.close)
        store.record(Event("goal.created", {"kind": "thing", "workflow": "flow", "step": "build"}, source="test"))
        self.assertEqual(store.get_goal("G-1")["facts"], {})

    def test_a_step_the_workflow_does_not_have_is_an_error(self):
        with self.assertRaisesRegex(Exception, "no step 'nope'"):
            self.create(step="nope")


class OfferTest(unittest.TestCase):
    STEP = {"type": "ask", "text": "?", "offer": "offer", "options": [{"id": x, "label": x.upper()} for x in "abc"],
            "on": {x: "end.done" for x in "abc"}}

    def flow(self, *ids, **step):
        r = registry({"name": "flow", "handles": ["thing"], "start": "ask", "step": {"ask": {**self.STEP, **step}}},
                     hooks={"offer": lambda view: list(ids)})
        return sim_for(self, r)[0]

    def test_only_what_the_hook_names_is_offered_in_the_order_of_the_file(self):
        [q] = self.flow("c", "a").store.list_questions(goal="G-1")
        self.assertEqual([o["id"] for o in q["options"]], ["a", "c"])

    def test_nothing_or_something_unknown_is_an_error(self):
        for ids in ((), ("a", "x")):
            with self.subTest(ids=ids), self.assertRaisesRegex(Exception, "hook offer"):
                self.flow(*ids)

    def test_the_hook_must_be_there(self):
        with self.assertRaisesRegex(LoadError, "offer"):
            self.flow("a", offer="nope")


if __name__ == "__main__":
    unittest.main()
