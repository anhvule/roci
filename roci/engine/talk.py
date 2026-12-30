"""Carrying out a talk plan (`roci.talk`): the store half of "prompt any goal".

- `goal_worker(store, registry, goal, jobs)`: the goal's worker — its newest job's, else
  `inputs.worker`, else the pack's `route` hook on the goal view; None when unknown.
- `plan_for(store, registry, gid, reason)`: the plan for a goal now.
- `message(store, registry, gid, text, …)`: plan and carry out in one transaction: queue the owner's
  words on the job the plan names, or start a talk job (`resume` / `fresh`) and queue them there.
  `text=None` (open) starts a talk job only when no live session exists.
- `hears(store, registry, gid)`: the goal's workflow takes the owner's words itself (`[said]`). `message` then
  hands them to it instead of a session: event `goal.said`, or the answer to the question that is open.
- `rehome(store, registry, now)`: retries owner input on closed or gone finished sessions and
  saved goal messages stranded behind a sleeping session. Each move withdraws and requeues the
  input once. A cutover skips input from before the first run. When a move fails, the owner is told.
- `tell_unsure(store, registry, events, now)`: tells the owner once about each message that a talk job
  could not confirm (`unsure_inputs` in its result) or that may not have reached the session of a run
  job or a done job (`session.input.unconfirmed`), and about each such answer he gave to a job's question.
- `mark_answers(store)`: at the first core step with this code, where the answers he is told about begin.
- `undelivered(store, registry, now, upto)`: tells the owner once about each answer he gave to a job's question
  that can never be typed (its job is over, or a retry dropped it), after making sure that it never is.
- `closed_dialogs(store, now)`: withdraws the line Roci queued when it closed a dialog, once the session that had
  the dialog can never take it.
- `keep(store, registry, now)`: the core step's pass that keeps every unfinished goal's agent
  session open: a goal with no live session gets a keep talk job (resume by id, idle; else a fresh
  agent with nothing typed), once per lost terminal.
"""

from __future__ import annotations

import json
import logging
import re

from .. import ids, talk
from ..keypress import stored_old_press
from ..model import GOAL_ACTIVE, GOAL_FINAL, JOB_ACTIVE, PICK_VIA, Event, RequestEffect

CUTOVER = "core:rehome:cutover"
ANSWERS_CUTOVER = "core:answers:cutover"
UNDELIVERED_CUTOVER = "core:undelivered:cutover"
SETTLED = "core:settled:answers"    # kv: how far `undelivered` has looked (`_unqueued`)
_ANSWER = "answer:"             # `from` of a typed answer: `answer:<Q>` (`Runner._queue_answers`)
_log = logging.getLogger("roci.engine.talk")


def _sorted(rows):
    return sorted(rows, key=lambda r: ids.id_num(r["id"]) if ids.is_id(r.get("id")) else 0)


def gather(store, gid: str) -> tuple:
    """`(goal, jobs, sessions)` for `talk.plan`: every job of the goal (talk jobs too) and every
    session of those jobs (closed ones too), in id order."""
    g = store.get_goal(gid)
    if g is None:
        raise KeyError(gid)
    jobs = store.list_jobs(goal=gid)
    sessions = _sorted([s for j in jobs for s in store.list_sessions(job=j["id"])])
    # what `talk.unused_fresh` needs: input typed into the session itself, a fresh recovery of it
    typed = typed_sessions(store, gid)
    fresh = {(e.body or {}).get("session") for e in store.events(goal=gid, type="session.resumed")
             if not e.rejected and (e.body or {}).get("how") == "fresh"}
    from .. import sleep
    asleep = sleep.asleep_ids(store.events(goal=gid, type=[sleep.SLEPT, sleep.WOKE]))
    for s in sessions:
        s["typed"] = s.get("id") in typed
        s["fresh_resume"] = s.get("id") in fresh
        s["asleep"] = s.get("id") in asleep
    return g, jobs, sessions


def typed_sessions(store, gid: str) -> set:
    """The sessions of a goal that had input typed into them: `session.input.sent` names its
    session (the runner sets it); an older one without counts for the newest session of its job
    started before it."""
    started = {}
    for e in store.events(goal=gid, type="session.started"):
        if not e.rejected:
            started.setdefault(e.job, []).append((e.seq, (e.body or {}).get("session")))
    out = set()
    for e in store.events(goal=gid, type="session.input.sent"):
        if e.rejected:
            continue
        sid = (e.body or {}).get("session")
        if not sid:
            before = [s for seq, s in started.get(e.job, []) if seq < e.seq]
            sid = before[-1] if before else None
        if sid:
            out.add(sid)
    return out


