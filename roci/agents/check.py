"""The action checker (CONTRACTS § 13). Pure: no I/O, no clock.

An agent's reply is data. `check(agent, out, state)` turns it into the actions code may carry
out, each a dict with `type`. An action that is not on the agent's list, names something that
does not exist, or breaks a rule becomes `{"type": "note", "text": <why>}`; nothing else
survives. Fields the agent was not asked for are dropped, and text is scrubbed and cut.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from ..model import (GOAL_ACTIVE, GOAL_FINAL, JOB_ACTIVE, LIVE_SETTABLE_INPUTS, WORDS_MAX,
                     running_refusal, validate_inputs_set, validate_question)
from ..runner.scrub import scrub
from ..runtime.questions import may_answer

ALLOWED = {
    "frontdoor": ("new_goal", "send_to_job", "answer_question", "set_inputs", "update_words",
                  "message_goal", "retry_job", "stop_goal", "pause_goal", "resume_goal", "reopen_goal",
                  "reply", "propose_rule", "none"),
    "manager": ("retry_job", "resume_job", "answer_question", "ask_you", "reframe_question", "start_step",
                "park_goal", "report_roci_bug", "note"),
    "reframer": ("reframe_question", "note"),
    "triage": ("silence", "draft_reply", "propose_goal"),
    "brief": ("text",),
}
MAX_ACTIONS = {"frontdoor": 20, "manager": 6, "reframer": 1, "triage": 3, "brief": 1}

# Every field an agent's actions may carry, for its reply format (`turn.schema`). The checks below
# still decide what counts; a field missing here is one the model is never shown.
_S = {"type": "string"}
_VALUES = {"type": "object", "additionalProperties": {"type": ["string", "number", "boolean", "array", "null"]}}
_OPTION_SCHEMA = {
    "type": "array", "maxItems": 6, "items": {
        "type": "object", "required": ["id", "label"],
        "properties": {"id": _S, "label": _S, "recommended": {"type": "boolean"},
                       "effect": _S, "pros": _S, "cons": _S, "maps_to": _S}}}
FIELDS = {
    "frontdoor": {"kind": _S, "title": _S, "inputs": _VALUES, "links": {"type": "object", "additionalProperties": _S},
                  "job": _S, "question": _S, "option": _S, "goal": _S, "set": _VALUES, "words": _S, "text": _S,
                  "reason": _S},
    "manager": {"job": _S, "question": _S, "answer": _S, "source": _S, "text": _S, "step": _S, "reason": _S,
                "options": _OPTION_SCHEMA},
    "reframer": {"question": _S, "text": _S, "reason": _S, "options": _OPTION_SCHEMA},
    "triage": {"reason": _S, "target": _S, "text": _S, "kind": _S, "title": _S},
    "brief": {"text": _S},
}

# Refusals worth a plain reason of their own.
NEVER = {
    "drop_goal": "never drops a goal",
    "approve_effect": "never approves an effect; only the owner's tap does",
    "decline_effect": "never declines an effect; only the owner's tap does",
}

RESUMABLE = ("leased", "running", "waiting")
RETRYABLE = ("failed", "lost")
TITLE_MAX = 120
REPLY_MAX = 1500
ANSWER_MAX = 2000
DRAFT_MAX = 3000
BRIEF_MAX = 3500
REASON_MAX = 300
RULE_MAX = 300
INPUTS_MAX = 4000


@dataclass
class State:
    """What the checker may look at. Rows are store dicts.

    `jobs`, `questions` and `goals` hold only what this turn may touch: the front door gets every
    live job and every question waiting on the owner; the manager gets its goal's own rows."""

    agent: str
    intake_kinds: set = field(default_factory=set)
    jobs: dict = field(default_factory=dict)
    goals: dict = field(default_factory=dict)
    questions: dict = field(default_factory=dict)
    goal: str | None = None
    steps: list = field(default_factory=list)
    manager_may: list = field(default_factory=list)
    targets: set = field(default_factory=set)
    scrub_known: tuple = ()
    live_workers: set | None = None     # None: worker liveness is not checked
    editable_workflows: set | None = None  # None: workflow editability is not checked
    auto_merge_workflows: set | None = None  # None: workflow auto-merge support is not checked
    auto_merge_workers: set | None = None    # None: worker auto-merge support is not checked
    goal_workers: dict = field(default_factory=dict)  # goal id -> known worker name


def note(text: str) -> dict:
    return {"type": "note", "text": cut(text, REASON_MAX * 2)}


