"""Question routing (CONTRACTS § 9) as code. It emits commands; it never talks to Telegram.

Order, each hop recorded by `question.routed`:

1. tag `approval` -> you. An ask with several questions (`roci.asks`) -> you, whatever its tags.
2. lookup: an answered question with the same normalized text in the same goal tree (for a
   `product` question only one you answered), or, except for a `product` question, the pack
   hook `lookup(view, question) -> {"answer", "source"} | None` -> answered by `lookup`.
3. the pack's `answerer` worker, unless the tag is `product` or `problem`: a child goal of kind `answer`
   (the core pack's `answer` workflow: one job on that worker, inputs = the question) is
   created under the asking goal, so the answerer job never mixes into the asking goal's own
   workflow (manager step, `@same`). A result with verdict `ok` answers: its `answer` and
   `source` when present (§ 9: `roci result --answer … --source …`), else its summary with
   source `job J-n`. Another verdict, a closed goal, or
   `answerer_timeout_s` without an answer moves on. The hop is skipped when no workflow for
   `answer` is loaded or the answerer worker is not `live` (its job would never start).
   Once routing leaves the hop unanswered, or the question is answered elsewhere, an answer
   job that has not finished is cancelled and its child goal dropped (`cleanup()`).
4. the manager agent, unless the tag is `product` (it may not answer those): an `AgentTurn`.
   When that turn is marked done without an answer, or after `manager_timeout_s`, it moves on.
5. you (Telegram picks up questions with `asked_of = you`).

`plan(question, info, now)` is pure; `QuestionRouter.run(now)` gathers `info` from the store and
applies the commands. Keys come from the question id and hop (`Q-3:route:manager`), so a repeat
adds nothing. `may_answer()` is the check the API and the manager use before an answer counts.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from .. import ids
from ..engine.core import apply
from ..model import GOAL_ACTIVE, AgentTurn, AnswerQuestion, CancelJob, CreateGoal, RouteQuestion, SetGoalState

HOPS = ("lookup", "answerer", "manager", "you")
ANSWER_KIND = "answer"
ANSWERER_TIMEOUT_S = 30 * 60
MANAGER_TIMEOUT_S = 10 * 60
JOB_FINISHED = ("done", "failed", "lost", "cancelled", "cleaned")
GOAL_CLOSED = ("done", "dropped", "parked")
# Parent execution/routing keys that should not overwrite an answer child goal's own execution settings.
_ANSWER_SKIP_INPUTS = frozenset({
    "worker", "question", "text", "tried", "options", "tags", "asked_in", "parent_inputs",
    "agent", "ai", "machine", "agent_session", "adopted_from", "auto_merge", "role", "mode",
    "resume", "reason", "wake",
})


def normalize(text: str) -> str:
    t = re.sub(r"\s+", " ", (text or "").strip().lower())
    return t.rstrip(" ?.!:;")


def tags(q: dict) -> set:
    return set(q.get("tags") or [])


_STANDING_AUTH_RE = re.compile(
    r"(?:conventions\.md.*(?:\u00a7\s*15|section\s*15)|standing\s+authoriz|owner_rules?)",
    re.I,
)


def _standing_auth_source(source: str | None) -> bool:
    return bool(source and _STANDING_AUTH_RE.search(str(source)))


def may_answer(question: dict, by: str, source: str | None) -> str | None:
    """Why `by` may not answer `question`, or None when it may. `by` is `you`, `lookup`,
    `worker:<name>` or `agent:manager` / `manager`."""
    t = tags(question)
    if by == "you":
        return None
    if "product" in t:
        if by in ("manager", "agent:manager"):
            return "the manager may not answer a product question"
        if by.startswith("worker:"):
            return "a worker may not answer a product question"
    if "approval" in t:
        if by in ("manager", "agent:manager") and question.get("job") and _standing_auth_source(source):
            return None
        return "only the owner answers an approval question"
    if by in ("manager", "agent:manager"):
        if not source:
            return "the manager must cite a source"
    return None


DEFAULT_OWNER_NAME = "Owner"


def owner_name(config=None) -> str:
    """Who `you` is in text sessions read: `[owner] name` of roci.toml (§ 9 `<owner name> chose …`)."""
    return config.owner_name if config is not None else DEFAULT_OWNER_NAME


def session_text(q: dict, owner: str = DEFAULT_OWNER_NAME) -> str:
    """The text the runner types into the waiting session (§ 9)."""
    if q.get("answered_by") == "you":
        opt = q.get("option")
        if opt:
            chosen = next((o for o in (q.get("options") or []) if isinstance(o, dict) and o.get("id") == opt), None)
            if isinstance(chosen, dict):
                label = chosen.get("label") or opt
                maps_to = chosen.get("maps_to")
                eff = (chosen.get("effect") or "").strip()
                if maps_to:
                    orig_label = chosen.get("maps_to_label") or label
                    if maps_to == opt and orig_label == label:
                        return f"{owner} chose {opt}: {label}" + (f" — {eff}" if eff else "")
                    detail = f"{label} — {eff}" if eff else label
                    return f"{owner} chose {maps_to}: {orig_label} (owner selected {opt}: {detail})"
                if eff:
                    return f"{owner} chose {opt}: {label} — {eff}"
                return f"{owner} chose {opt}: {label}"
            return f"{owner} chose {opt}: {opt}"
        return q.get("answer") or ""
    return f"Answer ({q.get('answered_by')}, source {q.get('source')}): {q.get('answer')}"


@dataclass
class Info:
    lookup: dict | None = None            # {"answer", "source"}
    answerer: str | None = None           # pack answerer worker, when an `answer` workflow is loaded
    answer_goal: dict | None = None       # the child goal created for this question, if any
    answer_job: dict | None = None        # its latest job, if any
    manager_turn: dict | None = None      # the AgentTurn command row, if any
    answerer_timeout_s: int = ANSWERER_TIMEOUT_S
    manager_timeout_s: int = MANAGER_TIMEOUT_S
    notes: list = field(default_factory=list)
    parent_inputs: dict = field(default_factory=dict)
    parent_links: dict = field(default_factory=dict)


def _eligible(hop: str, q: dict, info: Info) -> bool:
    t = tags(q)
    if hop == "lookup":
        return info.lookup is not None and "approval" not in t
    if hop == "answerer":
        return bool(info.answerer) and "product" not in t and "problem" not in t and "approval" not in t
    if hop == "manager":
        if "manager" in t:
            return False
        if "approval" in t or "product" in t:
            return bool(q.get("job"))
        return True
    return True


def _key(q, hop, what=None) -> str:
    return f"{q['id']}:route:{hop}" + (f":{what}" if what else "")


def _enter(hop: str, q: dict, info: Info) -> list:
    qid = q["id"]
    if hop == "lookup":
        src = info.lookup.get("source") or "lookup"
        return [RouteQuestion(key=_key(q, "lookup"), question=qid, to="lookup", note=f"source {src}"),
                AnswerQuestion(key=_key(q, "lookup", "answer"), question=qid,
                               answer=str(info.lookup.get("answer")), by="lookup", source=src)]
    if hop == "answerer":
        to = f"worker:{info.answerer}"
        p_inputs = dict(info.parent_inputs) if isinstance(info.parent_inputs, dict) else {}
        inputs = {k: v for k, v in p_inputs.items() if k not in _ANSWER_SKIP_INPUTS}
        if p_inputs:
            inputs["parent_inputs"] = p_inputs
        inputs.update({"worker": info.answerer, "question": qid, "text": q.get("text") or "",
                       "tried": q.get("tried") or "", "options": q.get("options") or [],
                       "tags": q.get("tags") or [], "asked_in": q["goal"]})
        links = dict(info.parent_links) if isinstance(info.parent_links, dict) else {}
        return [RouteQuestion(key=_key(q, "answerer"), question=qid, to=to, note="answerer worker"),
                CreateGoal(key=_key(q, "answerer", "goal"), kind=ANSWER_KIND, title=f"answer {qid}",
                           parent=q["goal"], inputs=inputs, links=links)]
    if hop == "manager":
        return [RouteQuestion(key=_key(q, "manager"), question=qid, to="manager", note="manager agent"),
                AgentTurn(key=_key(q, "manager", "agent"), agent="manager", goal=q["goal"],
                          reason=f"question {qid}: {(q.get('text') or '')[:200]}")]
    return [RouteQuestion(key=_key(q, "you"), question=qid, to="you",
                          note="; ".join(info.notes) or "no one else may answer")]


def _next(after: str | None, q: dict, info: Info) -> list:
    start = HOPS.index(after) + 1 if after in HOPS else 0
    for hop in HOPS[start:]:
        if _eligible(hop, q, info):
            return _enter(hop, q, info)
    return []


def _hop_of(asked_of) -> str | None:
    if asked_of is None:
        return None
    if asked_of.startswith("worker:"):
        return "answerer"
    return asked_of if asked_of in HOPS else None


def answerer_answer(job: dict | None) -> tuple[str, str] | None:
    """`(answer, source)` from a finished answer job, or None. Pure."""
    if not job or job.get("state") not in JOB_FINISHED:
        return None
    res = job.get("result") or {}
    if res.get("answer") not in (None, ""):
        return str(res["answer"]), str(res.get("source") or f"job {job['id']}")
    if res.get("verdict") == "ok" and job.get("state") in ("done", "cleaned") and res.get("summary") not in (None, ""):
        return str(res["summary"]), str(res.get("source") or f"job {job['id']}")
    return None


def cleanup(q: dict, info: Info) -> list:
    """Cancel the answer job and drop its child goal when they would outlive the hop. A job that
    already finished is left alone: the `answer` workflow closes its goal itself. Pure."""
    g, job = info.answer_goal, info.answer_job
    if not g or g.get("state") in GOAL_CLOSED:
        return []
    if job and job.get("state") in JOB_FINISHED:
        return []
    why = f"question {q['id']} moved on"
    out = [CancelJob(key=_key(q, "answerer", "cancel"), job=job["id"], reason=why)] if job else []
    return out + [SetGoalState(key=_key(q, "answerer", "drop"), goal=g["id"], state="dropped", reason=why)]


def plan(q: dict, info: Info, now: str) -> list:
    """Commands that move one open question along. Pure."""
    if q.get("state") != "open":
        return cleanup(q, info)
    asked_of = q.get("asked_of")
    if asked_of is None:
        if q.get("questions"):
            info.notes.append("several questions")
            return _enter("you", q, info)
        if "approval" in tags(q) and not q.get("job"):
            info.notes.append("approval")
            return _enter("you", q, info)
        return _next(None, q, info)
    hop = _hop_of(asked_of)
    waited = ids.seconds_between(now, q.get("updated") or now)
    if hop == "lookup":         # the lookup answer did not stick
        return _next("lookup", q, info)
    if hop == "answerer":
        job = info.answer_job
        got = answerer_answer(job)
        if got is not None and may_answer(q, asked_of, got[1]) is None:
            return [AnswerQuestion(key=_key(q, "answerer", "answer"), question=q["id"],
                                   answer=got[0], by=asked_of, source=got[1])]
        job_done = bool(job) and job.get("state") in JOB_FINISHED
        goal_closed = bool(info.answer_goal) and info.answer_goal.get("state") in GOAL_CLOSED
        if job_done or goal_closed or waited >= info.answerer_timeout_s:
            info.notes.append("the answerer did not answer")
            return cleanup(q, info) + _next("answerer", q, info)
        return []
    if hop == "manager":
        turn = info.manager_turn
        if (turn and turn.get("state") != "pending") or waited >= info.manager_timeout_s:
            info.notes.append("the manager did not answer")
            return _next("manager", q, info)
        return []
    return cleanup(q, info)


# --- gathering from the store ---------------------------------------------------------

def goal_tree(store, gid: str) -> list:
    """Every goal id in the tree that holds `gid` (root first)."""
    root, seen = gid, set()
    while True:
        g = store.get_goal(root)
        if not g or not g.get("parent") or g["parent"] in seen:
            break
        seen.add(root)
        root = g["parent"]
    out, todo = [], [root]
    while todo:
        cur = todo.pop(0)
        if cur in out:
            continue
        out.append(cur)
        todo.extend(c["id"] for c in store.list_goals(parent=cur))
    return out


def tree_lookup(store, q: dict) -> dict | None:
    want = normalize(q.get("text"))
    product = "product" in tags(q)
    if not want or not q.get("goal"):
        return None
    for gid in goal_tree(store, q["goal"]):
        for other in store.list_questions(state="answered", goal=gid):
            if other["id"] == q["id"] or other.get("questions") or normalize(other.get("text")) != want:
                continue
            if product and other.get("answered_by") != "you":
                continue
            ans = other.get("answer") if other.get("answer") not in (None, "") else other.get("option")
            if ans in (None, ""):
                continue
            return {"answer": ans, "source": other["id"]}
    return None


class QuestionRouter:
    def __init__(self, store, registry, config=None, *, clock=ids.utc_now,
                 log: logging.Logger | None = None):
        self.store, self.registry, self.config, self.clock = store, registry, config, clock
        self.log = log or logging.getLogger("roci.questions")
        sect = config.section("questions") if config is not None else {}
        self.answerer_timeout_s = int(sect.get("answerer_timeout_s", ANSWERER_TIMEOUT_S))
        self.manager_timeout_s = int(sect.get("manager_timeout_s", MANAGER_TIMEOUT_S))

    def _pack(self, q):
        g = self.store.get_goal(q["goal"]) if q.get("goal") else None
        return (self.registry.pack(g["pack"]) if g else None), g

    def info(self, q: dict) -> Info:
        pack, g = self._pack(q)
        answerer = pack.answerer if pack else None
        notes = []
        if answerer and self.registry.workflow_for_kind(ANSWER_KIND) is None:
            notes.append(f"no workflow handles {ANSWER_KIND!r} goals, so the answerer was skipped")
            answerer = None
        if answerer:
            w = self.registry.worker(answerer)
            if w is None or not w.live:
                notes.append(f"the answerer {answerer} is not live, so it was skipped")
                answerer = None
        parent_inputs = dict(g.get("inputs") or {}) if isinstance(g, dict) else {}
        parent_links = dict(g.get("links") or {}) if isinstance(g, dict) else {}
        info = Info(answerer=answerer, notes=notes,
                    answerer_timeout_s=self.answerer_timeout_s, manager_timeout_s=self.manager_timeout_s,
                    parent_inputs=parent_inputs, parent_links=parent_links)
        self._answer_goal(q, info)
        if q.get("state") != "open":
            return info
        if "approval" not in tags(q):
            info.lookup = tree_lookup(self.store, q)
            # A pack hook never answers a product question; only the owner's earlier answer does.
            if info.lookup is None and pack is not None and g is not None and "product" not in tags(q):
                fn = getattr(pack.hooks, "lookup", None) if pack.hooks is not None else None
                if callable(fn):
                    try:
                        got = fn(self.store.goal_view(g["id"]), dict(q))
                        if isinstance(got, dict) and got.get("answer") not in (None, ""):
                            if may_answer(q, "lookup", got.get("source")) is None:
                                info.lookup = {"answer": got["answer"], "source": got.get("source") or "pack lookup"}
                    except Exception as e:
                        self.log.warning("lookup hook for %s failed: %s: %s", q["id"], type(e).__name__, e)
        rows = [c for c in self.store.commands(type="AgentTurn", goal=q.get("goal"))
                if c["key"] == _key(q, "manager", "agent")]
        info.manager_turn = rows[0] if rows else None
        return info

    def _answer_goal(self, q: dict, info: Info) -> None:
        ev = self.store.event_by_key(_key(q, "answerer", "goal"))
        if ev is not None and ev.goal:
            info.answer_goal = self.store.get_goal(ev.goal)
            jobs = self.store.list_jobs(goal=ev.goal)
            info.answer_job = jobs[-1] if jobs else None

    def pending(self) -> list:
        """Open questions not yet with you, then any question whose answer goal is still open
        (answered by you or the manager while the answerer was working)."""
        out = [q for q in self.store.list_questions(state="open") if q.get("asked_of") != "you"]
        seen = {q["id"] for q in out}
        for g in self.store.list_goals(state=list(GOAL_ACTIVE), kind=ANSWER_KIND):
            qid = (g.get("inputs") or {}).get("question")
            if not qid or qid in seen:
                continue
            if self.store.has_command(_key({"id": qid}, "answerer", "drop")):
                continue
            q = self.store.get_question(qid)
            if q is not None:
                seen.add(qid)
                out.append(q)
        return out

    def run(self, now: str | None = None) -> list:
        """Route every open question not yet with you. Returns the commands applied."""
        now = now or self.clock()
        applied = []
        for q in self.pending():
            try:
                cmds = plan(q, self.info(q), now)
                applied += apply(self.store, cmds, now, self.registry)
            except Exception as e:
                self.log.exception("routing %s failed: %s", q["id"], e)
        return applied
