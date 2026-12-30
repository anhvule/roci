"""Applying commands and the core step (CONTRACTS § 6).

- `apply(store, commands, now, registry)` inserts each command whose key is new into
  `commands` and appends its event(s) in the same transaction (table of § 6).
- `expired_leases(jobs, now)` and `due_timers(timers, now)` are pure functions of `now`.
- `Core(store, registry).step(now)`, in this order:
  1. The cutover of the messages about lost answers, on the first step only (`engine.talk.mark_answers`); queued
     key presses that are old or late (`engine.presses`); the line of a closed dialog is withdrawn when the
     session that had the dialog can never take it (`engine.talk.closed_dialogs`); owner input stuck on a
     finished job with a closed or gone session goes on through the goal's talk plan (`engine.talk.rehome`).
  2. The heal pass of final goals (clears stale paused/held keys, withdraws open questions and cancels leftover
     active jobs on `done` / `dropped` goals), then the notices that failed in an earlier step (`Core.tell_again`).
  3. The rounds, until nothing new happens: lost leases and due timers become events, then for the batch of new
     events the owner is told of messages that may not have arrived (`engine.talk.tell_unsure`) and of what
     became of his key presses (`engine.presses.tell`), then evaluate every touched goal (final goals bypass
     pause) -> apply. Talk jobs and their events never reach `evaluate`.
  4. The owner hears of his answers that can never be typed (`engine.talk.undelivered`), closed dialogs once
     more, and every unfinished goal keeps its session open (`engine.talk.keep`).
  An error in a pass of 1 or 4 costs only that pass (`Core._guarded`). No threads; the runtime loop
  (`runtime/loop.py`) calls `step` on a wake-up, when a timer is due, or every 30 s.
- `goal_created_event(...)` builds a `goal.created` event the way the engine would (workflow,
  start step, space); the API, the CLI and agents use it to start goals.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field

from .. import ids
from ..model import (GOAL_ACTIVE, GOAL_FINAL, JOB_ACTIVE, JOB_CLEANABLE, JOB_HOLDS_LEASE, Advance, AgentTurn, AnswerQuestion, Ask,
                     CancelJob, Command, CreateGoal, Event, MessageGoal, ReframeQuestion, RequestEffect, RetryJob, RouteQuestion,
                     SendInput, SetFact, SetGoalState, SetJobWorker, SetLink, SetTimer, StartJob, WithdrawQuestion,
                     goal_auto_merge, is_own_space)
from ..once import Once
from . import presses
from . import talk as talk_apply
from .evaluate import EngineError, evaluate

LEASE_GRACE_S = 300
_log = logging.getLogger("roci.engine.core")


class ApplyError(Exception):
    pass


# --- pure sweeps ----------------------------------------------------------------

def expired_leases(jobs, now: str, grace_s: int = LEASE_GRACE_S) -> list:
    """Jobs holding a lease that is more than `grace_s` past due."""
    out = []
    for j in jobs:
        until = j.get("lease_until")
        if j.get("state") in JOB_HOLDS_LEASE and until and ids.seconds_between(now, until) > grace_s:
            out.append(j)
    return out


def due_timers(timers, now: str) -> list:
    """Timers not yet fired whose `due` is at or before `now`."""
    return [t for t in timers if not t.get("fired") and ids.seconds_between(now, t["due"]) >= 0]


# --- goal creation -----------------------------------------------------------------

def goal_space(registry, pack_name: str, kind: str, parent_space: str | None = None,
               inputs: dict | None = None) -> str:
    """Space for a new goal: when the pack configures `space_by_input` and `inputs` carries that
    key, use `<instance>-s-<slug>` (unless a parent already owns a per-goal `<instance>-g<n>` space);
    otherwise a child shares its parent's space; else the pack's policy: own (`@own`, made
    `roci-g<n>` when the id is assigned), shared (`roci-<pack>`) or a named group
    (`roci-<group>`, e.g. every build in `roci-builds`)."""
    pack = registry.pack(pack_name) if registry is not None else None
    by_in = pack.input_space(inputs) if pack is not None and hasattr(pack, "input_space") else None
    if by_in:
        if parent_space and is_own_space(parent_space):
            return parent_space
        return by_in
    if parent_space:
        return parent_space
    policy = pack.space_policy(kind) if pack is not None else "shared"
    if policy == "per_goal":
        return "@own"
    from .. import instance
    return instance.space(pack_name if policy == "shared" else policy)


def goal_created_event(registry, kind: str, title: str, *, inputs=None, links=None, words: str = "",
                       parent: str | None = None, parent_space: str | None = None,
                       source: str = "core", actor: str = "core", key: str | None = None,
                       ts: str | None = None, workflow: str | None = None,
                       by: str | None = None, step: str | None = None, facts=None) -> Event:
    """A `goal.created` event for a goal of `kind` (the workflow that handles it, its start step or `step`).
    `facts` are facts the goal has from the start.
    `by="you"` marks a goal the owner proposed or approved (kept in the event body only)."""
    wf = registry.workflow(workflow) if workflow else registry.workflow_for_kind(kind)
    if wf is None:
        raise ApplyError(f"no workflow handles goal kind {kind!r}")
    if step and step not in wf.steps:
        raise ApplyError(f"the workflow {wf.name} has no step {step!r}")
    body = {"kind": kind, "pack": wf.pack, "workflow": wf.name, "title": title, "words": words,
            "parent": parent, "inputs": dict(inputs or {}), "links": dict(links or {}),
            "space": goal_space(registry, wf.pack, kind, parent_space, inputs=inputs), "step": step or wf.start}
    if facts:
        body["facts"] = dict(facts)
    if by:
        body["by"] = by
    return Event("goal.created", body, source=source, actor=actor, key=key, ts=ts)


# --- apply ---------------------------------------------------------------------------

def _goal_of(store, cmd) -> str | None:
    g = getattr(cmd, "goal", None)
    if g:
        return g
    if getattr(cmd, "job", None):
        j = store.get_job(cmd.job)
        return j["goal"] if j else None
    if isinstance(cmd, (RouteQuestion, AnswerQuestion, WithdrawQuestion, ReframeQuestion)):
        q = store.get_question(cmd.question)
        return q["goal"] if q else None
    return getattr(cmd, "parent", None)


MERGE_KIND = "github.pr.merge"
# § 10: kinds that may go auto on an `auto_merge` job whose pack merge guard passes.
AUTO_MERGE_KINDS = (MERGE_KIND, "github.pr.ready")
MERGE_GUARD_HOOK = "merge_guard"


def _merge_guard_passes(store, registry, cmd: RequestEffect) -> bool:
    """The goal's pack hook `merge_guard(view, effect) -> bool`; missing or raising = no."""
    g = store.get_goal(cmd.goal) if cmd.goal else None
    if g is None or registry is None:
        return False
    fn = getattr(registry.hooks_for(g["workflow"]), MERGE_GUARD_HOOK, None)
    if not callable(fn):
        return False
    try:
        return fn(store.goal_view(cmd.goal), {"kind": cmd.kind, "payload": cmd.payload,
                                              "job": cmd.job}) is True
    except Exception as e:
        _log.warning("merge guard of %s failed, so no auto merge: %s: %s", cmd.goal, type(e).__name__, e)
        return False


