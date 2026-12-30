"""Routing of the owner's `you.said` (CONTRACTS § 12), in order:

1. `reply_to` is a question waiting on him with `allow_text` -> `question.answered` with his text.
   A reply to an answered question gets a closed-card notice. A direct question about an
   approval's solution can be answered from its adapter description.
2. `reply_to` is any other Roci message -> `SendInput` to that message's job, his words unchanged
   with the `<owner> (via Roci): ` prefix. No agent. The session is recovered first: a live job's
   session is the runner's to recover (§ 11, every tick, before the queued input is typed at
   rest). A `failed` / `lost` job is not retried for him: a recovery keeps the attempt and only
   the workflow or the manager starts a new one (§ 11), so his words go to the front door with
   the job's state as `replied_to`. So do his words to a `ready` job of a worker with
   `live = false` (not a target; `replied_to.not_a_target` holds why). A job that is finished
   for good gets a reply saying nothing was sent.
3. A `/command` -> code. Telegram's commands are T5's code (Telegram never stores them as
   `you.said`); this module answers the same commands for the other channels and replies to an
   unknown one on any channel.
4. Otherwise one front door turn (`frontdoor.py`).

Prompt any goal (`roci.talk`): a reply to a goal or job message that no active job takes (a
finished job, a parked or finished goal, a goal with no job) becomes `goal_message`: the goal's
talk plan decides where the words go, and the reply is the plan's text. A failed or lost job
still goes to the front door, and a goal step waiting for his words still takes them. A goal whose workflow
has `[said]` gets every reply about it, also when it is over, unless a question takes it as its answer. With no
`reply_to`, the code patterns `tell G-9 to <words>`, `ask G-9 <words>`, `G-9: <words>` (a goal
message with `<words>`) and `open G-9` (`goal_open`) reach the goal with no agent turn.

`reply_to` is a `G-`/`J-`/`Q-`/`E-` id, or a `tg_sent` row: `tg:<id>` or a bare row id.
`gather()` reads the store; `decide()` is pure.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .. import asks, ids
from ..engine.talk import hears
from ..model import GOAL_ACTIVE, GOAL_FINAL, JOB_ACTIVE, Event
from ..telegram.render import HELP, solution_brief
from .check import live_job
from .turn import data

COMMANDS = ("now", "goals", "pause", "resume", "stop", "help")
ENDED = ("failed", "lost")
_SOLUTION_ASK = re.compile(
    r"(?:but )?(?:what is|what's|what’s) (?:the |your )?(?:proposed )?(?:solution|fix)[?.! ]*"
    r"|(?:solution|fix)\?[ ]*", re.I)


@dataclass
class Facts:
    ref: str | None = None
    question: dict | None = None
    job: dict | None = None
    goal: dict | None = None
    goal_takes_said: bool = False
    goal_hears: bool = False      # its workflow takes every message to the goal (`[said]`), in any state
    live_workers: set | None = None
    said: dict | None = None      # what the message he replied to or quoted says (data, for the front door)


@dataclass
class Route:
    kind: str                     # answer | send | refuse | workflow | command | frontdoor | reply | goal_message | goal_open
    question: str | None = None
    job: str | None = None
    reason: str = ""
    replied_to: dict | None = None
    goal: str | None = None       # goal_message / goal_open: the goal
    text: str | None = None       # goal_message: his words to it (unchanged)


def resolve_reply_to(store, reply_to) -> str | None:
    """The id a reply points at, or None."""
    if reply_to in (None, ""):
        return None
    if isinstance(reply_to, str) and any(ids.is_id(reply_to, p) for p in "GJQE"):
        return reply_to
    raw = str(reply_to)
    raw = raw[3:] if raw.startswith("tg:") else raw
    if not raw.isdigit():
        return None
    with store._lock:
        r = store.conn.execute("SELECT ref FROM tg_sent WHERE id = ?", (int(raw),)).fetchone()
    ref = r[0] if r else None
    return ref if isinstance(ref, str) and any(ids.is_id(ref, p) for p in "GJQE") else None


def trace_reply(store, ref: str | None, hops: int = 5) -> str | None:
    """A Roci chat reply (`E-n`, kind `reply`) belongs to no goal or job; it answers one of his
    messages. Follow it back to the message he replied to there, so a reply to a reply still
    reaches the card the thread started on. Returns `ref` when there is nothing to follow."""
    for _ in range(hops):
        if not (isinstance(ref, str) and ids.is_id(ref, "E")):
            return ref
        e = store.get_effect(ref) or {}
        p = e.get("payload") or {}
        if e.get("goal") or e.get("job") or p.get("kind") != "reply" or not isinstance(p.get("reply_to"), int):
            return ref
        said = store.get_event(p["reply_to"])
        if said is None or said.type != "you.said":
            return ref
        nxt = resolve_reply_to(store, said.body.get("reply_to"))
        if nxt is None:
            return ref
        ref = nxt
    return ref


def approval_solution(store, said: Event, describe) -> str | None:
    """A direct question about a proposed fix can use the approval's saved solution."""
    if describe is None or not _SOLUTION_ASK.fullmatch(str(said.body.get("text") or "").strip()):
        return None
    ref = trace_reply(store, resolve_reply_to(store, said.body.get("reply_to")))
    if not ref or not ids.is_id(ref, "E"):
        return None
    effect = store.get_effect(ref)
    if effect and effect.get("policy") == "tap":
        d = describe(effect)
        brief = solution_brief(d.get("solution"))
        if brief and not d.get("broken"):
            return f"Solution: {brief}"
    return None


