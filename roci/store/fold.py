"""The fold: one event -> projection rows (CONTRACTS § 4, § 5).

`fold(conn, event)` runs inside the transaction that stored the event. It reads no clock (row
times are the event's `ts`) and does no I/O beyond the given connection. An event that breaks
a state rule gets `body["_rejected"] = reason` and changes nothing (a savepoint undoes any
partial write). `prepare(conn, event)` runs before the insert: it assigns new ids from
`counters` and fills `goal` / `job` / `question` from refs in the body, so every event that
concerns a goal is findable by `events.goal`.
"""

from __future__ import annotations

import json
import re

from .. import asks, ids
from ..model import (EFFECT_POLICIES, GOAL_ACTIVE, GOAL_FINAL, GOAL_STATES, JOB_ACTIVE,
                     JOB_CLEANABLE, JOB_HOLDS_LEASE, LIVE_SETTABLE_INPUTS, OWNER_ONLY_INPUTS, PICK_VIA, TAP_VIA,
                     VERDICTS, WORDS_MAX, Event, running_refusal, title_from_words, validate_inputs_set,
                     validate_question)


class Rejected(Exception):
    pass


def _j(v) -> str:
    return json.dumps(v, sort_keys=True, separators=(",", ":"))


def _load(v):
    return json.loads(v) if v else None


def _row(conn, table: str, ident):
    if not ident:
        return None
    cur = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (ident,))
    r = cur.fetchone()
    if r is None:
        return None
    return dict(zip([c[0] for c in cur.description], r))


def _update(conn, table: str, ident: str, **cols) -> None:
    sets = ", ".join(f"{k} = ?" for k in cols)
    conn.execute(f"UPDATE {table} SET {sets} WHERE id = ?", (*cols.values(), ident))


def _need(row, what: str, ident):
    if row is None:
        raise Rejected(f"unknown {what} {ident}")
    return row


# --- before insert -----------------------------------------------------------

_NEW_IDS = {"goal.created": "G", "job.created": "J", "question.asked": "Q"}
_BODY_IDS = {"session.started": ("session", "S"), "effect.requested": ("effect", "E"),
             "timer.set": ("timer", "T")}


def prepare(conn, ev: Event) -> None:
    """Assign ids for creating events and fill goal/job/question from body refs."""
    b = ev.body
    if ev.type in _NEW_IDS:
        col = {"G": "goal", "J": "job", "Q": "question"}[_NEW_IDS[ev.type]]
        cur = getattr(ev, col)
        if cur:
            ids.bump(conn, cur)
        else:
            setattr(ev, col, ids.next_id(conn, _NEW_IDS[ev.type]))
        if ev.type == "goal.created" and b.get("space") == "@own":
            from .. import instance
            b["space"] = instance.space(f"g{ids.id_num(ev.goal)}")
    elif ev.type in _BODY_IDS:
        field_name, prefix = _BODY_IDS[ev.type]
        if b.get(field_name):
            ids.bump(conn, b[field_name])
        else:
            b[field_name] = ids.next_id(conn, prefix)

    if ev.type == "you.tapped":
        ref = b.get("ref")
        if ids.is_id(ref, "Q") and not ev.question:
            ev.question = ref
        elif ids.is_id(ref, "G") and not ev.goal:
            ev.goal = ref
        elif ids.is_id(ref, "E"):
            _fill_from(conn, ev, "effects", ref)
    elif ev.type == "you.said":
        ref = b.get("reply_to")
        if ids.is_id(ref, "G") and not ev.goal:
            ev.goal = ref
        elif ids.is_id(ref, "J") and not ev.job:
            ev.job = ref
        elif ids.is_id(ref, "Q") and not ev.question:
            ev.question = ref

    if b.get("session") and ev.type.startswith("session.") and ev.type != "session.started":
        s = _row(conn, "sessions", b["session"])
        if s and not ev.job:
            ev.job = s["job"]
    if ev.type.startswith(("session.input.", "session.started")) and b.get("job") and not ev.job:
        ev.job = b["job"]
    if ev.type.startswith("effect.") and ev.type != "effect.requested" and b.get("effect"):
        _fill_from(conn, ev, "effects", b["effect"])
    if ev.type == "timer.fired" and b.get("timer") and not ev.goal:
        t = _row(conn, "timers", b["timer"])
        if t:
            ev.goal = t["goal"]

    if ev.question and ev.type != "question.asked":
        q = _row(conn, "questions", ev.question)
        if q:
            ev.goal = ev.goal or q["goal"]
            ev.job = ev.job or q["job"]
    if ev.job and not ev.goal:
        j = _row(conn, "jobs", ev.job)
        if j:
            ev.goal = j["goal"]


def _fill_from(conn, ev, table, ident):
    r = _row(conn, table, ident)
    if r:
        ev.goal = ev.goal or r.get("goal")
        ev.job = ev.job or r.get("job")


# --- fold ----------------------------------------------------------------------

def fold(conn, ev: Event, owner_actor: str = "owner") -> set:
    """Apply one stored event (with `seq`) to the projections. Returns the goal ids it touched.
    `owner_actor` is the instance's `[owner] actor` (§ 17); `question.answered` and `goal.inputs`
    read it."""
    touched = {ev.goal} if ev.goal else set()
    handler = HANDLERS.get(ev.type)
    if handler is None:
        return touched
    conn.execute("SAVEPOINT fold")
    try:
        if handler in (_question_answered, _goal_inputs):
            extra = handler(conn, ev, owner_actor) or set()
        else:
            extra = handler(conn, ev) or set()
    except Rejected as r:
        conn.execute("ROLLBACK TO fold")
        conn.execute("RELEASE fold")
        ev.body["_rejected"] = str(r)
        return touched
    touched |= extra
    for g in sorted(touched):
        _derive_waiting(conn, g, ev.ts)
    conn.execute("RELEASE fold")
    touched = {g for g in touched if g}
    if touched - {ev.goal}:
        ev.body["_goals"] = sorted(touched - {ev.goal})
    return touched