def live_workers(registry) -> set | None:
    if registry is None or not getattr(registry, "workers", None):
        return None
    live = {n for n, w in registry.workers.items() if getattr(w, "live", False)}
    return live | {a for a, n in (getattr(registry, "aliases", None) or {}).items() if n in live}


def goal_worker(store, registry, goal: dict, jobs: list) -> str | None:
    canon = getattr(registry, "canonical", None) or (lambda n: n)
    for j in reversed(jobs):
        if j.get("worker") and j.get("mode") != "cleanup":
            return canon(j["worker"])
    w = (goal.get("inputs") or {}).get("worker")
    if isinstance(w, str) and w.strip():
        name = w.strip()
        if registry is None or registry.worker(name) is not None:
            return canon(name)
    if registry is None:
        return None
    wf = registry.workflow(goal.get("workflow"))
    fn = getattr(registry.hooks_for(wf.name), "route", None) if wf is not None else None
    if not callable(fn):
        return None
    try:
        name = fn(store.goal_view(goal["id"]))
    except Exception as e:  # a route hook that cannot decide for this goal: no worker
        _log.debug("route hook gave no worker for %s: %s: %s", goal["id"], type(e).__name__, e)
        return None
    return canon(name) if isinstance(name, str) and name and name != "manager" else None


def plan_for(store, registry, gid: str, reason: str = "message") -> talk.Plan:
    g, jobs, sessions = gather(store, gid)
    return talk.plan(g, jobs, sessions, registry, goal_worker(store, registry, g, jobs), reason=reason,
                     live_workers=live_workers(registry))


def _job_created(p: talk.Plan, goal: dict, registry, key: str, now: str, actor: str, source: str) -> Event:
    canon = getattr(registry, "canonical", None) or (lambda n: n)
    body = {"step": talk.TALK, "kind": talk.TALK, "mode": talk.TALK, "worker": canon(p.worker),
            "inputs": talk.talk_inputs(p, goal), "attempt": 1}
    if p.agent:
        body["agent"] = p.agent
    if p.machine:
        body["machine"] = p.machine
    return Event("job.created", body, source=source, actor=actor, goal=goal["id"], key=key, ts=now)


def hears(store, registry, gid: str):
    """The workflow of the goal when it takes the owner's words itself, else None."""
    g = store.get_goal(gid)
    wf = registry.workflow(g["workflow"]) if g and registry is not None else None
    return wf if wf is not None and wf.said else None


def would_take(store, registry, wf, gid: str, text: str = "") -> tuple:
    """`(how, reply)` of the workflow's `said.take` hook now: how is take, answer or refuse. Changes nothing.
    A hook that fails refuses: the goal's page and the owner's other messages do not depend on it."""
    try:
        view = store.goal_view(gid)
        view.registry = registry
        how, reply = getattr(registry.hooks_for(wf.name), wf.said["take"])(view, text)
        if how not in ("take", "answer", "refuse"):
            raise ValueError(f"it returned {how!r}, not take, answer or refuse")
    except Exception:  # noqa: BLE001 — a pack's own code
        _log.exception("%s: the hook %s of the workflow %s failed", gid, wf.said["take"], wf.name)
        return "refuse", f"{gid} cannot take words now: its workflow failed on them. The core's log says why."
    if how == "answer" and _takes_words(store, gid) is None:
        return "refuse", f"The question of {gid} is answered already. Write again in a moment."
    return how, reply


def _takes_words(store, gid: str):
    """The goal's newest open question that takes the owner's words."""
    return next((q for q in reversed(store.list_questions(goal=gid, state="open")) if q.get("allow_text")), None)


def _to_workflow(store, registry, wf, gid: str, text: str, *, key: str, now: str, actor: str, source: str) -> tuple:
    """The owner's words go to the goal's workflow. A parked goal opens again for them."""
    text = text.partition(" (via Roci): ")[2] or text
    with store.tx():
        first = store.event_by_key(f"{key}:said")
        if first is not None and not first.rejected:
            return talk.Plan("flow", f"{gid} has these words already.", gid), None, first
        how, reply = would_take(store, registry, wf, gid, text)
        if how == "refuse":
            return talk.Plan("refuse", reply, gid), None, None
        goal, refs = store.get_goal(gid), {"goal": gid}
        body, type_ = {"text": text, "via": source}, "goal.said"
        if how == "answer":
            refs = {"question": _takes_words(store, gid)["id"]}
            body, type_ = {"answer": text, "by": "you", "source": source}, "question.answered"
        ev = store.record(Event(type_, body, source=source, actor=actor, key=f"{key}:said", ts=now, **refs))
        if ev.rejected:
            return talk.Plan("refuse", f"{gid}: {ev.rejected}; nothing was sent.", gid), None, None
        if goal["state"] == "parked":
            store.record(Event("goal.state", {"state": "open", "reason": "the owner wrote to it"}, source=source, actor=actor,
                               goal=gid, key=f"{key}:open", ts=now))
        return talk.Plan("flow", reply, gid), None, ev