def replied_said(store, ref: str | None, body: dict) -> dict:
    """What he pointed at, as prompt data: Roci's own words when `ref` is a Roci chat message
    (`E-n`), and his words that message answered (they often hold the link); the part he quoted
    and the text of an untracked message he replied to. Empty when there is nothing."""
    out = {}
    if isinstance(ref, str) and ids.is_id(ref, "E"):
        p = (store.get_effect(ref) or {}).get("payload") or {}
        if p.get("text"):
            out["roci_said"] = data("roci message", p["text"], 2500)
        if p.get("kind") == "reply" and isinstance(p.get("reply_to"), int):
            ev = store.get_event(p["reply_to"])
            if ev is not None and ev.type == "you.said" and ev.body.get("text"):
                out["answering_owner"] = data("owner message", ev.body["text"], 1000)
    if body.get("quote"):
        out["quote"] = data("quoted part", body["quote"], 1500)
    if body.get("replied_text"):
        out["replied_text"] = data("replied message", body["replied_text"], 1500)
    return out


def _goal_takes_said(registry, goal: dict | None) -> bool:
    if goal is None or registry is None:
        return False
    wf = registry.workflow(goal.get("workflow"))
    step = wf.step(goal.get("step")) if wf else None
    return bool(step) and step.type == "wait" and "you.said" in (step.for_ or [])


def gather(store, registry, said: Event) -> Facts:
    first = resolve_reply_to(store, said.body.get("reply_to"))
    f = Facts(ref=trace_reply(store, first))
    f.said = replied_said(store, first, said.body) or None
    if registry is not None:
        from .frontdoor import live_workers
        f.live_workers = live_workers(registry)
    ref = f.ref
    if ref is None:
        return f
    if ids.is_id(ref, "Q"):
        f.question = store.get_question(ref)
        if f.question and f.question.get("job"):
            f.job = store.get_job(f.question["job"])
        gid = (f.question or {}).get("goal")
    elif ids.is_id(ref, "J"):
        f.job = store.get_job(ref)
        gid = (f.job or {}).get("goal")
    elif ids.is_id(ref, "E"):
        e = store.get_effect(ref)
        if e and e.get("job"):
            f.job = store.get_job(e["job"])
        gid = (e or {}).get("goal")
    else:
        gid = ref
        live = store.list_jobs(goal=ref, state=list(JOB_ACTIVE))
        if _goal_takes_said(registry, store.get_goal(ref)):
            # the goal's step waits for his words: a talk job never takes them from it
            live = [j for j in live if j.get("mode") != "talk"]
        f.job = live[-1] if live else None
    if f.job and not gid:
        gid = f.job.get("goal")
    f.goal = store.get_goal(gid) if gid else None
    f.goal_takes_said = _goal_takes_said(registry, f.goal)
    f.goal_hears = bool(f.goal and hears(store, registry, f.goal["id"]))
    return f


