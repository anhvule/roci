"""The front door agent (CONTRACTS § 12 step 4, § 13): context for one free-text message from
the owner, and the plan its checked actions become.

- `new_goal` starts at once (D7: his own words are the instruction), words = his message.
- `send_to_job` never sends: it asks him once "Send to <terminal title>?" (tags `approval`,
  `route`) and `confirm_plan()` sends his unchanged message, prefixed `<owner> (via Roci): `,
  only after his `send` tap. The check carries `holds_goal: false`, so it does not make the
  job's goal `waiting_you`. A check whose job or goal ends before he taps is withdrawn
  (`withdraw()`: `question.withdrawn{reason}`, not an answer), so it stops waiting on him.
- A `ready` job of a worker with `live = false` is never a target (§ 12).
- `answer_question` answers with his own words, as him; with `option`, it also picks one of the
  question's buttons (the only way to answer a question that takes no text). A reply to an open
  question that the turn does not answer gets a reply saying it is still open.
- `reply` and every refusal go back to him with `telegram.send`.
- `propose_rule` asks "Add this standing rule?" (Add rule / No); `rules.confirm_events()` stores
  it only after his Add tap. Every turn sees the current rules as `owner_rules`.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from .. import ids
from ..model import (GOAL_ACTIVE, GOAL_FINAL, JOB_ACTIVE, Ask, CreateGoal, Event, MessageGoal,  # noqa: F401 — GOAL_ACTIVE: outside packs may import it from here
                     RequestEffect, RetryJob, SendInput)
from . import rules
from .check import State, live_job
from .turn import data

CONFIRM_KV = "agents:confirm:"
_log = logging.getLogger("roci.agents")
SEND, SKIP = "send", "skip"


def prefixed(owner_name: str, text: str) -> str:
    return f"{owner_name} (via Roci): {text}"


def job_title(store, job: dict) -> str:
    s = store.session_for_job(job["id"])
    if s and (s.get("title") or s.get("terminal_name")):
        return s.get("title") or s.get("terminal_name")
    g = store.get_goal(job["goal"]) if job.get("goal") else None
    base = (g or {}).get("title") or job["goal"]
    return f"{base} / {job.get('step')} ({job['id']})"


def live_workers(registry) -> set | None:
    """Names of the workers with `live = true`; None without a registry (nothing to check)."""
    if registry is None:
        return None
    live = {n for n, w in (getattr(registry, "workers", None) or {}).items() if getattr(w, "live", False)}
    # a job recorded under a worker's older name (`aliases`) is live when that worker is
    return live | {a for a, n in (getattr(registry, "aliases", None) or {}).items() if n in live}


def _goal_worker(store, registry, g: dict) -> str | None:
    gid = g["id"]
    all_jobs = store.list_jobs(goal=gid)
    non_clean = [j for j in all_jobs if j.get("mode") not in ("cleanup", "talk")] or all_jobs
    if non_clean and non_clean[-1].get("worker"):
        return non_clean[-1]["worker"]
    w = (g.get("inputs") or {}).get("worker")
    if isinstance(w, str) and w:
        return w
    if registry is not None and g.get("workflow"):
        fn = getattr(registry.hooks_for(g["workflow"]), "route", None)
        if callable(fn):
            try:
                routed = fn(store.goal_view(gid))
            except Exception as e:      # normal while the hook cannot decide for this goal yet
                _log.debug("route hook gave no worker for %s: %s: %s", gid, type(e).__name__, e)
                routed = None
            if isinstance(routed, str) and routed:
                return routed
    return None


def gather(store, registry, said: Event, replied_to: dict | None = None) -> tuple:
    """`(context, State)` for a front door turn on one `you.said`."""
    intake = registry.intake() if registry is not None else []
    active_jobs = store.list_jobs(state=list(JOB_ACTIVE))
    goals = {g["id"]: g for g in store.active_goals() + store.list_goals(state="parked")}
    for j in active_jobs:
        if j["goal"] not in goals:
            g = store.get_goal(j["goal"])
            if g:
                goals[g["id"]] = g
    jobs_by_id = {j["id"]: j for j in active_jobs}
    for j in store.list_jobs(state=["failed", "lost"]):
        if j.get("goal") in goals:
            jobs_by_id[j["id"]] = j
    workers = live_workers(registry)
    editable = ({wf.name for wf in (getattr(registry, "workflows", None) or {}).values()
                 if getattr(wf, "allow_edit_words", False)}
                if registry is not None else None)
    am_wfs = ({wf.name for wf in (getattr(registry, "workflows", None) or {}).values()
               if getattr(wf, "allow_auto_merge", False)}
              if registry is not None else None)
    if registry is not None:
        am_base = {n for n, w in (getattr(registry, "workers", None) or {}).items()
                   if getattr(w, "allow_auto_merge", False)}
        am_workers = am_base | {a for a, n in (getattr(registry, "aliases", None) or {}).items() if n in am_base}
    else:
        am_workers = None
    goal_workers = {gid: w for gid, g in goals.items() if (w := _goal_worker(store, registry, g))}
    live = [j for j in active_jobs if live_job(j, goals, workers) is None]
    retryable = [j for j in jobs_by_id.values()
                 if j.get("state") in ("failed", "lost", "waiting") and j.get("goal") in goals]
    qs = store.list_questions(state="open", asked_of="you")
    state = State(agent="frontdoor", intake_kinds={i["kind"] for i in intake},
                  jobs=jobs_by_id, goals=goals, questions={q["id"]: q for q in qs},
                  live_workers=workers, editable_workflows=editable,
                  auto_merge_workflows=am_wfs, auto_merge_workers=am_workers, goal_workers=goal_workers)

    def goal_row(g: dict) -> dict:
        row = {"id": g["id"], "kind": g.get("kind"), "state": g.get("state"), "step": g.get("step"),
               "title": data("goal title", g.get("title"), 160)}
        if g.get("parent"):
            row["parent"] = g["parent"]
        if editable and g.get("workflow") in editable:
            row["editable"] = True
        w = goal_workers.get(g["id"])
        if w:
            row["worker"] = w
        can_am = bool(am_wfs and g.get("workflow") in am_wfs
                      and (not w or (am_workers is not None and w in am_workers)))
        if can_am:
            row["can_auto_merge"] = True
            explicit = (g.get("inputs") or {}).get("auto_merge")
            if isinstance(explicit, bool):
                row["auto_merge"] = explicit
        return row

    ctx = {
        "via": said.body.get("via"),
        "intake": [{"kind": i["kind"], "describe": i.get("describe", ""), "pack": i.get("pack")} for i in intake],
        "jobs": [{"id": j["id"], "title": data("terminal title", job_title(store, j), 120),
                  "worker": j.get("worker"), "goal": j["goal"], "step": j.get("step"), "state": j.get("state"),
                  "progress": data("worker progress", j.get("progress"), 300)} for j in live[-30:]],
        "questions": [{"id": q["id"], "goal": q.get("goal"), "job": q.get("job"), "tags": q.get("tags") or [],
                       "allow_text": bool(q.get("allow_text")), "text": data("worker question", q.get("text"), 600),
                       "options": [o.get("id") for o in q.get("options") or [] if isinstance(o, dict)]}
                      for q in qs[-20:]],
        "goals": [goal_row(g) for g in list(goals.values())[-60:] if g.get("state") not in GOAL_FINAL],
    }
    if retryable:
        ctx["retryable_jobs"] = [
            {"id": j["id"], "goal": j["goal"], "step": j.get("step"), "worker": j.get("worker"),
             "state": j.get("state"), "progress": data("worker progress", j.get("progress"), 200)}
            for j in retryable[-20:]
        ]
    now_ts = said.ts or ids.utc_now()
    chat_cutoff = ids.add_seconds(now_ts, -7200)
    chat_items = []
    owner_turns = 0
    for ev in store.events(type=["you.said", "effect.requested"], before=said.seq, limit=40, desc=True):
        if ev.rejected:
            continue
        if ev.ts and ev.ts < chat_cutoff:
            break
        if ev.type == "you.said":
            if owner_turns >= 5:
                continue
            txt = str((ev.body or {}).get("text") or "").strip()
            if not txt:
                continue
            row = {"role": "owner", "ts": ev.ts, "text": data("owner message", txt, 400)}
            if (ev.body or {}).get("reply_to"):
                row["reply_to"] = ev.body["reply_to"]
            chat_items.append(row)
            owner_turns += 1
        elif ev.type == "effect.requested":
            b = ev.body or {}
            if b.get("kind") != "telegram.send":
                continue
            p = b.get("payload") or {}
            if p.get("kind") != "reply" or not str(p.get("text") or "").strip():
                continue
            chat_items.append({"role": "roci", "ts": ev.ts, "text": data("roci reply", p["text"], 400)})
        if len(chat_items) >= 10:
            break
    if chat_items:
        ctx["recent_chat"] = list(reversed(chat_items))
    goals_cutoff = ids.add_seconds(now_ts, -48 * 3600)
    finished = store.list_goals(state=list(GOAL_FINAL), since=goals_cutoff)
    if finished:
        finished.sort(key=lambda g: g.get("updated") or "", reverse=True)
        ctx["recent_goals"] = [
            {"id": g["id"], "kind": g.get("kind"), "state": g.get("state"),
             "title": data("goal title", g.get("title"), 160),
             "links": {k: str(v) for k, v in (g.get("links") or {}).items() if v}}
            for g in finished[:15]
        ]
    rule_texts = rules.texts(store)
    if rule_texts:
        ctx["owner_rules"] = rule_texts
    if replied_to:
        ctx["replied_to"] = replied_to
    return ctx, state


@dataclass
class Plan:
    """What a set of checked actions becomes. `events` are appended as the owner (answers);
    `commands` go through `engine.apply`; `confirms` are `(Ask key, record)` to keep in kv."""

    events: list = field(default_factory=list)
    commands: list = field(default_factory=list)
    confirms: list = field(default_factory=list)
    replies: list = field(default_factory=list)
    event_reply_keys: dict = field(default_factory=dict)


def reply_effect(key: str, text: str, ref=None) -> RequestEffect:
    return RequestEffect(key=key, goal=None, kind="telegram.send",
                         payload={"kind": "reply", "text": text, "reply_to": ref})


def _explicit_target_match(text: str, job: dict, goal: dict | None) -> bool:
    """True when the owner's message explicitly names this job's id, its goal id, or its ticket link."""
    if not text:
        return False
    tokens = [job.get("id"), job.get("goal")]
    ticket = ((goal or {}).get("links") or {}).get("ticket")
    if isinstance(ticket, str) and ticket.strip():
        tokens.append(ticket.strip())
    for tok in tokens:
        if not isinstance(tok, str) or not tok:
            continue
        if re.search(rf"(?<![A-Za-z0-9_-]){re.escape(tok)}(?![A-Za-z0-9_-])", text, re.I):
            return True
    return False


def plan(actions: list, said: Event, state: State, *, owner_actor: str, owner_name: str,
         titles: dict, replied_to: dict | None = None) -> Plan:
    """Checked front door actions -> Plan. `titles` maps a job id to its terminal title. When he
    replied to a job that is not a target and the agent sent no reply, the reason goes back to
    him anyway. Pure."""
    text = str(said.body.get("text") or "")
    via = said.body.get("via") or "telegram"
    base = f"said:{said.seq}"
    p = Plan()
    notes = []

    def add_reply(msg: str, event_key: str | None = None) -> None:
        p.replies.append(msg)
        if event_key is not None:
            p.event_reply_keys[event_key] = f"{base}:reply:{len(p.replies)}"

    for i, a in enumerate(actions, 1):
        t = a["type"]
        if t == "new_goal":
            p.commands.append(CreateGoal(key=f"{base}:goal:{i}", kind=a["kind"], title=a["title"],
                                         inputs=a["inputs"], links=a["links"], words=text))
        elif t == "send_to_job":
            job = state.jobs[a["job"]]
            goal = state.goals.get(job.get("goal"))
            if _explicit_target_match(text, job, goal):
                p.commands.append(SendInput(key=f"{base}:send:{i}", job=a["job"],
                                            text=prefixed(owner_name, text), sender=owner_actor))
                add_reply(f"Sent to {titles.get(a['job']) or a['job']}.")
            else:
                p.commands.append(confirm_ask(f"{base}:confirm:{i}", job, titles.get(a["job"]) or a["job"], text))
                p.confirms.append((f"{base}:confirm:{i}", {"do": "send", "job": a["job"],
                                                           "text": prefixed(owner_name, text), "said": said.seq,
                                                           "sender": owner_actor}))
        elif t == "answer_question":
            body = {"answer": text, "by": "you", "source": via}
            if a.get("option"):
                body["option"] = a["option"]
            p.events.append(Event("question.answered", body,
                                  source="core", actor=owner_actor, question=a["question"],
                                  key=f"{base}:answer:{i}"))
        elif t == "set_inputs":
            ekey = f"{base}:inputs:{i}"
            p.events.append(Event("goal.inputs", {"set": a["set"]}, source="core",
                                  actor=owner_actor, goal=a["goal"], key=ekey))
            if set(a["set"]) == {"auto_merge"} and isinstance(a["set"].get("auto_merge"), bool):
                add_reply(f"{a['goal']}: auto-merge {'enabled' if a['set']['auto_merge'] else 'disabled'}.", ekey)
            else:
                shown = ", ".join(f"{k}={v}" if v is not None else f"{k} removed" for k, v in a["set"].items())
                add_reply(f"{a['goal']}: {shown}. It applies to the next job it starts, or a retry; "
                          "a running job keeps its own.", ekey)
        elif t == "update_words":
            ekey = f"{base}:words:{i}"
            p.events.append(Event("goal.words", {"words": a["words"]}, source="core",
                                  actor=owner_actor, goal=a["goal"], key=ekey))
            add_reply(f"Updated {a['goal']}'s message.", ekey)
        elif t == "message_goal":
            p.commands.append(MessageGoal(key=f"{base}:msg:{i}", goal=a["goal"],
                                          text=prefixed(owner_name, a["text"]), sender=owner_actor))
            add_reply(f"Sent to {a['goal']}.")
        elif t == "retry_job":
            p.commands.append(RetryJob(key=f"{base}:retry:{i}", job=a["job"]))
            j = state.jobs.get(a["job"]) or {}
            g = state.goals.get(j.get("goal"))
            if g and g.get("state") == "parked":
                p.events.append(Event("goal.state", {"state": "open",
                                                     "reason": a["reason"] or "reopened for retry by the owner"},
                                      source="core", actor=owner_actor, goal=g["id"], key=f"{base}:retry-open:{i}"))
            add_reply(f"Retrying {a['job']}.")
        elif t == "stop_goal":
            ekey = f"{base}:stop:{i}"
            p.events.append(Event("goal.state", {"state": "dropped",
                                                 "reason": a["reason"] or "stopped by the owner"},
                                  source="core", actor=owner_actor, goal=a["goal"], key=ekey))
            add_reply(f"Stopped {a['goal']}.", ekey)
        elif t == "pause_goal":
            scope = a["goal"]
            ekey = f"{base}:pause:{i}"
            body = {"scope": scope} if scope and scope != "all" else {}
            p.events.append(Event("core.paused", body, source="core", actor=owner_actor, key=ekey))
            add_reply(f"Paused {scope or 'all'}.", ekey)
        elif t == "resume_goal":
            scope = a["goal"]
            ekey = f"{base}:resume:{i}"
            body = {"scope": scope} if scope and scope != "all" else {}
            p.events.append(Event("core.resumed", body, source="core", actor=owner_actor, key=ekey))
            if scope and scope != "all" and (state.goals.get(scope) or {}).get("state") == "parked":
                p.events.append(Event("goal.state", {"state": "open",
                                                     "reason": a["reason"] or "resumed by the owner"},
                                      source="core", actor=owner_actor, goal=scope, key=f"{base}:resume-open:{i}"))
            add_reply(f"Resumed {scope or 'all'}.", ekey)
        elif t == "reopen_goal":
            ekey = f"{base}:reopen:{i}"
            p.events.append(Event("goal.state", {"state": "open",
                                                 "reason": a["reason"] or "reopened by the owner"},
                                  source="core", actor=owner_actor, goal=a["goal"], key=ekey))
            add_reply(f"Reopened {a['goal']}.", ekey)
        elif t == "reply":
            add_reply(a["text"])
        elif t == "propose_rule":
            p.commands.append(rules.propose(f"{base}:rule:{i}", a["text"]))
            p.confirms.append((f"{base}:rule:{i}", {"do": rules.CONFIRM, "text": a["text"], "said": said.seq}))
        elif t == "note":
            notes.append(a["text"])
    if notes:
        add_reply("I did not do part of that: " + "; ".join(notes))
    # A reply to an open question that the turn acted on but did not answer leaves the question
    # (and its goal) waiting on him forever; say so instead of staying silent.
    ref = (replied_to or {}).get("ref")
    if (isinstance(ref, str) and ref in state.questions
            and not any(a["type"] == "answer_question" and a.get("question") == ref for a in actions)):
        add_reply(f"{ref} is still open: your message did not answer it. Tap a button on it.")
    why = (replied_to or {}).get("not_a_target")
    if why and not p.replies:
        add_reply(f"Nothing was sent: {why}.")
    for i, r in enumerate(p.replies, 1):
        p.commands.append(reply_effect(f"{base}:reply:{i}", r, said.seq))
    return p


def confirm_ask(key: str, job: dict, title: str, text: str) -> Ask:
    """The one-tap target check: "Send to <terminal title>?" with Send / Skip."""
    shown = text if len(text) <= 500 else text[:499] + "…"
    return Ask(key=key, goal=job["goal"], note="target check", question={
        "text": f"Send to {title}?", "tried": f"Your message: {shown}",
        "options": [{"id": SEND, "label": "Send"}, {"id": SKIP, "label": "Skip"}],
        "tags": ["approval", "route"], "allow_text": False, "blocking": False, "holds_goal": False})


def withdraw(question: dict, record: dict, job: dict | None, goals: dict, now: str,
             workers: set | None = None) -> Event | None:
    """`question.withdrawn{reason}` for a target check that is still open once its job is no
    longer a target, so it stops waiting on the owner. Pure."""
    if question.get("state") != "open" or record.get("do") != "send":
        return None
    why = live_job(job, goals, workers)
    if not why:
        return None
    return Event("question.withdrawn", {"reason": why}, source="core", actor="core",
                 question=question["id"], goal=question.get("goal"), key=f"{question['id']}:withdrawn", ts=now)


def confirm_plan(question: dict, record: dict, job: dict | None, goals: dict,
                 workers: set | None = None) -> tuple:
    """`(commands, reply or None)` once the target check is answered. Pure. Only `send` sends,
    and only to a job that is still a target."""
    if question.get("state") != "answered":
        return [], None
    if question.get("option") != SEND:
        return [], None
    why = live_job(job, goals, workers)
    if why:
        return [], f"Nothing was sent: {why}."
    return [SendInput(key=f"{question['id']}:send", job=job["id"], text=record["text"],
                      sender=record.get("sender") or "you")], None
