"""The manager agent (CONTRACTS § 13): context for one `AgentTurn{agent: manager}` and the
mapping from its checked actions to commands. Child goal links and last-seen facts let the
manager verify outside work before choosing a workflow's resolution step. Sent workflow effects
show which writes already happened when a job result still asks to send one.

The manager is called on (each one is an `AgentTurn` command row, `pending` until a turn ran):

- a step that targets `manager` (the engine, key `<goal>:manager:agent:…`);
- a job that used up its resumes (the runner, key `<goal>:runner:agent:…`, or its fallback
  question, which § 9 routing brings here);
- a question that reached hop 4 (the question router, key `<Q>:route:manager:agent`);
- an effect that failed for good (`triggers()`, key `<E>:manager:agent`);
- a goal with no progress for `[agents] stall_hours` (`triggers()`, key `<goal>:stall:agent:<ts>`);
- the owner's answer to the manager's own `ask_you` (`triggers()`, key `<Q>:answered:agent`), so
  the manager acts on it.

`gather()` reads the store; `commands()` and `triggers()`' planning half are pure.
"""

from __future__ import annotations

import json
import logging
import re

from .. import ids
from ..model import (GOAL_ACTIVE, JOB_ACTIVE, AgentTurn, AnswerQuestion, Ask, Advance, ReframeQuestion,
                     RetryJob, SendInput, SetGoalState, WithdrawQuestion)
from ..runner.native import NativeAdapter
from . import rules
from .check import State
from .turn import data

_log = logging.getLogger("roci.agents")

QUESTION_KEY = re.compile(r"^(Q-\d+):route:manager:agent$")
ANSWERED_KEY = re.compile(r"^(Q-\d+):answered:agent$")
MANAGER_TAG = "manager"
RECENT_EVENTS = 25
RECENT_ANSWERS = 5


def _workflow_jobs(store, gid: str) -> list:
    """A goal's jobs without its talk jobs (the owner's own words, outside the workflow): the
    manager never retries or resumes one, and one never counts as the goal's progress."""
    return [j for j in store.list_jobs(goal=gid) if j.get("mode") != "talk"]


def why_called(key: str) -> str:
    if QUESTION_KEY.match(key or ""):
        return "a question no one else could answer"
    if ANSWERED_KEY.match(key or ""):
        return "the owner answered your question; act on his answer"
    if ":runner:agent:" in key:
        return "a job used up its resumes or is stuck"
    if ":stall:agent:" in key:
        return "the goal made no progress for a long time"
    if re.match(r"^E-\d+:manager:agent$", key or ""):
        return "an effect failed after its retries"
    if ":manager:agent:" in key:
        return "the workflow reached its manager step"
    return "asked for a manager turn"


def _job_ctx(j: dict) -> dict:
    out = {k: j.get(k) for k in ("id", "step", "kind", "worker", "mode", "state", "attempt", "updated")}
    if j.get("progress"):
        out["progress"] = data("worker progress", j["progress"], 400)
    r = j.get("result") or {}
    if r:
        out["result"] = {"verdict": r.get("verdict"),
                         "summary": data("worker result", r.get("summary"), 800),
                         "needs_you": [data("worker result", n.get("text") if isinstance(n, dict) else n, 300)
                                       for n in (r.get("needs_you") or [])][:5]}
    return out


def _question_ctx(q: dict) -> dict:
    out = {"id": q["id"], "state": q.get("state"), "job": q.get("job"), "tags": q.get("tags") or [],
           "asked_of": q.get("asked_of"), "text": data("worker question", q.get("text"), 1500),
           "tried": data("worker question", q.get("tried"), 800),
           "options": [{"id": o.get("id"), "label": data("worker question", o.get("label"), 120)}
                       for o in (q.get("options") or []) if isinstance(o, dict)]}
    if q.get("state") == "answered":
        out["answer"] = {"by": q.get("answered_by"), "option": q.get("option"),
                         "text": data("answer", q.get("answer"), 800)}
    return out


def _is_manager_q(q: dict) -> bool:
    return MANAGER_TAG in (q.get("tags") or [])


