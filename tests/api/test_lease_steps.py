"""Each named step of a lease pass (`JobLeaser._lease_ready`) called on its own: no server and no `Api`."""

import dataclasses
import unittest
from types import SimpleNamespace
from unittest import mock

from roci import ids
from roci.api.app import ApiError
from roci.api.leasing import JobLeaser, _Pass
from roci.config import Config
from roci.model import Event
from roci.packs import load_packs
from roci.quota import QuotaTracker
from roci.router import QuotaRouter
from roci.store import Store

from ._util import SAMPLE, T0

WORKER = "sample-worker"        # cap = 2
HERE = ("test", WORKER)         # this machine and the worker's cap key


class StepCase(unittest.TestCase):
    def setUp(self):
        self.store = Store.open(":memory:")
        self.addCleanup(self.store.close)
        self.config, self.machines = None, []
        self.reg = load_packs([SAMPLE])
        self.quotas = QuotaTracker(self.store, None, clock=lambda: T0)
        self.leaser = JobLeaser(
            self.store, self.reg, self.quotas, QuotaRouter(None, home_machine="test"),
            machine="test", base_url="http://core", lease_s=90, config=lambda: self.config,
            all_machines=lambda now: self.machines, machine_priority=lambda m, caps=None: 7,
            load_caps=lambda m: {}, worker_models=lambda w, role: {}, job_view=self.reg.job_view)

    def worker(self, name=WORKER, **changes):
        """Give the registry a worker like the sample one, with these changes."""
        w = dataclasses.replace(self.reg.worker(WORKER), name=name, **changes)
        self.reg.workers[name] = self.reg.defs[name] = w
        self.reg._bound = {k: v for k, v in self.reg._bound.items() if k[0] != name}
        return w

    def ev(self, type_, body, **refs):
        ev = self.store.record(Event(type_, body, source="test", actor="core", ts=T0, **refs))
        self.assertIsNone(ev.rejected)
        return ev

    def goal(self, **inputs):
        return self.ev("goal.created", {"kind": "sample", "pack": "sample", "workflow": "sample-task",
                                        "step": "work", "title": "Demo", "inputs": inputs}).goal

    def job(self, goal=None, **body):
        jid = self.ev("job.created", {"step": "work", "worker": WORKER, **body}, goal=goal or self.goal()).job
        return self.store.get_job(jid)

    def hold(self, job, runner="r0", machine="test"):
        self.ev("job.leased", {"runner": runner, "machine": machine, "until": T0}, job=job["id"])

    def lease_pass(self, **kw):
        out = {"jobs": [], "reclaimed": [], "refused": [], "skipped": [], "lease_s": 90}
        args = {"out": out, "runner": "r1", "machine": "test", "workers": [WORKER], "capacity": {}, "now": T0,
                "until": ids.add_seconds(T0, 90), "agents": {}, "talk": False, "caps": {},
                "cap_key": self.reg.cap_key, **kw}
        return _Pass(**args)

    def match(self, p, job):
        r = self.leaser._match_worker(p, job)
        self.assertIsNotNone(r)
        return r


class LeaseReadyTests(StepCase):
    """The steps together: the pass sorts and marks before it leases, and counts as it goes."""

    def lease(self, **kw):
        return self.leaser.lease(**{"runner": "r1", "machine": "test", "workers": [WORKER], "capacity": {}, "reclaim": [],
                                    "agents": {}, "talk": False, "caps": None, "now": T0, **kw})

    def test_lower_layers_are_leased_first_even_when_their_jobs_are_newer(self):
        low, other = self.goal(), self.goal(parent_goal="G-404")
        upper, lower = self.job(other), self.job(low)
        out = self.lease(capacity={WORKER: 1})
        self.assertEqual([j["id"] for j in out["jobs"]], [lower["id"]])
        self.assertEqual(out["skipped"], [{"job": upper["id"], "reason": "worker at capacity"}])

    def test_an_upper_layer_waits_for_a_ready_job_this_runner_cannot_take(self):
        low = self.goal()
        up = self.job(self.goal(parent_goal=low))
        self.job(low, worker="other")
        out = self.lease()
        self.assertEqual((out["jobs"], out["skipped"]),
                         ([], [{"job": up["id"], "reason": f"waiting for stack ancestor {low}"}]))

    def test_a_bad_capacity_matters_only_for_a_worker_with_a_ready_job(self):
        j = self.job()
        out = self.lease(workers=[WORKER, "other"], capacity={"other": "x"})
        self.assertEqual([x["id"] for x in out["jobs"]], [j["id"]])