def cut(text, n: int) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def clean_text(text, n: int, known=()) -> str:
    """Scrubbed, trimmed, at most `n` characters; line breaks kept."""
    t = scrub(str(text or ""), known).strip()
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def _reason(a: dict) -> str:
    return cut(a.get("reason"), REASON_MAX)


def _str(v) -> str:
    return v.strip() if isinstance(v, str) else ""


def check(agent: str, out, state: State) -> list:
    """Agent output `{"actions": [...]}` -> checked actions."""
    if agent not in ALLOWED:
        return [note(f"unknown agent {agent!r}")]
    raw = out.get("actions") if isinstance(out, dict) else None
    if not isinstance(raw, list) or not raw:
        return [note("the agent returned no actions")]
    limit = MAX_ACTIONS[agent]
    result = []
    for i, a in enumerate(raw):
        if i >= limit:
            result.append(note(f"{agent} may return at most {limit} actions; {len(raw) - limit} dropped"))
            break
        result.append(check_one(agent, a, state))
    return result


def check_one(agent: str, a, state: State) -> dict:
    if not isinstance(a, dict) or not isinstance(a.get("type"), str):
        return note("an action without a type was dropped")
    t = a["type"].strip()
    if t not in ALLOWED[agent]:
        why = NEVER.get(t, "may not do that")
        return note(f"refused {cut(t, 40)!r}: the {agent} {why}")
    try:
        return _CHECKS[agent](t, a, state)
    except (TypeError, ValueError, AttributeError) as e:
        return note(f"refused {t}: malformed ({type(e).__name__})")


# --- front door ---------------------------------------------------------------------------

def _plain_dict(v, what: str):
    if v in (None, ""):
        return {}
    if not isinstance(v, dict) or not all(isinstance(k, str) for k in v):
        raise ValueError(f"{what} must be an object")
    if len(json.dumps(v, ensure_ascii=False, default=str)) > INPUTS_MAX:
        raise ValueError(f"{what} is too large")
    return json.loads(json.dumps(v, ensure_ascii=False, default=str))


def live_job(job: dict | None, goals: dict, live_workers: set | None = None) -> str | None:
    """Why a job is not live, or None when it is. With `live_workers`, a `ready` job of a worker
    not in it is not a target (§ 12): no session will ever pick it up."""
    if not job:
        return "not a live job"
    if job.get("state") not in JOB_ACTIVE:
        return f"{job['id']} is {job.get('state')}"
    if live_workers is not None and job.get("state") == "ready" and job.get("worker") not in live_workers:
        return f"{job['id']} waits for worker {job.get('worker')}, which is not live"
    g = goals.get(job.get("goal"))
    if g is not None and g.get("state") not in GOAL_ACTIVE:
        return f"its goal {g['id']} is {g.get('state')}"
    return None


