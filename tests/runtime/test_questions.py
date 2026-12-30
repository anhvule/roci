"""Question routing (§ 9): every hop, product questions, timeouts, the answer text."""

import os
import unittest

from roci.engine.core import Core, goal_created_event
from roci.runtime.questions import (Info, QuestionRouter, answerer_answer, may_answer, normalize, owner_name,
                                    plan, session_text)

from ._util import CORE_PACK, T0, Clock, config, registry, store, tmpdir, write_pack

PACK = """
name = "q"
version = "1"
answerer = "{answerer}"
"""
WORKERS = {
    "workers/w.toml": 'name = "w"\nbackend = "fake"\nlive = true\n',
    "workers/helper.toml": 'name = "helper"\nbackend = "fake"\nlive = true\n',
}
FLOW = """
name = "qflow"
handles = ["q"]
start = "build"

[step.build]
type = "job"
worker = "w"
on.ok = "end.done"
on.partial = "end.done"
on.failed = "manager"
on.lost = "manager"
"""
HOOKS = '''
def lookup(view, question):
    if "which port" in question["text"].lower():
        return {"answer": "7624", "source": "CONTRACTS 15"}
    return None
'''


def later(minutes):
    h, m = divmod(minutes, 60)
    return f"2026-01-01T{h:02d}:{m:02d}:00Z"