def _derive_waiting(conn, gid, ts):
    """A goal is `waiting_you` while it has an open question asked of you or a tap effect."""
    g = _row(conn, "goals", gid)
    if not g or g["state"] not in GOAL_ACTIVE:
        return
    (n,) = conn.execute(
        "SELECT (SELECT count(*) FROM questions WHERE goal = ? AND state = 'open' AND asked_of = 'you'"
        "        AND ('fold:free:' || id) NOT IN (SELECT key FROM kv WHERE key LIKE 'fold:free:%'))"
        " + (SELECT count(*) FROM effects WHERE goal = ? AND state = 'waiting_tap')",
        (gid, gid)).fetchone()
    want = "waiting_you" if n else "open"
    if want != g["state"]:
        _update(conn, "goals", gid, state=want, updated=ts)


# goals

def _goal_created(conn, ev):
    b = ev.body
    if _row(conn, "goals", ev.goal):
        raise Rejected(f"goal {ev.goal} exists")
    if not b.get("kind") or not b.get("workflow"):
        raise Rejected("goal.created needs kind and workflow")
    conn.execute(
        "INSERT INTO goals(id, kind, pack, workflow, title, words, state, step, parent, inputs, links,"
        " facts, space, created, updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (ev.goal, b.get("kind"), b.get("pack"), b.get("workflow"), b.get("title", ""),
         b.get("words", ""), "open", b.get("step"), b.get("parent"), _j(b.get("inputs") or {}),
         _j(b.get("links") or {}), _j(b.get("facts") or {}), b.get("space"), ev.ts, ev.ts))
    return {b["parent"]} if b.get("parent") else set()


def _live_goal(conn, ev):
    g = _need(_row(conn, "goals", ev.goal), "goal", ev.goal)
    if g["state"] in GOAL_FINAL:
        raise Rejected(f"goal {ev.goal} is {g['state']}")
    return g


def _goal_step(conn, ev):
    _live_goal(conn, ev)
    to = ev.body.get("to")
    if not isinstance(to, str) or not to:
        raise Rejected("goal.step needs to")
    _update(conn, "goals", ev.goal, step=to, updated=ev.ts)


_GOAL_MOVES = {("open", "waiting_you"), ("waiting_you", "open"), ("open", "parked"), ("parked", "open"),
               ("waiting_you", "parked")}


def _set_goal_state(conn, gid, new, ts):
    g = _need(_row(conn, "goals", gid), "goal", gid)
    old = g["state"]
    if new not in GOAL_STATES:
        raise Rejected(f"unknown goal state {new!r}")
    if old in GOAL_FINAL:
        raise Rejected(f"goal {gid} is {old}")
    if old != new and new not in GOAL_FINAL and (old, new) not in _GOAL_MOVES:
        raise Rejected(f"goal {gid} cannot go {old} -> {new}")
    _update(conn, "goals", gid, state=new, updated=ts)
    if new in GOAL_FINAL:
        _kv(conn, f"fold:paused:{gid}", None)
    return {g["parent"]} if g["parent"] else set()


def _goal_state(conn, ev):
    return _set_goal_state(conn, ev.goal, ev.body.get("state"), ev.ts)


# jobs

def _job(conn, ev, *states):
    j = _need(_row(conn, "jobs", ev.job), "job", ev.job)
    if states and j["state"] not in states:
        raise Rejected(f"job {ev.job} is {j['state']}, not {' or '.join(states)}")
    return j


def _job_created(conn, ev):
    b = ev.body
    if _row(conn, "jobs", ev.job):
        raise Rejected(f"job {ev.job} exists")
    if not ev.goal or not _row(conn, "goals", ev.goal):
        raise Rejected("job.created needs an existing goal")
    if b.get("mode") in ("talk", "delegate"):
        g = _row(conn, "goals", ev.goal)
        if g["state"] in GOAL_FINAL:
            raise Rejected(f"goal {ev.goal} is {g['state']}; nothing to prompt")
    am = b.get("auto_merge")
    agent = b.get("agent") if isinstance(b.get("agent"), str) and b.get("agent") else None
    parent_job = b.get("parent_job") if isinstance(b.get("parent_job"), str) and b.get("parent_job") else None
    conn.execute(
        "INSERT INTO jobs(id, goal, step, kind, worker, mode, state, attempt, inputs, result, machine,"
        " auto_merge, waiting_on, lease_owner, lease_until, session, progress, created, updated, agent, parent_job)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (ev.job, ev.goal, b.get("step"), b.get("kind") or b.get("step"), b.get("worker"),
         b.get("mode", "run"), "ready", int(b.get("attempt") or 1), _j(b.get("inputs") or {}), None,
         b.get("machine"), None if am is None else int(bool(am)), None, None, None, None, None,
         ev.ts, ev.ts, agent, parent_job))