class CountHeldTests(StepCase):
    def test_held_jobs_count_per_machine_and_cap_key(self):
        self.worker(cap_group="grp")
        self.worker("twin", cap_group="grp")
        for j, machine in ((self.job(), "test"), (self.job(worker="twin"), "test"), (self.job(machine="far"), "far")):
            self.hold(j, machine=machine)
        self.job()                                              # ready, so nobody holds it
        p = self.lease_pass()
        self.leaser._count_held(p)
        self.assertEqual(p.held, {("test", "grp"): 2, ("far", "grp"): 1})
        self.assertEqual(p.active_work, p.held)
        self.assertEqual(p.taken, {})

    def test_talk_and_cleanup_jobs(self):
        keep, prompt, cleanup = (self.job(mode="talk", inputs={"reason": "keep"}),
                                 self.job(mode="talk", inputs={"reason": "prompt"}), self.job(mode="cleanup"))
        for j in (keep, prompt, cleanup):
            self.hold(j)
        p = self.lease_pass()
        self.leaser._count_held(p)
        self.assertEqual((p.held, p.active_work, p.busy_goals), ({HERE: 1}, {HERE: 1}, {prompt["goal"]}))
        self.ev("session.input.queued", {"job": keep["id"], "text": "hi"}, job=keep["id"])
        p = self.lease_pass()
        self.leaser._count_held(p)
        self.assertEqual((p.unsent_jobs, p.active_work), ({keep["id"]}, {HERE: 2}))

    def test_a_done_job_counts_as_active_while_its_session_works(self):
        j = self.job()
        self.hold(j)
        self.ev("job.started", {}, job=j["id"])
        self.ev("job.result", {"verdict": "ok"}, job=j["id"])
        p = self.lease_pass()
        self.leaser._count_held(p)
        self.assertEqual((p.held, p.active_work, p.busy_goals), ({}, {}, set()))
        self.ev("session.started", {"job": j["id"], "status": "working"}, job=j["id"])
        self.leaser._count_held(p)
        self.assertEqual((p.held, p.active_work, p.busy_goals), ({}, {HERE: 1}, {j["goal"]}))


class MarkBusyGoalsTests(StepCase):
    def test_a_ready_work_job_makes_its_goal_busy(self):
        work, cleanup, keep, queued = (self.job(), self.job(mode="cleanup"), self.job(mode="talk", inputs={"reason": "keep"}),
                                       self.job(mode="talk", inputs={"reason": "keep"}))
        p = self.lease_pass(unsent_jobs={queued["id"]})
        self.leaser._mark_busy_goals(p, [work, cleanup, keep, queued])
        self.assertEqual(p.busy_goals, {work["goal"], queued["goal"]})
        self.assertEqual(p.active_work, {})


class SortBottomUpTests(StepCase):
    def test_lower_layers_first_then_the_older_job(self):
        low = self.goal()
        mid = self.goal(parent_goal=low)
        top = self.goal()
        self.ev("goal.fact", {"name": "stack_parent", "value": {"goal": mid}}, goal=top)
        jobs = [self.job(g) for g in (top, mid, low, low)]
        self.leaser._sort_bottom_up(self.lease_pass(), jobs)
        self.assertEqual([j["goal"] for j in jobs], [low, low, mid, top])
        self.assertEqual([j["id"] for j in jobs[:2]], ["J-3", "J-4"])

    def test_job_numbers_sort_as_numbers(self):
        jobs = [{"id": i} for i in ("J-10", "J-9", "odd")]
        self.leaser._sort_bottom_up(self.lease_pass(), jobs)
        self.assertEqual([j["id"] for j in jobs], ["odd", "J-9", "J-10"])


