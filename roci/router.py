"""Quota-aware capability auto-router (100% generic — zero install/repo names).

Given a job `(worker, role, requested_agent, requested_machine, exclude_agents)`, live
machine capabilities, `(account, agent)` quota states, historical cost estimates, and the
instance `[routing]` policy, picks the best `(machine, agent)` candidate and produces a full
auditable `RoutingDecision` recording every candidate's checks.

Key invariants:
- Explicit pinned `--agent <name>` ALWAYS wins (bypasses reserve buffers and soft min-headroom
  thresholds; still respects machine capability, login, exclude_agents, and active cooldown).
- Auto-routing (`requested_agent` is None / "" / `"auto"`) ranks candidates by:
  0. expiring spare first (`[routing.reset_aware]`): an agent whose weekly-type window resets
     within `promote_within_h` with at least `promote_min_spare_pct` left beyond an even pace
     beats agent priority, so quota that would reset unused is spent first,
  1. tier (`primary` before `fallback` — agents inside their reserve buffer fall back only when
     `allow_fallback = true` and `remaining_pct >= fallback_min_remaining_pct`),
  2. agent priority (`[routing.role_priority.<role>]` else `[routing] agent_priority`),
  3. machine load for this worker (busy seats / cap, lower wins), then all busy jobs on the
     machine, so a second build of one harness goes to the idle machine instead of stacking,
  3b. machine priority (lower number wins, e.g. 0 before 10),
  4. more spare quota: remaining % beyond an even pace to the binding long window's reset
     (raw remaining % minus 50 when no long window has a reset time); the hard checks still use
     the tightest live window that applies to the worker's pinned model (a model-scoped weekly
     limit, a model group's 5-hour bucket; a window whose reset time has passed never counts),
  5. more free worker slots,
  6. machine name (deterministic tie-breaker).
- Per-(worker, role, agent) minimum headroom thresholds (`[routing.min_headroom]`) allow heavy
  build jobs to require higher headroom while lighter review jobs still qualify.
- Reset-aware floors: min headroom and the reserve buffer protect later use, so they shrink in
  step with the share of the long window still to run, never below `floor_pct` (or the floor as
  configured, when lower). Near a reset there is little later left to protect.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from .config import AUTO_AGENT, AUTO_MACHINE, machine_accounts, routing_config
from .quota import DEFAULT_ACCOUNT, applicable_burn, applicable_remaining, reset_view


@dataclass
class CandidateEval:
    machine: str
    agent: str
    account: str
    eligible: bool
    tier: str = "primary"                  # expiring | primary | unknown | fallback | rejected
    reject_reason: str | None = None
    remaining_pct: float | None = None
    quota_source: str = "unknown"
    min_headroom_pct: float | None = None
    est_cost_usd: float | None = None
    est_pct: float | None = None
    free_slots: int = 0
    machine_priority: int = 0
    load: float = 0.0                      # this worker's busy seats / cap on the machine
    machine_busy: int = 0                  # busy jobs of every worker on the machine
    agent_priority: int = 999
    cooldown_until: str | None = None
    spare_pct: float | None = None         # left beyond an even pace to the long window's reset
    resets_in_s: int | None = None
    floor_scale: float | None = None       # applied to min headroom and reserve (1.0 = unscaled)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class RoutingDecision:
    worker: str
    role: str
    requested_agent: str | None
    requested_machine: str | None
    winner: dict | None                    # {machine, agent, account, tier, remaining_pct, est_cost_usd, est_pct}
    reason: str
    candidates: list = field(default_factory=list)
    est_cost_usd: float | None = None
    est_pct: float | None = None

    def to_dict(self) -> dict:
        return {
            "worker": self.worker,
            "role": self.role,
            "requested_agent": self.requested_agent,
            "requested_machine": self.requested_machine,
            "winner": dict(self.winner) if isinstance(self.winner, dict) else None,
            "reason": self.reason,
            "est_cost_usd": self.est_cost_usd,
            "est_pct": self.est_pct,
            "candidates": [c.to_dict() if isinstance(c, CandidateEval) else dict(c) for c in self.candidates],
        }


class QuotaRouter:
    """Evaluates `(machine, agent)` candidates under `[routing]` config."""

    def __init__(self, config=None, *, home_machine: str = "local"):
        self.config = config
        self.home_machine = home_machine

    def _rcfg(self) -> dict:
        return routing_config(self.config)

    def _agent_priority(self, role: str) -> list[str]:
        rc = self._rcfg()
        rp = rc.get("role_priority")
        if isinstance(rp, dict) and isinstance(rp.get(role), list):
            return [str(a).strip().lower() for a in rp[role] if str(a).strip()]
        ap = rc.get("agent_priority")
        if isinstance(ap, list):
            return [str(a).strip().lower() for a in ap if str(a).strip()]
        return []

    def _reset_cfg(self) -> dict:
        ra = self._rcfg().get("reset_aware")
        ra = dict(ra) if isinstance(ra, dict) else {}
        return {
            "enabled": ra.get("enabled", True) is not False,
            "floor_pct": float(ra.get("floor_pct", 5.0)),
            "promote_within_h": float(ra.get("promote_within_h", 24.0)),
            "promote_min_spare_pct": float(ra.get("promote_min_spare_pct", 10.0)),
        }

    @staticmethod
    def _scaled(floor: float, scale: float | None, floor_pct: float) -> float:
        """A protective floor shrunk to the share of the window still to run, never below
        `floor_pct` (a floor already under it stays as configured)."""
        if scale is None:
            return floor
        return min(floor, max(floor_pct, floor * scale))

    def _reserve(self, agent: str) -> dict:
        res = self._rcfg().get("reserve")
        if isinstance(res, dict) and isinstance(res.get(agent), dict):
            return dict(res[agent])
        return {}

    def _min_headroom(self, worker: str, role: str, agent: str) -> float | None:
        """Lookup order:
        1. `[routing.min_headroom.<worker>.<role>] <agent>`
        2. `[routing.min_headroom.<worker>] <agent>`
        3. `[routing.min_headroom.default.<role>] <agent>`
        4. `[routing.min_headroom.default] <agent>`
        """
        mh = self._rcfg().get("min_headroom")
        if not isinstance(mh, dict):
            return None
        for first_key in (worker, "default"):
            tbl = mh.get(first_key)
            if not isinstance(tbl, dict):
                continue
            rtbl = tbl.get(role)
            if isinstance(rtbl, dict) and isinstance(rtbl.get(agent), (int, float)):
                return float(rtbl[agent])
            if isinstance(tbl.get(agent), (int, float)):
                return float(tbl[agent])
        return None

    def _account(self, machine: str, agent: str) -> str:
        accts = machine_accounts(self.config, machine)
        return accts.get(agent) or DEFAULT_ACCOUNT

    def route(
        self,
        worker_name: str,
        *,
        role: str = "build",
        requested_agent: str | None = None,
        requested_machine: str | None = None,
        exclude_agents: list[str] | tuple[str, ...] | set[str] = (),
        worker_agents: list[str] | None = None,
        machines: list[dict] = (),
        quotas: dict[tuple[str, str], dict] | None = None,
        estimator=None,
        now: str | None = None,
        worker_models: dict[str, str] | None = None,
    ) -> RoutingDecision:
        role = (role or "build").strip().lower()
        req_ag = (requested_agent or "").strip().lower() or None
        pinned_agent = None if req_ag in (None, AUTO_AGENT) else req_ag
        req_m = (requested_machine or "").strip() or None
        is_auto_machine = req_m == AUTO_MACHINE
        excl = {str(a).strip().lower() for a in (exclude_agents or ()) if str(a).strip()}
        priority_list = self._agent_priority(role)
        quotas = quotas or {}
        rcfg = self._reset_cfg()

        # Filter target machines
        cand_machines = []
        for m in machines:
            mname = m.get("machine")
            if not mname:
                continue
            if not is_auto_machine:
                target_m = req_m or self.home_machine
                if mname != target_m:
                    continue
            cand_machines.append(m)

        evals: list[CandidateEval] = []
        eligible: list[CandidateEval] = []

        for m in cand_machines:
            mname = m["machine"]
            mpri = int(m.get("priority") or 0)
            w_info = (m.get("workers") or {}).get(worker_name)
            online = bool(m.get("online"))
            paused = bool(m.get("paused"))
            free = int(w_info.get("free") or 0) if isinstance(w_info, dict) else 0
            live_agents = list(w_info.get("agents") or []) if isinstance(w_info, dict) else []
            blocked = (w_info.get("blocked") or {}) if isinstance(w_info, dict) else {}
            wcap = int(w_info.get("cap") or 0) if isinstance(w_info, dict) else 0
            load = round((wcap - free) / wcap, 3) if wcap > 0 else 1.0
            m_busy = sum(int(v.get("busy") or 0) for k, v in (m.get("workers") or {}).items()
                         if isinstance(v, dict) and k != worker_name)
            m_busy += max(wcap - free, 0)

            # Determine which agents to consider on this machine
            if pinned_agent is not None:
                consider = [pinned_agent]
            else:
                seen = []
                for a in list(worker_agents or []) + live_agents:
                    if a not in seen:
                        seen.append(a)
                consider = seen

            for ag in consider:
                acct = self._account(mname, ag)
                q = quotas.get((acct, ag)) or {}
                # the live windows that bind this worker's model on `ag` (expired ones never count)
                rem = applicable_remaining(q, (worker_models or {}).get(ag))
                rv = reset_view(q, (worker_models or {}).get(ag)) if rcfg["enabled"] else None
                scale = rv["left_frac"] if rv else None
                q_src = str(q.get("source") or "unknown")
                cu = q.get("cooldown_until")
                in_cd = q.get("status") == "cooldown" or bool(cu and now and cu > now)
                est = estimator.estimate(worker_name, role, ag) if estimator is not None else {}
                est_cost = est.get("est_cost_usd")
                est_pct = est.get("est_pct")
                learned = applicable_burn(q, worker_name, role, (worker_models or {}).get(ag))
                if learned is not None:
                    est_pct = learned
                min_h = self._min_headroom(worker_name, role, ag) if pinned_agent is None else None
                apri = priority_list.index(ag) if ag in priority_list else len(priority_list) + 10

                ev = CandidateEval(
                    machine=mname,
                    agent=ag,
                    account=acct,
                    eligible=False,
                    tier="rejected",
                    remaining_pct=rem,
                    quota_source=q_src,
                    min_headroom_pct=min_h,
                    est_cost_usd=est_cost,
                    est_pct=est_pct,
                    free_slots=free,
                    machine_priority=mpri,
                    load=max(load, 0.0),
                    machine_busy=m_busy,
                    agent_priority=apri,
                    cooldown_until=cu if in_cd else None,
                    spare_pct=rv["spare_pct"] if rv else None,
                    resets_in_s=rv["resets_in_s"] if rv else None,
                    floor_scale=scale,
                )

                # Hard checks
                if not online:
                    ev.reject_reason = f"machine {mname} offline"
                elif paused:
                    ev.reject_reason = f"machine {mname} paused"
                elif not isinstance(w_info, dict):
                    ev.reject_reason = f"worker {worker_name} not available on {mname}"
                elif "worker" in blocked:
                    ev.reject_reason = str(blocked["worker"])
                elif ag in excl:
                    ev.reject_reason = f"agent {ag} excluded"
                elif worker_agents is not None and ag not in worker_agents:
                    ev.reject_reason = f"worker {worker_name} does not support {ag}"
                elif ag not in live_agents:
                    ev.reject_reason = str(blocked.get(ag) or f"{ag} unavailable on {mname}")
                elif free <= 0:
                    ev.reject_reason = f"worker {worker_name} at capacity on {mname}"
                elif in_cd:
                    cd_in = q.get("cooldown_in") or cu
                    ev.reject_reason = f"{ag} ({acct}) in cooldown until {cd_in}"
                elif pinned_agent is not None:
                    # Explicit pinned agent bypasses soft min-headroom and reserve guardrails!
                    ev.eligible = True
                    ev.tier = "primary"
                else:
                    # Auto-routing soft guardrails: min headroom + reserve buffer
                    reject = None
                    tier = "unknown" if rem is None else "primary"
                    if min_h is not None:
                        min_h = self._scaled(min_h, scale, rcfg["floor_pct"])
                        ev.min_headroom_pct = round(min_h, 1)
                    if rem is not None:
                        if min_h is not None and rem < min_h:
                            reject = f"remaining {rem:.0f}% < min_headroom {min_h:.0f}% for {worker_name}/{role}"
                        elif est_pct is not None and (rem - est_pct) < 0:
                            reject = (f"remaining {rem:.0f}% < estimated burn {est_pct:.1f}% "
                                      f"for {worker_name}/{role}")
                    if reject is None:
                        res = self._reserve(ag)
                        r_min = res.get("min_remaining_pct")
                        if isinstance(r_min, (int, float)):
                            r_min = self._scaled(float(r_min), scale, rcfg["floor_pct"])
                        if isinstance(r_min, (int, float)) and rem is not None:
                            after_burn = rem - float(est_pct or 0.0)
                            if rem < float(r_min) or after_burn < float(r_min):
                                allow_fb = bool(res.get("allow_fallback", False))
                                fb_min = float(res.get("fallback_min_remaining_pct", 0.0))
                                if allow_fb and rem >= fb_min:
                                    tier = "fallback"
                                else:
                                    reject = f"protected reserve buffer ({rem:.0f}% < {float(r_min):.0f}%)"
                        elif res.get("deprioritize") is True:
                            tier = "fallback"
                    if (reject is None and tier == "primary" and rv is not None
                            and rv["resets_in_s"] <= rcfg["promote_within_h"] * 3600
                            and rv["spare_pct"] - float(est_pct or 0.0) >= rcfg["promote_min_spare_pct"]):
                        tier = "expiring"
                    if reject is not None:
                        ev.reject_reason = reject
                    else:
                        ev.eligible = True
                        ev.tier = tier

                evals.append(ev)
                if ev.eligible:
                    eligible.append(ev)

        if not eligible:
            summary = "; ".join(f"{c.machine}/{c.agent}: {c.reject_reason}" for c in evals[:6]) or "no candidates"
            return RoutingDecision(
                worker=worker_name,
                role=role,
                requested_agent=requested_agent,
                requested_machine=requested_machine,
                winner=None,
                reason=f"no eligible candidate ({summary})",
                candidates=evals,
            )

        def _spare(c: CandidateEval) -> float:
            if c.spare_pct is not None:
                return c.spare_pct
            if c.remaining_pct is not None:
                return c.remaining_pct - 50.0
            return -100.0

        tier_rank = {"expiring": 0, "primary": 1, "unknown": 2, "fallback": 3}
        eligible.sort(key=lambda c: (
            tier_rank.get(c.tier, 3),
            # among expiring candidates the one resetting soonest spends first
            (c.resets_in_s or 0) if c.tier == "expiring" else 0,
            c.agent_priority,
            c.load,
            c.machine_busy,
            c.machine_priority,
            -_spare(c),
            -c.free_slots,
            c.machine,
            c.agent,
        ))
        win = eligible[0]
        if pinned_agent is not None:
            why = f"explicit agent {win.agent} on {win.machine}"
        else:
            rem_s = f"{win.remaining_pct:.0f}% left" if win.remaining_pct is not None else "quota unknown"
            tier_s = " (fallback)" if win.tier == "fallback" else ""
            if win.tier == "expiring":
                hrs = (win.resets_in_s or 0) / 3600.0
                tier_s = f" (spends {win.spare_pct:.0f}% spare before its reset in {hrs:.0f}h)"
            why = f"selected {win.machine}/{win.agent}{tier_s} ({rem_s}, pri={win.agent_priority}, mpri={win.machine_priority})"
        winner_dict = {
            "machine": win.machine,
            "agent": win.agent,
            "account": win.account,
            "tier": win.tier,
            "remaining_pct": win.remaining_pct,
            "quota_source": win.quota_source,
            "est_cost_usd": win.est_cost_usd,
            "est_pct": win.est_pct,
            "spare_pct": win.spare_pct,
            "resets_in_s": win.resets_in_s,
        }
        return RoutingDecision(
            worker=worker_name,
            role=role,
            requested_agent=requested_agent,
            requested_machine=requested_machine,
            winner=winner_dict,
            reason=why,
            candidates=evals,
            est_cost_usd=win.est_cost_usd,
            est_pct=win.est_pct,
        )