def message(store, registry, gid: str, text: str | None, *, sender: str, key: str, now: str,
            reason: str = "message", actor: str | None = None, source: str = "core",
            extra: dict | None = None) -> tuple:
    """Plan and carry out, atomically. Returns `(plan, talk job id or None, queued event or None)`.
    `text` is queued as given (callers add the `<owner> (via Roci): ` prefix); `extra` goes into the
    queued body. A refusal changes nothing. The same `key` twice writes nothing the second time and
    returns the talk job and queued event the first call made."""
    actor = actor or sender
    wf = hears(store, registry, gid) if text is not None and reason == "message" else None
    if wf is not None:
        return _to_workflow(store, registry, wf, gid, text, key=key, now=now, actor=sender, source=source)
    with store.tx():
        first_job = store.event_by_key(f"{key}:job")
        first_q = store.event_by_key(f"{key}:queued")
        if (first_job is not None and not first_job.rejected) or (first_q is not None and not first_q.rejected):
            p = plan_for(store, registry, gid, reason)
            return p, (first_job.job if first_job is not None and not first_job.rejected else None), first_q
        p = plan_for(store, registry, gid, reason)
        if p.how == "refuse":
            return p, None, None
        goal = store.get_goal(gid)
        job = p.job
        new = None
        if p.new_job:
            ev = store.record(_job_created(p, goal, registry, f"{key}:job", now, actor, source))
            if ev.rejected:
                p.how, p.text = "refuse", f"{gid}: {ev.rejected}; nothing was sent."
                return p, None, None
            job = new = ev.job
        queued = None
        if text is not None and job:
            queued = store.record(Event("session.input.queued",
                                        {**(extra or {}), "job": job, "text": text, "from": sender},
                                        source=source, actor=actor, job=job, key=f"{key}:queued", ts=now))
        return p, new, queued


def rehome(store, registry, now: str, owner_actors=None) -> list:
    """The rehome pass. Returns `[(input seq, plan or None, why or None)]` for each item handled now.

    The first run stores a cutover (kv `core:rehome:cutover` = the newest event seq then): input
    queued at or before it is never rehomed, so old unsent words are not replayed after a deploy.
    A moved item's new body carries `rehomed_from: <its seq>`, and such an item never moves again.
    An item for a step the goal is not at (`only_at`) is withdrawn where it waits, as the runner does with one
    in an open session: no talk job starts for it, and nobody is told.
    An item that cannot move (a second hop, a goal that is over, a talk job that ended failed or
    lost, a plan that refuses) is withdrawn with the reason and the owner is told once
    (`telegram.send`, kind problem, keyed by the item), so it is never looked at again."""
    owners = set(owner_actors or ()) | {getattr(store, "owner_actor", "owner"), "you"}
    raw = store.kv_get(CUTOVER)
    if raw is None:
        store.kv_set(CUTOVER, store.last_seq())
        return []
    cutover = int(raw)
    pending = [i for i in store.inbox(unsent_only=True) if (i.get("seq") or 0) > cutover]
    if not pending:
        return []
    jobs_of = {}
    for item in pending:
        j = store.get_job(item["job"])
        if j is not None:
            jobs_of.setdefault(j["goal"], []).append(item)
    out = []
    for gid in sorted(jobs_of, key=lambda g: ids.id_num(g) if ids.is_id(g) else 0):
        g, jobs, sessions = gather(store, gid)
        events = {item["seq"]: store.get_event(item["seq"]) for item in jobs_of[gid]}
        hopped = {seq for seq, e in events.items() if e and (e.body or {}).get("rehomed_from") is not None}
        # Older queues carry no routing intent of their own. The command key distinguishes
        # messages for the goal from instructions that were deliberately sent to a specific job.
        message_keys = {f"{cmd['key']}:queued" for cmd in store.commands(type="MessageGoal", goal=gid)}
        directed = {seq for seq, e in events.items() if e and _first_queued(store, e).key in message_keys}
        for item, why in talk.rehome_items(g, jobs, sessions, jobs_of[gid], owners, cutover=cutover,
                                           hopped=hopped, goal_messages=directed):
            seq = item["seq"]
            if store.event_by_key(f"inbox:{seq}:rehome") is not None:
                continue
            e = events[seq]
            only_at = (e.body or {}).get("only_at") if e is not None else None
            if why is None and only_at and only_at != g.get("step"):
                why = f"the goal left {only_at} (now {g.get('step')})"      # the runner's words (`Runner._pending`)
                store.record(Event("session.input.withdrawn", {"job": item["job"], "input_seq": seq, "reason": why},
                                   source="core", actor="core", job=item["job"], key=f"inbox:{seq}:rehome", ts=now))
                out.append((seq, None, why))
                continue
            with store.tx():
                p = None
                if why is None:
                    p = plan_for(store, registry, gid, "message")
                    if p.how == "refuse":
                        why = p.text
                    elif p.job == item["job"]:
                        continue   # the target became current again before the move
                if why is not None:
                    _drop(store, registry, gid, item, why, now)
                    out.append((seq, p, why))
                    continue
                w = store.record(Event("session.input.withdrawn", {
                    "job": item["job"], "input_seq": seq,
                    "reason": f"routed to the goal's current session through {p.how} ({p.job or 'a talk job'})"},
                    source="core", actor="core", job=item["job"], key=f"inbox:{seq}:rehome", ts=now))
                if w.rejected:
                    continue
                extra = {"rehomed_from": seq}
                if e is not None:
                    for field in ("only_at", "order"):
                        if field in (e.body or {}):
                            extra[field] = e.body[field]
                text = item["text"] if seq in directed else _unprefixed(item["text"], p)
                message(store, registry, gid, text, sender=item.get("sender") or "you",
                        key=f"rehome:{seq}", now=now, actor="core", extra=extra)
            out.append((seq, p, None))
    return out