def _job_leased(conn, ev):
    j = _job(conn, ev, "ready", *JOB_HOLDS_LEASE)
    runner = ev.body.get("runner")
    if not runner or not ev.body.get("until"):
        raise Rejected("job.leased needs runner and until")
    if j["state"] != "ready" and j["lease_owner"] != runner:
        raise Rejected(f"job {ev.job} is leased by {j['lease_owner']}")
    state = "leased" if j["state"] == "ready" else j["state"]
    fields = {"state": state, "lease_owner": runner, "lease_until": ev.body["until"], "updated": ev.ts}
    m = ev.body.get("machine")
    if isinstance(m, str) and m and m != "auto" and j.get("machine") in (None, "", "auto"):
        fields["machine"] = m
    a = ev.body.get("agent")
    if isinstance(a, str) and a and a != "auto" and j.get("agent") in (None, "", "auto"):
        fields["agent"] = a
    _update(conn, "jobs", ev.job, **fields)


def _job_started(conn, ev):
    _job(conn, ev, "leased")
    _update(conn, "jobs", ev.job, state="running", session=ev.body.get("session"), updated=ev.ts)


def _job_progress(conn, ev):
    _job(conn, ev, *JOB_ACTIVE)
    _update(conn, "jobs", ev.job, progress=str(ev.body.get("text", ""))[:2000], updated=ev.ts)


def _job_waiting(conn, ev):
    _job(conn, ev, "running")
    on = {"on": ev.body.get("on"), "ref": ev.body.get("ref")}
    _update(conn, "jobs", ev.job, state="waiting", waiting_on=_j(on), updated=ev.ts)


def _job_resumed(conn, ev):
    _job(conn, ev, "waiting")
    _update(conn, "jobs", ev.job, state="running", waiting_on=None, updated=ev.ts)


def _job_result(conn, ev):
    _job(conn, ev, "running", "waiting")
    verdict = ev.body.get("verdict")
    if verdict not in VERDICTS:
        raise Rejected(f"bad verdict {verdict!r}")
    result = {k: v for k, v in ev.body.items() if not k.startswith("_")}
    state = "failed" if verdict == "failed" else "done"
    _update(conn, "jobs", ev.job, state=state, result=_j(result), waiting_on=None, updated=ev.ts)
    outputs = [o for o in result.get("outputs") or [] if isinstance(o, dict)]
    links_new = {str(o["name"]).lower(): o["url"] for o in outputs if o.get("name") and o.get("url")}
    if links_new and ev.goal:
        g = _row(conn, "goals", ev.goal)
        if g:
            links = _load(g["links"]) or {}
            changed = False
            for k, v in links_new.items():
                if k not in links:
                    links[k] = v
                    changed = True
            if changed:
                _update(conn, "goals", ev.goal, links=_j(links), updated=ev.ts)


def _job_lost(conn, ev):
    _job(conn, ev, *JOB_HOLDS_LEASE)
    _update(conn, "jobs", ev.job, state="lost", updated=ev.ts)


def _job_retry(conn, ev):
    # a waiting job (stuck, asking for help) retries too: the runner closes its old session and
    # starts a fresh attempt, rather than an answer resuming a session that cannot recover
    j = _job(conn, ev, "failed", "lost", "waiting")
    _update(conn, "jobs", ev.job, state="ready", attempt=(j["attempt"] or 1) + 1, result=None,
            waiting_on=None, lease_owner=None, lease_until=None, session=None, updated=ev.ts)


def _job_cancelled(conn, ev):
    _job(conn, ev, *JOB_ACTIVE)
    _update(conn, "jobs", ev.job, state="cancelled", updated=ev.ts)


def _job_cleaned(conn, ev):
    _job(conn, ev, *JOB_CLEANABLE)
    _update(conn, "jobs", ev.job, state="cleaned", updated=ev.ts)


# sessions and inbox

_SESSION_COLS = ("attempt", "machine", "backend", "terminal_name", "terminal_address", "space",
                 "agent_host", "agent_session", "title", "cwd", "run_dir")


def _session(conn, ev):
    s = _need(_row(conn, "sessions", ev.body.get("session")), "session", ev.body.get("session"))
    if s["closed"]:
        raise Rejected(f"session {s['id']} is closed")
    return s


def _session_started(conn, ev):
    b = ev.body
    sid = b["session"]
    if _row(conn, "sessions", sid):
        raise Rejected(f"session {sid} exists")
    vals = {c: b.get(c) for c in _SESSION_COLS}
    conn.execute(
        f"INSERT INTO sessions(id, job, labels, status, turn, last_seen, closed, {', '.join(_SESSION_COLS)})"
        f" VALUES(?,?,?,?,?,?,?,{','.join('?' * len(_SESSION_COLS))})",
        (sid, b.get("job") or ev.job, _j(b.get("labels") or {}), b.get("status", "starting"),
         int(b.get("turn") or 0), ev.ts, None, *vals.values()))


def _session_status(conn, ev):
    """A status reading. A `gone` reading keeps the last turn (a dead terminal reports turn 0), and
    `used` is sticky: set once a turn past 0 is seen, so a session the owner used stays used."""
    s = _session(conn, ev)
    turn = ev.body.get("turn")
    status = ev.body.get("status", s["status"])
    turn = s["turn"] if turn is None or status == "gone" else int(turn)
    cols = {"used": 1} if isinstance(turn, int) and turn > 0 else {}
    _update(conn, "sessions", s["id"], status=status, turn=turn, last_seen=ev.ts, **cols)