class MatchWorkerTests(StepCase):
    def test_only_this_runners_workers_and_machine(self):
        p, far = self.lease_pass(), self.lease_pass(machine="far")
        for machine, here, there in ((None, True, False), ("test", True, False), ("far", False, True), ("auto", True, True)):
            with self.subTest(machine=machine):
                j = self.job(machine=machine)
                self.assertEqual([self.leaser._match_worker(q, j) is not None for q in (p, far)], [here, there])
        self.assertIsNone(self.leaser._match_worker(self.lease_pass(workers=["other"]), self.job()))

    def test_an_alias_job_matches_the_worker_that_answers_to_it(self):
        self.worker(cap_group="grp")
        self.reg.aliases["old-name"] = WORKER
        r = self.match(self.lease_pass(), self.job(worker="old-name"))
        self.assertEqual((r.worker, r.cap_key, r.definition.name), (WORKER, "grp", WORKER))

    def test_what_the_later_steps_need(self):
        self.worker(agents=["codex", "claude"])
        j = self.job(agent="auto", mode="talk", inputs={"reason": "keep", "exclude_agents": ["codex"]})
        r = self.match(self.lease_pass(), j)
        self.assertEqual((r.agent, r.chosen_agent, r.exclude_agents, r.is_talk, r.is_active_work, r.goal["id"]),
                         ("auto", None, ["codex"], True, False, j["goal"]))
        r = self.match(self.lease_pass(), self.job(agent="claude", inputs={"exclude_agents": "codex"}))
        self.assertEqual((r.agent, r.chosen_agent, r.exclude_agents, r.is_talk, r.is_active_work),
                         ("claude", "claude", [], False, True))


class AgentTests(StepCase):
    def setUp(self):
        super().setUp()
        self.worker(agents=["codex", "claude"])

    def test_agents_off_reads_the_config_live(self):
        r = self.match(self.lease_pass(), self.job(agent="codex"))
        self.assertIsNone(self.leaser._agent_off(r))
        self.config = Config(machine="test", raw={"packs": {"agents_off": ["codex"]}})
        self.assertEqual(self.leaser._agent_off(r), "agent codex is disabled")
        self.config = Config(machine="test", raw={"packs": {"agents_off": ["codex"], "agents_allow": {"codex": [WORKER]}}})
        self.assertIsNone(self.leaser._agent_off(r))

    def test_runner_has_agent(self):
        codex, auto = self.job(agent="codex"), self.job(agent="auto")
        for agents, want in ((None, True), ({}, True), ({"other": []}, True), ({WORKER: ["codex"]}, True),
                             ({WORKER: ["claude"]}, False), ({WORKER: []}, False)):
            with self.subTest(agents=agents):
                p = self.lease_pass(agents=agents)
                self.assertIs(self.leaser._runner_has_agent(p, self.match(p, codex)), want)
                self.assertTrue(self.leaser._runner_has_agent(p, self.match(p, auto)))


class SkipReasonTests(StepCase):
    def reason(self, job, **kw):
        p = self.lease_pass(**kw)
        return self.leaser._skip_reason(p, self.match(p, job))

    def test_a_worker_no_pack_defines(self):
        self.assertEqual(self.reason(self.job(worker="ghost"), workers=["ghost"]), "no loaded pack defines worker ghost")

    def test_a_worker_that_is_not_live_is_noted_once_per_attempt(self):
        self.worker(live=False)
        j = self.job(mode="talk")
        self.assertEqual([self.reason(j), self.reason(j)], ["worker not live"] * 2)
        self.assertEqual([(e.job, e.key, e.body["text"]) for e in self.store.events(type="job.progress")],
                         [(j["id"], f"{j['id']}:notlive:1", "worker not live")])

    def test_talk_jobs_need_a_runner_that_takes_them(self):
        j = self.job(mode="talk")
        self.assertEqual(self.reason(j), "this runner does not run talk jobs")
        self.assertIsNone(self.reason(j, talk=True))

    def test_a_parked_goal_holds_all_but_talk_and_a_final_goal_holds_everything(self):
        g = self.goal()
        run, talk = self.job(g), self.job(g, mode="talk")
        for state, run_why, talk_why in (("open", None, None), ("parked", f"goal {g} is parked", None),
                                         ("done", f"goal {g} is done", f"goal {g} is done")):
            with self.subTest(state=state):
                if state != "open":
                    self.ev("goal.state", {"state": state}, goal=g)
                self.assertEqual((self.reason(run), self.reason(talk, talk=True)), (run_why, talk_why))

    def test_a_paused_pack_goal_or_worker(self):
        j = self.job()
        for scope in ("sample", j["goal"], WORKER):
            with self.subTest(scope=scope):
                self.ev("core.paused", {"scope": scope})
                self.assertEqual(self.reason(j), "paused")
                self.ev("core.resumed", {"scope": scope})
                self.assertIsNone(self.reason(j))