def _first_queued(store, ev):
    """The event that first queued the input of `ev`: an input the runner certainly did not type is queued
    again (`inbox:<seq>:again`), and its `order` is the seq of the first one."""
    order = (ev.body or {}).get("order")
    if not re.fullmatch(r"inbox:\d+:again", str(ev.key or "")) or not isinstance(order, int):
        return ev
    return store.get_event(order) or ev


def _unprefixed(text: str, p) -> str:
    """Words that start with the run's own resume command (a workflow's `<resume> — Roci: …`) lose
    it when a woken session is typed that command first anyway."""
    cmd = (p.command or "").strip() if p is not None and p.wake else ""
    t = str(text or "")
    matched = ""
    if cmd and t.startswith(cmd):
        matched = cmd
    elif cmd and cmd[:1] in ("/", "$") and t[:1] in ("/", "$") and t[1:].startswith(cmd[1:]):
        matched = t[:len(cmd)]
    if matched:
        rest = t[len(matched):].lstrip()
        rest = rest[1:].lstrip() if rest[:1] in ("—", "-", ":") else rest
        return rest or t
    return t


def _shown(text) -> str:
    words = str(text or "")
    return words if len(words) <= 300 else words[:299] + "…"


def _drop(store, registry, gid: str, item: dict, why: str, now: str) -> None:
    """Withdraw an item rehome will not move, and tell the owner once."""
    from .core import apply
    seq = item["seq"]
    store.record(Event("session.input.withdrawn", {"job": item["job"], "input_seq": seq,
                                                   "reason": f"not delivered: {why}"[:500]},
                       source="core", actor="core", job=item["job"], key=f"inbox:{seq}:rehome", ts=now))
    sender = str(item.get("sender") or "")
    if sender.startswith(_ANSWER):
        q = store.get_question(sender[len(_ANSWER):])
        if _typed_for_him(store, q):
            _tell_undelivered(store, registry, gid, q, why, now)
        return
    shown = _shown(item.get("text"))
    apply(store, [RequestEffect(key=f"inbox:{seq}:rehome:told", goal=gid, kind="telegram.send", payload={
        "kind": "problem", "goal": gid,
        "text": f"{gid}: your words were not delivered ({why}). They were: {shown}"})], now, registry)


def mark_answers(store) -> None:
    """The first core step with this code stores a cutover (kv `core:answers:cutover` = the newest event
    seq then): an answer typed at or before it never causes a message. `core:undelivered:cutover` does the
    same for answers that are never typed: a question asked at or before it never causes one."""
    for key in (ANSWERS_CUTOVER, UNDELIVERED_CUTOVER):
        if store.kv_get(key) is None:
            store.kv_set(key, store.last_seq())