def _session_reattached(conn, ev):
    s = _session(conn, ev)
    _update(conn, "sessions", s["id"],
            terminal_address=ev.body.get("terminal_address", s["terminal_address"]), last_seen=ev.ts)


def _session_resumed(conn, ev):
    s = _session(conn, ev)
    if ev.body.get("how") not in ("in_place", "new_terminal", "fresh"):
        raise Rejected("session.resumed needs how = in_place | new_terminal | fresh")
    cols = {c: ev.body[c] for c in ("terminal_name", "terminal_address", "agent_session", "status")
            if c in ev.body}
    _update(conn, "sessions", s["id"], last_seen=ev.ts, **cols)


def _session_agent_session(conn, ev):
    """`session.agent_session{session, agent_session}`: the runner found the id an agent gave its own
    session (a Codex thread, looked up after the start); refused for a closed session or no id."""
    s = _session(conn, ev)
    sid = ev.body.get("agent_session")
    if not isinstance(sid, str) or not sid.strip():
        raise Rejected("session.agent_session needs agent_session")
    _update(conn, "sessions", s["id"], agent_session=sid.strip(), last_seen=ev.ts)


def _session_closed(conn, ev):
    s = _session(conn, ev)
    _update(conn, "sessions", s["id"], status="closed", closed=ev.ts, last_seen=ev.ts)


def _session_woke(conn, ev):
    """`session.woke{session, reopen}`: a sleeping session (`roci.sleep`) is awake again. With
    `reopen` (an active job's session the runner brings back in a new terminal) the closed row
    opens again; without it (a sleep cancelled before its terminal closed, or a `done` job woken
    through a talk job) only the marker moves, which the readers fold from the events."""
    s = _need(_row(conn, "sessions", ev.body.get("session")), "session", ev.body.get("session"))
    if ev.body.get("reopen") and s["closed"]:
        _update(conn, "sessions", s["id"], status="starting", closed=None, last_seen=ev.ts)


def _input_queued(conn, ev):
    job = ev.body.get("job") or ev.job
    _need(_row(conn, "jobs", job), "job", job)
    conn.execute("INSERT INTO inbox(seq, job, text, sender, sent) VALUES(?,?,?,?,0)",
                 (ev.seq, job, str(ev.body.get("text", "")), ev.body.get("from")))


def _input_withdrawn(conn, ev):
    seq = ev.body.get("input_seq")
    r = conn.execute("SELECT sent FROM inbox WHERE seq = ?", (seq,)).fetchone()
    if r is None:
        raise Rejected(f"unknown inbox entry {seq}")
    if r[0]:
        raise Rejected(f"inbox entry {seq} was already sent")
    conn.execute("UPDATE inbox SET sent = 1 WHERE seq = ?", (seq,))


def _goal_fact(conn, ev):
    g = _need(_row(conn, "goals", ev.goal), "goal", ev.goal)
    name = ev.body.get("name")
    if not isinstance(name, str) or not name:
        raise Rejected("goal.fact needs a name")
    f = _load(g["facts"]) or {}
    if ev.body.get("value") is None:
        f.pop(name, None)
    else:
        f[name] = ev.body["value"]
    _update(conn, "goals", ev.goal, facts=_j(f), updated=ev.ts)


def _goal_link(conn, ev):
    """`goal.link{name, value}`: one link of a goal is set, or removed with null."""
    g = _need(_row(conn, "goals", ev.goal), "goal", ev.goal)
    name, value = ev.body.get("name"), ev.body.get("value")
    if not isinstance(name, str) or not name:
        raise Rejected("goal.link needs a name")
    if value is not None and (not isinstance(value, str) or not value):
        raise Rejected("goal.link needs text as its value, or null")
    links = _load(g["links"]) or {}
    if value is None:
        links.pop(name, None)
    else:
        links[name] = value
    _update(conn, "goals", ev.goal, links=_j(links), updated=ev.ts)


def _goal_said(conn, ev):
    """`goal.said{text, via?}`: the owner's words to a goal whose workflow takes them. Only the workflow acts on it."""
    _need(_row(conn, "goals", ev.goal), "goal", ev.goal)
    if not isinstance(ev.body.get("text"), str) or not ev.body["text"].strip():
        raise Rejected("goal.said needs text")


def _goal_inputs(conn, ev, owner_actor="owner"):
    """`goal.inputs{set}`: the owner changed a live goal's inputs (null removes a key). Refused
    while a run job of the goal holds a lease (leased, running, waiting): a running job keeps the
    inputs and worker it started with. A talk job (the owner's own words to the goal) never
    blocks it. `agent_session` is the owner's to set only."""
    g = _live_goal(conn, ev)
    sets = ev.body.get("set")
    errs = validate_inputs_set(sets)
    if errs:
        raise Rejected("; ".join(errs))
    only = [k for k in OWNER_ONLY_INPUTS if isinstance(sets, dict) and k in sets]
    if only and ev.actor not in ("you", owner_actor):
        raise Rejected(f"only the owner sets {', '.join(only)}")
    if not (set(sets) <= set(LIVE_SETTABLE_INPUTS)):
        busy = conn.execute(
            f"SELECT id, worker, state, agent FROM jobs WHERE goal = ? AND state IN ({','.join('?' * len(JOB_HOLDS_LEASE))})"
            " AND coalesce(mode, '') != 'talk' ORDER BY id", (ev.goal, *JOB_HOLDS_LEASE)).fetchone()
        if busy:
            if any(k in sets for k in ("agent", "ai")):
                raise Rejected(running_refusal(busy[0], busy[1], busy[2], busy[3]))
            raise Rejected(f"job {busy[0]} ({busy[1]}) is {busy[2]}; a goal's inputs change only while none of "
                           "its jobs runs (stop or finish that job first)")
    inputs = _load(g["inputs"]) or {}
    for k, v in sets.items():
        if v is None:
            inputs.pop(k, None)
        else:
            inputs[k] = v
    _update(conn, "goals", ev.goal, inputs=_j(inputs), updated=ev.ts)