def _frontdoor(t: str, a: dict, s: State) -> dict:
    if t == "new_goal":
        kind = _str(a.get("kind"))
        if kind not in s.intake_kinds:
            return note(f"refused new_goal: no loaded pack offers goal kind {cut(kind, 40)!r}")
        title = cut(scrub(_str(a.get("title")), s.scrub_known), TITLE_MAX)
        if not title:
            return note("refused new_goal: no title")
        try:
            inputs = _plain_dict(a.get("inputs"), "inputs")
            links = _plain_dict(a.get("links"), "links")
        except ValueError as e:
            return note(f"refused new_goal: {e}")
        return {"type": t, "kind": kind, "title": title, "inputs": inputs,
                "links": {k: str(v) for k, v in links.items()}, "reason": _reason(a)}
    if t == "send_to_job":
        jid = _str(a.get("job"))
        why = live_job(s.jobs.get(jid), s.goals, s.live_workers)
        if why:
            return note(f"refused send_to_job {cut(jid, 20)!r}: {why}")
        return {"type": t, "job": jid, "reason": _reason(a)}
    if t == "answer_question":
        qid = _str(a.get("question"))
        q = s.questions.get(qid)
        if not q:
            return note(f"refused answer_question {cut(qid, 20)!r}: no open question waits on the owner")
        if q.get("state") != "open" or q.get("asked_of") != "you":
            return note(f"refused answer_question {qid}: it is not waiting on the owner")
        opts = [o.get("id") for o in q.get("options") or [] if isinstance(o, dict) and o.get("id")]
        opt = _str(a.get("option")) or None
        if opt is not None and opt not in opts:
            return note(f"refused answer_question {qid}: {cut(opt, 20)!r} is not one of its options")
        if opt is None and not q.get("allow_text"):
            return note(f"refused answer_question {qid}: it takes an option, not text")
        return {"type": t, "question": qid, **({"option": opt} if opt else {}), "reason": _reason(a)}
    if t == "set_inputs":
        return _set_inputs(a, s)
    if t == "update_words":
        return _update_words(a, s)
    if t == "message_goal":
        gid = _str(a.get("goal"))
        g = s.goals.get(gid)
        if not g or g.get("state") in GOAL_FINAL:
            return note(f"refused message_goal {cut(gid, 20)!r}: not an open or parked goal")
        text = clean_text(a.get("text"), WORDS_MAX, s.scrub_known)
        if not text:
            return note(f"refused message_goal {gid}: empty")
        return {"type": t, "goal": gid, "text": text, "reason": _reason(a)}
    if t == "retry_job":
        jid = _str(a.get("job"))
        j = s.jobs.get(jid)
        if not j:
            return note(f"refused retry_job {cut(jid, 20)!r}: unknown job")
        if j.get("state") not in (*RETRYABLE, "waiting"):
            return note(f"refused retry_job {jid}: it is {j.get('state')}")
        g = s.goals.get(j.get("goal"))
        if not g or g.get("state") in GOAL_FINAL:
            why = g.get("state") if g else "not active"
            return note(f"refused retry_job {jid}: its goal {j.get('goal')} is {why}")
        return {"type": t, "job": jid, "reason": _reason(a)}
    if t == "stop_goal":
        gid = _str(a.get("goal"))
        g = s.goals.get(gid)
        if not g or g.get("state") in GOAL_FINAL:
            return note(f"refused stop_goal {cut(gid, 20)!r}: not an open or parked goal")
        return {"type": t, "goal": gid, "reason": _reason(a)}
    if t in ("pause_goal", "resume_goal"):
        gid = _str(a.get("goal"))
        if not gid or gid.lower() == "all":
            return {"type": t, "goal": "all", "reason": _reason(a)}
        g = s.goals.get(gid)
        if not g or g.get("state") in GOAL_FINAL:
            return note(f"refused {t} {cut(gid, 20)!r}: not an open or parked goal")
        return {"type": t, "goal": gid, "reason": _reason(a)}
    if t == "reopen_goal":
        gid = _str(a.get("goal"))
        g = s.goals.get(gid)
        if not g:
            return note(f"refused reopen_goal {cut(gid, 20)!r}: unknown goal")
        if g.get("state") != "parked":
            return note(f"refused reopen_goal {gid}: it is {g.get('state')}, not parked")
        return {"type": t, "goal": gid, "reason": _reason(a)}
    if t == "reply":
        text = clean_text(a.get("text"), REPLY_MAX, s.scrub_known)
        if not text:
            return note("refused reply: empty")
        return {"type": t, "text": text, "reason": _reason(a)}
    if t == "propose_rule":
        text = cut(scrub(_str(a.get("text")), s.scrub_known), RULE_MAX)
        if not text:
            return note("refused propose_rule: empty")
        return {"type": t, "text": text, "reason": _reason(a)}
    return {"type": "none", "reason": _reason(a)}


# A message may change only these on a live goal (a subset of `model.SETTABLE_INPUTS`).
FRONTDOOR_SETTABLE = ("agent", "ai", "stacked", "auto_merge")


def _set_inputs(a: dict, s: State) -> dict:
    """Change a live goal's inputs: short plain values only. Inputs in `LIVE_SETTABLE_INPUTS`
    (such as `auto_merge`) may change while a job runs; other inputs require no running job."""
    gid = _str(a.get("goal"))
    g = s.goals.get(gid)
    if not g or g.get("state") not in GOAL_ACTIVE:
        return note(f"refused set_inputs {cut(gid, 20)!r}: not an open goal")
    try:
        sets = _plain_dict(a.get("set"), "set")
    except ValueError as e:
        return note(f"refused set_inputs {gid}: {e}")
    bad = [k for k in sets if k not in FRONTDOOR_SETTABLE]
    if bad:
        return note(f"refused set_inputs {gid}: {cut(bad[0], 40)!r} cannot be changed from a message "
                    f"(only {', '.join(FRONTDOOR_SETTABLE)})")
    if "ai" in sets and "agent" not in sets:
        sets["agent"] = sets.pop("ai")          # `ai` is the old word; `agent` is read first
    if isinstance(sets.get("agent"), str):
        sets["agent"] = sets["agent"].strip().lower()
    if "agent" in sets and sets["agent"] is None:
        sets["ai"] = None                       # removing the agent removes the old key too
    errs = validate_inputs_set(sets)
    if errs:
        return note(f"refused set_inputs {gid}: {errs[0]}")
    if sets.get("auto_merge") is True:
        if s.auto_merge_workflows is not None and g.get("workflow") not in s.auto_merge_workflows:
            return note(f"refused set_inputs {gid}: workflow {g.get('workflow') or 'this'} does not support auto-merge")
        worker = s.goal_workers.get(gid)
        if worker and s.auto_merge_workers is not None and worker not in s.auto_merge_workers:
            return note(f"refused set_inputs {gid}: {worker} does not support auto-merge")
    if not (set(sets) <= set(LIVE_SETTABLE_INPUTS)):
        busy = [j for j in s.jobs.values() if j.get("goal") == gid and j.get("state") in RESUMABLE
                and j.get("mode") != "talk"]       # the owner's own words to the goal never block it
        if busy:
            j = busy[0]
            if any(k in sets for k in ("agent", "ai")):
                return note(f"refused set_inputs {gid}: " + running_refusal(j["id"], j.get("worker"), j.get("state"),
                                                                            j.get("agent")))
            return note(f"refused set_inputs {gid}: job {j['id']} ({j.get('worker')}) is {j.get('state')}, and a "
                        "goal's inputs change only while none of its jobs runs")
    return {"type": "set_inputs", "goal": gid, "set": sets, "reason": _reason(a)}