def _owners(store) -> set:
    return {getattr(store, "owner_actor", "owner"), "you"}


def _his_answer(q: dict) -> str:
    """The question and his answer, on lines of their own (a question may end without a full stop)."""
    answer, option = q.get("answer"), q.get("option")
    if option:
        label = next((o.get("label") for o in q.get("options") or [] if o.get("id") == option), None)
        answer = f"{option}: {label}" if label and label != option else option
    return f"The question was: {_shown(q.get('text'))}\nYour answer was: {_shown(answer)}"


def _lost_answer(store, gid: str, qid: str, seq: int, owners) -> str | None:
    """What the owner is told when his answer to question `qid`, typed as input `seq`, may not have
    arrived. None when he did not give it himself (the manager, a worker, or a lookup that used an
    earlier answer of his) or when it was typed before the cutover (`mark_answers`)."""
    q = store.get_question(qid)
    if q is None or q.get("answered_by") not in owners:
        return None
    cutover, sent = store.kv_get(ANSWERS_CUTOVER), store.event_by_key(f"inbox:{seq}:sent")
    if cutover is None or sent is None or sent.seq <= int(cutover):
        return None
    return (f"{gid}: your answer to {qid} may not have reached the agent. Roci could not confirm it and did not "
            "type it again. Look at the session, and send it again if it is missing.\n"
            f"{_his_answer(q)}")


def _typed_for_him(store, q: dict | None) -> bool:
    """Whether the answer to `q` is one he gave himself and one the runner types: not a question tagged
    `blocked`, not an answer picked in the session's own dialog, and not a question the core asked for a
    workflow, which reads the answer itself. False for a question from before the cutover."""
    if q is None or not q.get("job") or q.get("answered_by") not in _owners(store):
        return False
    if "blocked" in (q.get("tags") or []) or q.get("source") == PICK_VIA:
        return False
    asked = next((e for e in store.events(goal=q["goal"], type="question.asked") if e.question == q["id"]), None)
    cutover = store.kv_get(UNDELIVERED_CUTOVER)
    return asked is not None and asked.source != "core" and cutover is not None and asked.seq > int(cutover)


def _tell_undelivered(store, registry, gid: str, q: dict, why: str, now: str) -> None:
    from .core import apply
    over = (store.get_goal(gid) or {}).get("state") in GOAL_FINAL       # it takes no message any more
    text = (f"{gid}: your answer to {q['id']} did not reach the agent: {why.rstrip('.')}. Roci did not type it and "
            f"will not.{'' if over else ' If it still matters, send it to the goal as a new message.'}\n{_his_answer(q)}")
    apply(store, [RequestEffect(key=f"answer:{q['id']}:undelivered:told", goal=gid, kind="telegram.send", payload={
        "kind": "problem", "goal": gid, "text": text})], now, registry)


def _of_earlier_attempt(store, q: dict, job: dict) -> str | None:
    """Why the answer to `q` is not for the job's newest session: the job was started again after the question
    (what `Runner._stale_question` drops). None when it is, or when the new session is not started yet."""
    sessions = _sorted(store.list_sessions(job=job["id"]))
    if not sessions or int(sessions[-1].get("attempt") or 1) <= 1:
        return None
    started = next((e.ts for e in store.events(job=job["id"], type="session.started")
                    if (e.body or {}).get("session") == sessions[-1]["id"]), None)
    return (f"{job['id']} was started again after the question, and the new session gets no answer to an older one"
            if started and q["created"] < started else None)


def _never_typed(store, q: dict, job: dict, queued: bool, upto: int) -> str | None:
    """Why the answer to `q` can never be typed into the session of `job` (which holds it when it is
    `queued`), or None while it still can. Events after `upto` are not evaluated yet: the workflow may
    start a failed or lost job again at once."""
    jid, state = job["id"], job.get("state")
    sessions = _sorted(store.list_sessions(job=jid))
    s = sessions[-1] if sessions else None
    if state in JOB_ACTIVE:
        return _of_earlier_attempt(store, q, job)
    if state in ("failed", "lost"):
        ends = store.events(job=jid, type=["job.result", "job.lost"])
        if ends and ends[-1].seq > upto:
            return None
        return f"{jid} failed" if state == "failed" else f"{jid} was lost"
    if state != "done":
        return f"{jid} was cancelled" if state == "cancelled" else f"{jid} is over and its session closed"
    if not queued or s is None or job.get("mode") not in ("run", talk.TALK):    # the runner types into no other done job
        return f"{jid} had already finished"
    earlier = _of_earlier_attempt(store, q, job)
    if earlier:
        return earlier
    if not s.get("closed") and s.get("status") not in talk.GONE:
        return None                 # typed once the agent is at rest
    if _asleep(store, job):
        return None                 # `rehome` wakes the session with it
    return f"{jid} finished and its session closed first"