def _goal_words(conn, ev):
    """`goal.words{words, title?}`: update a queued goal's message before any non-talk job has
    started. Also updates `words` / `title` in any `ready` non-talk job's inputs so the runner
    sends the updated kickoff when the job is leased."""
    _live_goal(conn, ev)
    raw = ev.body.get("words")
    if not isinstance(raw, str) or not raw.strip():
        raise Rejected("goal.words needs non-empty words")
    words = raw.strip()
    if len(words) > WORDS_MAX:
        raise Rejected(f"goal.words is longer than {WORDS_MAX} characters")
    raw_title = ev.body.get("title")
    title = raw_title.strip()[:120] if isinstance(raw_title, str) and raw_title.strip() else title_from_words(words)
    started = conn.execute(
        "SELECT id, state, attempt FROM jobs WHERE goal = ? AND coalesce(mode, '') != 'talk'"
        " AND (state != 'ready' OR coalesce(attempt, 1) > 1) ORDER BY id LIMIT 1",
        (ev.goal,)).fetchone()
    if started:
        raise Rejected(f"job {started[0]} has already started ({started[1]}); "
                       "the message can only be updated before the goal starts")
    sess = conn.execute(
        "SELECT s.id, j.id FROM sessions s JOIN jobs j ON s.job = j.id"
        " WHERE j.goal = ? AND coalesce(j.mode, '') != 'talk' LIMIT 1",
        (ev.goal,)).fetchone()
    if sess:
        raise Rejected(f"job {sess[1]} has already started; the message can only be updated before the goal starts")
    _update(conn, "goals", ev.goal, words=words, title=title, updated=ev.ts)
    for jid, jinputs in conn.execute(
            "SELECT id, inputs FROM jobs WHERE goal = ? AND state = 'ready' AND coalesce(mode, '') != 'talk'",
            (ev.goal,)).fetchall():
        ji = _load(jinputs) or {}
        changed = False
        if "words" in ji:
            ji["words"] = words
            changed = True
        if "title" in ji:
            ji["title"] = title
            changed = True
        if changed:
            _update(conn, "jobs", jid, inputs=_j(ji), updated=ev.ts)


_REROUTABLE = ("ready", "failed", "lost")


def _job_worker(conn, ev):
    """`job.worker{worker, was, agent?}`: a job that has not started (or failed / was lost, before
    a retry) moves to another worker, and to another agent when `agent` is given."""
    j = _job(conn, ev, *_REROUTABLE)
    w = ev.body.get("worker")
    if not isinstance(w, str) or not w:
        raise Rejected("job.worker needs worker")
    a = ev.body.get("agent")
    if a is not None and (not isinstance(a, str) or not a):
        raise Rejected("job.worker agent must be a name")
    if a:
        _update(conn, "jobs", ev.job, worker=w, agent=a, updated=ev.ts)
    else:
        _update(conn, "jobs", ev.job, worker=w, updated=ev.ts)
    return {j["goal"]} if j.get("goal") else set()


def _job_machine(conn, ev):
    """`job.machine{machine, was}`: a job moves to another machine (`roci/bin/move_machine.py`, when
    the machine it ran on is retired; its worktree and agent session were copied first). Any state:
    a done job counts too, because a goal's next job of the same worker follows its newest job's
    machine. A lease the old machine's runner held passes to the new one, and the job's session
    rows on the old machine move with it, so the new runner re-attaches or resumes them."""
    j = _job(conn, ev)
    m, was = ev.body.get("machine"), ev.body.get("was")
    if not isinstance(m, str) or not m or m == "auto":
        raise Rejected("job.machine needs a machine name")
    fields = {"machine": m, "updated": ev.ts}
    if was and j.get("lease_owner") == was:
        fields["lease_owner"] = m
    _update(conn, "jobs", ev.job, **fields)
    if was:
        conn.execute("UPDATE sessions SET machine = ? WHERE job = ? AND machine = ?", (m, ev.job, was))
    return {j["goal"]} if j.get("goal") else set()


def _goal_machine(conn, ev):
    """`goal.machine{machine, was}`: a goal handed to machine `was` (`inputs.machine`) now places its
    jobs on `machine` (the old one was retired; `roci/bin/move_machine.py`). Only that input
    changes, and only while it still names `was`."""
    g = _need(_row(conn, "goals", ev.goal), "goal", ev.goal)
    m, was = ev.body.get("machine"), ev.body.get("was")
    if not isinstance(m, str) or not m or not isinstance(was, str) or not was:
        raise Rejected("goal.machine needs machine and was")
    inputs = _load(g["inputs"]) or {}
    if inputs.get("machine") != was:
        raise Rejected(f"goal {ev.goal} is not placed on {was}")
    inputs["machine"] = m
    _update(conn, "goals", ev.goal, inputs=_j(inputs), updated=ev.ts)