def _update_words(a: dict, s: State) -> dict:
    """Update a queued goal's message before any non-talk job has started (only when its workflow
    allows editing)."""
    gid = _str(a.get("goal"))
    g = s.goals.get(gid)
    if not g or g.get("state") not in GOAL_ACTIVE:
        return note(f"refused update_words {cut(gid, 20)!r}: not an open goal")
    if s.editable_workflows is not None and g.get("workflow") not in s.editable_workflows:
        return note(f"refused update_words {gid}: {g.get('workflow') or 'this'} goals do not support updating their message")
    words = clean_text(a.get("words"), WORDS_MAX, s.scrub_known)
    if not words:
        return note(f"refused update_words {gid}: empty")
    started = [j for j in s.jobs.values() if j.get("goal") == gid and j.get("mode") != "talk"
               and (j.get("state") != "ready" or int(j.get("attempt") or 1) > 1)]
    if started:
        j = started[0]
        return note(f"refused update_words {gid}: job {j['id']} has already started ({j.get('state')}); "
                    "the message can only be updated before the goal starts")
    return {"type": "update_words", "goal": gid, "words": words, "reason": _reason(a)}


# --- manager ------------------------------------------------------------------------------

def _own_job(jid: str, s: State):
    j = s.jobs.get(jid)
    if not j or j.get("goal") != s.goal:
        return None
    return j


def _options(raw, *, valid_orig_ids: set | None = None) -> list:
    if raw in (None, ""):
        return []
    if not isinstance(raw, list):
        raise ValueError("options must be a list")
    out = []
    for o in raw:
        if not isinstance(o, dict):
            raise ValueError("an option must be an object")
        oid, label = cut(o.get("id"), 20), cut(o.get("label"), 60)
        if not oid or not label:
            raise ValueError("an option needs an id and a label")
        item = {"id": oid, "label": label}
        if isinstance(o.get("recommended"), bool) and o["recommended"]:
            item["recommended"] = True
        eff = cut(o.get("effect"), 180) if isinstance(o.get("effect"), str) else ""
        if eff:
            item["effect"] = eff
        pros = cut(o.get("pros"), 100) if isinstance(o.get("pros"), str) else ""
        if pros:
            item["pros"] = pros
        cons = cut(o.get("cons"), 100) if isinstance(o.get("cons"), str) else ""
        if cons:
            item["cons"] = cons
        maps_to = cut(o.get("maps_to"), 20) if isinstance(o.get("maps_to"), str) else ""
        if maps_to and (valid_orig_ids is None or maps_to in valid_orig_ids):
            item["maps_to"] = maps_to
        out.append(item)
    return out


def _reframe_action(a: dict, s: State) -> dict:
    qid = _str(a.get("question"))
    q = s.questions.get(qid)
    if not q:
        return note(f"refused reframe_question {cut(qid, 20)!r}: not a question of {s.goal}")
    if q.get("state") != "open":
        return note(f"refused reframe_question {qid}: already {q.get('state')}")
    text = clean_text(a.get("text"), 600, s.scrub_known)
    orig_ids = {o.get("id") for o in (q.get("options") or []) if isinstance(o, dict) and o.get("id")}
    try:
        options = _options(a.get("options"), valid_orig_ids=orig_ids or None)
    except ValueError as e:
        return note(f"refused reframe_question {qid}: {e}")
    errs = validate_question({"text": text, "options": options})
    if errs:
        return note(f"refused reframe_question {qid}: {'; '.join(errs)}")
    out = {"type": "reframe_question", "question": qid, "text": text, "reason": _reason(a)}
    if options:
        out["options"] = options
    return out