def gather(store, registry, row: dict) -> tuple:
    """`(context, State, goal row or None)` for one AgentTurn command row."""
    body = row.get("body") or {}
    gid = body.get("goal") or row.get("goal")
    g = store.get_goal(gid) if gid else None
    state = State(agent="manager", goal=gid)
    if g is None:
        return {"turn": {"why": why_called(row["key"]), "reason": body.get("reason")}}, state, None
    wf = registry.workflow(g["workflow"]) if registry is not None else None
    jobs = _workflow_jobs(store, gid)
    all_qs = store.list_questions(goal=gid)
    qs = [q for q in all_qs if q.get("state") == "open"]
    # His answers to the manager's own questions, so a later turn knows what he chose.
    qs += [q for q in all_qs if q.get("state") == "answered" and _is_manager_q(q)][-RECENT_ANSWERS:]
    m = QUESTION_KEY.match(row["key"]) or ANSWERED_KEY.match(row["key"])
    if m and not any(q["id"] == m.group(1) for q in qs):
        q = store.get_question(m.group(1))
        if q is not None:
            qs.append(q)
    children = store.list_goals(parent=gid)
    failed = store.list_effects(goal=gid, state="failed")
    sent = [e for e in store.list_effects(goal=gid, state="sent") if _effect_step_key(e, wf)]
    state.goals = {gid: g}
    state.jobs = {j["id"]: j for j in jobs}
    state.questions = {q["id"]: q for q in qs}
    state.steps = sorted(wf.steps) if wf else []
    state.manager_may = list(wf.manager_may) if wf else []
    events = store.events(goal=gid)[-RECENT_EVENTS:]
    ctx = {
        "turn": {"why": why_called(row["key"]), "reason": data("roci", body.get("reason"), 400)},
        "goal": {"id": gid, "title": data("goal title", g.get("title"), 200), "kind": g.get("kind"),
                 "state": g.get("state"), "step": g.get("step"), "pack": g.get("pack"),
                 "inputs": data("goal inputs", g.get("inputs"), 1500),
                 "links": data("goal links", json.dumps(g.get("links") or {}, ensure_ascii=False, default=str),
                               1000),
                 "facts": data("outside facts", g.get("facts"), 1500)},
        "workflow": {"name": wf.name if wf else None, "manager_may": state.manager_may,
                     "steps": [{"id": s.id, "type": s.type, "on": s.on} for s in (wf.steps.values() if wf else [])]},
        "jobs": [_job_ctx(j) for j in jobs[-10:]],
        "children": [{"id": c["id"], "state": c["state"], "step": c["step"],
                      "links": data("child goal links", c.get("links"), 500),
                      "last_seen_facts": data("cached outside facts", c.get("facts"), 800)}
                     for c in children],
        "questions": [_question_ctx(q) for q in qs],
        "sent_step_effects": [{"id": e["id"], "kind": e.get("kind"),
                               "result": data("sent effect result", e.get("result"), 800)} for e in sent[-5:]],
        "failed_effects": [{"id": e["id"], "kind": e.get("kind"),
                            "result": data("effect error", e.get("result"), 400)} for e in failed[-5:]],
        "recent_events": [{"seq": e.seq, "ts": e.ts, "type": e.type, "actor": e.actor} for e in events],
    }
    if body.get("reason") == "reopened at the manager step":
        decisions = store.events(goal=gid, type="manager.decided")
        if decisions:
            ctx["previous_decision"] = data("previous manager decision", decisions[-1].body, 1800)
    rule_texts = rules.texts(store)
    if rule_texts:
        ctx["owner_rules"] = rule_texts
    return ctx, state, g


def resume_text(registry, store, job: dict) -> str:
    w = None
    if registry is not None:
        agent = registry.job_agent(job) if hasattr(registry, "job_agent") else None
        try:
            w = registry.worker(job.get("worker"), agent=agent)
        except TypeError:
            w = registry.worker(job.get("worker"))
    try:
        return NativeAdapter(w, goal_lookup=store.get_goal).resume_text(job)
    except Exception as e:
        _log.warning("%s: resume text without its worker's own: %s: %s", job.get("id"), type(e).__name__, e)
        return NativeAdapter(None).resume_text(job)


