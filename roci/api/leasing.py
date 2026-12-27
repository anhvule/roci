"""Which jobs a runner is leased (CONTRACTS § 15, `POST /v1/runner/lease`).

`JobLeaser.lease(...)` is one lease call of one runner: it renews the jobs the runner says it still
holds, then goes through the ready jobs and leases those that every rule allows (worker live, goal and
scopes not paused, caps, stack order, quota routing). It returns the route's response body. The route
in `app.py` checks the request, notes that the runner is there, and wakes the listeners.
"""

from __future__ import annotations

import threading
from dataclasses import asdict

from .. import ids
from ..config import AUTO_AGENT, AUTO_MACHINE, machine_worker_overrides, routing_config
from ..model import GOAL_FINAL, JOB_HOLDS_LEASE, Event
from ..packs import agent_disabled
from ..quota import job_role
from . import tokens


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
        # `agents` = {worker: [agents]}: that runner may start those workers' jobs only on those
        # agents (another agent is logged out there, or its pinned model is missing).
        job_agent = getattr(self.registry, "job_agent", None) or (lambda j: j.get("agent"))
        # Caps count per `(machine, cap_key)`: workers in one `cap_group` on the SAME machine share
        # one cap, while two machines have independent caps. A talk job never counts against `cap`,
        # unless the machine configures `max_active`, which caps total active work (run + non-keep talk).
        reg = self.registry
        cap_key = getattr(reg, "cap_key", None) or (lambda n: n)
        canon = getattr(reg, "canonical", None) or (lambda n: n)
        held: dict = {}
        active_work: dict = {}
        taken: dict = {}
        unsent_jobs = {i["job"] for i in self.store.inbox(unsent_only=True) if i.get("job")}
        open_sessions = self.store.list_sessions(open_only=True)
        working_jobs = {s["job"] for s in open_sessions if s.get("status") == "working" and s.get("job")}
        counted_active: set[str] = set()
        busy_goals: set[str] = set()
        for j in self.store.list_jobs(state=list(JOB_HOLDS_LEASE)):
            ck = cap_key(j["worker"])
            jm = j.get("machine") or self.machine
            is_jtalk = j.get("mode") == "talk"
            reason = (j.get("inputs") or {}).get("reason") if isinstance(j.get("inputs"), dict) else None
            is_idle_keep = is_jtalk and reason == "keep" and j["id"] not in unsent_jobs
            if not is_jtalk:
                held[(jm, ck)] = held.get((jm, ck), 0) + 1
            if not is_idle_keep and j.get("mode") != "cleanup":
                active_work[(jm, ck)] = active_work.get((jm, ck), 0) + 1
                counted_active.add(j["id"])
                if j.get("goal"):
                    busy_goals.add(j["goal"])
        # Done talk jobs whose terminal is still actively working or has queued work count too.
        for jid in (working_jobs | unsent_jobs):
            if jid in counted_active:
                continue
            jj = self.store.get_job(jid)
            if not jj or jj.get("mode") == "cleanup" or jj.get("state") != "done":
                continue
            ck = cap_key(jj["worker"])
            jm = jj.get("machine") or self.machine
            active_work[(jm, ck)] = active_work.get((jm, ck), 0) + 1
            counted_active.add(jid)
            if jj.get("goal"):
                busy_goals.add(jj["goal"])

        caps_workers = (caps or {}).get("workers") if isinstance(caps, dict) else {}
        mw_overrides = machine_worker_overrides(self.config, machine) if self.config is not None else {}
        routing_on = bool(routing_config(self.config).get("enabled"))
        quotas_map = None
        all_machines = None

        def _machines_snapshot():
            nonlocal all_machines
            if all_machines is None:
                all_machines = self._all_machines(now)
            # Overlay the polling runner's live free slots & agents for this pass.
            snaps = []
            found_self = False
            for m in all_machines:
                mc = dict(m)
                if mc["machine"] == machine:
                    found_self = True
                    mc["online"] = True
                    mc["paused"] = False
                    wmap = {k: dict(v) for k, v in (mc.get("workers") or {}).items() if isinstance(v, dict)}
                    for wn in workers:
                        wdef = self.registry.worker(wn) if self.registry else None
                        ck_w = cap_key(wn)
                        cw_i = caps_workers.get(wn) if isinstance(caps_workers, dict) else None
                        eff_c = int(cw_i["cap"]) if isinstance(cw_i, dict) and isinstance(cw_i.get("cap"), int) else (wdef.cap if wdef else 1)
                        rm = max(eff_c - held.get((machine, ck_w), 0), 0)
                        if wn in capacity:
                            try:
                                rm = min(rm, max(int(capacity[wn]) - taken.get(ck_w, 0), 0))
                            except (TypeError, ValueError):
                                pass
                        allowed_a = list(agents[wn]) if (agents and wn in agents) else (
                            list(cw_i.get("agents") or []) if isinstance(cw_i, dict) and "agents" in cw_i
                            else (list(wdef.agents) if wdef else []))
                        wmap[wn] = {**(cw_i if isinstance(cw_i, dict) else {}),
                                    "cap": eff_c, "free": rm, "agents": allowed_a,
                                    "blocked": (cw_i.get("blocked") if isinstance(cw_i, dict) else {}) or {}}
                    mc["workers"] = wmap
                snaps.append(mc)
            if not found_self:
                wmap = {}
                for wn in workers:
                    wdef = self.registry.worker(wn) if self.registry else None
                    ck_w = cap_key(wn)
                    eff_c = wdef.cap if wdef else 1
                    rm = max(eff_c - held.get((machine, ck_w), 0), 0)
                    if wn in capacity:
                        try:
                            rm = min(rm, max(int(capacity[wn]) - taken.get(ck_w, 0), 0))
                        except (TypeError, ValueError):
                            pass
                    allowed_a = list(agents[wn]) if (agents and wn in agents) else (list(wdef.agents) if wdef else [])
                    wmap[wn] = {"cap": eff_c, "free": rm, "agents": allowed_a, "blocked": {}}
                snaps.append({"machine": machine, "home": machine == self.machine, "online": True,
                              "paused": False, "priority": self._machine_priority(machine, caps),
                              "workers": wmap, "agents": {}})
            return snaps

        ready_jobs = self.store.list_jobs(state="ready")
        goals_cache: dict[str, dict] = {}
        # Mark goals that already have a ready work job so upper stack layers wait for lower layers.
        for rj in ready_jobs:
            if rj.get("mode") == "cleanup":
                continue
            r_reason = (rj.get("inputs") or {}).get("reason") if isinstance(rj.get("inputs"), dict) else None
            if rj.get("mode") == "talk" and r_reason == "keep" and rj["id"] not in unsent_jobs:
                continue
            if rj.get("goal"):
                busy_goals.add(rj["goal"])

        def _ready_sort_key(rj: dict) -> tuple[int, int]:
            gid = rj.get("goal") or ""
            depth = len(self._stack_ancestors(gid, goals_cache)) if gid else 0
            try:
                num = int(str(rj.get("id") or "0").split("-", 1)[-1])
            except ValueError:
                num = 0
            return (depth, num)

        ready_jobs.sort(key=_ready_sort_key)

        for j in ready_jobs:
            wname = canon(j["worker"])
            ck = cap_key(wname)
            jm = j.get("machine")
            is_auto = jm == AUTO_MACHINE
            # a job with no machine runs on the core's own machine; `machine = "auto"` runs on any
            # runner whose live capabilities match `(worker, agent)`
            if wname not in workers:
                continue
            if not is_auto and (jm or self.machine) != machine:
                continue
            raw_agent = j.get("agent")
            jagent = raw_agent if raw_agent == AUTO_AGENT else job_agent(j)
            is_auto_agent = jagent == AUTO_AGENT
            if agent_disabled(self.config, jagent, wname):
                out["skipped"].append({"job": j["id"], "reason": f"agent {jagent} is disabled"})
                continue
            jinputs = j.get("inputs") if isinstance(j.get("inputs"), dict) else {}
            exclude_agents = jinputs.get("exclude_agents") if isinstance(jinputs.get("exclude_agents"), list) else []
            if not is_auto_agent and agents and wname in agents and jagent not in agents[wname]:
                continue
            g = goals_cache.get(j["goal"])
            if g is None:
                g = self.store.get_goal(j["goal"]) or {}
                goals_cache[j["goal"]] = g
            w = self.registry.worker(wname) if self.registry else None
            is_talk = j.get("mode") == "talk"
            talk_reason = jinputs.get("reason")
            is_idle_keep = is_talk and talk_reason == "keep" and j["id"] not in unsent_jobs
            why = None
            chosen_agent = None if is_auto_agent else jagent
            decision = None
            ov = mw_overrides.get(wname) if isinstance(mw_overrides, dict) else None
            max_active = ov.get("max_active") if isinstance(ov, dict) else None
            if not isinstance(max_active, int) or isinstance(max_active, bool) or max_active <= 0:
                max_active = None
            if w is None:
                why = f"no loaded pack defines worker {wname}"
            elif not w.live:
                why = "worker not live"
                self.store.record(Event("job.progress", {"text": why}, source="core", actor="core",
                                        job=j["id"], key=f"{j['id']}:notlive:{j['attempt'] or 1}", ts=now))
            elif is_talk and not talk:
                why = "this runner does not run talk jobs"
            elif g.get("state") in GOAL_FINAL or (g.get("state") == "parked" and not is_talk):
                why = f"goal {g.get('id')} is {g.get('state')}"
            elif self.store.paused(g.get("pack"), g.get("id"), wname):
                why = "paused"
            elif not is_idle_keep and j.get("mode") != "cleanup":
                # Deadlock-free stack ordering: never lease an upper stack layer while an open
                # ancestor in the same stack has queued, active, or working work.
                anc_busy = None
                for aid in self._stack_ancestors(j["goal"], goals_cache):
                    ag = goals_cache.get(aid) or {}
                    if ag.get("state") in ("open", "waiting_you") and aid in busy_goals:
                        anc_busy = aid
                        break
                if anc_busy:
                    why = f"waiting for stack ancestor {anc_busy}"
                elif max_active is not None and active_work.get((machine, ck), 0) >= max_active:
                    why = f"worker at max_active ({max_active})"
            if why is None and not is_talk:
                cw = caps_workers.get(wname) if isinstance(caps_workers, dict) else None
                eff_cap = int(cw["cap"]) if isinstance(cw, dict) and isinstance(cw.get("cap"), int) else w.cap
                room = eff_cap - held.get((machine, ck), 0)
                if wname in capacity:
                    try:
                        room = min(room, int(capacity[wname]) - taken.get(ck, 0))
                    except (TypeError, ValueError):
                        from .app import bad        # not at the top: app imports this module
                        raise bad(f"capacity.{wname} must be a number") from None
                if room <= 0:
                    why = "worker at capacity"
                elif w.agents and (is_auto_agent or exclude_agents or routing_on):
                    if quotas_map is None:
                        quotas_map = {(q["account"], q["agent"]): q
                                      for q in self.quotas.all_effective(now, registry=self.registry)}
                    role = job_role(j)
                    decision = self.router.route(
                        wname, role=role,
                        requested_agent=AUTO_AGENT if is_auto_agent else jagent,
                        requested_machine=jm or self.machine,
                        exclude_agents=exclude_agents,
                        worker_agents=list(w.agents),
                        machines=_machines_snapshot(),
                        quotas=quotas_map,
                        estimator=self.quotas.estimator,
                        now=now,
                        worker_models=self._worker_models(w, role),
                    )
                    if decision.winner is None:
                        why = decision.reason
                        self._record_routing_wait(j, decision, now)
                    elif decision.winner["machine"] != machine:
                        why = f"preferred machine {decision.winner['machine']} available"
                    else:
                        chosen_agent = decision.winner["agent"]
                else:
                    # Legacy/fixed path (routing disabled, fixed agent): still honor active cooldown
                    # and Phase 1 preferred-machine check for `machine = "auto"`.
                    if chosen_agent and w.agents:
                        acct = self.quotas.account_for(machine, chosen_agent)
                        eff_q = self.quotas.effective_quota(acct, chosen_agent, now)
                        if eff_q["status"] == "cooldown":
                            why = f"{chosen_agent} ({acct}) in cooldown until {eff_q.get('cooldown_in') or eff_q.get('cooldown_until')}"
                    if why is None and is_auto:
                        pref = self._preferred_machine_free(machine, wname, chosen_agent, now)
                        if pref:
                            why = f"preferred machine {pref} available"
            if why:
                out["skipped"].append({"job": j["id"], "reason": why})
                continue
            # No key: the fold refuses a second runner (job no longer ready), and a keyed
            # event would hand that runner the first runner's lease as a "duplicate".
            lease_body = {"runner": runner, "machine": machine, "until": until}
            if chosen_agent and chosen_agent != AUTO_AGENT:
                lease_body["agent"] = chosen_agent
            ev = self.store.record(Event("job.leased", lease_body,
                                         source=f"runner:{machine}", actor="core", job=j["id"], ts=now))
            j = self.store.get_job(j["id"])
            if ev.rejected or (ev.body or {}).get("runner") != runner or j["lease_owner"] != runner:
                out["skipped"].append({"job": j["id"], "reason": ev.rejected or
                                       f"leased by {j['lease_owner']}"})
                continue
            if decision is not None and decision.winner is not None:
                self._record_routing_decision(j, decision, now)
            if not is_talk:
                held[(machine, ck)] = held.get((machine, ck), 0) + 1
                taken[ck] = taken.get(ck, 0) + 1
            if not is_idle_keep and j.get("mode") != "cleanup":
                active_work[(machine, ck)] = active_work.get((machine, ck), 0) + 1
                if j.get("goal"):
                    busy_goals.add(j["goal"])
            out["jobs"].append(self._lease_info(self._jv(j), tokens.mint(self.store, j, runner, machine, now), until))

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
