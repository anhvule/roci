"""Sleeping sessions: a goal that waits on the outside world gives its terminal back. Pure.

A worker opts in with a `[sleep]` table (no table: its sessions never sleep):

    [sleep]
    after_min = 10            # at rest this long, with nothing pending -> the terminal closes
    wake = "fresh"            # fresh: a new agent typed the worker's `resume` command (the run
                              #        folder is the memory); resume: the old agent session by id
    while_waiting = ["parent"]  # an active job parked in `job.waiting` with one of these `on`
                              # values may sleep too (default: none; `you` / `question` never)

`due(...)` picks the one session of a goal that may sleep now:

- the goal is `open` (not `waiting_you`, `parked` or final);
- no question of the goal is open, and no queued input of any of its jobs is unsent;
- its newest agent session (run and talk jobs, a terminal backend) is open and at rest, and its
  job is `done`, or `waiting` on a value its worker's `while_waiting` lists;
- no other job of the goal is active;
- nothing happened in that session for `after_min` minutes (`last_activity`).

The core appends `session.slept{session, job, wake}`; the runner that owns the terminal closes it
(`session.closed`, reason `sleep`) or, when the agent turned busy, cancels with
`session.woke{session, reason}`. A session is asleep while its newest slept/woke marker is
`session.slept` (`asleep_ids`). The keep pass leaves an asleep goal alone; the next words for it
wake it: a `done` job through a talk job (`roci.talk.plan`), an active job by the runner reopening
the same session row (`session.woke{reopen: true}`) in a new terminal.
"""

from __future__ import annotations

from . import ids

SLEPT, WOKE = "session.slept", "session.woke"
AT_REST = ("idle", "done")
NEVER_WAIT_ON = ("you", "question")
WAKES = ("fresh", "resume")


def config(worker) -> dict | None:
    """A worker's `[sleep]` table, checked, or None (no table, `after_min` missing or not > 0)."""
    raw = (getattr(worker, "raw", None) or {}) if not isinstance(worker, dict) else worker
    t = raw.get("sleep")
    if not isinstance(t, dict):
        return None
    after = t.get("after_min")
    if not isinstance(after, (int, float)) or isinstance(after, bool) or after <= 0:
        return None
    wake = t.get("wake", "fresh")
    wake = wake if wake in WAKES else "fresh"
    waits = t.get("while_waiting") or []
    waits = [str(w) for w in waits if isinstance(w, str) and w not in NEVER_WAIT_ON] \
        if isinstance(waits, list) else []
    out = {"after_min": float(after), "wake": wake, "while_waiting": waits}
    max_ctx = t.get("max_context_tokens")
    if wake == "fresh" and isinstance(max_ctx, (int, float)) and not isinstance(max_ctx, bool) and max_ctx > 0:
        out["max_context_tokens"] = int(max_ctx)
    return out


def asleep_ids(events) -> set:
    """Session ids whose newest slept/woke marker is `session.slept` (events oldest first; event
    objects or dicts)."""
    out = set()
    for e in events:
        t = getattr(e, "type", None) or (e.get("type") if isinstance(e, dict) else None)
        b = getattr(e, "body", None) if not isinstance(e, dict) else e.get("body")
        b = b or {}
        if getattr(e, "rejected", None) or b.get("_rejected"):
            continue
        sid = b.get("session")
        if not sid:
            continue
        if t == SLEPT:
            out.add(sid)
        elif t == WOKE:
            out.discard(sid)
    return out


def last_activity(events, session_id: str | None = None) -> str:
    """The time of the last activity in a job's events (oldest first): a start, a resume, a wake,
    a result, input queued or typed, a status whose turn moved or that is not at rest. Pure."""
    last, turn = "", None
    for e in events:
        t = getattr(e, "type", None) or (e.get("type") if isinstance(e, dict) else None)
        b = (getattr(e, "body", None) if not isinstance(e, dict) else e.get("body")) or {}
        ts = getattr(e, "ts", None) if not isinstance(e, dict) else e.get("ts")
        if session_id and b.get("session") not in (None, session_id) and t.startswith("session."):
            continue
        if t in ("job.result", "job.started", "job.resumed", "job.waiting", "session.started",
                 "session.resumed", "session.input.queued", "session.input.sent", WOKE):
            last = max(last, ts or "")
        elif t == "session.status":
            tn = b.get("turn")
            if (turn is not None and tn != turn) or b.get("status") not in AT_REST:
                last = max(last, ts or "")
            if tn is not None:
                turn = tn
    return last


def _agentful(s: dict, agents=None) -> bool:
    return bool(s.get("agent_host")) and s.get("backend") != "headless" \
        and (agents is None or s.get("agent_host") in agents)


def due(goal: dict, jobs: list, sessions: list, *, questions=(), inbox=(), cfg_of=None,
        activity=None, now: str = "", agents=None) -> dict | None:
    """The session of `goal` that may sleep now, as `{session, job, wake, after_min}`, else None.

    `jobs` / `sessions` in id order (closed sessions too; each session may carry `asleep`),
    `questions` the goal's questions, `inbox` its jobs' queued input, `cfg_of(worker name)` the
    worker's `config` (None: never), `activity(job id, session id)` the last activity time of that
    session. Pure."""
    if goal.get("state") != "open" or cfg_of is None or activity is None:
        return None
    if any(q.get("state") == "open" for q in questions or ()):
        return None
    if any(not i.get("sent") for i in inbox or ()):
        return None
    work = {j["id"]: j for j in jobs if j.get("mode") in ("run", "talk")}
    rows = [s for s in sessions if s.get("job") in work and _agentful(s, agents)]
    if not rows:
        return None
    s = rows[-1]
    if s.get("closed") or s.get("asleep") or s.get("status") not in AT_REST:
        return None
    j = work[s["job"]]
    cfg = cfg_of(j.get("worker"))
    if not cfg:
        return None
    if j.get("state") == "done":
        pass
    elif j.get("state") == "waiting":
        on = (j.get("waiting_on") or {}).get("on") if isinstance(j.get("waiting_on"), dict) else None
        if on not in cfg["while_waiting"]:
            return None
    else:
        return None
    from .model import JOB_ACTIVE
    if any(o.get("state") in JOB_ACTIVE for o in jobs if o["id"] != j["id"]):
        return None
    since = activity(j["id"], s["id"]) or s.get("last_seen") or ""
    if not since or ids.seconds_between(now, since) < cfg["after_min"] * 60:
        return None
    return {"session": s["id"], "job": j["id"], "wake": cfg["wake"], "after_min": cfg["after_min"]}