def _input_sent(conn, ev):
    seq = ev.body.get("input_seq")
    r = conn.execute("SELECT sent FROM inbox WHERE seq = ?", (seq,)).fetchone()
    if r is None:
        raise Rejected(f"unknown inbox entry {seq}")
    if r[0]:
        raise Rejected(f"inbox entry {seq} was already sent")
    conn.execute("UPDATE inbox SET sent = 1 WHERE seq = ?", (seq,))


# questions

def _question_asked(conn, ev):
    b = ev.body
    errs = validate_question(b)
    if errs:
        raise Rejected("; ".join(errs))
    if _row(conn, "questions", ev.question):
        raise Rejected(f"question {ev.question} exists")
    conn.execute(
        "INSERT INTO questions(id, goal, job, text, tried, options, tags, blocking, allow_text, state,"
        " asked_of, answer, answered_by, source, created, updated, questions) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (ev.question, ev.goal, ev.job, b["text"], b.get("tried"), _j(b.get("options") or []),
         _j(b.get("tags") or []), int(bool(b.get("blocking", True))),
         # words answer one question, never several
         int(bool(b.get("allow_text", True)) and not b.get("questions")), "open", None, None, None, None, ev.ts, ev.ts,
         _j(b["questions"]) if b.get("questions") else None))
    # § 5: `holds_goal: false` keeps the goal out of `waiting_you`; there is no column for it, so
    # the fold keeps it in kv (`fold:` keys are rebuilt with the projections).
    if b.get("holds_goal") is False:
        _kv(conn, f"fold:free:{ev.question}", "1")
    if ev.job:
        j = _row(conn, "jobs", ev.job)
        if j and j["state"] == "running":
            _update(conn, "jobs", ev.job, state="waiting",
                    waiting_on=_j({"on": "question", "ref": ev.question}), updated=ev.ts)


def _open_question(conn, qid):
    q = _need(_row(conn, "questions", qid), "question", qid)
    if q["state"] != "open":
        raise Rejected(f"question {qid} is already {q['state']}")
    return q


def _question_withdrawn(conn, ev):
    _open_question(conn, ev.question)
    _update(conn, "questions", ev.question, state="withdrawn", updated=ev.ts)


_ASK_BOILERPLATE_RE = re.compile(
    r"^\s*\S+\s+(?:run\s+asked\s+in\s+(?:logs|reports)/ask(?:-\d+)?\.json|asked\s+via\s+mc-ask)\s*$", re.I
)


def _question_reframed(conn, ev):
    q = _open_question(conn, ev.question)
    if q["questions"]:
        raise Rejected(f"question {ev.question} carries several questions and is not reframed")
    b = ev.body
    text = b.get("text")
    if not isinstance(text, str) or not text.strip():
        raise Rejected("question.reframed needs non-empty text")
    text = text.strip()
    cols = {"text": text, "allow_text": 1, "updated": ev.ts}
    orig = (q.get("text") or "").strip()
    if orig and orig != text:
        tried = (q.get("tried") or "").strip()
        if _ASK_BOILERPLATE_RE.match(tried):
            tried = ""
        note = f"Original question:\n{orig}"
        cols["tried"] = f"{tried}\n\n{note}" if tried else note
    opts = b.get("options")
    if opts is not None:
        if not isinstance(opts, list):
            raise Rejected("options must be a list")
        if opts:
            errs = validate_question({"text": text, "options": opts})
            if errs:
                raise Rejected("; ".join(errs))
            orig_opts = _load(q.get("options")) or []
            orig_by_id = {o.get("id"): o.get("label") for o in orig_opts
                          if isinstance(o, dict) and o.get("id")}
            enriched = []
            for o in opts:
                if not isinstance(o, dict):
                    enriched.append(o)
                    continue
                item = dict(o)
                mt = item.get("maps_to")
                if mt and mt in orig_by_id and not item.get("maps_to_label"):
                    item["maps_to_label"] = orig_by_id[mt]
                enriched.append(item)
            cols["options"] = _j(enriched)
    _update(conn, "questions", ev.question, **cols)


def _question_routed(conn, ev):
    _open_question(conn, ev.question)
    to = ev.body.get("to")
    if not isinstance(to, str) or not to:
        raise Rejected("question.routed needs to")
    _update(conn, "questions", ev.question, asked_of=to, updated=ev.ts)


def _answer(conn, qid, text, option, by, source, ts, answers=None):
    answer = {"text": text, "option": option, **({"answers": answers} if answers else {})}
    _update(conn, "questions", qid, state="answered", answer=_j(answer),
            answered_by=by, source=source, updated=ts)


_MANAGER = ("manager", "agent:manager")


def _by_owner(conn, ev, owner_actor) -> bool:
    if ev.actor in ("you", owner_actor):
        return True
    by = ev.body.get("by")
    # A lookup may reuse an earlier answer the owner gave (its source is that question).
    if by == "lookup":
        src = _row(conn, "questions", ev.body.get("source")) if ids.is_id(ev.body.get("source"), "Q") else None
        return bool(src) and src["state"] == "answered" and src["answered_by"] in ("you", owner_actor)
    return False


def _check_answers(qid, questions, answers):
    errs = asks.problems(questions, answers)
    if errs:
        raise Rejected(f"{qid}: {'; '.join(errs)}")