_GOAL = r"(G-[1-9][0-9]*)"
TALK_PATTERNS = (
    ("open", re.compile(rf"^open\s+{_GOAL}\s*[.!]?$", re.I)),
    ("message", re.compile(rf"^tell\s+{_GOAL}\s+to\s+(.+)$", re.I | re.S)),
    ("message", re.compile(rf"^ask\s+{_GOAL}[\s,:]+(.+)$", re.I | re.S)),
    ("message", re.compile(rf"^{_GOAL}\s*:\s*(.+)$", re.I | re.S)),
)


def talk_pattern(text: str):
    """`(reason, goal id, words or None)` for `tell G-9 to …`, `ask G-9 …`, `G-9: …` and `open G-9`;
    None for anything else. Pure."""
    t = str(text or "").strip()
    for reason, rx in TALK_PATTERNS:
        m = rx.match(t)
        if m:
            words = m.group(2).strip() if reason == "message" else None
            if reason == "message" and not words:
                return None
            return reason, m.group(1).upper(), words
    return None


def decide(body: dict, f: Facts) -> Route:
    """Where one `you.said` goes. Pure.

    Beyond § 12: a reply to a goal (`G-`) or job (`J-`) message of a goal that is not over, that no
    active job takes, goes to the goal's talk plan (`goal_message`; a failed or lost job still goes
    to the front door; `Q-` / `E-` replies keep the old routes), and the code
    patterns `tell G-9 to …` / `ask G-9 …` / `G-9: …` / `open G-9` reach a goal with no agent."""
    text = str(body.get("text") or "").strip()
    if f.ref is None:
        hit = talk_pattern(text)
        if hit is not None:
            reason, gid, words = hit
            return Route("goal_open" if reason == "open" else "goal_message", goal=gid, text=words,
                         reason=reason)
    if f.ref is not None:
        q = f.question
        if q and q.get("state") == "answered":
            return Route("refuse", reason=f"{q['id']} is already answered")
        if q and q.get("state") == "open" and q.get("questions"):
            return Route("refuse", reason=f"{q['id']} has {asks.count(q['questions'])}, answered in its form on the board")
        if q and q.get("state") == "open" and q.get("asked_of") == "you" and q.get("allow_text"):
            return Route("answer", question=q["id"])
        if f.goal_hears and not text.startswith("/"):
            return Route("goal_message", goal=f.goal["id"], text=str(body.get("text") or ""))
        if f.goal_hears:
            return Route("command")
        # only a reply to a goal or job message, of a goal not over, becomes a talk message
        talkable = (f.goal is not None and f.goal.get("state") not in GOAL_FINAL and not text.startswith("/")
                    and isinstance(f.ref, str) and (ids.is_id(f.ref, "G") or ids.is_id(f.ref, "J")))
        j = f.job
        if j is not None:
            goal_ok = f.goal is None or f.goal.get("state") in GOAL_ACTIVE
            idle = live_job(j, {}, f.live_workers) if j.get("state") == "ready" else None
            if idle and goal_ok and not text.startswith("/"):
                # No session will pick the job up, so it is no target (§ 12); the front door
                # tells him why, or reads his words as something else.
                replied = {"ref": f.ref, "job": j["id"], "job_state": j.get("state"), "not_a_target": idle,
                           **(f.said or {})}
                if f.goal:
                    replied.update(goal=f.goal["id"], goal_state=f.goal.get("state"),
                                   goal_step=f.goal.get("step"))
                return Route("frontdoor", job=j["id"], replied_to=replied, reason=idle)
            if j.get("state") in JOB_ACTIVE and goal_ok and not idle:
                return Route("send", job=j["id"])
            if j.get("state") in ENDED and goal_ok and not text.startswith("/"):
                # Recovery keeps the attempt (§ 11); only the workflow's `on.failed` / `on.lost` or
                # the manager starts a new one. His words go to the front door with the job's state.
                r = j.get("result") or {}
                replied = {"ref": f.ref, "job": j["id"], "job_state": j.get("state"),
                           "result": data("worker result", r.get("summary"), 600) if r else None,
                           **(f.said or {})}
                if f.goal:
                    replied.update(goal=f.goal["id"], goal_state=f.goal.get("state"),
                                   goal_step=f.goal.get("step"))
                return Route("frontdoor", job=j["id"], replied_to=replied)
            if talkable and not idle:
                # a finished job, or a goal that is parked or over: the goal's talk plan decides
                # (its open session, a resumed or fresh one, or a plain refusal)
                return Route("goal_message", goal=f.goal["id"], job=j["id"], text=str(body.get("text") or ""))
            why = (f"{j['id']} is {j.get('state')}" if j.get("state") not in JOB_ACTIVE
                   else idle if goal_ok else f"its goal {f.goal['id']} is {f.goal.get('state')}")
            return Route("refuse", job=j["id"], reason=why)
        if f.goal_takes_said:
            return Route("workflow", reason=f"{f.goal['id']} is waiting for your words")
        if talkable:
            return Route("goal_message", goal=f.goal["id"], text=str(body.get("text") or ""))
        replied = {"ref": f.ref, **(f.said or {})}
        if f.goal:
            replied.update(goal=f.goal["id"], goal_state=f.goal.get("state"), goal_step=f.goal.get("step"))
        if not text.startswith("/"):
            return Route("frontdoor", replied_to=replied)
    if text.startswith("/"):
        return Route("command")
    return Route("frontdoor", replied_to=f.said) if f.said else Route("frontdoor")