def _asleep(store, job: dict) -> bool:
    from .. import sleep
    sessions = _sorted(store.list_sessions(job=job["id"]))
    return bool(sessions and sessions[-1].get("closed")) and sessions[-1]["id"] in sleep.asleep_ids(
        store.events(goal=job["goal"], type=[sleep.SLEPT, sleep.WOKE]))


def _unqueued(store) -> tuple:
    """`(questions, mark)`: the questions whose answer he gave, the runner types and nobody has queued yet
    (no `<Q>:typed` event), in the order they were asked. Only answers newer than the stored mark are looked at,
    and the ones that still waited then (`waiting`). All others are settled for good: an answer never changes, nor
    who gave it. Another owner actor in the config makes other answers his, so then all are looked at again."""
    actor = getattr(store, "owner_actor", "owner")
    old = json.loads(store.kv_get(SETTLED) or "{}")
    if old.get("actor") != actor:
        old = {"actor": actor, "seq": 0, "waiting": []}
    new, last = store.answered_after(old["seq"])
    waiting = set(old["waiting"])
    found = [q for q in _sorted(filter(None, map(store.get_question, waiting | new)))
             if q["state"] == "answered" and store.event_by_key(f"{q['id']}:typed") is None
             and (q["id"] in waiting or _typed_for_him(store, q))]
    return found, {"actor": actor, "seq": last}


def undelivered(store, registry, now: str, upto: int, owner_name: str = "Owner") -> list:
    """The owner is told once about each answer of his to a job's question that can never be typed
    (`_never_typed`), whether it waits in the inbox or was never queued. First the answer is withdrawn; one
    never queued is claimed under the runner's own key (`<Q>:typed`) and withdrawn in the same transaction,
    so a late runner cannot type it. An answer whose typing started (`session.input.sent`) is no longer in the
    inbox and cannot be withdrawn: that is `tell_unsure`'s case. An answer that is settled is not looked at again
    (`_unqueued`); after an error the whole pass is done again. The runner does not look for new answers of an
    active job whose session is asleep, so one given just before it fell asleep is queued here: that wakes it.
    Returns the questions told now."""
    cutover = store.kv_get(UNDELIVERED_CUTOVER)
    if cutover is None:
        return []
    found = [(store.get_question(i["sender"][len(_ANSWER):]), i) for i in store.inbox(unsent_only=True)
             if str(i.get("sender") or "").startswith(_ANSWER)]
    unqueued, mark = _unqueued(store)
    out, waiting = [], []
    for q, item in found + [(q, None) for q in unqueued]:
        job = store.get_job(item["job"] if item else q["job"])
        if job is None or q is None:
            continue
        if item and not _typed_for_him(store, q):
            why = _of_earlier_attempt(store, q, job)
            if why:                 # not his to hear of, but it must not wait there for ever
                store.record(Event("session.input.withdrawn", {
                    "job": job["id"], "input_seq": item["seq"], "reason": f"not delivered: {why}"[:500]},
                    source="core", actor="core", job=job["id"], key=f"inbox:{item['seq']}:rehome", ts=now))
            continue
        why = _never_typed(store, q, job, item is not None, upto)
        if why is None:
            if item is None and job.get("state") in JOB_ACTIVE and _asleep(store, job):
                store.record(Event("session.input.queued", {
                    "job": job["id"], "text": talk.format_answer(q, owner_name, getattr(store, "owner_actor", "owner")),
                    "from": f"{_ANSWER}{q['id']}"}, source="core", actor="core", job=job["id"],
                    key=f"{q['id']}:typed", ts=now))
            elif item is None:
                waiting.append(q["id"])
            continue
        with store.tx():
            seq = item["seq"] if item else store.record(Event("session.input.queued", {
                "job": job["id"], "text": _shown(q.get("answer")), "from": f"{_ANSWER}{q['id']}"}, source="core",
                actor="core", job=job["id"], key=f"{q['id']}:typed", ts=now)).seq
            w = store.record(Event("session.input.withdrawn", {
                "job": job["id"], "input_seq": seq, "reason": f"not delivered: {why}"[:500]}, source="core",
                actor="core", job=job["id"], key=f"inbox:{seq}:rehome", ts=now))
            if not w.rejected:
                _tell_undelivered(store, registry, job["goal"], q, why, now)
                out.append(q["id"])
    mark = json.dumps({**mark, "waiting": waiting})
    if mark != store.kv_get(SETTLED):
        store.kv_set(SETTLED, mark)
    return out