def _question_answered(conn, ev, owner_actor="owner"):
    q = _open_question(conn, ev.question)
    b = ev.body
    several = _load(q["questions"])
    if several:
        _check_answers(ev.question, several, b.get("answers"))
    elif b.get("answer") is None and b.get("option") is None:
        raise Rejected("question.answered needs answer or option" if b.get("answers") is None else
                       f"{ev.question} is one question: it takes answer or option, not answers")
    # § 9: may-answer holds below the router too.
    if "product" in (_load(q["tags"]) or []) and not _by_owner(conn, ev, owner_actor):
        raise Rejected(f"only the owner answers product question {ev.question}")
    if (b.get("by") in _MANAGER or ev.actor in _MANAGER) and not b.get("source"):
        raise Rejected("the manager must cite a source")
    if several:
        _answer(conn, ev.question, asks.answer_text(several, b["answers"]), None, b.get("by"), b.get("source"), ev.ts,
                asks.chosen(several, b["answers"]))
        return
    _answer(conn, ev.question, b.get("answer"), b.get("option"), b.get("by"), b.get("source"), ev.ts)


def _you_tapped(conn, ev):
    b = ev.body
    ref, option, via = b.get("ref"), b.get("option"), b.get("via")
    if ids.is_id(ref, "Q"):
        q = _open_question(conn, ref)
        if q["questions"]:
            _check_answers(ref, _load(q["questions"]), None)
        opts = {o["id"]: o for o in (_load(q["options"]) or [])}
        if option not in opts:
            raise Rejected(f"question {ref} has no option {option!r}")
        _answer(conn, ref, opts[option].get("label", option), option, "you", via, ev.ts)
    elif ids.is_id(ref, "E"):
        e = _need(_row(conn, "effects", ref), "effect", ref)
        if e["state"] != "waiting_tap":
            raise Rejected(f"effect {ref} is {e['state']}, not waiting_tap")
        # a pick in the session's own dialog counts only from the runner, which saw the dialog open
        picked = via == PICK_VIA and str(ev.source or "").startswith("runner:")
        if via not in TAP_VIA and not picked:
            raise Rejected(f"an effect is approved only via {' or '.join(TAP_VIA)}")
        if option in ("send", "approve", "yes"):
            _update(conn, "effects", ref, state="pending", updated=ev.ts)
        elif option in ("skip", "decline", "no"):
            _update(conn, "effects", ref, state="declined", updated=ev.ts)
        else:
            raise Rejected(f"unknown effect option {option!r}")
        return {e["goal"]} if e["goal"] else set()
    elif ids.is_id(ref, "G"):
        if option != "stop":
            raise Rejected(f"unknown goal option {option!r}")
        return _set_goal_state(conn, ref, "dropped", ev.ts)
    else:
        raise Rejected(f"bad ref {ref!r}")


# effects

def _effect_requested(conn, ev):
    b = ev.body
    eid = b["effect"]
    if _row(conn, "effects", eid):
        raise Rejected(f"effect {eid} exists")
    policy = b.get("policy", "tap")
    if policy not in EFFECT_POLICIES:
        raise Rejected(f"bad policy {policy!r}")
    if not b.get("kind"):
        raise Rejected("effect.requested needs kind")
    if ev.key and conn.execute("SELECT 1 FROM effects WHERE key = ?", (ev.key,)).fetchone():
        raise Rejected(f"an effect with key {ev.key} exists")
    conn.execute(
        "INSERT INTO effects(id, key, goal, job, kind, payload, describe, policy, state, attempts, result,"
        " created, updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (eid, ev.key, ev.goal, ev.job, b["kind"], _j(b.get("payload") or {}),
         _j(b.get("describe") or {}), policy, "pending" if policy == "auto" else "waiting_tap", 0,
         None, ev.ts, ev.ts))


def _effect(conn, ev, *states):
    eid = ev.body.get("effect")
    e = _need(_row(conn, "effects", eid), "effect", eid)
    if e["state"] not in states:
        raise Rejected(f"effect {eid} is {e['state']}, not {' or '.join(states)}")
    return e


def _effect_approved(conn, ev):
    e = _effect(conn, ev, "waiting_tap")
    if ev.body.get("via") not in TAP_VIA:
        raise Rejected(f"an effect is approved only via {' or '.join(TAP_VIA)}")
    _update(conn, "effects", e["id"], state="pending", updated=ev.ts)


def _effect_declined(conn, ev):
    e = _effect(conn, ev, "waiting_tap")
    _update(conn, "effects", e["id"], state="declined", updated=ev.ts)


def _effect_sent(conn, ev):
    e = _effect(conn, ev, "pending")
    res = {"result": ev.body.get("result"), "dry_run": bool(ev.body.get("dry_run"))}
    _update(conn, "effects", e["id"], state="sent", result=_j(res), updated=ev.ts)


def _effect_reconciled(conn, ev):
    e = _effect(conn, ev, "failed")
    if ev.source != f"effect:{e['kind']}" or not isinstance(ev.body.get("result"), dict) or not ev.body["result"]:
        raise Rejected("effect.reconciled needs a receipt from the effect worker")
    res = {"result": ev.body["result"], "dry_run": False}
    _update(conn, "effects", e["id"], state="sent", result=_j(res), updated=ev.ts)


def _effect_failed(conn, ev):
    e = _effect(conn, ev, "pending")
    attempt = int(ev.body.get("attempt") or (e["attempts"] or 0) + 1)
    retry = bool(ev.body.get("retryable")) and attempt <= 3     # 3 retries, 4 tries in all
    _update(conn, "effects", e["id"], state="pending" if retry else "failed", attempts=attempt,
            result=_j({"error": str(ev.body.get("error", ""))[:2000],
                       **({"result": ev.body["result"]} if isinstance(ev.body.get("result"), dict) else {})}), updated=ev.ts)