class HoldUpperLayerTests(StepCase):
    def setUp(self):
        super().setUp()
        self.low = self.goal()
        self.top = self.goal(parent_goal=self.goal(parent_goal=self.low))

    def reason(self, job, busy):
        p = self.lease_pass(busy_goals=busy)
        return self.leaser._hold_upper_layer(p, self.match(p, job))

    def test_waits_for_any_busy_open_ancestor(self):
        j = self.job(self.top)
        self.assertEqual(self.reason(j, {self.low, self.top}), f"waiting for stack ancestor {self.low}")
        self.assertIsNone(self.reason(j, {self.top}))
        self.ev("goal.state", {"state": "waiting_you"}, goal=self.low)
        self.assertIsNotNone(self.reason(j, {self.low}))
        self.ev("goal.state", {"state": "parked"}, goal=self.low)
        self.assertIsNone(self.reason(j, {self.low}))

    def test_cleanup_and_idle_keep_jobs_do_not_wait(self):
        for body in ({"mode": "cleanup"}, {"mode": "talk", "inputs": {"reason": "keep"}}):
            self.assertIsNone(self.reason(self.job(self.top, **body), {self.low}))


class AtMaxActiveTests(StepCase):
    def reason(self, limit, active, **body):
        p = self.lease_pass(overrides={WORKER: {"max_active": limit}}, active_work={HERE: active})
        return self.leaser._at_max_active(p, self.match(p, self.job(**body)))

    def test_active_work_at_the_limit(self):
        self.assertIsNone(self.reason(2, 1))
        self.assertEqual(self.reason(2, 2), "worker at max_active (2)")
        self.assertEqual(self.reason(2, 2, mode="talk"), "worker at max_active (2)")

    def test_what_is_no_limit(self):
        for limit in (None, 0, -1, True, "1"):
            with self.subTest(limit=limit):
                self.assertIsNone(self.reason(limit, 9))
        self.assertIsNone(self.reason(1, 9, mode="cleanup"))
        self.assertIsNone(self.reason(1, 9, mode="talk", inputs={"reason": "keep"}))


class AtCapTests(StepCase):
    def reason(self, job=None, **kw):
        p = self.lease_pass(**kw)
        return self.leaser._at_cap(p, self.match(p, job or self.job()))

    def test_the_cap_against_the_held_jobs(self):
        self.assertIsNone(self.reason(held={HERE: 1, ("far", WORKER): 9}))
        self.assertEqual(self.reason(held={HERE: 2}), "worker at capacity")
        self.assertIsNone(self.reason(held={HERE: 9}, job=self.job(mode="talk")))

    def test_the_cap_the_runner_said_comes_first(self):
        self.assertEqual(self.reason(held={HERE: 1}, said={WORKER: {"cap": 1}}), "worker at capacity")
        self.assertIsNone(self.reason(held={HERE: 2}, said={WORKER: {"cap": 3}}))
        self.assertIsNone(self.reason(held={HERE: 1}, said={WORKER: {"cap": "1"}}))

    def test_the_runners_capacity_against_the_jobs_taken_in_this_pass(self):
        self.assertIsNone(self.reason(capacity={WORKER: 1}, held={HERE: 1}))
        self.assertIsNone(self.reason(capacity={WORKER: "1"}))
        self.assertEqual(self.reason(capacity={WORKER: 1}, taken={WORKER: 1}), "worker at capacity")
        self.assertEqual(self.reason(capacity={WORKER: 0}), "worker at capacity")

    def test_a_capacity_that_is_not_a_number_is_a_400(self):
        for bad in ("x", None):
            with self.subTest(capacity=bad), self.assertRaises(ApiError) as cm:
                self.reason(capacity={WORKER: bad})
            self.assertEqual((cm.exception.status, str(cm.exception)), (400, f"capacity.{WORKER} must be a number"))