def _line_over(store, item: dict, first: int) -> str | None:
    """Why the line of a closed dialog, first queued as event `first` and now waiting as `item`, can never be
    typed into the session that had the dialog (`talk.session_before`), or None while it still can: into an
    active job in that same session, and into a done job while that session is open."""
    line, job = store.get_event(first), store.get_job(item["job"])
    if job is None or line is None or line.job != job["id"]:
        return "it was moved away from the job that had the dialog"
    jid, state = job["id"], job.get("state")
    sessions = _sorted(store.list_sessions(job=jid))
    started = [(e.seq, (e.body or {}).get("session")) for e in store.events(job=jid, type="session.started")
               if not e.rejected]
    sid = talk.session_before(started, first)
    s = next((x for x in sessions if x["id"] == sid), None)
    if s is None:
        return "the session that had the dialog is not known"
    if sessions[-1]["id"] != sid or int(job.get("attempt") or 1) != int(s.get("attempt") or 1):
        return f"{jid} was started again, and the new session never had the dialog"
    if state in JOB_ACTIVE:
        return None                 # typed once the agent is at rest; a lost terminal comes back as this session
    if state != "done":
        return f"{jid} failed" if state == "failed" else f"{jid} was {state}"
    if job.get("mode") not in ("run", talk.TALK):
        return f"{jid} had already finished"
    if not s.get("closed") and s.get("status") not in talk.GONE:
        return None
    return f"{jid} finished and its session closed first"


def closed_dialogs(store, now: str) -> list:
    """The line Roci queues when it closes a dialog whose card was answered in Roci (`Runner._dialog_close`, also
    a copy of it: `talk.closed_dialog_line`) is withdrawn once the session that had the dialog can never take it
    (`_line_over`). So it is never typed into the new session of a job that was started again, also by a runner
    that does not know this rule, and it does not wait for ever. Nobody is told: the line is a note to that one
    agent, and the answer on the card is the workflow's, which has it. Lines from before this code are read the
    same way. Returns the seqs withdrawn now."""
    out = []
    for item in store.inbox(unsent_only=True):
        if item.get("sender") != talk.DIALOG_LINE_FROM:
            continue

        def get(n):
            ev = store.get_event(n)
            return (ev.key, ev.body) if ev is not None and ev.type == "session.input.queued" else None
        first = talk.closed_dialog_line(get, item["seq"])
        why = _line_over(store, item, first) if first is not None else None
        if why is None:
            continue
        w = store.record(Event("session.input.withdrawn", {
            "job": item["job"], "input_seq": item["seq"], "reason": f"not delivered: {why}"[:500]},
            source="core", actor="core", job=item["job"], key=f"inbox:{item['seq']}:withdrawn", ts=now))
        out += [] if w.rejected else [item["seq"]]
    return out


def _unsure_text(store, job: dict, seq, late: bool, owners) -> str | None:
    """What the owner is told about input `seq` of `job`, or None when it is not his to hear of."""
    if not isinstance(seq, int) or isinstance(seq, bool):
        return None
    gid, q = job["goal"], store.get_event(seq)
    if q is None or q.type != "session.input.queued" or q.job != job["id"]:
        return None
    if stored_old_press(store, seq):
        return None                 # a key press that an older runner typed as text
    sender = (q.body or {}).get("from")
    if isinstance(sender, str) and sender.startswith(_ANSWER):
        return _lost_answer(store, gid, sender[len(_ANSWER):], seq, owners)
    if late and sender not in owners:
        return None
    unsent = store.event_by_key(f"inbox:{seq}:withdrawn") if late and job.get("state") == "done" else None
    if unsent is not None and not unsent.rejected:      # certainly not typed (`Runner._give_up_words`)
        why = str((unsent.body or {}).get("reason") or "").removeprefix("not delivered: ")
        return (f"{gid}: your words were not delivered ({why}). If they still matter, type them in its terminal "
                f"yourself. They were: {_shown((q.body or {}).get('text'))}")
    return (f"{gid}: a message may not have reached the agent. Roci could not confirm it and did not "
            "type it again. Look at the session, and send it again if it is missing. It was: "
            f"{_shown((q.body or {}).get('text'))}")


