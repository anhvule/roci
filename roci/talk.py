"""Prompt any goal: where the owner's words to a goal go (the talk plan). Pure: no I/O, no clock.

`plan(goal, jobs, sessions, registry, worker_of_goal, reason=...) -> Plan`, in this order:

1. The goal is done or dropped -> `refuse`.
2. Its newest active run or talk job -> `live` when its session is at rest, `busy` while it works
   (the words wait in its inbox), `recover` when its terminal is gone (the runner brings it back
   first). A `ready` job of a worker that is not live -> `refuse` with why.
3. Else the newest `done` job (run or talk, not cleanup) whose newest session is open and not
   gone -> `live` (typed into that open session when it is at rest). A newer sleeping session takes
   precedence over older open terminals. Failed, lost, cancelled and cleaned jobs are skipped so
   words never land on a dead job whose session row has not yet been marked gone.
4. Else a known agent session id (the newest session of the goal with one, on an agent that can
   resume by id; else the goal's `inputs.agent_session` with the goal's agent) -> `resume`: a new
   talk job resumes that agent session in a new terminal. A session that was opened fresh (a talk
   job with no `inputs.resume`, or `fresh_resume` set by the caller) and was never used (turn 0,
   nothing typed: `typed` set by the caller) holds an empty conversation: its id does not count.
5. Else a worker for the goal -> `fresh`: a new talk job opens a fresh agent in the worker's folder
   with nothing typed (no harness work starts by itself); the text names the `resume` command the
   owner can type to reload the run.
6. Else `refuse`.

A sleeping session (`roci.sleep`; the caller sets `asleep` on each session dict): the keep pass
leaves it closed; step 2 queues words on an asleep active job (`busy`, `wake`: the runner reopens
it); step 4 is skipped when the worker wakes `fresh` and its `resume` command renders, so step 5
starts a fresh agent typed that command first (`wake`, talk input `wake`). Workflow input queued
on an asleep `done` job is rehomed like the owner's.

A talk job (`mode = step = kind = "talk"`) lives outside the workflow: the store leaves it out
of the goal view, the lease does not count it against caps, and it may run on a parked goal.

`rehome_items(...)` is the pure half of the core's rehome pass: owner input queued on a job that
ended `done` and whose newest session is closed or gone (after a reboot the runner marks dead
terminals gone), plus saved goal messages stranded on an older session when the newest one
is asleep. The core withdraws each one and sends the words through `plan` again, once; what
cannot move (a second hop, a goal that is over, a talk job that ended failed or lost) is withdrawn
and the owner told.

Which agent a session or goal runs on is decided in ONE place, `pick_agent`, so it can be swapped
for the agent registry when that lands.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from . import ids
from .backends import NO_REST_STATUS
from .model import GOAL_FINAL, JOB_ACTIVE

TALK = "talk"
_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
AT_REST = ("idle", "done")
GONE = ("gone", "closed")
REASONS = ("message", "open", "keep")

# The agents this core knows until the agent registry lands: title, how a session id is kept
# (`assign`: Roci picks it at start; `lookup`: read after start; `none`: no resume by id), and how a
# harness command starts.
AGENTS = {
    "claude": {"title": "Claude", "session": "assign", "prefix": "/"},
    "codex": {"title": "Codex", "session": "lookup", "prefix": "$"},
    "agy": {"title": "Antigravity", "session": "lookup", "prefix": "/"},
}


@dataclass(frozen=True)
class Agent:
    name: str
    title: str
    session: str = "none"          # assign | lookup | none
    prefix: str = ""

    @property
    def resumes_by_id(self) -> bool:
        return self.session in ("assign", "lookup")


def _agent_def(name) -> Agent | None:
    n = str(name or "").strip().lower()
    d = AGENTS.get(n)
    return Agent(n, d["title"], d["session"], d["prefix"]) if d else None


def _from_registry(registry, name) -> Agent | None:
    a = registry.agent(name) if registry is not None and hasattr(registry, "agent") else None
    return Agent(a.name, a.shown, a.session, a.prefix) if a is not None else None


def pick_agent(registry=None, *, session: dict | None = None, goal: dict | None = None,
               worker: str | None = None) -> Agent | None:
    """The agent of a session (its `agent_host`), else of a goal. With the agent registry loaded
    (`Registry.agent` / `Registry.pick_agent`): the goal's `inputs.agent` / `inputs.ai`, else the
    agent its worker alias pins (`<harness>-codex`), else the worker's default; an agent the worker
    does not run on gives None. Without a registry (plain tests): the built-in table."""
    has_reg = registry is not None and hasattr(registry, "pick_agent")
    if session is not None:
        return (_from_registry(registry, session.get("agent_host")) if has_reg else None) \
            or _agent_def(session.get("agent_host"))
    inputs = (goal or {}).get("inputs") or {}
    if has_reg:
        for name in (inputs.get("worker"), worker):
            if not isinstance(name, str) or not name:
                continue
            w, _ = registry.resolve(name)
            if w is None:
                continue
            got, _why = registry.pick_agent(name, inputs)
            return _from_registry(registry, got) if got else None
    for key in ("agent", "ai"):
        a = _agent_def(inputs.get(key))
        if a:
            return a
    for name in (inputs.get("worker"), worker):
        if isinstance(name, str) and "-" in name:
            a = _agent_def(name.rsplit("-", 1)[1])
            if a:
                return a
    w = registry.worker(worker) if registry is not None and worker else None
    return _agent_def(getattr(w, "host", None)) if w is not None else None


# --- the plan --------------------------------------------------------------------------------

@dataclass
class Plan:
    how: str                        # refuse | live | busy | recover | resume | fresh | flow (the workflow took them)
    text: str
    goal: str
    reason: str = "message"
    job: str | None = None          # live / busy / recover: the job the words are queued on
    session: str | None = None      # the session row (S-n) it types into or resumes from
    agent: str | None = None
    agent_title: str | None = None
    agent_session: str | None = None
    worker: str | None = None
    resume: dict | None = None      # resume: {agent, id, cwd, from_session, from_job}
    command: str | None = None      # fresh: the worker's resume command
    cwd: str | None = None
    terminal: str | None = None
    space: str | None = None
    machine: str | None = None
    wake: bool = False              # fresh: the goal's session is asleep; the new agent is typed `command` first

    @property
    def new_job(self) -> bool:
        """True when carrying the plan out starts a talk job."""
        return self.how in ("resume", "fresh")

    def to_dict(self) -> dict:
        return asdict(self)


def own_space(goal, registry=None) -> str:
    """The Herdr space a talk job opens in: the pack's `space_by_input` slug space when the goal
    carries that input (unless it already owns a per-goal `roci-g<n>` space), else the goal's
    work-type space (`roci-builds`, `roci-mc`…), the same one its runs use, so a kept session sits
    beside its family. A goal made before the work-type spaces (its space is the pack's old shared
    one) gets the pack's current policy. Its own `roci-g<n>` only for a `per_goal` kind, or when
    nothing is known. `goal` may be a bare id."""
    from . import instance
    from .model import is_own_space
    g = goal if isinstance(goal, dict) else {"id": goal}
    m = re.search(r"(\d+)$", str(g.get("id") or ""))
    own = instance.space(f"g{m.group(1)}" if m else "talk")
    stored, pname = g.get("space") or "", g.get("pack") or ""
    pack = registry.pack(pname) if registry is not None and pname and hasattr(registry, "pack") else None
    by_in = pack.input_space(g.get("inputs")) if pack is not None and hasattr(pack, "input_space") else None
    if by_in and not is_own_space(stored):
        return by_in
    if stored and stored != "@own" and not (pname and stored == instance.space(pname)):
        return stored
    policy = pack.space_policy(g.get("kind")) if pack is not None else None
    if policy and policy not in ("per_goal", "shared"):
        return instance.space(policy)
    if policy == "shared" or (stored and stored != "@own"):
        return stored or instance.space(pname)
    return own


def unused_fresh(session: dict, job: dict | None) -> bool:
    """A session opened fresh with nothing typed and no turn: its id names an empty conversation,
    so it is never resumed (a session resumed by id keeps its id, even at turn 0). `typed` and
    `fresh_resume` are set on the session dict by the caller (the store side)."""
    if not session or session.get("typed") or session.get("used"):
        return False
    started_fresh = bool(session.get("fresh_resume")) or (
        is_talk(job) and not ((job or {}).get("inputs") or {}).get("resume"))
    return started_fresh and int(session.get("turn") or 0) <= 0


def short(agent_session) -> str:
    """The first block of an agent session id (`01a1ecec`), as messages show it."""
    s = str(agent_session or "")
    return s.split("-", 1)[0][:8] if s else ""


def is_talk(job: dict | None) -> bool:
    return bool(job) and (job.get("mode") == TALK or job.get("kind") == TALK)


def _newest_session(sessions, jid) -> dict | None:
    rows = [s for s in sessions if s.get("job") == jid]
    return rows[-1] if rows else None


def _open(s: dict | None) -> bool:
    return bool(s) and not s.get("closed") and s.get("status") not in GONE


def _who(agent: Agent | None, s: dict | None) -> str:
    """`Codex session 01a1ecec` (or `session S-4` when the agent or its id is unknown)."""
    sid = short((s or {}).get("agent_session"))
    title = agent.title if agent else "agent"
    if sid:
        return f"{title} session {sid}"
    return f"{title} session {s['id']}" if s else f"{title} session"


def _where(s: dict | None, space: str | None) -> str:
    bits = []
    if s and s.get("terminal_name"):
        bits.append(f"terminal {s['terminal_name']}")
    if space:
        bits.append(f"space {space}")
    return f" ({', '.join(bits)})" if bits else ""


def render_command(template: str, goal: dict, agent: Agent | None) -> str:
    """A worker text template filled from the goal's inputs (`{ticket}`, `{prefix}`); a value the
    goal lacks stays as written (an empty `{…_flag}` / `{…_note}` drops out)."""
    vals = {k: v for k, v in ((goal or {}).get("inputs") or {}).items() if isinstance(v, (str, int, float))}
    vals.setdefault("prefix", agent.prefix if agent else "")

    def sub(m):
        v = vals.get(m.group(1))
        return str(v) if v is not None else ("" if m.group(1).endswith("_flag") or m.group(1).endswith("_note")
                                             else m.group(0))
    return " ".join(re.sub(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", sub, template or "").split())


def _wake_agent(registry, goal: dict | None, worker: str | None, last_session: dict | None) -> Agent | None:
    """Agent for waking or starting a fresh session: an explicit non-auto `inputs.agent` / `inputs.ai`
    wins; else keep the newest prior session's `agent_host` when the worker still runs it (preserves
    run ownership on auto-routed harnesses like ios-north); else fall back to `pick_agent`."""
    inputs = (goal or {}).get("inputs") or {}
    explicit = next((str(inputs.get(k) or "").strip() for k in ("agent", "ai")
                     if isinstance(inputs.get(k), str) and inputs.get(k).strip()
                     and inputs.get(k).strip().lower() != "auto"), None)
    if not explicit and last_session and last_session.get("agent_host"):
        host = last_session["agent_host"]
        allowed = None
        if registry is not None and hasattr(registry, "resolve") and worker:
            w, _ = registry.resolve(worker)
            allowed = getattr(w, "agents", None) if w is not None else None
        if not allowed or host in allowed:
            a = pick_agent(registry, session=last_session)
            if a is not None:
                return a
    return pick_agent(registry, goal=goal, worker=worker)


def _worker_for(registry, name: str | None, agent: Agent | None):
    if registry is None or not name:
        return None
    if agent is not None:
        try:
            return registry.worker(name, agent.name)
        except TypeError:
            pass
    return registry.worker(name)


def _latest_agent_session(jobs: list, sessions: list) -> dict | None:
    work = {j["id"] for j in jobs if j.get("mode") != "cleanup" and j.get("state") != "cancelled"}
    return next((s for s in reversed(sessions) if s.get("job") in work and s.get("agent_host")), None)


def _asleep_wake(goal: dict, work: list, session: dict | None, registry, worker_of_goal) -> str | None:
    """How the goal's newest agent session wakes, if asleep. A renderable resume command
    allows a fresh wake; otherwise resume by id. Pure."""
    from . import sleep
    if not session or not session.get("asleep"):
        return None
    jw = next((j.get("worker") for j in work if j["id"] == session.get("job")), None) or worker_of_goal
    agent = _wake_agent(registry, goal, jw, session)
    w = _worker_for(registry, jw, agent)
    cfg = sleep.config(w) if w is not None else None
    if not cfg or cfg["wake"] != "fresh":
        return "resume"
    cmd = render_command(getattr(w, "resume", "") or "", goal, agent)
    return "fresh" if cmd and not _PLACEHOLDER.findall(cmd) else "resume"


def plan(goal: dict, jobs: list, sessions: list, registry=None, worker_of_goal: str | None = None, *,
         reason: str = "message", live_workers: set | None = None) -> Plan:
    """Where words to `goal` go now. `jobs` are the goal's jobs in id order (talk jobs included),
    `sessions` every session of those jobs in id order (closed ones too), `worker_of_goal` the
    goal's worker (newest job's, `inputs.worker`, or the route hook) or None, `live_workers` the
    names of live workers (None: not checked). Pure."""
    gid = goal["id"]
    space = goal.get("space")
    reason = reason if reason in REASONS else "message"
    tail = {"message": "send this", "open": "you can open it",
            "keep": "leave it open, idle, with nothing typed"}[reason]
    p = Plan(how="refuse", text="", goal=gid, reason=reason, space=space)

    def not_live(w):
        return live_workers is not None and w and w not in live_workers

    # 1. final
    if goal.get("state") in GOAL_FINAL:
        p.text = f"{gid} is {goal.get('state')}; nothing to prompt."
        return p

    work = [j for j in jobs if j.get("mode") != "cleanup"]

    # 2. the newest active run or talk job
    active = [j for j in work if j.get("state") in JOB_ACTIVE]
    if active:
        j = active[-1]
        s = _newest_session(sessions, j["id"])
        slept = bool(s and s.get("closed") and s.get("asleep"))
        s = s if s and not s.get("closed") else None
        agent = pick_agent(registry, session=s) if s else pick_agent(registry, goal=goal, worker=j.get("worker"))
        p.job, p.worker, p.machine = j["id"], j.get("worker"), j.get("machine")
        p.agent, p.agent_title = (agent.name, agent.title) if agent else (None, None)
        if s:
            p.session, p.terminal, p.agent_session = s["id"], s.get("terminal_name"), s.get("agent_session")
            p.space = s.get("space") or space
        if j.get("state") == "ready" and not_live(j.get("worker")):
            p.how, p.job = "refuse", None
            p.text = (f"{gid}: {j['id']} waits for worker {j.get('worker')}, which is not live, so nothing "
                      "would read your words; nothing was sent.")
            return p
        who, where = _who(agent, s), _where(s, p.space)
        if s is None and slept:
            p.how, p.wake = "busy", True
            p.text = (f"{gid}: {j['id']} is asleep; Roci wakes it in a new terminal, then types this."
                      if reason == "message" else
                      f"{gid}: {j['id']} is asleep; Roci wakes it when words arrive for it.")
        elif s is None:
            p.how = "busy"
            p.text = (f"{gid}: {j['id']} has not started its session yet; your words wait and reach it once it "
                      "is at rest." if reason == "message" else
                      f"{gid}: {j['id']} has not started its session yet; nothing to open.")
        elif s.get("status") in AT_REST:
            p.how = "live"
            p.text = (f"{gid}: I will type this into {j['id']}'s {who}{where}; it is at rest." if reason == "message"
                      else f"{gid} is live: {j['id']}'s {who}{where}.")
        elif s.get("status") == "gone":
            p.how = "recover"
            p.text = (f"{gid}: {j['id']}'s terminal is gone; the runner brings its {who} back in space "
                      f"{p.space} first, then types this." if reason == "message" else
                      f"{gid}: {j['id']}'s terminal is gone; the runner brings its {who} back in space "
                      f"{p.space} first.")
        else:
            p.how = "busy"
            p.text = (f"{gid}: {j['id']}'s {who}{where} is {s.get('status') or 'busy'}; your words wait until "
                      "it is at rest." if reason == "message" else
                      f"{gid} is live: {j['id']}'s {who}{where} is {s.get('status') or 'busy'}.")
        return p

    # 3. the newest done job whose newest session is still open, unless superseded by sleep
    latest = _latest_agent_session(work, sessions)
    asleep = _asleep_wake(goal, work, latest, registry, worker_of_goal)
    for j in reversed(work):
        if j.get("state") != "done":
            continue
        s = _newest_session(sessions, j["id"])
        if not _open(s) or (asleep and ids.id_num(s["id"]) < ids.id_num(latest["id"])):
            continue
        agent = pick_agent(registry, session=s)
        p.how, p.job, p.worker, p.machine = "live", j["id"], j.get("worker"), s.get("machine") or j.get("machine")
        p.session, p.terminal, p.agent_session = s["id"], s.get("terminal_name"), s.get("agent_session")
        p.space = s.get("space") or space
        p.agent, p.agent_title = (agent.name, agent.title) if agent else (None, None)
        who, where = _who(agent, s), _where(s, p.space)
        when = (f"unless it reported nothing since its last input: on {s['backend']} Roci cannot see whether it is "
                "at rest. You are told if it is not typed." if s.get("backend") in NO_REST_STATUS
                else "when it is at rest.")
        p.text = (f"{gid}: I will type this into the open {who}{where} of {j['id']} ({j.get('state')}) {when}"
                  if reason == "message" else f"{gid} is live: the open {who}{where} of {j['id']}.")
        return p

    # 4. a known agent session id (skipped for a sleeping session whose worker wakes fresh)
    src = None
    by_job = {j["id"]: j for j in jobs}
    for s in ([] if asleep == "fresh" else reversed(sessions)):
        if not s.get("agent_session") or unused_fresh(s, by_job.get(s.get("job"))):
            continue
        a = pick_agent(registry, session=s)
        if a and a.resumes_by_id and any(j["id"] == s.get("job") for j in work):
            src = (s, a)
            break
    worker = worker_of_goal
    if src is not None:
        s, agent = src
        j = next(j for j in work if j["id"] == s.get("job"))
        worker = j.get("worker") or worker
        p.resume = {"agent": agent.name, "id": s["agent_session"], "cwd": s.get("cwd"),
                    "from_session": s["id"], "from_job": j["id"]}
        p.session, p.agent_session, p.cwd = s["id"], s["agent_session"], s.get("cwd")
        p.machine = s.get("machine") or j.get("machine")
    else:
        agent = pick_agent(registry, goal=goal, worker=worker)
        sid = ((goal.get("inputs") or {}).get("agent_session") or "")
        if sid and agent and agent.resumes_by_id:
            w = registry.worker(worker) if registry is not None and worker else None
            cwd = getattr(w, "cwd", None)
            p.resume = {"agent": agent.name, "id": sid, "cwd": cwd, "from_session": None, "from_job": None}
            p.agent_session, p.cwd = sid, cwd
    # a new talk job runs where the goal says, else where its newest job ran
    # (an `auto` goal: the machine its newest job really ran on, where the worktree lives)
    ran_on = next((j.get("machine") for j in reversed(work) if j.get("machine") not in (None, "", "auto")), None)
    gm = (goal.get("inputs") or {}).get("machine")
    newest_machine = (ran_on or gm) if gm in (None, "", "auto") else gm
    newest_machine = newest_machine or next((j.get("machine") for j in reversed(work) if j.get("machine")), None)
    if p.resume is not None:
        p.agent, p.agent_title, p.worker = agent.name, agent.title, worker
        p.machine = p.machine or newest_machine
        if not worker:
            p.how, p.resume = "refuse", None
            p.text = (f"{gid} has a {agent.title} session {short(p.agent_session)} but no worker to resume it "
                      "on; nothing was sent.")
            return p
        if not_live(worker):
            p.how, p.resume = "refuse", None
            p.text = f"{gid}: worker {worker} is not live, so nothing can resume its session; nothing was sent."
            return p
        p.how = "resume"
        p.space = own_space(goal, registry)
        p.text = (f"{gid} has no live session; I will resume its {agent.title} session {short(p.agent_session)} "
                  f"in a new terminal in space {p.space} and {tail}.")
        return p

    # 5. a worker that can reload the run
    if worker:
        work_ids = {j["id"] for j in work if j.get("state") != "cancelled"}
        prior_sessions = [s for s in sessions if s.get("job") in work_ids and s.get("agent_host")]
        agent = _wake_agent(registry, goal, worker, prior_sessions[-1] if prior_sessions else None)
        w = _worker_for(registry, worker, agent)
        p.worker, p.machine = worker, newest_machine
        p.agent, p.agent_title = (agent.name, agent.title) if agent else (None, None)
        if registry is not None and w is None:
            p.text = f"{gid}: no loaded pack defines worker {worker}; nothing was sent."
            return p
        if not_live(worker):
            p.text = f"{gid}: worker {worker} is not live, so nothing can start for it; nothing was sent."
            return p
        p.cwd = getattr(w, "cwd", None)
        tmpl = getattr(w, "resume", "") or getattr(w, "kickoff", "")
        p.command = render_command(tmpl, goal, agent) or None
        missing = _PLACEHOLDER.findall(p.command or "")
        if missing:
            p.command = None
            p.text = (f"{gid}: the {worker} resume command needs {', '.join('{' + m + '}' for m in missing)}, "
                      "which this goal does not have; nothing was sent.")
            return p
        p.how = "fresh"
        p.space = own_space(goal, registry)
        title = agent.title if agent else "agent"
        where = f" in {p.cwd}" if p.cwd else ""
        if asleep == "fresh" and p.command:
            p.wake = True
            then = {"message": ", then type this", "open": "", "keep": ""}[reason]
            p.text = (f"{gid} is asleep; I will open a fresh {title} session{where} (a new terminal in space "
                      f"{p.space}) that reloads the run with `{p.command}`{then}.")
            return p
        hint = f" To reload the run there, type `{p.command}`." if p.command else ""
        then = {"message": " and send this (nothing else is typed)",
                "open": "; nothing is typed", "keep": "; nothing is typed"}[reason]
        p.text = (f"{gid} has no live session and no session id; I will open a fresh {title} session{where} "
                  f"(a new terminal in space {p.space}){then}.{hint}")
        return p

    # 6. nothing to reach
    p.text = f"{gid} has no session, no session id and no worker I could start; nothing was sent."
    return p


def talk_inputs(p: Plan, goal: dict) -> dict:
    """The inputs of the talk job a `resume` / `fresh` plan starts: the goal's own inputs (so
    worker templates render) plus `resume` and `reason`."""
    out = {**((goal or {}).get("inputs") or {}), "resume": dict(p.resume) if p.resume else None,
           "reason": p.reason}
    if p.wake and p.command:
        out["wake"] = p.command
    return out


# --- answers ---------------------------------------------------------------------------------

def format_answer(q: dict, owner: str = "Owner", actor: str = "owner") -> str:
    """How an answer reaches the session as typed text (CONTRACTS § 9)."""
    by = q.get("answered_by") or ""
    answer = q.get("answer")
    option = q.get("option")
    if isinstance(answer, dict):
        option = option or answer.get("option")
        answer = answer.get("text")
    if by in (actor, "you"):
        if option:
            label = next((o.get("label") for o in q.get("options") or []
                          if isinstance(o, dict) and o.get("id") == option), None) or answer or ""
            return f"{owner} chose {option}: {label}"
        return f"{owner} (via Roci): {answer or ''}"
    return f"Answer ({by}, source {q.get('source') or 'none'}): {answer if answer is not None else option}"


# --- the line Roci queues when it closes a dialog ----------------------------------------------

DIALOG_LINE_FROM = "roci"       # `from` of that line (`Runner._dialog_close`)
_DIALOG_LINE_KEY = re.compile(r"dialog:.+:closed")


def closed_dialog_line(get, seq) -> int | None:
    """The seq of the line Roci queued when it closed a dialog whose card was answered in Roci, when the input
    with event `seq` is that line or stands for it (queued again: `order`; moved on: `rehomed_from`), else
    None. `get(seq)` gives `(key, body)` of a `session.input.queued`, or None. The line is for the agent
    that had the dialog and for no other (`session_before`). Pure."""
    seen = set()
    while isinstance(seq, int) and not isinstance(seq, bool) and seq not in seen:
        seen.add(seq)
        key, body = get(seq) or (None, None)
        body = body or {}
        if body.get("from") != DIALOG_LINE_FROM:
            return None
        if _DIALOG_LINE_KEY.fullmatch(str(key or "")):
            return seq
        seq = body.get("rehomed_from", body.get("order"))
    return None


def session_before(started, seq: int) -> str | None:
    """The session that had the dialog of the line queued as event `seq`: the job's newest session that
    was started before it. `started` holds `(seq, session id)` of the job's `session.started` events. The
    runner queues the line only for the session it tends, which is the job's newest then. Pure."""
    before = [(n, sid) for n, sid in started if isinstance(n, int) and n < seq and sid]
    return max(before)[1] if before else None


