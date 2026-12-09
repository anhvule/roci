"""The brief agent (CONTRACTS § 13): `text` only.

`gather(store, now)` builds the context of a daily brief (what waits on the owner, what finished
or failed, what was decided without him, in the last `hours`); `write()` runs one turn and
returns the checked text ("" when there is nothing to say). The core pack's `daily-brief`
workflow runs its own headless job; this is the same brief as an agent turn, for a caller that
wants text without a job.
"""

from __future__ import annotations

from .. import ids
from .check import ALLOWED, FIELDS, State, check
from .turn import build_prompt, data, load_core_prompt, pack_prompt_lines, schema, system_prompt


def gather(store, now: str, hours: float = 24) -> dict:
    since = ids.add_seconds(now, -hours * 3600)

    def recent(row):
        return (row.get("updated") or row.get("created") or "") >= since

    goals = store.list_goals()
    titles = {g["id"]: g.get("title") for g in goals}
    waiting = [{"question": q["id"], "goal": q.get("goal"), "text": data("question", q.get("text"), 300)}
               for q in store.list_questions(state="open", asked_of="you")]
    waiting += [{"effect": e["id"], "goal": e.get("goal"), "kind": e.get("kind")}
                for e in store.list_effects(state="waiting_tap")]
    finished = [{"goal": g["id"], "title": data("goal title", g.get("title"), 160), "state": g["state"]}
                for g in goals if g.get("state") in ("done", "dropped", "parked") and recent(g)]
    failed = [{"job": j["id"], "goal": j.get("goal"), "goal_title": data("goal title", titles.get(j.get("goal")), 160)}
              for j in store.list_jobs(state=["failed", "lost"]) if recent(j)]
    decided = []
    for e in store.events(type="manager.decided"):
        if (e.ts or "") >= since:
            decided.append({"goal": e.goal, "reason": data("manager", e.body.get("reason"), 300),
                            "actions": [a.get("type") for a in e.body.get("actions") or []]})
    for q in store.list_questions(state="answered"):
        if recent(q) and q.get("answered_by") not in ("you", None):
            decided.append({"question": q["id"], "goal": q.get("goal"), "by": q.get("answered_by"),
                            "answer": data("answer", q.get("answer"), 300)})
    return {"since": since, "waiting_on_you": waiting, "finished": finished, "failed": failed,
            "decided_without_you": decided[-20:]}


def run(turns, store, registry, owner_name: str, now: str, ref: str | None = None) -> tuple:
    """`(text, TurnResult)`; text is "" when the turn failed, was limited or had nothing to say."""
    ctx = gather(store, now)
    system = system_prompt(load_core_prompt("brief"), owner_name, pack_prompt_lines(registry, "brief"))
    res = turns.run("brief", system, build_prompt(ctx), schema(ALLOWED["brief"], FIELDS["brief"]),
                    ref=ref or f"brief:{now[:16]}",
                    now=now)
    if not res.ok:
        return "", res
    acts = check("brief", res.out, State(agent="brief"))
    return next((a["text"] for a in acts if a["type"] == "text"), ""), res


def write(turns, store, registry, owner_name: str, now: str) -> str:
    return run(turns, store, registry, owner_name, now)[0]