def _policy(store, registry, cmd: RequestEffect) -> str:
    """§ 10: a command may tighten policy to tap, but `auto` over a tap kind is honoured only for a kind
    whose pack says `may_skip_tap` (the goal's workflow then answers for the owner's yes), and for
    a merge or ready-for-review on a job with `auto_merge` whose pack merge guard passes."""
    base = registry.effect_policy(cmd.kind) if registry is not None else "tap"
    if cmd.policy == "tap":
        return "tap"
    if cmd.policy == "auto":
        if base == "auto":
            return "auto"
        if cmd.goal and registry is not None and (registry.effect_def(cmd.kind) or {}).get("may_skip_tap") is True:
            return "auto"
        if cmd.kind not in AUTO_MERGE_KINDS:
            return "tap"
        goal = store.get_goal(cmd.goal) if cmd.goal else None
        job = store.get_job(cmd.job) if cmd.job else None
        if job and goal_auto_merge(goal, job) and _merge_guard_passes(store, registry, cmd):
            return "auto"
        return "tap"
    if cmd.policy not in (None, ""):
        raise ApplyError(f"{cmd.key}: bad policy {cmd.policy!r}")
    return base


def _events(store, registry, cmd: Command, now: str) -> list:
    """The events a command appends (Ask's second event is added by `apply`)."""
    def ev(type_, body, **refs):
        return Event(type_, body, source="core", actor="core", key=cmd.key, ts=now, **refs)

    if isinstance(cmd, StartJob):
        # an alias (a worker's older name, e.g. the worker of an earlier job for `@same`) resolves here
        worker = registry.canonical(cmd.worker) if hasattr(registry, "canonical") else cmd.worker
        # the engine picked the agent (`pick_agent`); a command without one (a bare evaluate) gets
        # the agent its worker name pins, else the worker's default
        agent = cmd.agent
        if agent is None and hasattr(registry, "job_agent"):
            agent = registry.job_agent({"worker": cmd.worker})
        body = {"step": cmd.step, "kind": cmd.kind or cmd.step, "worker": worker, "mode": cmd.mode,
                "inputs": cmd.inputs, "attempt": 1}
        if agent:
            body["agent"] = agent
        if cmd.machine:
            body["machine"] = cmd.machine
        if cmd.auto_merge is not None:
            body["auto_merge"] = bool(cmd.auto_merge)
        return [ev("job.created", body, goal=cmd.goal)]
    if isinstance(cmd, CancelJob):
        return [ev("job.cancelled", {"reason": cmd.reason}, job=cmd.job)]
    if isinstance(cmd, RetryJob):
        j = store.get_job(cmd.job)
        if j is None:
            raise ApplyError(f"{cmd.key}: unknown job {cmd.job}")
        return [ev("job.retry", {"attempt": (j["attempt"] or 1) + 1}, job=cmd.job)]
    if isinstance(cmd, Advance):
        g = store.get_goal(cmd.goal)
        body = {"from": g["step"] if g else None, "to": cmd.to, "reason": cmd.reason}
        if cmd.via:
            body["via"] = cmd.via
        return [ev("goal.step", body, goal=cmd.goal)]
    if isinstance(cmd, SetGoalState):
        return [ev("goal.state", {"state": cmd.state, "reason": cmd.reason}, goal=cmd.goal)]
    if isinstance(cmd, CreateGoal):
        parent = store.get_goal(cmd.parent) if cmd.parent else None
        if registry is None:
            raise ApplyError(f"{cmd.key}: CreateGoal needs a registry")
        e = goal_created_event(registry, cmd.kind, cmd.title, inputs=cmd.inputs, links=cmd.links,
                               words=cmd.words, parent=cmd.parent,
                               parent_space=parent["space"] if parent else None,
                               source="core", actor="core", key=cmd.key, ts=now, by=cmd.by,
                               step=cmd.step, facts=cmd.facts)
        return [e]
    if isinstance(cmd, Ask):
        q = {"blocking": True, "allow_text": True, "options": [], "tags": [], **cmd.question}
        return [ev("question.asked", q, goal=cmd.goal, job=cmd.job)]
    if isinstance(cmd, RouteQuestion):
        return [ev("question.routed", {"to": cmd.to, "note": cmd.note}, question=cmd.question)]
    if isinstance(cmd, WithdrawQuestion):
        return [ev("question.withdrawn", {"reason": cmd.reason}, question=cmd.question)]
    if isinstance(cmd, ReframeQuestion):
        body = {"text": cmd.text, "note": cmd.note}
        if cmd.options:
            body["options"] = cmd.options
        return [ev("question.reframed", body, question=cmd.question)]
    if isinstance(cmd, AnswerQuestion):
        return [ev("question.answered", {"answer": cmd.answer, "option": cmd.option, "by": cmd.by,
                                         "source": cmd.source}, question=cmd.question)]
    if isinstance(cmd, RequestEffect):
        body = {"kind": cmd.kind, "payload": cmd.payload, "policy": _policy(store, registry, cmd),
                "describe": {}}
        return [ev("effect.requested", body, goal=cmd.goal, job=cmd.job)]
    if isinstance(cmd, SetTimer):
        return [ev("timer.set", {"due": cmd.due, "kind": cmd.kind, "ref": cmd.ref}, goal=cmd.goal)]
    if isinstance(cmd, AgentTurn):
        return []
    if isinstance(cmd, SendInput):
        body = {"job": cmd.job, "text": cmd.text, "from": cmd.sender}
        if cmd.only_at:
            body["only_at"] = cmd.only_at
        return [ev("session.input.queued", body, job=cmd.job)]
    if isinstance(cmd, SetFact):
        return [ev("goal.fact", {"name": cmd.name, "value": cmd.value}, goal=cmd.goal)]
    if isinstance(cmd, SetLink):
        return [ev("goal.link", {"name": cmd.name, "value": cmd.value}, goal=cmd.goal)]
    if isinstance(cmd, SetJobWorker):
        j = store.get_job(cmd.job)
        body = {"worker": cmd.worker, "was": j["worker"] if j else None}
        if cmd.agent:
            body["agent"] = cmd.agent
            body["was_agent"] = registry.job_agent(j) if j and hasattr(registry, "job_agent") else None
        return [ev("job.worker", body, job=cmd.job)]
    raise ApplyError(f"unknown command {cmd!r}")