# --- rehome ----------------------------------------------------------------------------------

def rehome_items(goal: dict, jobs: list, sessions: list, inbox: list, owner_actors, *,
                 cutover: int = 0, hopped=(), goal_messages=()) -> list:
    """`[(item, None | why)]` in inbox order: unsent owner input, queued after `cutover`, that can no
    longer arrive where it waits. `None` = move it on through the goal's plan: its job (run or talk)
    ended `done` and the job's newest session is closed or gone. A saved `MessageGoal` input may
    also move from an older terminal superseded by the newest sleeping session. A reason means
    withdraw it and tell the owner once. It already moved (`hopped` holds its seq), the goal is
    over, or a talk job holding it failed or was lost. Input on a run job that was cancelled, cleaned, failed or
    lost, or on a job that never had a session, is left alone. Pure."""
    by_id = {j["id"]: j for j in jobs}
    hopped = set(hopped or ())
    final = goal.get("state") in GOAL_FINAL
    latest = _latest_agent_session(jobs, sessions) if goal_messages else None
    if latest and not (latest.get("asleep") and latest.get("closed")):
        latest = None
    out = []
    for item in inbox:
        if item.get("sent") or (item.get("seq") or 0) <= cutover:
            continue
        j = by_id.get(item.get("job"))
        if j is None or j.get("mode") not in ("run", TALK):
            continue
        if j.get("mode") == TALK and j.get("state") in ("failed", "lost"):
            out.append((item, f"the talk job {j['id']} that held it ended {j['state']}"))
            continue
        s = _newest_session(sessions, j["id"])
        directed = item["seq"] in goal_messages
        superseded = bool(directed and s and latest and ids.id_num(s["id"]) < ids.id_num(latest["id"]))
        if item.get("sender") not in owner_actors and not directed:
            # Direct job input from a workflow only moves when that job's own session slept.
            if not (j.get("state") == "done" and s and s.get("asleep") and s.get("closed")):
                continue
        if j.get("state") != "done" or s is None:
            continue
        if not (superseded or s.get("closed") or s.get("status") in GONE):
            continue
        if final:
            out.append((item, f"{goal['id']} is {goal.get('state')}"))
        elif item.get("seq") in hopped:
            out.append((item, "it was already moved once from a closed session"))
        else:
            out.append((item, None))
    return out


