"""The triage agent (CONTRACTS § 13): one turn on something seen outside.

Called by an `AgentTurn{agent: "triage", goal}` whose goal's inputs describe what was seen:
either `subjects = [{target, text, …}]` or one subject from `permalink` / `url` / `ticket` plus
`text_excerpt` / `text`. Every outside text goes into the prompt as data.

- `silence` ends the goal (`done`).
- `draft_reply` becomes a `slack.reply` effect with policy `tap`: nothing is sent without his tap.
- `propose_goal` becomes a question with Start / Skip; `confirm_plan()` creates the goal only
  after his `start` tap, with `by: "you"` in `goal.created` (§ 13).
"""

from __future__ import annotations

from ..model import Ask, CreateGoal, RequestEffect, SetGoalState
from . import rules
from .check import State
from .turn import data

START, SKIP = "start", "skip"
TARGET_KEYS = ("target", "permalink", "url", "ticket")
TEXT_KEYS = ("text_excerpt", "text", "body", "title")


def subjects(inputs: dict) -> list:
    rows = inputs.get("subjects") if isinstance(inputs.get("subjects"), list) else [inputs]
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        target = next((str(r[k]) for k in TARGET_KEYS if r.get(k)), "")
        text = next((r[k] for k in TEXT_KEYS if r.get(k)), "")
        if target:
            out.append({"target": target, "kind": r.get("kind") or r.get("type"),
                        "channel": r.get("channel"), "text": data(r.get("source") or "outside text", text, 2500)})
    return out


def gather(store, registry, row: dict) -> tuple:
    body = row.get("body") or {}
    gid = body.get("goal") or row.get("goal")
    g = store.get_goal(gid) if gid else None
    intake = registry.intake() if registry is not None else []
    subs = subjects((g or {}).get("inputs") or {})
    state = State(agent="triage", goal=gid, goals={gid: g} if g else {},
                  intake_kinds={i["kind"] for i in intake}, targets={s["target"] for s in subs})
    ctx = {"reason": data("roci", body.get("reason"), 300), "subjects": subs,
           "intake": [{"kind": i["kind"], "describe": i.get("describe", "")} for i in intake]}
    rule_texts = rules.texts(store)
    if rule_texts:
        ctx["owner_rules"] = rule_texts
    return ctx, state, g


def commands(actions: list, row: dict, state: State) -> tuple:
    """`(commands, confirms)`. Pure."""
    key, gid = row["key"], state.goal
    cmds, confirms = [], []
    for i, a in enumerate(actions, 1):
        k = f"{key}:a{i}"
        t = a["type"]
        if t == "silence":
            cmds.append(SetGoalState(key=k, goal=gid, state="done", reason=f"triage: {a['reason']}"))
        elif t == "draft_reply":
            cmds.append(RequestEffect(key=k, goal=gid, kind="slack.reply", policy="tap",
                                      payload={"target": a["target"], "text": a["text"]}))
        elif t == "propose_goal":
            cmds.append(Ask(key=k, goal=gid, note="proposed goal", question={
                "text": f"Start {a['kind']}: {a['title']}?", "tried": a.get("reason") or "",
                "options": [{"id": START, "label": "Start"}, {"id": SKIP, "label": "Skip"}],
                "tags": ["approval", "propose"], "allow_text": False, "blocking": False}))
            confirms.append((k, {"do": "new_goal", "kind": a["kind"], "title": a["title"],
                                 "links": {"seen": next(iter(sorted(state.targets)), "")} if state.targets else {}}))
    return cmds, confirms


def confirm_plan(question: dict, record: dict, intake_kinds: set) -> list:
    """The goal to create once a proposal is answered `start`. Pure."""
    if question.get("state") != "answered" or question.get("option") != START:
        return []
    if record.get("kind") not in intake_kinds:
        return []
    return [CreateGoal(key=f"{question['id']}:start", kind=record["kind"], title=record["title"],
                       links=record.get("links") or {}, by="you")]