class RouteByQuotaTests(StepCase):
    def setUp(self):
        super().setUp()
        self.worker(agents=["codex", "claude"])
        self.asked = []

    def route(self, p, winner, reason="because", **body):
        def fake(worker, **kw):
            self.asked.append((worker, kw))
            return SimpleNamespace(winner=winner, reason=reason, worker=worker, role=kw["role"], candidates=[],
                                   requested_agent=kw["requested_agent"], requested_machine=kw["requested_machine"],
                                   est_cost_usd=None, est_pct=None)
        r = self.match(p, self.job(**{"agent": "auto", **body}))
        with mock.patch.object(self.leaser.router, "route", fake):
            return r, self.leaser._route_by_quota(p, r)

    def test_the_winner_on_this_machine_picks_the_agent(self):
        r, why = self.route(self.lease_pass(), {"machine": "test", "agent": "claude"}, machine="auto",
                            inputs={"role": "review", "exclude_agents": ["codex"]})
        self.assertEqual((why, r.chosen_agent, r.decision.winner["agent"]), (None, "claude", "claude"))
        [(worker, kw)] = self.asked
        self.assertEqual((worker, kw["role"], kw["requested_agent"], kw["requested_machine"], kw["exclude_agents"], kw["worker_agents"]),
                         (WORKER, "review", "auto", "auto", ["codex"], ["codex", "claude"]))

    def test_a_better_machine_or_no_winner_makes_the_job_wait(self):
        r, why = self.route(self.lease_pass(), {"machine": "far", "agent": "claude"})
        self.assertEqual((why, r.chosen_agent), ("preferred machine far available", None))
        self.assertEqual(self.store.events(type="job.progress"), [])
        r, why = self.route(self.lease_pass(), None, reason="nobody is free")
        self.assertEqual((why, r.chosen_agent), ("nobody is free", None))
        [ev] = self.store.events(type="job.progress")
        self.assertEqual((ev.job, ev.body["text"]), (r.job["id"], "waiting: nobody is free"))

    def test_quotas_and_the_machine_list_are_read_once_and_only_when_needed(self):
        with mock.patch.object(self.quotas, "all_effective", wraps=self.quotas.all_effective) as quotas, \
                mock.patch.object(self.leaser, "_all_machines", wraps=self.leaser._all_machines) as machines:
            first = [self.job(agent="claude")["id"], self.job(agent="claude")["id"]]
            out = self.leaser.lease(runner="r1", machine="test", workers=[WORKER], capacity={}, reclaim=[], agents={},
                                    talk=False, caps=None, now=T0)
            self.assertEqual(([j["id"] for j in out["jobs"]], quotas.call_count, machines.call_count), (first, 0, 0))
            p = self.lease_pass()
            for _ in range(2):
                self.route(p, {"machine": "test", "agent": "claude"})
            self.assertEqual((quotas.call_count, machines.call_count), (1, 1))