# --- keep: every unfinished goal keeps its session open --------------------------------------

def keep_source(goal: dict, jobs: list, sessions: list, agents=None) -> str | None:
    """Whether the goal needs a keep talk job now, as the key part naming where it comes from (the
    newest session id, or `start` for a goal that never had one), else None. Pure.

    A goal is kept when it is not done or dropped and has had an agent session in a terminal (a
    session row with an agent, on a backend other than `headless`), or is an adopted run
    (`inputs.adopted_from` / `inputs.agent_session`). It needs one now when no job of it is active
    (the runner recovers active jobs itself) and the newest session of its run and talk jobs is
    closed or gone (or it never had one). A keep talk job that ended failed or lost stops it:
    the owner is told once and opens it himself with `roci open`."""
    if goal.get("state") in GOAL_FINAL:
        return None
    if any(j.get("state") in JOB_ACTIVE for j in jobs):
        return None
    inputs = goal.get("inputs") or {}
    work = {j["id"]: j for j in jobs if j.get("mode") in ("run", TALK) and j.get("state") != "cancelled"}
    agentful = [s for s in sessions if s.get("job") in work and s.get("agent_host")
                and s.get("backend") != "headless"
                and (agents is None or s.get("agent_host") in agents)]
    adopted = bool(inputs.get("adopted_from") or inputs.get("agent_session"))
    if not agentful and not adopted:
        return None
    if keep_stopped(goal, jobs) is not None:
        return None
    if agentful:
        newest = agentful[-1]
        if _open(newest) or newest.get("asleep"):
            return None     # open, or asleep (`roci.sleep`): the next words wake it
        return newest["id"]
    return "start"


def keep_stopped(goal: dict, jobs: list) -> dict | None:
    """The goal's newest talk job when it is a keep job that ended failed or lost (keep stops), else None."""
    if goal.get("state") in GOAL_FINAL:
        return None
    talks = [j for j in jobs if j.get("mode") == TALK]
    last = talks[-1] if talks else None     # a later `roci open` that worked starts it again
    if last is not None and (last.get("inputs") or {}).get("reason") == "keep" \
            and last.get("state") in ("failed", "lost"):
        return last
    return None