def commands(actions: list, row: dict, state: State, resume=lambda job: "") -> list:
    """Checked manager actions -> commands. `resume(job)` gives a job's resume text. Pure."""
    key, gid = row["key"], state.goal
    out = []
    for i, a in enumerate(actions, 1):
        k = f"{key}:a{i}"
        t = a["type"]
        if t == "retry_job":
            out.append(RetryJob(key=k, job=a["job"]))
        elif t == "resume_job":
            out.append(SendInput(key=k, job=a["job"], text=resume(state.jobs[a["job"]]), sender="agent:manager"))
        elif t == "answer_question":
            out.append(AnswerQuestion(key=k, question=a["question"], answer=a["answer"], by="agent:manager",
                                      source=a["source"]))
        elif t == "reframe_question":
            out.append(ReframeQuestion(key=k, question=a["question"], text=a["text"],
                                       options=a.get("options") or None, note=a.get("reason") or ""))
        elif t == "ask_you":
            out.append(Ask(key=k, goal=gid, note="manager", question={
                "text": a["text"], "options": a["options"], "tags": ["manager"], "allow_text": True,
                "blocking": True, "tried": a.get("reason") or ""}))
        elif t == "start_step":
            out.append(Advance(key=k, goal=gid, to=a["step"], reason=f"manager: {a.get('reason') or 'restart'}"))
        elif t == "park_goal":
            out.append(SetGoalState(key=k, goal=gid, state="parked", reason=f"manager: {a['reason']}"))
    types = {a.get("type") for a in actions}
    if "report_roci_bug" in types and not (types & {"ask_you", "reframe_question", "answer_question"}):
        m = QUESTION_KEY.match(key or "")
        if m:
            qid = m.group(1)
            q = state.questions.get(qid)
            if q is None or q.get("state") == "open":
                out.append(WithdrawQuestion(key=f"{key}:withdraw:{qid}", question=qid,
                                            reason="reported as Roci bug for self-fix"))
    return out


# --- when the manager is called beyond the engine, router and runner ---------------------------

def _effect_step_key(e: dict, wf) -> bool:
    """True when an `effect` step of the workflow requested this effect (its `on.failed` decides)."""
    k = e.get("key") or ""
    if wf is None or not e.get("goal"):
        return False
    for s in wf.steps.values():
        if s.type == "effect" and k.startswith(f"{e['goal']}:{s.id}:"):
            return True
    return False


def plan_triggers(goals: list, jobs_by_goal: dict, failed_effects: list, workflows: dict, live_workers: set,
                  now: str, stall_s: float, answered: list = ()) -> list:
    """`AgentTurn` commands for answered manager questions, failed effects and stalled goals. Pure.

    A goal waiting on the owner is not stalled; neither is one whose active jobs all wait for a
    worker that is not live (a manager cannot fix that)."""
    out = []
    # a workflow with `manager = false` never gets a manager turn (nor, through it, asks the owner)
    active = {g["id"]: g for g in goals if g.get("state") in GOAL_ACTIVE
              and getattr(workflows.get(g.get("workflow")), "manager", True) is not False}
    for q in answered:
        if q.get("state") == "answered" and _is_manager_q(q) and q.get("goal") in active:
            out.append(AgentTurn(key=f"{q['id']}:answered:agent", agent="manager", goal=q["goal"],
                                 reason=f"the owner answered {q['id']}"))
    for e in failed_effects:
        g = active.get(e.get("goal"))
        if g is None or _effect_step_key(e, workflows.get(g.get("workflow"))):
            continue
        if (e.get("payload") or {}).get("handled_by") == "workflow":
            continue        # the workflow's own hook reads the failure and acts
        out.append(AgentTurn(key=f"{e['id']}:manager:agent", agent="manager", goal=g["id"],
                             reason=f"effect {e['id']} ({e.get('kind')}) failed after its retries"))
    if stall_s and stall_s > 0:
        for gid, g in active.items():
            if g.get("state") != "open":
                continue
            jobs = jobs_by_goal.get(gid) or []
            live = [j for j in jobs if j.get("state") in JOB_ACTIVE]
            if live and all(j.get("worker") not in live_workers for j in live):
                continue
            last = max([g.get("updated") or g.get("created") or now] + [j.get("updated") or "" for j in jobs])
            if ids.seconds_between(now, last) >= stall_s:
                out.append(AgentTurn(key=f"{gid}:stall:agent:{last}", agent="manager", goal=gid,
                                     reason=f"no progress since {last}"))
    return out


def triggers(store, registry, now: str, stall_hours: float) -> list:
    goals = store.active_goals()
    jobs = {g["id"]: _workflow_jobs(store, g["id"]) for g in goals}
    wfs = dict(registry.workflows) if registry is not None else {}
    from .frontdoor import live_workers
    live = live_workers(registry) or set()
    answered = [q for g in goals for q in store.list_questions(goal=g["id"], state="answered") if _is_manager_q(q)]
    return plan_triggers(goals, jobs, store.list_effects(state="failed"), wfs, live, now, stall_hours * 3600,
                         answered)