class MachinesSnapshotTests(StepCase):
    def test_this_machine_shows_what_is_free_now(self):
        self.worker(agents=["codex", "claude"])
        far = {"machine": "far", "online": False, "workers": {}}
        self.machines = [far, {"machine": "test", "online": False, "paused": True,
                               "workers": {"other": {"cap": 1}, WORKER: {"cap": 9, "free": 9}}}]
        p = self.lease_pass(capacity={WORKER: 3}, said={WORKER: {"cap": 4, "agents": ["claude"], "blocked": {"codex": "off"}}})
        me = {"cap": 4, "free": 3, "agents": ["claude"], "blocked": {"codex": "off"}}
        self.assertEqual(self.leaser._machines_snapshot(p), [
            far, {"machine": "test", "online": True, "paused": False, "workers": {"other": {"cap": 1}, WORKER: me}}])
        p.held[HERE], p.taken[WORKER] = 2, 1
        self.assertEqual(self.leaser._machines_snapshot(p)[1]["workers"][WORKER]["free"], 2)
        p.taken[WORKER] = 2
        self.assertEqual(self.leaser._machines_snapshot(p)[1]["workers"][WORKER]["free"], 1)
        p.held[HERE] = 5
        self.assertEqual(self.leaser._machines_snapshot(p)[1]["workers"][WORKER]["free"], 0)
        self.assertEqual(self.machines[1]["workers"][WORKER], {"cap": 9, "free": 9}, "the list itself is not changed")

    def test_the_runners_agents_come_first(self):
        self.worker(agents=["codex", "claude"])
        for agents, said, want in (({WORKER: ["codex"]}, {"agents": ["claude"]}, ["codex"]),
                                   ({}, {"agents": None}, []), ({}, {}, ["codex", "claude"])):
            with self.subTest(agents=agents, said=said):
                p = self.lease_pass(agents=agents)
                self.assertEqual(self.leaser._live_worker(p, WORKER, said)["agents"], want)

    def test_a_machine_that_is_not_in_the_list_is_added(self):
        p = self.lease_pass(workers=[WORKER, "ghost"], capacity={WORKER: "x"}, said={WORKER: {"cap": 9}})
        self.assertEqual(self.leaser._machines_snapshot(p), [
            {"machine": "test", "home": True, "online": True, "paused": False, "priority": 7, "agents": {},
             "workers": {WORKER: {"cap": 2, "free": 2, "agents": list(self.reg.worker(WORKER).agents), "blocked": {}},
                         "ghost": {"cap": 1, "free": 1, "agents": [], "blocked": {}}}}])


class CheckFixedAgentTests(StepCase):
    def reason(self, **body):
        p = self.lease_pass()
        return self.leaser._check_fixed_agent(p, self.match(p, self.job(**body)))

    def test_a_cooldown_holds_only_its_agent(self):
        self.worker(agents=["codex", "claude"])
        self.store.upsert_quota(self.quotas.account_for("test", "codex"), "codex", cooldown_until=ids.add_seconds(T0, 7200))
        self.assertRegex(self.reason(agent="codex"), r"^codex \(.+\) in cooldown until 2h")
        self.assertIsNone(self.reason(agent="claude"))

    def test_an_auto_job_waits_for_the_preferred_machine(self):
        self.machines = [{"machine": "far", "online": True, "paused": False, "priority": 0,
                          "workers": {WORKER: {"cap": 2, "free": 2}}}]
        self.assertEqual(self.reason(machine="auto"), "preferred machine far available")
        self.assertIsNone(self.reason(machine="test"))
        self.machines[0]["online"] = False
        self.assertIsNone(self.reason(machine="auto"))


class FirstReasonTests(StepCase):
    """The order of the rules: a job that breaks several gets the reason of the first."""

    def test_each_rule_comes_before_the_next(self):
        self.worker(live=False, agents=["codex", "claude"])
        low = self.goal()
        g = self.goal(parent_goal=low)
        j = self.job(g, agent="codex")
        self.ev("goal.state", {"state": "parked"}, goal=g)
        self.ev("core.paused", {"scope": g})
        self.store.upsert_quota(self.quotas.account_for("test", "codex"), "codex", cooldown_until=ids.add_seconds(T0, 7200))
        kw = {"busy_goals": {low}, "overrides": {WORKER: {"max_active": 1}}, "active_work": {HERE: 1}, "held": {HERE: 2}}
        fixes = [lambda: self.worker(live=True, agents=["codex", "claude"]),
                 lambda: self.ev("goal.state", {"state": "open"}, goal=g),
                 lambda: self.ev("core.resumed", {"scope": g}),
                 lambda: kw.pop("busy_goals"), lambda: kw.pop("active_work"), lambda: kw.pop("held"),
                 lambda: self.store.upsert_quota(self.quotas.account_for("test", "codex"), "codex", cooldown_until=None)]
        got = []
        for fix in [lambda: None, *fixes]:
            fix()
            p = self.lease_pass(**kw)
            got.append(self.leaser._first_reason(p, self.match(p, j)))
        self.assertRegex(got.pop(-2), "^codex .* in cooldown")
        self.assertEqual(got, ["worker not live", f"goal {g} is parked", "paused", f"waiting for stack ancestor {low}",
                               "worker at max_active (1)", "worker at capacity", None])

    def test_agents_off_is_named_even_when_the_runner_lacks_the_agent(self):
        self.worker(agents=["codex", "claude"])
        j = self.job(agent="codex")
        ask = {"runner": "r1", "machine": "test", "workers": [WORKER], "capacity": {}, "reclaim": [],
               "agents": {WORKER: ["claude"]}, "talk": False, "caps": None, "now": T0}
        out = self.leaser.lease(**ask)
        self.assertEqual((out["jobs"], out["skipped"]), ([], []), "a job for another runner is passed over silently")
        self.config = Config(machine="test", raw={"packs": {"agents_off": ["codex"]}})
        self.assertEqual(self.leaser.lease(**ask)["skipped"], [{"job": j["id"], "reason": "agent codex is disabled"}])

    def test_when_the_router_is_asked(self):
        self.worker(agents=["codex", "claude"])
        self.worker("plain", agents=[])
        cases = (("claude", {}, False, False), ("claude", {}, True, True), ("auto", {}, False, True),
                 ("claude", {"exclude_agents": ["codex"]}, False, True))
        with mock.patch.object(self.leaser, "_route_by_quota", return_value="routed"):
            for agent, inputs, on, routed in cases:
                with self.subTest(agent=agent, inputs=inputs, routing_on=on):
                    p = self.lease_pass(routing_on=on, talk=True)
                    self.assertEqual(self.leaser._first_reason(p, self.match(p, self.job(agent=agent, inputs=inputs))),
                                     "routed" if routed else None)
                    talk = self.match(p, self.job(agent=agent, inputs=inputs, mode="talk"))
                    self.assertIsNone(self.leaser._first_reason(p, talk))
            p = self.lease_pass(routing_on=True, workers=["plain"])
            self.assertIsNone(self.leaser._first_reason(p, self.match(p, self.job(worker="plain"))))