def apply(store, commands, now: str, registry=None) -> list:
    """Apply each command whose key is new: insert it into `commands` and append its events, in
    one transaction per command. Returns the commands that were applied (new keys only)."""
    done = []
    for cmd in commands:
        if not cmd.key:
            raise ApplyError(f"{cmd.type} has no key")
        if store.has_command(cmd.key):
            continue
        with store.tx():
            state = "pending" if isinstance(cmd, AgentTurn) else "applied"
            body = {k: v for k, v in cmd.to_dict().items() if k not in ("type", "key")}
            if not store.insert_command(cmd.key, cmd.type, _goal_of(store, cmd), body, state, now):
                continue
            if isinstance(cmd, MessageGoal):
                p, _, _ = talk_apply.message(store, registry, cmd.goal, cmd.text, sender=cmd.sender,
                                             key=cmd.key, now=now, actor="core", source="core")
                if p.how == "refuse" and talk_apply.hears(store, registry, cmd.goal):
                    apply(store, [RequestEffect(key=f"{cmd.key}:refused", goal=cmd.goal, kind="telegram.send", payload={
                        "kind": "problem", "goal": cmd.goal, "text": f"Nothing was sent to {cmd.goal}: {p.text}"})], now, registry)
            else:
                for e in _events(store, registry, cmd, now):
                    stored = store.record(e)
                    if isinstance(cmd, Ask) and stored.question:
                        store.record(Event("question.routed", {"to": "you", "note": cmd.note},
                                           source="core", actor="core", question=stored.question,
                                           key=cmd.key + ":routed", ts=now))
        done.append(cmd)
    return done