@dataclass
class CommandResult:
    """`events` to append as the owner; `reply` to send back once they are stored; `show` names a
    view the caller renders from the store (`now` or `goals`)."""

    events: list
    reply: str | None = None
    show: str | None = None


def run_command(text: str, via: str, *, owner_actor: str, key: str) -> CommandResult:
    """What a `/command` does. Telegram's known commands are T5's, so they do nothing here. Pure."""
    parts = text.strip()[1:].split()
    name, args = (parts[0].split("@", 1)[0].lower() if parts else ""), parts[1:]
    if name not in COMMANDS:
        return CommandResult([], f"Unknown command /{name}.\n\n{HELP}")
    if via == "telegram":
        return CommandResult([])

    def ev(type_, body, **refs):
        return Event(type_, {**body, "via": via}, source=via if via in ("cli", "board") else "core",
                     actor=owner_actor, key=key, **refs)

    if name in ("now", "goals"):
        return CommandResult([], show=name)
    if name == "help":
        return CommandResult([], HELP)
    if name in ("pause", "resume"):
        scope = args[0] if args else None
        if scope and ids.is_id(scope.upper()):
            scope = scope.upper()
        return CommandResult([ev("core.paused" if name == "pause" else "core.resumed",
                                 {"scope": scope} if scope else {})],
                             f"{'Paused' if name == 'pause' else 'Resumed'} {scope or 'all'}.")
    gid = args[0].upper() if args else ""
    if not ids.is_id(gid, "G"):
        return CommandResult([], "Usage: /stop G-<n>")
    return CommandResult([ev("goal.state", {"state": "dropped", "reason": "stopped by the owner"}, goal=gid)],
                         f"Stopped {gid}.")