class RouterTest(unittest.TestCase):
    def build(self, answerer="helper", core_pack=True, flow=FLOW, helper_live=True):
        text = PACK.format(answerer=answerer) if answerer else PACK.replace('answerer = "{answerer}"\n', "")
        workers = dict(WORKERS)
        if not helper_live:
            workers["workers/helper.toml"] = workers["workers/helper.toml"].replace("live = true", "live = false")
        root = write_pack(os.path.join(tmpdir(self), "q"),
                          {"pack.toml": text, **workers, "workflows/qflow.toml": flow, "hooks.py": HOOKS})
        self.reg = registry(*([CORE_PACK] if core_pack else []), root)
        self.store = store(self)
        self.clock = Clock(T0)
        self.core = Core(self.store, self.reg)
        self.router = QuestionRouter(self.store, self.reg, config(""), clock=self.clock)
        self.gid = self.store.record(goal_created_event(self.reg, "q", "demo", ts=T0)).goal
        self.core.step(T0)
        self.job = self.store.list_jobs(goal=self.gid)[0]["id"]
        for t, b in (("job.leased", {"runner": "r", "until": "2026-01-01T00:01:30Z"}),
                     ("job.started", {"session": "S-1"})):
            self.store.append({"type": t, "job": self.job, "body": b, "source": "test", "ts": T0})

    def ask(self, text, tags=(), goal=None, job=None, ts=T0):
        return self.store.record({"type": "question.asked", "source": "test", "goal": goal or self.gid,
                                  "job": job if job is not None else self.job, "ts": ts,
                                  "body": {"text": text, "tags": list(tags), "options": [
                                      {"id": "A", "label": "Use A"}, {"id": "B", "label": "Use B"}]}}).question

    def route(self, now=T0):
        self.clock.now = now
        applied = self.router.run(now)
        self.core.step(now)
        return applied

    def helper_jobs(self):
        return [j for j in self.store.list_jobs() if j["worker"] == "helper"]

    def q(self, qid):
        return self.store.get_question(qid)

    def routed(self, qid):
        return [e.body["to"] for e in self.store.events(type="question.routed") if e.question == qid]

    # --- hop 1 ----------------------------------------------------------------------

    def test_non_worker_approval_goes_straight_to_you(self):
        self.build()
        qid = self.ask("Merge this?", tags=["approval"], job="")
        self.route()
        self.assertEqual(self.routed(qid), ["you"])
        self.assertEqual(self.store.get_goal(self.gid)["state"], "waiting_you")

    def test_worker_approval_routes_through_manager_then_you(self):
        self.build()
        qid = self.ask("Provide the Test 0 loan fixture", tags=["approval"])
        self.route()
        self.assertEqual(self.routed(qid), ["manager"])
        self.assertFalse(self.helper_jobs())
        self.store.mark_command(f"{qid}:route:manager:agent", "done", later(2))
        self.route(later(2))
        self.assertEqual(self.routed(qid), ["manager", "you"])
        self.assertEqual(self.store.get_goal(self.gid)["state"], "waiting_you")

    def test_an_ask_with_several_questions_goes_straight_to_you(self):
        """Nobody else can answer each of its questions."""
        self.build()
        for tags in ((), ("product",), ("approval",)):
            with self.subTest(tags=tags):
                qid = self.store.record({"type": "question.asked", "source": "test", "goal": self.gid, "ts": T0, "body": {
                    "text": "Which port does the API use?", "tags": list(tags),
                    "questions": [{"id": "a", "text": "A?", "allow_text": True}]}}).question
                self.route()
                self.assertEqual(self.routed(qid), ["you"])
                self.assertEqual(self.q(qid)["state"], "open")

    def test_answers_to_several_questions_answer_no_other_question(self):
        self.build(answerer=None)
        first = self.store.record({"type": "question.asked", "source": "test", "goal": self.gid, "ts": T0, "body": {
            "text": "Which DB?", "questions": [{"id": "a", "text": "A?", "allow_text": True}]}}).question
        self.assertFalse(self.store.record({"type": "question.answered", "source": "board", "actor": "you", "ts": T0,
                                            "question": first, "body": {"by": "you", "answers": {
                                                "a": {"text": "x"}}}}).rejected)
        qid = self.ask("Which DB?", job="")
        self.route()
        self.assertEqual(self.routed(qid), ["manager"])

    # --- hop 2 ----------------------------------------------------------------------

    def test_lookup_answers_from_the_same_goal_tree(self):
        self.build()
        first = self.ask("Which DB should I use?")
        self.store.append({"type": "you.tapped", "source": "telegram", "body": {"ref": first, "option": "A", "via": "telegram"}})
        child = self.store.record(goal_created_event(self.reg, "q", "child", parent=self.gid, ts=T0)).goal
        qid = self.ask("  which db should I use ", goal=child, job="")
        self.route()
        q = self.q(qid)
        self.assertEqual(self.routed(qid), ["lookup"])
        self.assertEqual((q["state"], q["answered_by"], q["source"], q["answer"]), ("answered", "lookup", first, "Use A"))
        self.assertEqual(session_text(q), f"Answer (lookup, source {first}): Use A")

    def test_lookup_does_not_cross_goal_trees(self):
        self.build(answerer=None)
        first = self.ask("Which DB should I use?")
        self.store.append({"type": "you.tapped", "source": "telegram", "body": {"ref": first, "option": "A", "via": "telegram"}})
        other = self.store.record(goal_created_event(self.reg, "q", "other", ts=T0)).goal
        qid = self.ask("Which DB should I use?", goal=other, job="")
        self.route()
        self.assertEqual(self.routed(qid), ["manager"])

    def test_pack_lookup_hook(self):
        self.build()
        qid = self.ask("Which port does the API use?")
        self.route()
        q = self.q(qid)
        self.assertEqual((q["answer"], q["source"], q["answered_by"]), ("7624", "CONTRACTS 15", "lookup"))

    # --- hop 3 ----------------------------------------------------------------------

    def test_answerer_worker_gets_a_job_and_its_answer_counts(self):
        self.build()
        qid = self.ask("Should the retry be 3 or 5?")
        self.route()
        self.assertEqual(self.routed(qid), ["worker:helper"])
        jobs = self.helper_jobs()
        self.assertEqual(len(jobs), 1)
        aj = jobs[0]
        self.assertEqual((aj["step"], aj["inputs"]["question"], aj["inputs"]["asked_in"]), ("answer", qid, self.gid))
        child = self.store.get_goal(aj["goal"])
        self.assertEqual((child["kind"], child["parent"]), ("answer", self.gid))
        self.assertEqual([j["id"] for j in self.store.list_jobs(goal=self.gid)], [self.job])
        self.route(later(5))                       # still working: nothing new
        self.assertEqual(self.routed(qid), ["worker:helper"])
        for t, b in (("job.leased", {"runner": "r", "until": "2026-01-01T00:10:00Z"}),
                     ("job.started", {"session": "S-2"}),
                     ("job.result", {"verdict": "ok", "summary": "3", "answer": "3", "source": "DECISIONS D4"})):
            self.store.append({"type": t, "job": aj["id"], "body": b, "source": "test", "ts": later(6)})
        self.route(later(6))
        q = self.q(qid)
        self.assertEqual((q["state"], q["answered_by"], q["source"]), ("answered", "worker:helper", "DECISIONS D4"))

    def test_answerer_without_answer_moves_to_the_manager(self):
        self.build()
        qid = self.ask("Should the retry be 3 or 5?")
        self.route()
        aj = self.helper_jobs()[0]
        for t, b in (("job.leased", {"runner": "r", "until": "2026-01-01T00:10:00Z"}),
                     ("job.started", {"session": "S-2"}),
                     ("job.result", {"verdict": "failed", "summary": "cannot tell"})):
            self.store.append({"type": t, "job": aj["id"], "body": b, "source": "test", "ts": later(2)})
        self.route(later(2))
        self.assertEqual(self.routed(qid), ["worker:helper", "manager"])

    def test_answerer_timeout_moves_to_the_manager(self):
        self.build()
        qid = self.ask("Should the retry be 3 or 5?")
        self.route()
        self.route(later(29))
        self.assertEqual(self.routed(qid), ["worker:helper"])
        self.route(later(30))
        self.assertEqual(self.routed(qid), ["worker:helper", "manager"])
        [turn] = [c for c in self.store.commands(type="AgentTurn") if c["key"] == f"{qid}:route:manager:agent"]
        self.assertEqual(turn["state"], "pending")

    def finish(self, job, ts, **result):
        for t, b in (("job.leased", {"runner": "r", "until": "2026-01-01T03:00:00Z"}),
                     ("job.started", {"session": f"S-{job}"}),
                     ("job.result", result)):
            self.store.append({"type": t, "job": job, "body": b, "source": "test", "ts": ts})
        self.core.step(ts)

    def test_answerer_job_does_not_wake_the_manager_step(self):
        self.build()
        self.finish(self.job, later(1), verdict="failed", summary="broke")
        self.assertEqual(self.store.get_goal(self.gid)["step"], "manager")
        turns = lambda: [c for c in self.store.commands(type="AgentTurn") if c["key"].startswith(f"{self.gid}:manager")]
        self.assertEqual(len(turns()), 1)
        qid = self.ask("Should the retry be 3 or 5?", ts=later(2))
        self.route(later(2))
        [aj] = self.helper_jobs()
        self.finish(aj["id"], later(3), verdict="ok", summary="3", answer="3", source="DECISIONS D4")
        self.route(later(3))
        self.assertEqual(self.q(qid)["answered_by"], "worker:helper")
        self.assertEqual(len(turns()), 1)
        self.assertEqual(self.store.get_goal(self.gid)["step"], "manager")

    def test_same_worker_step_ignores_the_answerer_job(self):
        flow = FLOW.replace('on.ok = "end.done"', 'on.ok = "review"', 1) + (
            '\n[step.review]\ntype = "job"\nworker = "@same"\non.ok = "end.done"\non.partial = "end.done"\n'
            'on.failed = "end.done"\non.lost = "end.done"\n')
        self.build(flow=flow)
        qid = self.ask("Should the retry be 3 or 5?")
        self.route()
        [aj] = self.helper_jobs()
        self.finish(aj["id"], later(1), verdict="ok", summary="3", answer="3", source="DECISIONS D4")
        self.route(later(1))
        self.assertEqual(self.q(qid)["state"], "answered")
        self.store.append({"type": "job.result", "job": self.job, "source": "test", "ts": later(2),
                           "body": {"verdict": "ok", "summary": "built"}})
        self.core.step(later(2))
        [review] = self.store.list_jobs(goal=self.gid, step="review")
        self.assertEqual(review["worker"], "w")

    def test_answerer_is_skipped_without_an_answer_workflow(self):
        self.build(core_pack=False)
        qid = self.ask("Should the retry be 3 or 5?")
        self.route()
        self.assertEqual(self.routed(qid), ["manager"])
        self.assertFalse(self.helper_jobs())

    def test_answerer_that_is_not_live_is_skipped(self):
        self.build(helper_live=False)
        qid = self.ask("Should the retry be 3 or 5?")
        self.route()
        self.assertEqual(self.routed(qid), ["manager"])
        self.assertFalse(self.helper_jobs())
        self.assertEqual(len(self.store.list_goals(parent=self.gid)), 0)

    def test_answerer_ok_summary_counts_as_the_answer(self):
        self.build()
        qid = self.ask("Should the retry be 3 or 5?")
        self.route()
        [aj] = self.helper_jobs()
        self.finish(aj["id"], later(2), verdict="ok", summary="3, per DECISIONS D4")
        self.route(later(2))
        q = self.q(qid)
        self.assertEqual((q["state"], q["answered_by"], q["answer"], q["source"]),
                         ("answered", "worker:helper", "3, per DECISIONS D4", f"job {aj['id']}"))
        self.assertEqual(self.store.get_goal(aj["goal"])["state"], "done")
        self.assertFalse([c for c in self.store.commands(type="CancelJob")])

    def test_answerer_result_answer_and_source_win_over_the_summary(self):
        self.build()
        qid = self.ask("Should the retry be 3 or 5?")
        self.route()
        [aj] = self.helper_jobs()
        self.finish(aj["id"], later(2), verdict="ok", summary="checked the decisions log",
                    answer="5", source="DECISIONS D7")
        self.route(later(2))
        q = self.q(qid)
        self.assertEqual((q["answer"], q["source"], q["answered_by"]), ("5", "DECISIONS D7", "worker:helper"))

    def test_answerer_answer_reads_the_result_shape(self):
        done = {"id": "J-4", "state": "done"}
        self.assertEqual(answerer_answer({**done, "result": {"verdict": "ok", "summary": "s", "answer": "a",
                                                             "source": "src"}}), ("a", "src"))
        self.assertEqual(answerer_answer({**done, "result": {"verdict": "ok", "summary": "s", "answer": "a"}}),
                         ("a", "job J-4"))
        self.assertEqual(answerer_answer({**done, "result": {"verdict": "ok", "summary": "s"}}), ("s", "job J-4"))
        self.assertIsNone(answerer_answer({**done, "result": {"verdict": "partial", "summary": "s"}}))
        self.assertIsNone(answerer_answer({**done, "result": {"verdict": "ok", "summary": ""}}))
        self.assertIsNone(answerer_answer({"id": "J-4", "state": "running", "result": None}))

    def test_answerer_timeout_cancels_the_job_and_drops_the_goal(self):
        self.build()
        qid = self.ask("Should the retry be 3 or 5?")
        self.route()
        [aj] = self.helper_jobs()
        self.route(later(30))
        self.assertEqual(self.routed(qid), ["worker:helper", "manager"])
        self.assertEqual(self.store.get_job(aj["id"])["state"], "cancelled")
        self.assertEqual(self.store.get_goal(aj["goal"])["state"], "dropped")
        self.route(later(31))
        self.assertEqual(len(self.store.commands(type="CancelJob")), 1)

    def test_answer_from_you_while_the_answerer_works_cleans_up(self):
        self.build()
        qid = self.ask("Should the retry be 3 or 5?")
        self.route()
        [aj] = self.helper_jobs()
        self.store.append({"type": "you.tapped", "source": "telegram", "body": {"ref": qid, "option": "A", "via": "telegram"}})
        self.assertEqual(self.q(qid)["state"], "answered")
        self.route(later(1))
        self.assertEqual(self.store.get_job(aj["id"])["state"], "cancelled")
        self.assertEqual(self.store.get_goal(aj["goal"])["state"], "dropped")
        self.route(later(2))
        self.assertEqual(len(self.store.commands(type="SetGoalState", goal=aj["goal"])), 1)

    def test_pack_lookup_hook_never_answers_a_product_question(self):
        self.build()
        qid = self.ask("Which port should the button show?", tags=["product"])
        self.route()
        self.assertEqual(self.routed(qid), ["manager"])
        self.assertEqual(self.q(qid)["state"], "open")

    # --- hop 4 ----------------------------------------------------------------------

    def test_no_answerer_goes_to_the_manager_then_you(self):
        self.build(answerer=None)
        qid = self.ask("Retry 3 or 5?")
        self.route()
        self.assertEqual(self.routed(qid), ["manager"])
        self.route(later(5))
        self.assertEqual(self.routed(qid), ["manager"])
        self.store.mark_command(f"{qid}:route:manager:agent", "done", later(6))   # the turn ended, no answer
        self.route(later(6))
        self.assertEqual(self.routed(qid), ["manager", "you"])
        self.assertEqual(self.q(qid)["asked_of"], "you")
        self.route(later(60))
        self.assertEqual(self.routed(qid), ["manager", "you"])

    def test_manager_timeout_goes_to_you(self):
        self.build(answerer=None)
        qid = self.ask("Retry 3 or 5?")
        self.route()
        self.route(later(10))
        self.assertEqual(self.routed(qid), ["manager", "you"])

    def test_manager_answer_with_source_ends_routing(self):
        self.build(answerer=None)
        qid = self.ask("Retry 3 or 5?")
        self.route()
        self.store.append({"type": "question.answered", "question": qid, "source": "core",
                           "body": {"answer": "3", "by": "agent:manager", "source": "DECISIONS D1"}})
        self.route(later(20))
        self.assertEqual(self.routed(qid), ["manager"])
        self.assertEqual(session_text(self.q(qid)), "Answer (agent:manager, source DECISIONS D1): 3")

    # --- product ----------------------------------------------------------------------

    def test_product_skips_the_answerer_and_routes_worker_product_to_manager_for_reframe(self):
        self.build()
        qid = self.ask("Should the button say Stake or Earn?", tags=["product"])
        self.route()
        self.assertEqual(self.routed(qid), ["manager"])
        self.assertFalse(self.helper_jobs())
        self.assertEqual(len(self.store.commands(type="AgentTurn")), 1)
        q = self.q(qid)
        self.assertEqual(may_answer(q, "agent:manager", "a source"), "the manager may not answer a product question")
        self.assertIsNotNone(may_answer(q, "worker:helper", "x"))
        self.assertIsNone(may_answer(q, "you", None))
        # Non-worker product questions still go directly to you.
        direct = self.ask("Should we launch next week?", tags=["product"], job="")
        self.route()
        self.assertEqual(self.routed(direct), ["you"])

    def test_problem_skips_the_answerer_and_routes_to_the_manager(self):
        self.build()
        qid = self.ask("Build runner crashed with exit 137", tags=["problem"])
        self.route()
        self.assertEqual(self.routed(qid), ["manager"])
        self.assertFalse(self.helper_jobs())
        [turn] = [c for c in self.store.commands(type="AgentTurn") if c["key"] == f"{qid}:route:manager:agent"]
        self.assertEqual(turn["state"], "pending")

    def test_product_lookup_reuses_only_your_answers(self):
        self.build()
        old = self.ask("Stake or Earn?", tags=["product"])
        self.route()
        self.store.append({"type": "question.answered", "question": old, "source": "core",
                           "body": {"answer": "Earn", "by": "agent:manager", "source": "guess"}})
        qid = self.ask("Stake or Earn?", tags=["product"])
        self.route()
        self.assertEqual(self.routed(qid), ["manager"])
        self.store.mark_command(f"{qid}:route:manager:agent", "done", later(2))
        self.route(later(2))
        self.assertEqual(self.routed(qid), ["manager", "you"])
        self.store.append({"type": "you.tapped", "source": "telegram", "body": {"ref": qid, "option": "B", "via": "telegram"}})
        self.assertEqual(session_text(self.q(qid), owner_name(config('[owner]\nname = "Sam"\n'))), "Sam chose B: Use B")
        self.assertEqual(session_text(self.q(qid), owner_name(config(""))), "Owner chose B: Use B")
        self.assertEqual(session_text(self.q(qid)), "Owner chose B: Use B")
        third = self.ask("stake or earn", tags=["product"])
        self.route()
        self.assertEqual((self.q(third)["answered_by"], self.q(third)["source"]), ("lookup", qid))

    # --- pure parts -----------------------------------------------------------------------

    def test_may_answer_rules(self):
        q = {"tags": []}
        self.assertEqual(may_answer(q, "agent:manager", None), "the manager must cite a source")
        self.assertIsNone(may_answer(q, "agent:manager", "DECISIONS D2"))
        self.assertIsNotNone(may_answer({"tags": ["approval"]}, "agent:manager", "x"))
        self.assertIsNotNone(may_answer({"tags": ["approval"], "job": "J-1"}, "agent:manager", "DECISIONS D2"))
        self.assertIsNone(may_answer({"tags": ["approval"], "job": "J-1"}, "agent:manager",
                                     "conventions.md §15 (Test 0 balances: 3.05 SOL)"))
        self.assertIsNotNone(may_answer({"tags": ["approval"]}, "agent:manager", "conventions.md §15"))
        self.assertIsNotNone(may_answer({"tags": ["product"], "job": "J-1"}, "agent:manager", "conventions.md §15"))

    def test_session_text_maps_reframed_option_back_to_original_id(self):
        q = {
            "answered_by": "you",
            "option": "a",
            "options": [
                {"id": "a", "label": "Let agent open & close test loan",
                 "effect": "Opens minimum SOL/USDC loan then repays it.",
                 "maps_to": "b", "maps_to_label": "Authorize test loan setup"},
            ],
        }
        self.assertEqual(
            session_text(q, "Sam"),
            "Sam chose b: Authorize test loan setup (owner selected a: Let agent open & close test loan — Opens minimum SOL/USDC loan then repays it.)",
        )

    def test_plan_is_pure_and_keyed(self):
        q = {"id": "Q-9", "goal": "G-1", "state": "open", "asked_of": None, "text": "x", "tags": []}
        a = plan(dict(q), Info(answerer="helper"), T0)
        b = plan(dict(q), Info(answerer="helper"), T0)
        self.assertEqual([c.key for c in a], [c.key for c in b])
        self.assertEqual([c.key for c in a], ["Q-9:route:answerer", "Q-9:route:answerer:goal"])
        self.assertEqual(plan({**q, "state": "answered"}, Info(), T0), [])
        self.assertEqual(normalize("  Which DB?? "), "which db")

    def test_typed_answer_text(self):
        q = {"answered_by": "you", "option": None, "answer": "use the second one"}
        self.assertEqual(session_text(q), "use the second one")


if __name__ == "__main__":
    unittest.main()
