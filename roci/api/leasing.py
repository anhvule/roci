"""Which jobs a runner is leased (CONTRACTS § 15, `POST /v1/runner/lease`).

`JobLeaser.lease(...)` is one lease call of one runner: it renews the jobs the runner says it still
holds, then goes through the ready jobs and leases those that every rule allows (worker live, goal and
scopes not paused, caps, stack order, quota routing). It returns the route's response body. The route
in `app.py` checks the request, notes that the runner is there, and wakes the listeners.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass, field

from .. import ids
from ..config import AUTO_AGENT, AUTO_MACHINE, machine_worker_overrides, routing_config
from ..model import GOAL_FINAL, JOB_HOLDS_LEASE, Event
from ..packs import agent_disabled
from ..quota import job_role
from . import tokens


@dataclass
class _Pass:
    """One pass over the ready jobs: the lease call, the counts that change as jobs are leased, and
    the reads made at most once."""

    out: dict
    runner: str
    machine: str
    workers: list
    capacity: dict
    now: str
    until: str
    agents: dict | None
    talk: bool
    caps: dict | None
    # Caps count per `(machine, cap_key)`: workers in one `cap_group` on the SAME machine share one
    # cap, while two machines have independent caps.
    cap_key: Callable[[str], str]
    held: dict = field(default_factory=dict)            # (machine, cap key) -> jobs held, talk not counted
    active_work: dict = field(default_factory=dict)     # (machine, cap key) -> work that `max_active` caps
    taken: dict = field(default_factory=dict)           # cap key -> jobs leased in this pass
    busy_goals: set = field(default_factory=set)
    unsent_jobs: set = field(default_factory=set)       # jobs with queued input
    goals_cache: dict = field(default_factory=dict)
    said: dict | None = None                            # `workers` in what the runner said about itself
    overrides: dict = field(default_factory=dict)       # the config's worker settings for this machine
    routing_on: bool = False
    quotas: dict | None = None                          # None: not read yet
    all_machines: list | None = None                    # None: not read yet

    def said_of(self, worker: str):
        return self.said.get(worker) if isinstance(self.said, dict) else None


@dataclass
class _ReadyJob:
    """One ready job that the polling runner could take."""

    job: dict
    worker: str                 # the canonical name
    cap_key: str
    machine: str | None         # as the job says it: None, a name or "auto"
    agent: str | None           # "auto": the router picks
    goal: dict
    definition: object          # the worker's definition; None: no loaded pack has it
    exclude_agents: list
    is_talk: bool
    is_active_work: bool
    chosen_agent: str | None    # the agent it is leased on
    decision: object = None     # the router's, when it was asked


class JobLeaser:
    """The lease rules, on a store, a pack registry, the quota tracker and the router.

    `config` is a function, so a config set on the API later counts from the next lease on. The last
    five are reads of the API that its other routes use too."""

    def __init__(self, store, registry, quotas, router, *, machine: str, base_url: str, lease_s: int,
                 config, all_machines, machine_priority, load_caps, worker_models, job_view):
        self.store, self.registry, self.quotas, self.router = store, registry, quotas, router
        self.machine, self.base_url, self.lease_s = machine, base_url, lease_s
        self._config = config
        self._all_machines, self._machine_priority = all_machines, machine_priority
        self._load_caps, self._worker_models, self._jv = load_caps, worker_models, job_view
        # One lease pass at a time, so two runners never count the same free capacity.
        self._lease_lock = threading.Lock()

    @property
    def config(self):
        return self._config()

    def lease(self, *, runner: str, machine: str, workers: list, capacity: dict, reclaim: list,
              agents: dict, talk: bool, caps: dict | None, now: str) -> dict:
        """`{jobs, reclaimed, refused, skipped, lease_s}` for one lease call. `caps` is what the runner
        said about itself in this call (None: what it said last counts)."""
        until = ids.add_seconds(now, self.lease_s)
        out = {"jobs": [], "reclaimed": [], "refused": [], "skipped": [], "lease_s": self.lease_s}
        # `jobs` holds every job this runner now holds a fresh token for, reclaimed ones first.

        for jid in reclaim:
            j = self.store.get_job(jid) if isinstance(jid, str) else None
            if j is None or j["state"] not in JOB_HOLDS_LEASE or j["lease_owner"] != runner:
                out["refused"].append({"job": jid, "state": j["state"] if j else None,
                                       "reason": "not leased by this runner"})
                continue
            self.store.record(Event("job.leased", {"runner": runner, "machine": machine, "until": until},
                                    source=f"runner:{machine}", actor="core", job=jid, ts=now))
            j = self.store.get_job(jid)
            out["jobs"].append(self._lease_info(self._jv(j), tokens.mint(self.store, j, runner, machine, now),
                                                until, True))
            out["reclaimed"].append(jid)

        if self.store.paused("all", machine):
            out["skipped"].append({"job": None, "reason": "paused"})
            return out
        with self._lease_lock:
            self._lease_ready(out, runner, machine, workers, capacity, now, until, agents,
                              talk=talk,
                              caps=caps if isinstance(caps, dict) else self._load_caps(machine))
        return out

    def _lease_info(self, job: dict, token: str, until: str, reclaimed: bool = False) -> dict:
        """A leased job row plus what the runner needs to start it."""
        g = self.store.get_goal(job["goal"]) or {}
        try:
            w = self.registry.worker(job["worker"], agent=job.get("agent")) if self.registry else None
        except TypeError:
            w = self.registry.worker(job["worker"])
        return {**job, "token": token, "until": until, "reclaimed": reclaimed,
                "goal_info": {k: g.get(k) for k in ("id", "kind", "pack", "workflow", "title", "words",
                                                    "step", "inputs", "links", "space", "parent")},
                "worker_def": {k: v for k, v in asdict(w).items() if k != "raw"} if w else None,
                "env": {"ROCI_JOB": job["id"], "ROCI_TOKEN": token, "ROCI_URL": self.base_url}}

    def _preferred_machine_free(self, machine: str, wname: str, agent: str | None, now: str) -> str | None:
        """For `machine = "auto"` jobs: returns another online, unpaused machine with free capacity
        for `(wname, agent)` that ranks before this one — lower load for the worker (busy / cap),
        then lower priority number — or None."""
        def rank(m):
            w = (m.get("workers") or {}).get(wname) or {}
            cap = int(w.get("cap") or 0)
            load = (cap - int(w.get("free") or 0)) / cap if cap > 0 else 1.0
            return (round(load, 3), m["priority"])
        machines = self._all_machines(now)
        mine = next((m for m in machines if m["machine"] == machine), None)
        my_rank = rank(mine) if mine else (1.0, self._machine_priority(machine))
        for m in sorted(machines, key=rank):
            if m["machine"] == machine or not m["online"] or m["paused"]:
                continue
            if rank(m) >= my_rank:
                continue
            w = (m.get("workers") or {}).get(wname)
            if not isinstance(w, dict) or int(w.get("free") or 0) <= 0:
                continue
            w_agents = w.get("agents")
            if agent and isinstance(w_agents, list) and agent not in w_agents:
                continue
            return m["machine"]
        return None

    @staticmethod
    def _stack_parent_id(g: dict | None) -> str | None:
        if not isinstance(g, dict):
            return None
        sp = (g.get("facts") or {}).get("stack_parent")
        if isinstance(sp, dict) and sp.get("goal"):
            return str(sp["goal"])
        inp = g.get("inputs") or {}
        if isinstance(inp, dict) and inp.get("parent_goal"):
            return str(inp["parent_goal"])
        return None

    def _stack_ancestors(self, gid: str, goals_cache: dict) -> list[str]:
        """Parent, grandparent, ... goal ids in a stacked chain (nearest first, cycle-safe)."""
        out, seen = [], {gid}
        cur = gid
        while True:
            g = goals_cache.get(cur)
            if g is None:
                g = self.store.get_goal(cur) or {}
                goals_cache[cur] = g
            pg = self._stack_parent_id(g)
            if not pg or pg in seen:
                break
            seen.add(pg)
            out.append(pg)
            cur = pg
        return out

    def _lease_ready(self, out, runner, machine, workers, capacity, now, until, agents=None,
                     talk: bool = False, caps: dict | None = None) -> None:
        """One pass over the ready jobs. The order of the steps decides which skip reason a job gets."""
        reg = self.registry
        p = _Pass(out, runner, machine, workers, capacity, now, until, agents, talk, caps,
                  cap_key=getattr(reg, "cap_key", None) or (lambda n: n))
        self._count_held(p)
        p.said = (caps or {}).get("workers") if isinstance(caps, dict) else {}
        p.overrides = machine_worker_overrides(self.config, machine) if self.config is not None else {}
        p.routing_on = bool(routing_config(self.config).get("enabled"))
        ready_jobs = self.store.list_jobs(state="ready")
        self._mark_busy_goals(p, ready_jobs)
        self._sort_bottom_up(p, ready_jobs)
        for j in ready_jobs:
            r = self._match_worker(p, j)
            if r is None:
                continue
            why = self._agent_off(r)
            if not why:
                if not self._runner_has_agent(p, r):
                    continue
                why = self._first_reason(p, r)
            if why:
                out["skipped"].append({"job": j["id"], "reason": why})
            else:
                self._mint_lease(p, r)

    # --- what the pass counts --------------------------------------------------------------

    def _count_held(self, p: _Pass) -> None:
        """Count the jobs that runners hold, and the active work, per `(machine, cap key)`."""
        p.unsent_jobs = {i["job"] for i in self.store.inbox(unsent_only=True) if i.get("job")}
        open_sessions = self.store.list_sessions(open_only=True)
        working_jobs = {s["job"] for s in open_sessions if s.get("status") == "working" and s.get("job")}
        counted_active: set[str] = set()
        for j in self.store.list_jobs(state=list(JOB_HOLDS_LEASE)):
            key = (j.get("machine") or self.machine, p.cap_key(j["worker"]))
            if j.get("mode") != "talk":
                p.held[key] = p.held.get(key, 0) + 1
            if self._is_active_work(p, j):
                self._add_active_work(p, j, key)
                counted_active.add(j["id"])
        # Done talk jobs whose terminal is still actively working or has queued work count too.
        for jid in (working_jobs | p.unsent_jobs):
            if jid in counted_active:
                continue
            j = self.store.get_job(jid)
            if not j or j.get("mode") == "cleanup" or j.get("state") != "done":
                continue
            self._add_active_work(p, j, (j.get("machine") or self.machine, p.cap_key(j["worker"])))
            counted_active.add(jid)

    @staticmethod
    def _is_active_work(p: _Pass, j: dict) -> bool:
        """False for a cleanup job, and for a talk job that only keeps a session open (`keep`) with
        nothing queued for it."""
        if j.get("mode") == "cleanup":
            return False
        reason = (j.get("inputs") or {}).get("reason") if isinstance(j.get("inputs"), dict) else None
        return not (j.get("mode") == "talk" and reason == "keep" and j["id"] not in p.unsent_jobs)

    @staticmethod
    def _add_active_work(p: _Pass, j: dict, key: tuple) -> None:
        p.active_work[key] = p.active_work.get(key, 0) + 1
        if j.get("goal"):
            p.busy_goals.add(j["goal"])

    def _mark_busy_goals(self, p: _Pass, ready_jobs: list) -> None:
        """A goal with a ready work job is busy too, so upper stack layers wait for lower layers."""
        for j in ready_jobs:
            if self._is_active_work(p, j) and j.get("goal"):
                p.busy_goals.add(j["goal"])

    def _sort_bottom_up(self, p: _Pass, ready_jobs: list) -> None:
        """Lower stack layers first, then the older job."""
        def depth_and_number(j: dict) -> tuple[int, int]:
            gid = j.get("goal") or ""
            depth = len(self._stack_ancestors(gid, p.goals_cache)) if gid else 0
            try:
                num = int(str(j.get("id") or "0").split("-", 1)[-1])
            except ValueError:
                num = 0
            return (depth, num)

        ready_jobs.sort(key=depth_and_number)

    # --- whose job it is -------------------------------------------------------------------

    def _match_worker(self, p: _Pass, j: dict) -> _ReadyJob | None:
        """The job as this pass sees it, or None when it is not for this runner's workers or machine.
        An alias worker counts as the worker that answers to it. A job with no machine runs on the
        core's own machine; `machine = "auto"` runs on any runner that has its worker and agent."""
        canon = getattr(self.registry, "canonical", None) or (lambda n: n)
        job_agent = getattr(self.registry, "job_agent", None) or (lambda j: j.get("agent"))
        worker = canon(j["worker"])
        machine = j.get("machine")
        if worker not in p.workers:
            return None
        if machine != AUTO_MACHINE and (machine or self.machine) != p.machine:
            return None
        agent = j.get("agent") if j.get("agent") == AUTO_AGENT else job_agent(j)
        inputs = j.get("inputs") if isinstance(j.get("inputs"), dict) else {}
        exclude = inputs.get("exclude_agents")
        goal = p.goals_cache.get(j["goal"])
        if goal is None:
            goal = p.goals_cache[j["goal"]] = self.store.get_goal(j["goal"]) or {}
        return _ReadyJob(j, worker, p.cap_key(worker), machine, agent, goal,
                         definition=self.registry.worker(worker) if self.registry else None,
                         exclude_agents=exclude if isinstance(exclude, list) else [],
                         is_talk=j.get("mode") == "talk", is_active_work=self._is_active_work(p, j),
                         chosen_agent=None if agent == AUTO_AGENT else agent)

    def _agent_off(self, r: _ReadyJob) -> str | None:
        """`[packs] agents_off`, minus the workers in `agents_allow`."""
        return f"agent {r.agent} is disabled" if agent_disabled(self.config, r.agent, r.worker) else None

    @staticmethod
    def _runner_has_agent(p: _Pass, r: _ReadyJob) -> bool:
        """`agents` = {worker: [agents]}: that runner may start those workers' jobs only on those
        agents (another agent is logged out there, or its pinned model is missing)."""
        return r.agent == AUTO_AGENT or not p.agents or r.worker not in p.agents or r.agent in p.agents[r.worker]

    # --- why it must wait ------------------------------------------------------------------

    def _first_reason(self, p: _Pass, r: _ReadyJob) -> str | None:
        """The first rule that keeps the job from this runner now, or None."""
        why = (self._skip_reason(p, r) or self._hold_upper_layer(p, r) or self._at_max_active(p, r)
               or self._at_cap(p, r))
        if why or r.is_talk:
            return why
        if r.definition.agents and (r.agent == AUTO_AGENT or r.exclude_agents or p.routing_on):
            return self._route_by_quota(p, r)
        return self._check_fixed_agent(p, r)

    def _skip_reason(self, p: _Pass, r: _ReadyJob) -> str | None:
        """The worker is not live, the runner takes no talk jobs, or the goal is over or paused."""
        j, g = r.job, r.goal
        if r.definition is None:
            return f"no loaded pack defines worker {r.worker}"
        if not r.definition.live:
            why = "worker not live"
            self.store.record(Event("job.progress", {"text": why}, source="core", actor="core",
                                    job=j["id"], key=f"{j['id']}:notlive:{j['attempt'] or 1}", ts=p.now))
            return why
        if r.is_talk and not p.talk:
            return "this runner does not run talk jobs"
        if g.get("state") in GOAL_FINAL or (g.get("state") == "parked" and not r.is_talk):
            return f"goal {g.get('id')} is {g.get('state')}"
        if self.store.paused(g.get("pack"), g.get("id"), r.worker):
            return "paused"
        return None

    def _hold_upper_layer(self, p: _Pass, r: _ReadyJob) -> str | None:
        """Deadlock-free stack ordering: never lease an upper stack layer while an open ancestor in
        the same stack has queued, active, or working work."""
        if not r.is_active_work:
            return None
        for aid in self._stack_ancestors(r.job["goal"], p.goals_cache):
            ancestor = p.goals_cache.get(aid) or {}
            if ancestor.get("state") in ("open", "waiting_you") and aid in p.busy_goals:
                return f"waiting for stack ancestor {aid}"
        return None

    @staticmethod
    def _at_max_active(p: _Pass, r: _ReadyJob) -> str | None:
        """`max_active` caps a machine's total active work for a worker: run jobs and non-keep talk."""
        ov = p.overrides.get(r.worker) if isinstance(p.overrides, dict) else None
        limit = ov.get("max_active") if isinstance(ov, dict) else None
        if not r.is_active_work or not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
            return None
        if p.active_work.get((p.machine, r.cap_key), 0) >= limit:
            return f"worker at max_active ({limit})"
        return None

    def _at_cap(self, p: _Pass, r: _ReadyJob) -> str | None:
        """The worker's cap (shared by its cap group on this machine) and the runner's `capacity`. A
        talk job never counts against them."""
        if r.is_talk:
            return None
        room = self._cap(p.said_of(r.worker), r.definition) - p.held.get((p.machine, r.cap_key), 0)
        if r.worker in p.capacity:
            try:
                room = min(room, int(p.capacity[r.worker]) - p.taken.get(r.cap_key, 0))
            except (TypeError, ValueError):
                from .app import bad        # not at the top: app imports this module
                raise bad(f"capacity.{r.worker} must be a number") from None
        return "worker at capacity" if room <= 0 else None

    @staticmethod
    def _cap(said: dict | None, definition) -> int:
        """The cap the runner said it has for a worker, else the one in the worker's file."""
        if isinstance(said, dict) and isinstance(said.get("cap"), int):
            return int(said["cap"])
        return definition.cap if definition else 1

    # --- which agent and machine -----------------------------------------------------------

    def _route_by_quota(self, p: _Pass, r: _ReadyJob) -> str | None:
        """Ask the router for the machine and agent. Sets `r.decision`, and `r.chosen_agent` when this
        machine wins. The quotas are read for the first job that needs them."""
        if p.quotas is None:
            p.quotas = {(q["account"], q["agent"]): q
                        for q in self.quotas.all_effective(p.now, registry=self.registry)}
        role = job_role(r.job)
        r.decision = self.router.route(
            r.worker, role=role,
            requested_agent=r.agent,
            requested_machine=r.machine or self.machine,
            exclude_agents=r.exclude_agents,
            worker_agents=list(r.definition.agents),
            machines=self._machines_snapshot(p),
            quotas=p.quotas,
            estimator=self.quotas.estimator,
            now=p.now,
            worker_models=self._worker_models(r.definition, role),
        )
        winner = r.decision.winner
        if winner is None:
            self._record_routing_wait(r.job, r.decision, p.now)
            return r.decision.reason
        if winner["machine"] != p.machine:
            return f"preferred machine {winner['machine']} available"
        r.chosen_agent = winner["agent"]
        return None

    def _machines_snapshot(self, p: _Pass) -> list[dict]:
        """The machine list, read once per pass, with the polling runner's live free slots and agents."""
        if p.all_machines is None:
            p.all_machines = self._all_machines(p.now)
        snaps, found_self = [], False
        for m in p.all_machines:
            mc = dict(m)
            if mc["machine"] == p.machine:
                found_self = True
                mc["online"] = True
                mc["paused"] = False
                mc["workers"] = {k: dict(v) for k, v in (mc.get("workers") or {}).items() if isinstance(v, dict)}
                mc["workers"].update((wn, self._live_worker(p, wn, p.said_of(wn))) for wn in p.workers)
            snaps.append(mc)
        if not found_self:
            snaps.append({"machine": p.machine, "home": p.machine == self.machine, "online": True,
                          "paused": False, "priority": self._machine_priority(p.machine, p.caps),
                          "workers": {wn: self._live_worker(p, wn, None) for wn in p.workers}, "agents": {}})
        return snaps

    def _live_worker(self, p: _Pass, name: str, said: dict | None) -> dict:
        """One worker of the polling runner as the router sees it: what the runner said about it, with
        the cap, free slots and agents that hold at this point of the pass."""
        definition = self.registry.worker(name) if self.registry else None
        key, said = p.cap_key(name), said if isinstance(said, dict) else {}
        cap = self._cap(said, definition)
        free = max(cap - p.held.get((p.machine, key), 0), 0)
        if name in p.capacity:
            try:
                free = min(free, max(int(p.capacity[name]) - p.taken.get(key, 0), 0))
            except (TypeError, ValueError):
                pass
        if p.agents and name in p.agents:
            agents = list(p.agents[name])
        elif "agents" in said:
            agents = list(said.get("agents") or [])
        else:
            agents = list(definition.agents) if definition else []
        return {**said, "cap": cap, "free": free, "agents": agents, "blocked": said.get("blocked") or {}}

    def _check_fixed_agent(self, p: _Pass, r: _ReadyJob) -> str | None:
        """Routing disabled and a fixed agent, or a worker with no agents: still honor an active
        cooldown, and the preferred machine for `machine = "auto"`."""
        agent = r.chosen_agent
        if agent and r.definition.agents:
            acct = self.quotas.account_for(p.machine, agent)
            q = self.quotas.effective_quota(acct, agent, p.now)
            if q["status"] == "cooldown":
                return f"{agent} ({acct}) in cooldown until {q.get('cooldown_in') or q.get('cooldown_until')}"
        if r.machine == AUTO_MACHINE:
            pref = self._preferred_machine_free(p.machine, r.worker, agent, p.now)
            if pref:
                return f"preferred machine {pref} available"
        return None

    # --- the lease -------------------------------------------------------------------------

    def _mint_lease(self, p: _Pass, r: _ReadyJob) -> None:
        """Lease the job, count it for the rest of the pass, and answer it with a fresh token."""
        # No key: the fold refuses a second runner (job no longer ready), and a keyed
        # event would hand that runner the first runner's lease as a "duplicate".
        lease_body = {"runner": p.runner, "machine": p.machine, "until": p.until}
        if r.chosen_agent and r.chosen_agent != AUTO_AGENT:
            lease_body["agent"] = r.chosen_agent
        ev = self.store.record(Event("job.leased", lease_body, source=f"runner:{p.machine}", actor="core",
                                     job=r.job["id"], ts=p.now))
        j = self.store.get_job(r.job["id"])
        if ev.rejected or (ev.body or {}).get("runner") != p.runner or j["lease_owner"] != p.runner:
            p.out["skipped"].append({"job": j["id"], "reason": ev.rejected or f"leased by {j['lease_owner']}"})
            return
        if r.decision is not None and r.decision.winner is not None:
            self._record_routing_decision(j, r.decision, p.now)
        key = (p.machine, r.cap_key)
        if not r.is_talk:
            p.held[key] = p.held.get(key, 0) + 1
            p.taken[r.cap_key] = p.taken.get(r.cap_key, 0) + 1
        if r.is_active_work:
            self._add_active_work(p, j, key)
        token = tokens.mint(self.store, j, p.runner, p.machine, p.now)
        p.out["jobs"].append(self._lease_info(self._jv(j), token, p.until))

    def _record_routing_wait(self, job: dict, dec, now: str) -> None:
        jid = job["id"]
        sig = f"{job.get('attempt') or 1}:{dec.reason[:120]}"
        if self.store.kv_get(f"api:audit_wait:{jid}") == sig:
            return
        self.store.kv_set(f"api:audit_wait:{jid}", sig)
        self.store.record(Event(
            "job.progress", {"text": f"waiting: {dec.reason[:240]}"},
            source="core", actor="core", job=jid, ts=now,
        ))
        self.store.record_routing_audit({
            "ts": now, "job": jid, "goal": job.get("goal"), "parent_job": job.get("parent_job"),
            "worker": dec.worker, "role": dec.role,
            "requested_agent": dec.requested_agent, "requested_machine": dec.requested_machine,
            "selected_agent": None, "selected_machine": None, "selected_account": None,
            "reason": dec.reason, "est_cost_usd": dec.est_cost_usd, "est_pct": dec.est_pct,
            "candidates": [c.to_dict() for c in dec.candidates],
        })

    def _record_routing_decision(self, job: dict, dec, now: str) -> None:
        jid = job["id"]
        win = dec.winner
        self.store.kv_set(f"api:audit_wait:{jid}", None)
        self.store.record_routing_audit({
            "ts": now, "job": jid, "goal": job.get("goal"), "parent_job": job.get("parent_job"),
            "worker": dec.worker, "role": dec.role,
            "requested_agent": dec.requested_agent, "requested_machine": dec.requested_machine,
            "selected_agent": win["agent"], "selected_machine": win["machine"],
            "selected_account": win["account"], "reason": dec.reason,
            "est_cost_usd": win.get("est_cost_usd"), "est_pct": win.get("est_pct"),
            "candidates": [c.to_dict() for c in dec.candidates],
        })
        self.store.record(Event(
            "routing.decided",
            {"worker": dec.worker, "role": dec.role, "machine": win["machine"], "agent": win["agent"],
             "account": win["account"], "tier": win.get("tier"), "reason": dec.reason,
             "est_cost_usd": win.get("est_cost_usd"), "est_pct": win.get("est_pct"),
             "remaining_pct": win.get("remaining_pct")},
            source="core", actor="core", goal=job.get("goal"), job=jid,
            key=f"{jid}:a{job.get('attempt') or 1}:route", ts=now,
        ))