# --- the core step ---------------------------------------------------------------------

@dataclass
class StepReport:
    events: int = 0
    evaluated: list = field(default_factory=list)
    applied: list = field(default_factory=list)
    errors: list = field(default_factory=list)       # [(goal, message)]


class Core:
    """Evaluates goals after new events. One instance per process; not thread-safe by itself
    (the runtime loop calls `step` from one thread)."""

    CURSOR = "core:seq"

    def __init__(self, store, registry, *, max_rounds: int = 50, strict: bool = False,
                 lease_grace_s: int = LEASE_GRACE_S, keep_sessions: bool = True,
                 auto_agent_default: bool = False, tell_undelivered: bool = False,
                 owner_name: str = "Owner"):
        self.store, self.registry = store, registry
        # Whether a runner works for this core: on in the daemon only (`engine/sim.py` and a pack's tests have none).
        # Its name is from the first pass it gated. Without it no answer is ever typed (`undelivered`), no key is
        # pressed (`key_presses`: giving up late ones) and no dialog is closed (`closed_dialogs`), so none of these run.
        self.tell_undelivered = tell_undelivered
        self.owner_name = owner_name            # who he is in an answer that is typed (`talk.format_answer`)
        self.keep_sessions = keep_sessions      # off only in tests of other passes
        self.auto_agent_default = auto_agent_default
        self.max_rounds, self.strict, self.lease_grace_s = max_rounds, strict, lease_grace_s
        self._defer_leases = False
        self._failing = Once()      # the passes (`_guarded`) that failed when they last ran

    def sweep(self, now: str) -> int:
        """Append `job.lost` for expired leases and `timer.fired` for due timers."""
        n = 0
        if not self._defer_leases:
            for j in expired_leases(self.store.list_jobs(state=list(JOB_HOLDS_LEASE)), now, self.lease_grace_s):
                self.store.append(Event("job.lost", {"reason": "lease"}, source="core", actor="core",
                                        job=j["id"], key=f"{j['id']}:lost:{j['attempt'] or 1}", ts=now))
                n += 1
        for t in due_timers(self.store.list_timers(fired=False), now):
            self.store.append(Event("timer.fired", {"timer": t["id"], "due": t["due"], "kind": t["kind"],
                                                    "ref": t["ref"]},
                                    source="core", actor="core", goal=t["goal"], key=f"{t['id']}:fired",
                                    ts=now))
            n += 1
        return n

    def _talk_event(self, ev) -> bool:
        """An event of a talk or delegated sub-job: the workflow evaluator never reacts to those."""
        if not getattr(ev, "job", None):
            return False
        j = self.store.get_job(ev.job)
        return bool(j) and j.get("mode") in ("talk", "delegate")

    # The passes beside the workflow rounds, by the name in their kv key `core:error:<name>`, which holds the
    # error while one fails. "unsure" has only notices (`_tell`); "keys" is the name of a pass and of notices.

    PASSES = {"unsure": "telling the owner about messages that may be lost",
              "answers": "storing from when on lost answers are told", "rehome": "moving stranded owner input",
              "keys": "following up queued key presses",
              "undelivered": "telling the owner about undelivered answers",
              "dialog-lines": "withdrawing the lines of closed dialogs", "keep": "keeping agent sessions open"}
    ERROR = "core:error:"

    def _guarded(self, name: str, fn) -> list:
        """What the pass `fn()` returns, or [] when it fails: that never stops the step. The traceback is logged
        once while it goes on failing, and one line when it works again."""
        try:
            out = fn()
        except Exception as e:     # noqa: BLE001 — the workflow steps must go on
            if self.strict:
                raise
            if self._failing.first(name):
                _log.exception("%s failed", self.PASSES[name])
            self.store.kv_set(self.ERROR + name, f"{type(e).__name__}: {e}"[:1000])
            return []
        self._failing.forget(name)
        self._clear_error(name)
        return out or []

    def _clear_error(self, name: str) -> None:
        """Remove `core:error:<name>`, also one that an earlier process left, unless the pass of that name fails
        now or a notice of that name is still to be told."""
        if self._failing.has(name) or self.store.kv_get(self.ERROR + name) is None \
                or self.store.kv_keys(f"{self.UNTOLD}{name}:"):
            return
        self.store.kv_set(self.ERROR + name, None)
        _log.info("%s works again", self.PASSES[name])

    def rehome(self, now: str) -> list:
        """Owner input stuck on a finished job whose session is closed or gone goes on through the
        goal's talk plan (`engine.talk.rehome`)."""
        return self._guarded("rehome", lambda: talk_apply.rehome(self.store, self.registry, now))

    # What the owner is told about single events. An event whose notice failed is kept in kv
    # `core:untold:<pass>:<seq>` (its value: the error) until a later step tells it.

    UNTOLD = "core:untold:"

    def _tell(self, name: str, tell, events, now: str) -> list:
        """`tell(store, registry, [event], now)` for each event on its own, so an error costs only that event's
        notice, and only until `tell_again` succeeds. Never stops the step, unless the event cannot be kept
        either (a locked database): then the cursor stays, and the next step reads the batch again."""
        out = []
        for ev in events:
            try:
                out += tell(self.store, self.registry, [ev], now)
            except Exception as e:     # noqa: BLE001 — the other notices and the workflow steps must go on
                if self.strict:
                    raise
                key, why = f"{self.UNTOLD}{name}:{ev.seq}", f"{type(e).__name__}: {e}"[:1000]
                if self.store.kv_get(key) is not None:
                    continue            # kept and logged when this batch was read before
                with self.store.tx():
                    self.store.kv_set(key, why)
                    self.store.kv_set(self.ERROR + name, why)
                _log.exception("telling the owner about event %s (%s) failed; each later step tries again",
                               ev.seq, ev.type)
        return out

    def tell_again(self, now: str) -> None:
        """The notices that failed in an earlier step. One that fails again stays; its error is in the log already."""
        passes = {"unsure": talk_apply.tell_unsure, "keys": presses.tell}
        kept = [k[len(self.UNTOLD):].split(":") for k in self.store.kv_keys(self.UNTOLD)]
        for name, seq in sorted(kept, key=lambda k: int(k[1])):
            try:
                passes[name](self.store, self.registry, [self.store.get_event(int(seq))], now)
                self.store.kv_set(f"{self.UNTOLD}{name}:{seq}", None)
            except Exception as e:     # noqa: BLE001 — the other notices and the workflow steps must go on
                if self.strict:
                    raise
                _log.debug("telling the owner about event %s failed again: %s: %s", seq, type(e).__name__, e)
        for name in passes:
            self._clear_error(name)

    def tell_unsure(self, events, now: str) -> list:
        """The owner hears of each message that may not have reached its agent (`engine.talk.tell_unsure`)."""
        return self._tell("unsure", talk_apply.tell_unsure, events, now)

    def key_presses(self, now: str, events=None) -> None:
        """Queued key presses (`engine.presses`): before the rounds the old and the late ones, then for each
        batch of `events` what the owner is told. Never stops the step (but see `_tell`)."""
        if events is not None:
            self._tell("keys", presses.tell, events, now)
            return

        def follow_up():
            presses.withdraw_old(self.store, now)
            if self.tell_undelivered:
                presses.give_up(self.store, now)
        self._guarded("keys", follow_up)

    def undelivered(self, now: str) -> list:
        """The owner hears of each answer of his that can never be typed (`engine.talk.undelivered`)."""
        if not self.tell_undelivered:
            return []
        return self._guarded("undelivered", lambda: talk_apply.undelivered(
            self.store, self.registry, now, int(self.store.kv_get(self.CURSOR, 0) or 0), self.owner_name))

    def closed_dialogs(self, now: str) -> list:
        """A line for the agent of a closed dialog never waits for another session (`engine.talk.closed_dialogs`)."""
        if not self.tell_undelivered:
            return []
        return self._guarded("dialog-lines", lambda: talk_apply.closed_dialogs(self.store, now))

    def keep(self, now: str) -> list:
        """Every unfinished goal keeps its agent session open (`engine.talk.keep`)."""
        if not self.keep_sessions:
            return []
        return self._guarded("keep", lambda: talk_apply.keep(self.store, self.registry, now))

    def _heal_final(self, now: str, rep: StepReport) -> None:
        """Heal final goals (`done`/`dropped`) left with stale paused/held keys or uncancelled
        active jobs (e.g. a paused goal stopped before final goals bypassed the pause guard)."""
        stale: set = set()
        for j in self.store.list_jobs(state=list(JOB_ACTIVE)):
            gid = j.get("goal")
            if gid:
                g = self.store.get_goal(gid)
                if g and g["state"] in GOAL_FINAL:
                    stale.add(gid)
        for q in self.store.list_questions(state="open"):
            gid = q.get("goal")
            if gid and q.get("blocking"):
                g = self.store.get_goal(gid)
                if g and g["state"] in GOAL_FINAL:
                    stale.add(gid)
        for gid in self.held_goals():
            g = self.store.get_goal(gid)
            if g and g["state"] in GOAL_FINAL:
                stale.add(gid)
        for k in self.store.kv_keys("fold:paused:"):
            scope = k[len("fold:paused:"):]
            if ids.is_id(scope, "G"):
                g = self.store.get_goal(scope)
                if g and g["state"] in GOAL_FINAL:
                    self.store.append(Event("core.resumed", {"scope": scope, "reason": f"goal {g['state']}"},
                                            source="core", actor="core",
                                            key=f"{scope}:unpause:{g['state']}", ts=now))
        for gid in sorted(stale):
            self._goal(gid, [], now, rep)

    def step(self, now: str, *, defer_leases: bool = False) -> StepReport:
        rep = StepReport()
        self._guarded("answers", lambda: talk_apply.mark_answers(self.store))
        self.key_presses(now)       # before `rehome`: an old one must not move on as words
        self.closed_dialogs(now)    # nor the line of a dialog whose session is gone
        self.rehome(now)
        self._heal_final(now, rep)
        self.tell_again(now)
        prev_defer = self._defer_leases
        self._defer_leases = defer_leases
        try:
            for _ in range(self.max_rounds):
                self.sweep(now)
                cursor = int(self.store.kv_get(self.CURSOR, 0) or 0)
                events = self.store.events(after=cursor)
                if not events:
                    break
                rep.events += len(events)
                self.tell_unsure(events, now)
                self.key_presses(now, events)
                per_goal: dict = {}
                for ev in events:
                    for g in self.store.touched_goals(ev):
                        per_goal.setdefault(g, []).append(ev)
                    if ev.type == "core.resumed":
                        for g in self.held_goals():
                            per_goal.setdefault(g, [])
                peer_evs = self._peer_events(per_goal, events)
                for gid in peer_evs:
                    per_goal.setdefault(gid, [])
                last = events[-1].seq
                for gid, evs in per_goal.items():
                    self._goal(gid, evs, now, rep, upto=last, peer_events=peer_evs.get(gid, ()))
                self.store.kv_set(self.CURSOR, last)
            else:
                if self.max_rounds > 0:
                    _log.warning("Core.step reached max_rounds=%d (cursor=%s); stopping step loop",
                                 self.max_rounds, self.store.kv_get(self.CURSOR, 0))
        finally:
            self._defer_leases = prev_defer
        # after the workflow rounds: they may have started a lost job again
        self.undelivered(now)
        self.closed_dialogs(now)
        # and a goal they just finished or started a job for needs no keep job
        self.keep(now)
        return rep

    # Peers (`Workflow.peers`): a goal says which link values it waits on; an event that touches
    # a goal holding one of those values is handed to the waiting goal too, as a peer event, so
    # it re-evaluates at once. The values are kept in kv `core:watch:<goal>` after each evaluate.

    PEER_ROUNDS = 11          # a chain of 10 levels under the goal

    def _peer_events(self, per_goal: dict, events) -> dict:
        watches = self.store.watches()
        if not watches:
            return {}
        out: dict = {}
        for gid, evs in per_goal.items():
            g = self.store.get_goal(gid)
            if g is None:
                continue
            for w in self.store.watchers_of(gid, g.get("links"), watches):
                lst = out.setdefault(w, [])
                own = {e.seq for e in per_goal.get(w, ())}
                for e in evs:
                    if e.seq not in own and all(x.seq != e.seq for x in lst):
                        lst.append(e)
        return {w: sorted(lst, key=lambda e: e.seq) for w, lst in out.items() if lst}

    def _fill_peers(self, view, wf) -> None:
        """Set `view.peers`, `watchers`, `workers` and record what the goal waits on. The peers
        hook may name more values once it sees the first peers (a chain), so it runs again until
        the values stop growing (at most `PEER_ROUNDS` times)."""
        gid = view.id
        view.workers = {n: dict(w.raw or {}) for n, w in (self.registry.workers or {}).items()} \
            if self.registry is not None and getattr(self.registry, "workers", None) else {}
        view.registry = self.registry if hasattr(self.registry, "pick_agent") else None
        view.auto_agent_default = self.auto_agent_default
        values: set = set()
        if wf.peers and view.state not in GOAL_FINAL:
            fn = getattr(self.registry.hooks_for(wf.name), wf.peers, None)
            if not callable(fn):
                raise EngineError(f"{wf.name}: peers hook {wf.peers!r} is not defined")
            for _ in range(self.PEER_ROUNDS):
                got = {str(v) for v in (fn(view) or []) if v not in (None, "")}
                if got <= values:
                    break
                values |= got
                view.peers = self.store.peer_goals(values, exclude=gid)
        if wf.always and view.state not in GOAL_FINAL:
            view.spent = self.store.spent([gid, *(c["id"] for c in view.children)])
        self.store.set_watch(gid, values)
        view.watchers = [self.store._peer_row(g) for g in
                         (self.store.get_goal(w) for w in self.store.watchers_of(gid, view.links))
                         if g is not None]

    # A goal skipped while paused, or parked by an engine error, keeps the events it missed:
    # `core:held:<goal>` = the seq after which its events were not delivered. The next evaluate
    # of that goal gets them back (keys make the replay safe).

    HELD = "core:held:"
    HELD_PEER = "core:held_peer:"

    def held_goals(self) -> list:
        gids = {k[len(self.HELD):] for k in self.store.kv_keys(self.HELD)}
        gids |= {k[len(self.HELD_PEER):] for k in self.store.kv_keys(self.HELD_PEER)}
        return sorted(gids)

    def _hold(self, gid, evs, peer_events=()) -> None:
        seqs = [e.seq for e in evs if e.seq is not None]
        if seqs:
            mark = min(seqs) - 1
            old = self.store.kv_get(self.HELD + gid)
            if old is None or int(old) > mark:
                self.store.kv_set(self.HELD + gid, mark)
        pseqs = [e.seq for e in peer_events if e.seq is not None]
        if pseqs:
            raw = self.store.kv_get(self.HELD_PEER + gid)
            try:
                prev = set(json.loads(raw)) if raw else set()
            except ValueError:
                prev = set()
            merged = sorted(prev | set(pseqs))
            self.store.kv_set(self.HELD_PEER + gid, json.dumps(merged))

    @staticmethod
    def _to_second_message(wf, evs) -> tuple:
        """`(events before the owner's second message, the rest)`, for a workflow with `[said]`. The first may move
        the goal, so the next one is for the goal as it is then."""
        said = [i for i, e in enumerate(evs) if e.type == "goal.said"] if wf.said else []
        return (evs[:said[1]], evs[said[1]:]) if len(said) > 1 else (evs, [])

    def _with_held(self, gid, evs, upto) -> list:
        held = self.store.kv_get(self.HELD + gid)
        if held is None:
            return list(evs)
        seen = {e.seq for e in evs}
        top = upto if upto is not None else self.store.last_seq()
        back = [e for e in self.store.goal_events(gid)
                if int(held) < e.seq <= top and e.seq not in seen]
        return sorted(back + list(evs), key=lambda e: e.seq)

    def _with_held_peers(self, gid, peer_events, upto) -> list:
        raw = self.store.kv_get(self.HELD_PEER + gid)
        if not raw:
            return list(peer_events)
        try:
            seqs = json.loads(raw)
        except ValueError:
            return list(peer_events)
        seen = {e.seq for e in peer_events if e.seq is not None}
        top = upto if upto is not None else self.store.last_seq()
        back = []
        for s in seqs:
            if isinstance(s, int) and s <= top and s not in seen:
                ev = self.store.get_event(s)
                if ev is not None:
                    back.append(ev)
                    seen.add(s)
        return sorted(back + list(peer_events), key=lambda e: e.seq or 0)

    def _withdraw_open(self, gid: str, state: str, now: str) -> None:
        """A finished goal keeps no blocking open questions waiting on the owner."""
        why = f"goal {state}"
        for q in self.store.list_questions(state="open", goal=gid):
            if not q.get("blocking"):
                continue
            self.store.record(Event("question.withdrawn", {"reason": why}, source="core", actor="core",
                                    question=q["id"], goal=gid, key=f"{gid}:withdraw:{q['id']}", ts=now))

    def _clean_talk(self, gid: str, state: str, now: str) -> None:
        """A finished goal keeps no session open: every talk or delegated job of it (done ones too,
        active ones once cancelled) becomes `job.cleaned`, so the runner's sweep removes their terminals."""
        for j in self.store.list_jobs(goal=gid):
            if j.get("mode") not in ("talk", "delegate") or j.get("state") not in JOB_CLEANABLE:
                continue
            self.store.record(Event("job.cleaned", {"reason": f"goal {state}"}, source="core", actor="core",
                                    job=j["id"], key=f"{gid}:clean:{j['id']}", ts=now))

    def _close_after(self, gid: str, wf, state: str, now: str) -> None:
        """A workflow's `close_after`: a goal that ends `done` from one of those steps has nothing
        left to say in its sessions (an answer was given, its tickets were built), so every
        finished job of it becomes `job.cleaned` and the runner's sweep removes the terminals.
        A goal of any workflow that ends `dropped` (from any step) is closed the same way:
        nothing resumes it (G-277/G-280: dropped pr-review goals kept their terminals). A goal
        that ends done from a cleanup step also applies this policy to its dropped children.
        A goal that ends done from another step keeps its sessions."""
        if state not in ("done", "dropped") or (state == "done" and not wf.close_after):
            return
        if state == "done":
            steps = [e for e in self.store.goal_events(gid) if e.type == "goal.step" and not e.rejected]
            last = (steps[-1].body or {}) if steps else {}
            src = last.get("from")
            if src == "manager":
                # A job retried at `manager` takes its own step's `on.<outcome> = end.done`,
                # recording `from = "manager"`. Check the step that actually ended the goal
                # (`via`, else the last non-manager step before `manager`).
                src = last.get("via") or next(
                    (b.get("from") for e in reversed(steps[:-1])
                     for b in [e.body or {}] if b.get("from") not in (None, "manager")),
                    None,
                )
            if src not in wf.close_after:
                return
            # A child may have been stopped before its own cleanup ran, including on old builds.
            for child in self.store.list_goals(parent=gid, state="dropped"):
                child_wf = self.registry.workflow(child["workflow"])
                if child_wf is not None:
                    self._close_after(child["id"], child_wf, "dropped", now)
        for j in self.store.list_jobs(goal=gid):
            if j.get("mode") == "talk" or j.get("state") not in JOB_CLEANABLE:
                continue
            if state == "dropped" and j.get("state") == "cancelled":
                continue        # a cancel already closes its session
            self.store.record(Event("job.cleaned", {"reason": f"goal {state}"}, source="core", actor="core",
                                    job=j["id"], key=f"{gid}:clean:{j['id']}", ts=now))

    def evaluate_goal(self, gid: str, now: str, events=()) -> list:
        """Evaluate and apply one goal now (for tools and tests). Returns applied commands."""
        rep = StepReport()
        self._goal(gid, list(events), now, rep)
        return rep.applied

    def _goal(self, gid, evs, now, rep, upto=None, peer_events=()) -> None:
        g = self.store.get_goal(gid)
        if g is None:
            return
        # A parked goal does nothing until it reopens (so a broken one stops erroring); its
        # events are held for then. A final goal (done/dropped) always runs its cleanup/cancel
        # even when paused so stopped goals never keep active jobs or held cursors.
        if g["state"] == "parked" or (g["state"] not in GOAL_FINAL and self.store.paused(g.get("pack"), gid)):
            self._hold(gid, evs, peer_events)
            return
        evs = self._with_held(gid, evs, upto)
        peer_evs = self._with_held_peers(gid, peer_events, upto)
        try:
            wf = self.registry.workflow(g["workflow"])
            if wf is None:
                raise EngineError(f"goal {gid}: workflow {g['workflow']!r} is not loaded")
            first, later = self._to_second_message(wf, evs)
            view = self.store.goal_view(gid, first)
            view.peer_events = [e for e in peer_evs if not self._talk_event(e)]
            self._fill_peers(view, wf)
            cmds = evaluate(view, wf, self.registry.hooks_for(wf.name), now)
            if view.state in GOAL_FINAL:        # the view leaves talk/delegate jobs out; a final goal ends them too
                cmds += [CancelJob(key=f"{gid}:cancel:{j['id']}", job=j["id"], reason=f"goal {view.state}")
                         for j in self.store.list_jobs(goal=gid, state=list(JOB_ACTIVE))
                         if j.get("mode") in ("talk", "delegate")]
            rep.evaluated.append(gid)
            rep.applied.extend(apply(self.store, cmds, now, self.registry))
            if view.state in GOAL_FINAL:
                self._withdraw_open(gid, view.state, now)
                self._clean_talk(gid, view.state, now)
                self._close_after(gid, wf, view.state, now)
            if view.state == "parked":      # kept for when it reopens
                self._hold(gid, evs, peer_evs)
            else:
                self.store.kv_set(self.HELD + gid, None)
                self.store.kv_set(self.HELD_PEER + gid, None)
                if later:
                    self._goal(gid, later, now, rep, upto)
        except Exception as e:      # a hook or a bad workflow must not stop the other goals
            if self.strict:
                raise
            msg = f"{type(e).__name__}: {e}"
            _log.exception("%s: engine error", gid)
            rep.errors.append((gid, msg))
            self.store.kv_set(f"core:error:{gid}", msg[:1000])
            self._hold(gid, evs, peer_evs)
            if g["state"] in GOAL_ACTIVE:
                self.store.append(Event("goal.state", {"state": "parked", "reason": f"engine error: {msg}"[:500]},
                                        source="core", actor="core", goal=gid,
                                        key=f"{gid}:error:{self.store.last_seq()}", ts=now))