class MintLeaseTests(StepCase):
    def test_the_job_is_leased_and_counted(self):
        p, j = self.lease_pass(), self.job()
        self.leaser._mint_lease(p, self.match(p, j))
        [got] = p.out["jobs"]
        self.assertEqual((got["id"], got["lease_owner"], got["until"], got["reclaimed"]), (j["id"], "r1", p.until, False))
        self.assertEqual(len(self.store.kv_keys("api:token:")), 1)
        self.assertEqual((p.held, p.taken, p.active_work, p.busy_goals), ({HERE: 1}, {WORKER: 1}, {HERE: 1}, {j["goal"]}))

    def test_talk_and_cleanup_jobs_count_only_where_they_should(self):
        for body, held, active in (({"mode": "talk"}, {}, {HERE: 1}), ({"mode": "cleanup"}, {HERE: 1}, {}),
                                   ({"mode": "talk", "inputs": {"reason": "keep"}}, {}, {})):
            with self.subTest(**body):
                p = self.lease_pass()
                self.leaser._mint_lease(p, self.match(p, self.job(**body)))
                self.assertEqual((len(p.out["jobs"]), p.held, p.active_work), (1, held, active))

    def test_the_chosen_agent_and_the_decision_are_recorded(self):
        self.worker(agents=["codex", "claude"])
        p = self.lease_pass()
        r = self.match(p, self.job(agent="auto"))
        r.chosen_agent = "claude"
        r.decision = SimpleNamespace(winner={"machine": "test", "agent": "claude", "account": "a"}, reason="best", worker=WORKER,
                                     role="build", requested_agent="auto", requested_machine="test", candidates=[])
        self.leaser._mint_lease(p, r)
        self.assertEqual(self.store.get_job(r.job["id"])["agent"], "claude")
        [ev] = self.store.events(type="routing.decided")
        self.assertEqual((ev.job, ev.body["agent"], ev.body["reason"]), (r.job["id"], "claude", "best"))

    def test_a_job_that_was_taken_meanwhile_is_skipped_and_not_counted(self):
        p, j = self.lease_pass(), self.job()
        r = self.match(p, j)
        self.hold(j, runner="r2")
        self.leaser._mint_lease(p, r)
        self.assertEqual((p.out["jobs"], p.out["skipped"]), ([], [{"job": j["id"], "reason": f"job {j['id']} is leased by r2"}]))
        self.assertEqual((p.held, p.taken, p.active_work, self.store.kv_keys("api:token:")), ({}, {}, {}, []))