def _manager(t: str, a: dict, s: State) -> dict:
    g = s.goals.get(s.goal) if s.goal else None
    if g is None and t != "note":
        return note(f"refused {t}: the turn has no goal")
    if t in ("retry_job", "resume_job"):
        jid = _str(a.get("job"))
        j = _own_job(jid, s)
        if j is None:
            return note(f"refused {t} {cut(jid, 20)!r}: not a job of {s.goal}")
        ok = RETRYABLE if t == "retry_job" else RESUMABLE
        if j.get("state") not in ok:
            return note(f"refused {t} {jid}: it is {j.get('state')}")
        return {"type": t, "job": jid, "reason": _reason(a)}
    if t == "answer_question":
        qid = _str(a.get("question"))
        q = s.questions.get(qid)
        if not q:
            return note(f"refused answer_question {cut(qid, 20)!r}: not a question of {s.goal}")
        if q.get("state") != "open":
            return note(f"refused answer_question {qid}: already answered")
        source = cut(scrub(_str(a.get("source")), s.scrub_known), 200)
        why = may_answer(q, "agent:manager", source)
        if why:
            return note(f"refused answer_question {qid}: {why}")
        answer = clean_text(a.get("answer"), ANSWER_MAX, s.scrub_known)
        if not answer:
            return note(f"refused answer_question {qid}: empty answer")
        return {"type": t, "question": qid, "answer": answer, "source": source, "reason": _reason(a)}
    if t == "ask_you":
        text = clean_text(a.get("text"), 1000, s.scrub_known)
        try:
            options = _options(a.get("options"))
        except ValueError as e:
            return note(f"refused ask_you: {e}")
        errs = validate_question({"text": text, "options": options})
        if errs:
            return note(f"refused ask_you: {'; '.join(errs)}")
        return {"type": t, "text": text, "options": options, "reason": _reason(a)}
    if t == "reframe_question":
        return _reframe_action(a, s)
    if t == "start_step":
        step = _str(a.get("step"))
        if step not in s.manager_may:
            return note(f"refused start_step {cut(step, 40)!r}: not in manager_may "
                        f"({', '.join(s.manager_may) or 'empty'})")
        if step not in s.steps:
            return note(f"refused start_step {step!r}: the workflow has no such step")
        return {"type": t, "step": step, "reason": _reason(a)}
    if t == "report_roci_bug":
        # No command: the dev pack's `self-fix` trigger reads it from `manager.decided`.
        text = clean_text(a.get("text"), 1500, s.scrub_known)
        if not text:
            return note("refused report_roci_bug: empty text")
        return {"type": t, "text": text, "reason": _reason(a)}
    if t == "park_goal":
        if g.get("state") not in GOAL_ACTIVE:
            return note(f"refused park_goal: {s.goal} is {g.get('state')}")
        return {"type": t, "reason": _reason(a) or "parked by the manager"}
    return note(cut(a.get("text") or a.get("reason") or "note", REASON_MAX * 2))


# --- triage and brief ---------------------------------------------------------------------

def _triage(t: str, a: dict, s: State) -> dict:
    if t == "silence":
        return {"type": t, "reason": _reason(a) or "nothing to do"}
    if t == "draft_reply":
        target = _str(a.get("target"))
        if target not in s.targets:
            return note(f"refused draft_reply: {cut(target, 80)!r} is not a conversation this turn was given")
        text = clean_text(a.get("text"), DRAFT_MAX, s.scrub_known)
        if not text:
            return note("refused draft_reply: empty")
        return {"type": t, "target": target, "text": text, "reason": _reason(a)}
    kind = _str(a.get("kind"))
    if kind not in s.intake_kinds:
        return note(f"refused propose_goal: no loaded pack offers goal kind {cut(kind, 40)!r}")
    title = cut(scrub(_str(a.get("title")), s.scrub_known), TITLE_MAX)
    if not title:
        return note("refused propose_goal: no title")
    return {"type": t, "kind": kind, "title": title, "reason": _reason(a)}


def _reframer(t: str, a: dict, s: State) -> dict:
    if t == "reframe_question":
        return _reframe_action(a, s)
    return note(cut(a.get("text") or a.get("reason") or "note", REASON_MAX * 2))


def _brief(t: str, a: dict, s: State) -> dict:
    text = clean_text(a.get("text"), BRIEF_MAX, s.scrub_known)
    return {"type": "text", "text": text}


_CHECKS = {"frontdoor": _frontdoor, "manager": _manager, "reframer": _reframer, "triage": _triage, "brief": _brief}