def tell_unsure(store, registry, events, now: str) -> list:
    """For each message that `events` name as one which may not have reached the agent: one
    `telegram.send` problem, keyed by it, with its words. A talk job's result names them in
    `unsure_inputs`; `session.input.unconfirmed` names one typed into the session of a run job or of a
    done talk job, told only when the owner wrote it (workflow input is not his to send again), or withdrawn
    from a done job because it could not be typed safely: then he is told so, and why. An answer to
    a question is told only when he gave it, with the question (`_lost_answer`). Both come from the
    runner; an older one sends neither. Nothing is queued again: they may have arrived. An error on one message
    is raised after the others were told. Returns the seqs told now."""
    from .core import apply
    owners = _owners(store)
    out, failed = [], None
    for ev in events:
        b = ev.body or {}
        late = ev.type == "session.input.unconfirmed"
        seqs = [b.get("input_seq")] if late else b.get("unsure_inputs")
        if not (late or ev.type == "job.result") or ev.rejected or not ev.job or not isinstance(seqs, list):
            continue
        job = store.get_job(ev.job)
        if job is None or not (late or talk.is_talk(job)):
            continue
        gid = job["goal"]
        for seq in seqs:
            try:
                text = _unsure_text(store, job, seq, late, owners)
                if text is not None and apply(store, [RequestEffect(
                        key=f"inbox:{seq}:unsure:told", goal=gid, kind="telegram.send",
                        payload={"kind": "problem", "goal": gid, "text": text})], now, registry):
                    out.append(seq)
            except Exception as e:     # noqa: BLE001 — raised below
                _log.debug("telling the owner about input %s failed: %s: %s", seq, type(e).__name__, e)
                failed = failed or e
    if failed is not None:
        raise failed
    return out


def keep(store, registry, now: str) -> list:
    """The keep pass: every unfinished goal that has had an agent session (or is an adopted run)
    and has no live one gets a keep talk job (`reason = "keep"`): the runner resumes the exact agent
    session by id, idle, in the goal's own space, or opens a fresh agent in the worker's folder with
    nothing typed. Keyed `<goal>:keep:<newest session id | start>`, so each lost terminal is brought
    back once; a keep job that ended failed or lost stops the pass for that goal and the owner is
    told once. Returns `[(goal, plan)]` for each job started or refusal told now."""
    agents = set((getattr(registry, "agents", None) or {})) or None
    out = []
    goals = store.list_goals(state=[*GOAL_ACTIVE, "parked"])
    for g in goals:
        gid = g["id"]
        _, jobs, sessions = gather(store, gid)
        stopped = talk.keep_stopped(g, jobs)
        if stopped is not None:
            key = f"{gid}:keep:stopped:{stopped['id']}"
            if store.event_by_key(key) is None and not store.has_command(key):
                from .core import apply
                apply(store, [RequestEffect(key=key, goal=gid, kind="telegram.send", payload={
                    "kind": "problem", "goal": gid,
                    "text": f"{gid}: Roci could not bring its session back ({stopped['id']} ended "
                            f"{stopped['state']}). Run `roci open {gid}` to try again, or open it yourself."})],
                      now, registry)
            continue
        src = talk.keep_source(g, jobs, sessions, agents)
        if src is None:
            continue
        key = f"{gid}:keep:{src}"
        # a keep job that was cancelled (by hand, or by a goal action) does not use up its key: the
        # next one gets `:again<n>` (at most 3 more), so a terminal closed later still comes back
        for n in range(1, 4):
            prev = store.event_by_key(f"{key}:job")
            pj = store.get_job(prev.job) if prev is not None and prev.job else None
            if pj is None or pj.get("state") != "cancelled":
                break
            key = f"{gid}:keep:{src}:again{n}"
        if store.event_by_key(f"{key}:job") is not None or store.kv_get(f"core:keep:refused:{key}"):
            continue
        p, job, _ = message(store, registry, gid, None, sender="core", key=key, now=now, reason="keep",
                            actor="core")
        if p.how != "refuse":
            if job:
                out.append((gid, p))
            continue        # live, busy or recover: the session is there or coming back; nothing to do
        store.kv_set(f"core:keep:refused:{key}", p.text[:500])     # tried once; `roci open` retries
        from .core import apply
        apply(store, [RequestEffect(key=f"{key}:refused:told", goal=gid, kind="telegram.send", payload={
            "kind": "problem", "goal": gid,
            "text": f"{p.text} Run `roci open {gid}` to try again, or open it yourself."[:1000]})],
              now, registry)
        out.append((gid, p))
    return out
