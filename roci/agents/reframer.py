"""Dedicated question reframer sub-agent called by the Manager facade.

Manager (Opus) owns triage, reading files/PRs/rules, auto-answering when standing rules apply,
and gathering verified context. When a worker question still needs the owner, Manager delegates
human-facing wording to `[agents.reframer]` (e.g. Gemini 4 Neon High via `agy` or Opus Medium via
`claude`), validates the result through `check("reframer", ...)`, and presents it as one Manager
question. On any reframer failure, Manager falls back cleanly without losing the escalation.
"""

from __future__ import annotations

from ..model import ReframeQuestion
from .check import ALLOWED, FIELDS, State, check
from .turn import TurnRunner, build_prompt, data, load_core_prompt, pack_prompt_lines, schema, system_prompt


def enabled(turns: TurnRunner) -> bool:
    """True when `[agents.reframer]` is configured and not explicitly disabled."""
    cfg = (getattr(turns, "settings", None) and turns.settings.per_agent.get("reframer")) or None
    if not isinstance(cfg, dict) or not cfg:
        return False
    if cfg.get("enabled") is False:
        return False
    return True


def gather(g: dict, q: dict, *, manager_reason: str = "", manager_draft: dict | None = None,
           jobs: list | None = None) -> tuple[dict, State]:
    """Build `(context, State)` for one Reframer turn. Pure."""
    gid = g["id"]
    state = State(agent="reframer", goal=gid, goals={gid: g}, questions={q["id"]: q})
    facts = g.get("facts") if isinstance(g.get("facts"), dict) else {}
    ticket = facts.get("ticket") if isinstance(facts.get("ticket"), dict) else {}
    inputs = g.get("inputs") if isinstance(g.get("inputs"), dict) else {}
    orig_opts = []
    for o in q.get("options") or []:
        if not isinstance(o, dict):
            continue
        item = {"id": o.get("id"), "label": data("worker option", o.get("label"), 120)}
        if o.get("effect"):
            item["effect"] = data("worker option", o.get("effect"), 240)
        if o.get("recommended"):
            item["recommended"] = True
        orig_opts.append(item)

    ctx = {
        "goal": {
            "id": gid,
            "title": data("goal title", g.get("title"), 200),
            "ticket": ticket.get("ticket") or inputs.get("ticket") or "",
            "ticket_title": data("ticket title", ticket.get("title"), 200) if ticket.get("title") else "",
            "task": inputs.get("mc") or "",
            "step": g.get("step") or "",
        },
        "question": {
            "id": q["id"],
            "tags": q.get("tags") or [],
            "text": data("worker question", q.get("text"), 2000),
            "tried": data("worker question", q.get("tried"), 600),
            "options": orig_opts,
        },
    }
    mgr = {}
    if manager_reason:
        mgr["reason"] = data("manager note", manager_reason, 600)
    if isinstance(manager_draft, dict):
        if manager_draft.get("text"):
            mgr["draft_text"] = data("manager draft", manager_draft["text"], 800)
        if manager_draft.get("options"):
            mgr["draft_options"] = manager_draft["options"]
        if manager_draft.get("reason"):
            mgr["draft_reason"] = data("manager draft", manager_draft["reason"], 400)
    if mgr:
        ctx["manager_context"] = mgr
    if jobs:
        job_lines = []
        for j in jobs[-3:]:
            if j.get("progress"):
                job_lines.append({"id": j.get("id"), "worker": j.get("worker"),
                                  "progress": data("worker progress", j.get("progress"), 260)})
        if job_lines:
            ctx["recent_progress"] = job_lines
    return ctx, state


def run_reframe(turns: TurnRunner, registry, owner_name: str, g: dict, q: dict, *,
                ref: str, now: str, manager_reason: str = "", manager_draft: dict | None = None,
                jobs: list | None = None) -> tuple[ReframeQuestion | None, object]:
    """Run one Reframer turn and return `(ReframeQuestion | None, TurnResult)`."""
    ctx, state = gather(g, q, manager_reason=manager_reason, manager_draft=manager_draft, jobs=jobs)
    sys_prompt = system_prompt(load_core_prompt("reframer"), owner_name,
                               pack_prompt_lines(registry, "reframer"))
    res = turns.run("reframer", sys_prompt, build_prompt(ctx),
                    schema(ALLOWED["reframer"], FIELDS["reframer"]),
                    ref=ref, goal=g["id"], now=now)
    if not res.ok:
        return None, res
    actions = check("reframer", res.out, state)
    for a in actions:
        if a.get("type") == "reframe_question" and a.get("question") == q["id"]:
            return ReframeQuestion(key=f"{ref}:apply", question=q["id"], text=a["text"],
                                   options=a.get("options") or None, note=a.get("reason") or ""), res
    return None, res


def reframe_ask(turns: TurnRunner, registry, owner_name: str, g: dict, ask_cmd, *,
                ref: str, now: str, manager_reason: str = "", jobs: list | None = None):
    """Polish a Manager `Ask` command before presenting it to the owner; returns a new `Ask` or `ask_cmd`."""
    from dataclasses import replace
    q_dict = dict(ask_cmd.question or {})
    synthetic_q = {
        "id": "Q-draft",
        "state": "open",
        "tags": list(q_dict.get("tags") or ["manager"]),
        "text": q_dict.get("text") or "",
        "tried": q_dict.get("tried") or "",
        "options": list(q_dict.get("options") or []),
    }
    cmd, _ = run_reframe(turns, registry, owner_name, g, synthetic_q, ref=ref, now=now,
                         manager_reason=manager_reason, jobs=jobs)
    if cmd is None:
        return ask_cmd
    new_q = {**q_dict, "text": cmd.text, "allow_text": True}
    if cmd.options:
        orig_by_id = {o.get("id"): o.get("label") for o in synthetic_q["options"]
                      if isinstance(o, dict) and o.get("id")}
        enriched = []
        for o in cmd.options:
            item = dict(o)
            mt = item.get("maps_to")
            if mt and mt in orig_by_id and not item.get("maps_to_label"):
                item["maps_to_label"] = orig_by_id[mt]
            enriched.append(item)
        new_q["options"] = enriched
    return replace(ask_cmd, question=new_q)