# timers

def _timer_set(conn, ev):
    b = ev.body
    if _row(conn, "timers", b["timer"]):
        raise Rejected(f"timer {b['timer']} exists")
    if not b.get("due"):
        raise Rejected("timer.set needs due")
    conn.execute("INSERT INTO timers(id, goal, kind, ref, due, fired) VALUES(?,?,?,?,?,0)",
                 (b["timer"], ev.goal, b.get("kind"), b.get("ref"), b["due"]))


def _timer_fired(conn, ev):
    tid = ev.body.get("timer")
    t = _need(_row(conn, "timers", tid), "timer", tid)
    if t["fired"]:
        raise Rejected(f"timer {tid} already fired")
    conn.execute("UPDATE timers SET fired = 1 WHERE id = ?", (tid,))


# outside facts

def _link_matches(links: dict, values) -> list:
    out = []
    for name, v in links.items():
        vs = v if isinstance(v, list) else [v]
        if any(x in values for x in vs if isinstance(x, (str, int))):
            out.append(name)
    return out


def _update_facts(conn, ev, values, extra=None):
    touched = set()
    body = {k: v for k, v in ev.body.items() if not k.startswith("_")}
    if extra:
        body.update(extra)
    rows = conn.execute(
        "SELECT id, links, facts FROM goals WHERE state NOT IN ('done', 'dropped') ORDER BY id").fetchall()
    for gid, links, facts in rows:
        names = _link_matches(_load(links) or {}, values)
        if not names:
            continue
        f = _load(facts) or {}
        for n in names:
            f[n] = {**(f.get(n) or {}), **body}
        _update(conn, "goals", gid, facts=_j(f), updated=ev.ts)
        touched.add(gid)
    return touched


def _linear_changed(conn, ev):
    t = ev.body.get("ticket")
    return _update_facts(conn, ev, {t} if t else set())


def _jira_changed(conn, ev):
    # a Jira issue is linked by its key (`ABC-12`) or its browse URL
    b = ev.body
    return _update_facts(conn, ev, {v for v in (b.get("ticket"), b.get("url")) if isinstance(v, str) and v})


def _pr_values(b):
    vals = set()
    if b.get("url"):
        vals.add(b["url"])
    if b.get("repo") and b.get("number") is not None:
        vals.add(f"{b['repo']}#{b['number']}")
    return vals


def _pr_changed(conn, ev):
    return _update_facts(conn, ev, _pr_values(ev.body))


def _pr_merged(conn, ev):
    return _update_facts(conn, ev, _pr_values(ev.body), {"state": "merged"})


def _pr_closed(conn, ev):
    return _update_facts(conn, ev, _pr_values(ev.body), {"state": "closed"})


# health

def _kv(conn, key, value):
    if value is None:
        conn.execute("DELETE FROM kv WHERE key = ?", (key,))
    else:
        conn.execute("INSERT INTO kv(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                     (key, value))


def _core_paused(conn, ev):
    _kv(conn, f"fold:paused:{ev.body.get('scope') or 'all'}", ev.ts)


def _core_resumed(conn, ev):
    _kv(conn, f"fold:paused:{ev.body.get('scope') or 'all'}", None)


def _core_started(conn, ev):
    _kv(conn, "fold:core.started", _j({"ts": ev.ts, "version": ev.body.get("version")}))


def _runner_online(conn, ev):
    _kv(conn, f"fold:runner:{ev.body.get('machine') or ev.source}", ev.ts)


HANDLERS = {
    "goal.created": _goal_created, "goal.step": _goal_step, "goal.state": _goal_state,
    "job.created": _job_created, "job.leased": _job_leased, "job.started": _job_started,
    "job.progress": _job_progress, "job.waiting": _job_waiting, "job.resumed": _job_resumed,
    "job.result": _job_result, "job.lost": _job_lost, "job.retry": _job_retry,
    "job.cancelled": _job_cancelled, "job.cleaned": _job_cleaned,
    "session.started": _session_started, "session.status": _session_status,
    "session.reattached": _session_reattached, "session.resumed": _session_resumed,
    "session.closed": _session_closed, "session.agent_session": _session_agent_session,
    "session.woke": _session_woke,
    "session.input.queued": _input_queued,
    "session.input.sent": _input_sent, "session.input.withdrawn": _input_withdrawn,
    "goal.fact": _goal_fact, "goal.link": _goal_link, "goal.said": _goal_said,
    "goal.inputs": _goal_inputs, "goal.words": _goal_words, "job.worker": _job_worker,
    "job.machine": _job_machine, "goal.machine": _goal_machine,
    "question.asked": _question_asked, "question.routed": _question_routed,
    "question.answered": _question_answered, "question.withdrawn": _question_withdrawn,
    "question.reframed": _question_reframed,
    "you.tapped": _you_tapped,
    "effect.requested": _effect_requested, "effect.approved": _effect_approved,
    "effect.declined": _effect_declined, "effect.sent": _effect_sent, "effect.failed": _effect_failed,
    "effect.reconciled": _effect_reconciled,
    "timer.set": _timer_set, "timer.fired": _timer_fired,
    "linear.ticket.changed": _linear_changed, "jira.issue.changed": _jira_changed,
    "github.pr.changed": _pr_changed,
    "github.pr.merged": _pr_merged, "github.pr.closed": _pr_closed,
    "core.paused": _core_paused, "core.resumed": _core_resumed, "core.started": _core_started,
    "runner.online": _runner_online,
}
