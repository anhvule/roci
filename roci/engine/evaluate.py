"""`evaluate(view, wf, hooks, now) -> list[Command]` (CONTRACTS § 6, § 7). Pure.

State in, commands out. The same view always gives the same commands with the same keys, so
the core can call it as often as it likes; `apply` drops keys it has seen.

Keys are `<goal>:<step>:<what>:<visit>` where `visit` counts entries into the step:

| what | command |
|---|---|
| `job` | `StartJob` for the step's job of this visit |
| `retry:<attempt>` | `RetryJob` after a lost job, while `attempt <= retries` |
| `enter:<kind>` | `RequestEffect` for an `enter = ["<kind>:<arg>"]` entry |
| `goto` | `Advance` out of the step (one per visit; the first outcome wins), or out of `end.parked` when you reopen a goal |
| `timer` | `SetTimer` for a wait step's `after` |
| `ask` | `Ask` of an ask step |
| `effect` | `RequestEffect` of an effect step |
| `child:<item id>` | `CreateGoal` for one fanout item |
| `agent` | `AgentTurn` of the manager step |
| `agent:<event seq>` | a further `AgentTurn` at the manager step: a reopen, or a finished job with no transition (key `<goal>:<step>:agent:<visit>:<event seq>`) |
| `retry:<job>:<attempt>` | `RetryJob` at the manager step for a lost job still within its step's `retries` |
| `state` | `SetGoalState` on an `end.*` step |
| `do:<event seq>:<i>` | a command from a wait step's `do` hook that came without a key |
| `said:<event seq>:<i>` | a command from the workflow's `said.do` hook that came without a key |

A job's agent (CONTRACTS § 8): with the registry in the view, `StartJob` carries the worker's
canonical name and `agent` = `registry.pick_agent(worker, goal inputs)` (`@same` keeps the agent
of the job it repeats). A worker that lacks the agent asked for gets no job: the step goes to
`manager` with the refusal text ("review runs only on Claude; it cannot run on Codex.").

A `goal.inputs` event (the owner changed the goal's inputs) re-runs `route` for every job of a
`@route` step that has not started, or that failed or was lost (before a retry): one
`SetJobWorker` keyed `<goal>:<job step>:reroute:<job>:<event seq>` when the worker or the agent
changes; when the new inputs route to no worker (or to a worker that lacks the agent), the job
stays and one `telegram.send` (same key) says so.

A wait step also hands its `do` hook the view's `peer_events` (events of goals this goal waits
on, `Workflow.peers`) whose type is in `for`; they never take an `on` transition. Once a hook
returns an `Advance` keyed `goto`, later events of the batch are not looked at. A job step's
`more_inputs` hook adds keys to the rendered inputs, and its `then` hook is called when the job is over
(not for a lost one that is retried): an `Advance` keyed `goto` it returns wins over `on`. A fanout step with `start_all` creates every
child at once (its `blocked_by` is still checked for unknown ids and cycles; the children's own
workflow decides when they start).

and `<goal>:cancel:<job>` cancels the active jobs of a goal that is done or dropped. Hooks
may build their own keys with `view.key("<what>")`.

A workflow's `always` hook (`(view, now)`) is called on every pass of an open goal at a step of its own, before
the step: at least once a minute. It may set facts (the step's hooks see them), send, ask, or move the goal; then
the step is not looked at. A command without a key gets `<goal>:<step>:always:<i>:<visit>`.
"""

from __future__ import annotations

import logging

from ..model import (END_TARGETS, GOAL_FINAL, JOB_ACTIVE, Advance, AgentTurn, Ask, CancelJob,
                     Command, CreateGoal, GoalView, RequestEffect, RetryJob, SetGoalState,
                     SetFact, SetJobWorker, SetTimer, StartJob, Workflow, command_from_dict, validate_question)
from .. import ids
from .templates import TemplateError, render

_log = logging.getLogger("roci.engine.evaluate")


class EngineError(Exception):
    pass


_REOPEN_APPROVAL = "reopened approval: "
_END_STATE = {"end.done": "done", "end.dropped": "dropped", "end.parked": "parked"}


def template_ctx(view: GoalView) -> dict:
    g = view.goal
    goal = {k: g.get(k) for k in ("id", "kind", "pack", "workflow", "title", "words", "state",
                                  "step", "parent", "space")}
    goal["inputs"] = view.inputs
    goal["links"] = view.links
    return {"goal": goal, "result": view.results(), "facts": view.facts, "answers": view.answers()}


def evaluate(view: GoalView, wf: Workflow, hooks, now: str) -> list:
    return _Eval(view, wf, hooks, now).run()


def _check_cycles(hook: str, deps: dict) -> None:
    state: dict = {}

    def visit(n, path):
        if state.get(n) == 2 or n not in deps:
            return
        if state.get(n) == 1:
            raise EngineError(f"fanout hook {hook}: blocked_by cycle {' -> '.join(path + [n])}")
        state[n] = 1
        for d in deps[n]:
            visit(d, path + [n])
        state[n] = 2

    for n in deps:
        visit(n, [])


class _Eval:
    def __init__(self, view, wf, hooks, now):
        self.v, self.wf, self.hooks, self.now = view, wf, hooks, now
        self.gid = view.id
        self.out: list = []

    # --- helpers --------------------------------------------------------------

    def k(self, what: str) -> str:
        return f"{self.gid}:{self.v.step}:{what}:{self.v.visit}"

    def render(self, value, where: str):
        try:
            return render(value, template_ctx(self.v))
        except TemplateError as e:
            raise TemplateError(f"{self.wf.name} step {self.v.step} {where}: {e}") from None

    def hook(self, name: str):
        fn = getattr(self.hooks, name, None) if self.hooks is not None else None
        if not callable(fn):
            raise EngineError(f"{self.wf.name}: hook {name!r} is not defined")
        return fn

    def goto(self, target: str, reason: str, *, via: str | None = None) -> None:
        if target == "manager" and not getattr(self.wf, "manager", True):
            # A workflow with `manager = false` never calls the manager (nor, through it, the
            # owner): what would go there, a reopen at end.parked included, ends the goal.
            target, reason = "end.dropped", f"{reason}; this workflow has no manager"
        if target not in END_TARGETS and target != "manager" and target not in self.wf.steps:
            raise EngineError(f"{self.wf.name} step {self.v.step}: no step {target!r}")
        self.out.append(Advance(key=self.k("goto"), goal=self.gid, to=target, reason=reason, via=via))

    def enter_effects(self, step) -> None:
        for kind, arg in step.enter:
            key = self.k(f"enter:{kind}")
            if self.v.effect_by_key(key):
                continue
            payload = {"arg": arg, "goal": self.gid, "links": self.v.links}
            self.out.append(RequestEffect(key=key, goal=self.gid, kind=kind, payload=payload))

    # --- main -------------------------------------------------------------------

    def run(self) -> list:
        v = self.v
        if v.state in GOAL_FINAL:
            for j in v.jobs:
                if j["state"] in JOB_ACTIVE:
                    self.out.append(CancelJob(key=f"{self.gid}:cancel:{j['id']}", job=j["id"],
                                              reason=f"goal {v.state}"))
            if self.wf.said:
                self._said()
            return self.out
        if v.state == "parked":
            return self.out
        self._reroute()
        if v.step is None:
            self.out.append(Advance(key=f"{self.gid}:start", goal=self.gid, to=self.wf.start,
                                    reason="start"))
            return self.out
        if self.wf.said and v.step not in ("end.done", "end.dropped") and self._said():
            self._check_asks(self.wf.said["do"])
            return self.out
        if v.step in _END_STATE:
            want = _END_STATE[v.step]
            if want == "parked" and v.state == "open" and self._reopened():
                skipped = self._declined_approval(v.entered_reason)
                if skipped:
                    self.goto(skipped[0], _REOPEN_APPROVAL + v.entered_reason)
                else:
                    self.goto("manager", "reopened at end.parked")
                return self.out
            if want != "parked" or v.state == "open":
                self.out.append(SetGoalState(key=self.k("state"), goal=self.gid, state=want,
                                             reason=v.entered_reason or v.step))
                if want != "parked" and self.wf.said:   # words that were taken just before are for the goal that is over
                    now_open, v.goal = v.goal, {**v.goal, "state": want}
                    self._said()
                    v.goal = now_open
            return self.out
        step = self.wf.step(v.step)
        if step is None:
            raise EngineError(f"{self.wf.name}: goal {self.gid} is at unknown step {v.step!r}")
        if self.wf.always and not self.out:         # after the owner's words the goal is evaluated again at once
            self._add(self.wf.always, self.hook(self.wf.always)(v, self.now), "always")
            self._note_facts(self.out)
            self._check_asks(self.wf.always)
            if self._went():
                return self.out
        self.enter_effects(step)
        getattr(self, "_" + step.type)(step)
        self._check_asks(step.do or (step.questions if isinstance(step.questions, str) else None), step)
        return self.out

    def _goal_machine(self) -> str | None:
        """A goal's `machine` input (a hand-over to another machine's runner) places its jobs
        when the step names none; no input: the core's own machine."""
        m = (self.v.inputs or {}).get("machine") if isinstance(self.v.inputs, dict) else None
        return m.strip() if isinstance(m, str) and m.strip() else None

    def _settle_machine(self, m: str | None, worker: str) -> str | None:
        """No machine from the step or the goal: the worker's own `machine` setting (e.g. `"auto"`
        for a harness that runs on every machine). An `auto` placement sticks to the machine where
        this goal's newest job of the same worker ran, because its worktree and session live there."""
        reg = self.v.registry
        if m is None and reg is not None:
            try:
                wd = reg.worker(worker)
            except Exception as e:  # noqa: BLE001 — an unknown worker keeps the old placement
                _log.warning("%s: worker %s not looked up: %s: %s", self.gid, worker, type(e).__name__, e)
                wd = None
            raw = getattr(wd, "raw", None) or {}
            wm = raw.get("machine") if isinstance(raw, dict) else None
            m = wm.strip() if isinstance(wm, str) and wm.strip() else None
        if m != "auto":
            return m
        canon = reg.canonical if reg is not None else (lambda n: n)
        for j in reversed(list(self.v.jobs or [])):
            jm = j.get("machine")
            if isinstance(jm, str) and jm and jm != "auto" and canon(j.get("worker") or "") == canon(worker):
                return jm
        return m

    def _reroute(self) -> None:
        """After the owner changed the goal's inputs: the newest job of each `@route` step that is
        still `ready`, or `failed` / `lost` (a retry reuses the job), goes to the worker the new
        inputs route to. A running job keeps its worker (the fold refuses the change then)."""
        seqs = [e.seq or 0 for e in self.v.events
                if e.type == "goal.inputs" and not (e.body or {}).get("_rejected")]
        if not seqs:
            return
        newest = {}
        for j in self.v.jobs:
            newest[j.get("step")] = j
        want = None
        reg = self.v.registry
        for step_id, j in newest.items():
            st = self.wf.step(step_id)
            if st is None or st.worker != "@route" or j["state"] not in ("ready", "failed", "lost"):
                continue
            if want is None:
                want = self.hook("route")(self.v) or ""
            key = f"{self.gid}:{step_id}:reroute:{j['id']}:{max(seqs)}"
            if want and reg is not None:
                try:
                    agent, why = reg.pick_agent(want, self.v.inputs,
                                                auto_default=bool(getattr(self.v, "auto_agent_default", False)))
                except TypeError:
                    agent, why = reg.pick_agent(want, self.v.inputs)
                canon = reg.canonical(want)
                if why:
                    self.out.append(RequestEffect(key=key, goal=self.gid, kind="telegram.send", payload={
                        "kind": "problem", "goal": self.gid,
                        "text": f"{self.gid}: {why} Job {j['id']} was not moved and stays on "
                                f"{j['worker']}. Change the agent again, or stop the goal."}))
                elif (canon, agent) != (reg.canonical(j["worker"]), reg.job_agent(j)):
                    self.out.append(SetJobWorker(key=key, job=j["id"], worker=canon, agent=agent))
            elif want and want != j["worker"]:
                self.out.append(SetJobWorker(key=key, job=j["id"], worker=want))
            elif not want:
                # The job stays where it is (cancelling it would send the step to the manager); say so once.
                self.out.append(RequestEffect(key=key, goal=self.gid, kind="telegram.send", payload={
                    "kind": "problem", "goal": self.gid,
                    "text": f"{self.gid}: the new inputs route to no worker, so job {j['id']} was not moved and "
                            f"still runs on {j['worker']}. Change the inputs again, or stop the goal."}))

    def _reopened(self) -> bool:
        """You reopened the goal after the workflow parked it here (the core keeps a parked
        goal's events, so the `goal.state open` event is in the view)."""
        return any(e.type == "goal.state" and (e.body or {}).get("state") == "open"
                   and (e.seq or 0) > self.v.entered_seq for e in self.v.events)

    # --- step types ---------------------------------------------------------------

    def _job(self, step) -> None:
        job = self.v.job_by_key(self.k("job"))
        if job is None:
            worker = self._worker(step)
            if worker is None:
                self.goto("manager", f"no worker for step {step.id}")
                return
            agent = None
            reg = self.v.registry
            if reg is not None and reg.resolve(worker)[0] is not None:
                pin = None
                if step.worker == "@same":
                    last = self.v.last_job()
                    pin = reg.job_agent(last) if last else None
                if pin:
                    agent, why = pin, None
                else:
                    try:
                        agent, why = reg.pick_agent(worker, self.v.inputs,
                                                    auto_default=bool(getattr(self.v, "auto_agent_default", False)))
                    except TypeError:
                        agent, why = reg.pick_agent(worker, self.v.inputs)
                if why:
                    self.goto("manager", f"step {step.id}: {why}")
                    return
                worker = reg.canonical(worker)
            auto = step.auto_merge
            if isinstance(auto, str):
                auto = bool(self.render(auto, "auto_merge"))
            inputs = self.render(step.inputs, "inputs")
            if step.more_inputs:
                more = self.hook(step.more_inputs)(self.v) or {}
                if not isinstance(more, dict):
                    raise EngineError(f"hook {step.more_inputs} returned {type(more).__name__}, not a dict")
                inputs = {**inputs, **more}
            same_machine = None
            if step.worker == "@same":
                last = self.v.last_job()
                lm = last.get("machine") if isinstance(last, dict) else None
                if isinstance(lm, str) and lm and lm != "auto":
                    same_machine = lm
            self.out.append(StartJob(
                key=self.k("job"), goal=self.gid, step=step.id, worker=worker, mode=step.mode,
                inputs=inputs,
                machine=(self.render(step.machine, "machine") if step.machine
                         else self._settle_machine(same_machine or self._goal_machine(), worker)),
                auto_merge=auto, kind=step.kind or step.id, agent=agent))
            return
        outcome = self._outcome(job)
        if outcome is None:
            if step.do:
                self._run_job_hook(step.do, job)
            return
        if outcome == "lost" and (job.get("attempt") or 1) <= step.retries:
            self.out.append(RetryJob(key=self.k(f"retry:{job.get('attempt') or 1}"), job=job["id"]))
            return
        if step.then:
            self._run_job_hook(step.then, job)
            if self._went():
                return
        self.goto(step.on[outcome], f"job {job['id']} {outcome}")

    def _run_job_hook(self, name: str, job) -> None:
        self._add(name, self.hook(name)(self.v, job, self.now), f"do:{job['id']}")

    def _add(self, name: str, got, what: str) -> None:
        """Add the commands a hook returned; one without a key gets `what:<i>`."""
        for i, c in enumerate(got or []):
            c = command_from_dict(c) if isinstance(c, dict) else c
            if not isinstance(c, Command):
                raise EngineError(f"hook {name} returned {type(c).__name__}, not a command")
            if not c.key:
                c.key = self.k(f"{what}:{i}")
            if not getattr(self.wf, "manager", True):
                if isinstance(c, AgentTurn) and c.agent == "manager":
                    continue        # `manager = false`: no manager turn, from a hook either
                if isinstance(c, Advance) and c.to == "manager":
                    c.to = "end.dropped"
                    c.reason = f"{c.reason or 'hook'}; this workflow has no manager"
            self.out.append(c)

    def _went(self) -> bool:
        return any(isinstance(c, Advance) and c.key == self.k("goto") for c in self.out)

    def _note_facts(self, commands) -> None:
        """Put the facts that a hook set into the view, so the hooks after it see them."""
        for c in commands:
            if isinstance(c, SetFact) and c.goal == self.gid:
                facts = {k: v for k, v in self.v.facts.items() if k != c.name}
                self.v.goal = {**self.v.goal, "facts": facts if c.value is None else {**facts, c.name: c.value}}

    def _said(self) -> bool:
        """Hand each of the owner's new messages to the workflow's `said.do` hook, before the step looks at
        anything. True when that moved the goal on. A fact the hook sets is in the view from then on, so the
        hooks of the step see it also when what they wait for comes in the same batch."""
        for ev in sorted(self.v.events, key=lambda e: e.seq or 0):
            if ev.type != "goal.said" or ev.goal != self.gid or ev.body.get("_rejected"):
                continue
            first = len(self.out)
            self._add(self.wf.said["do"], self.hook(self.wf.said["do"])(self.v, ev, self.now), f"said:{ev.seq}")
            self._note_facts(self.out[first:])
            if self._went():
                return True
        return False

    @staticmethod
    def _outcome(job):
        """ok | partial | failed | lost for a finished job, None while it is still active."""
        state = job["state"]
        if state == "cleaned":      # cleanup may land before the engine saw the outcome
            state = job.get("cleaned_from") or "done"
        if state == "done":
            return "partial" if (job.get("result") or {}).get("verdict") == "partial" else "ok"
        if state in ("failed", "lost"):
            return state
        if state == "cancelled":
            return "failed"         # cancelled while the goal still needs the step
        return None

    def _worker(self, step):
        w = step.worker
        if w == "@route":
            w = self.hook("route")(self.v)
        elif w == "@same":
            last = self.v.last_job()
            w = last["worker"] if last else None
        if not w or w == "manager":
            return None
        return w

    def _wait(self, step) -> None:
        # Decided by event order: a listed event stored before `timer.fired` wins over the timeout.
        v = self.v
        fired_seq = None
        if step.after:
            seconds, target, _ = step.after
            ref = f"{step.id}:{v.visit}"
            t = v.timer_by_ref(ref)
            if t is None:
                base = v.entered_ts or v.goal.get("created")
                self.out.append(SetTimer(key=self.k("timer"), goal=self.gid,
                                         due=ids.add_seconds(base, seconds), kind="wait.after", ref=ref))
            elif t.get("fired"):
                # not in this batch = it fired before every event the view holds
                fired_seq = next((e.seq for e in v.events if e.type == "timer.fired"
                                  and (e.body or {}).get("timer") == t["id"] and e.seq is not None), 0)
        own = {e.seq for e in v.events}
        peer = [e for e in v.peer_events if e.seq is not None and e.seq not in own]
        for ev in sorted(list(v.events) + peer, key=lambda e: e.seq or 0):
            if ev.seq is not None and ev.seq <= v.entered_seq:
                continue
            if fired_seq is not None and (ev.seq or 0) >= fired_seq:
                break
            if ev.type not in step.for_ or ev.body.get("_rejected"):
                continue
            is_peer = ev in peer
            if step.do:
                self._add(step.do, self.hook(step.do)(v, ev, self.now), f"do:{ev.seq}")
            if ev.type in step.on and not is_peer:
                self.goto(step.on[ev.type], f"{ev.type} seen")
                return
            if self._went():
                return          # the hook moved the goal on
        if fired_seq is not None:
            self.goto(step.after[1], f"waited {step.after[2].split('->')[0].strip()}")

    def _ask(self, step) -> None:
        q = self.v.question_by_key(self.k("ask"))
        if q is None:
            options = [dict(o) for o in step.options]
            if step.offer:
                ids_ = list(self.hook(step.offer)(self.v) or [])
                unknown = [x for x in ids_ if x not in [o["id"] for o in options]]
                if unknown or not ids_:
                    raise EngineError(f"hook {step.offer} offers {', '.join(map(str, unknown)) or 'nothing'}")
                options = [o for o in options if o["id"] in ids_]
            question = {"text": self.render(step.text, "text"), "tags": list(step.tags),
                        "options": options, "blocking": True,
                        "allow_text": step.allow_text}
            if step.questions:
                question["questions"] = (self.render(step.questions, "questions") if isinstance(step.questions, list)
                                         else self.hook(step.questions)(self.v))
            self.out.append(Ask(key=self.k("ask"), goal=self.gid, question=question))
            return
        if q["state"] != "answered":
            return
        if q.get("questions"):
            self.goto(step.on.get("answered", "manager"), "every question answered")
            return
        opt = q.get("option")
        if opt in step.on:
            self.goto(step.on[opt], f"answer {opt}")
        elif "text" in step.on:
            self.goto(step.on["text"], "answered in words")
        else:
            self.goto("manager", f"answer {opt!r} has no transition")

    def _check_asks(self, hook, step=None) -> None:
        """An ask with several questions is checked before it is stored: the store refuses a bad list, and the
        goal would then wait for an answer nobody can give."""
        for c in self.out:
            if isinstance(c, Ask) and "questions" in c.question:
                errs = validate_question({**c.question, "questions": c.question["questions"] or []})
                if errs:
                    raise EngineError(f"{f'hook {hook}' if hook else f'step {step.id}'}: {'; '.join(errs)}")

    def _declined_approval(self, reason: str):
        """Find an opted-in tap that parked this goal, using the saved transition reason and key."""
        for e in self.v.effects:
            if reason != f"effect {e['id']} declined" or e["state"] != "declined" or e["policy"] != "tap":
                continue
            step_key, sep, visit = (e.get("key") or "").rpartition(":effect:")
            owner, _, step_id = step_key.partition(":")
            if not sep or not visit.isdecimal() or owner != self.gid:
                continue
            step = self.wf.steps.get(step_id)
            if not step or not step.resume_on_decline or step.effect != e["kind"]:
                continue
            # Any earlier send or send attempt at this step could already have made a write.
            prefix = step_key + sep
            if all(other["state"] == "declined" and not other.get("attempts") for other in self.v.effects
                   if (other.get("key") or "").startswith(prefix)):
                return step_id, e
        return None

    def _effect(self, step) -> None:
        e = self.v.effect_by_key(self.k("effect"))
        if e is None:
            reason = self.v.entered_reason
            if reason.startswith(_REOPEN_APPROVAL):
                skipped = self._declined_approval(reason.removeprefix(_REOPEN_APPROVAL))
                if not skipped or skipped[0] != step.id:
                    self.goto("manager", "the skipped approval could not be reopened safely")
                    return
                payload, policy = skipped[1]["payload"], "tap"
            else:
                payload, policy = self.render(step.payload, "payload"), None
            self.out.append(RequestEffect(key=self.k("effect"), goal=self.gid, kind=step.effect,
                                          payload=payload, policy=policy))
            return
        if e["state"] in ("sent", "declined", "failed"):
            reason = f"effect {e['id']} {e['state']}"
            error = str(((e.get("result") or {}) if isinstance(e.get("result"), dict) else {}).get("error") or "")
            if e["state"] == "failed" and error:
                reason += ": " + error[:200]
            self.goto(step.on[e["state"]], reason)

    def _fanout(self, step) -> None:
        items = self.hook(step.items)(self.v) or []
        norm = []
        for i, it in enumerate(items):
            if not isinstance(it, dict) or not it.get("kind"):
                raise EngineError(f"fanout hook {step.items}: item {i} needs a kind")
            iid = str(it.get("id", i))
            if ":" in iid:
                raise EngineError(f"fanout hook {step.items}: item id {iid!r} may not contain ':'")
            norm.append((iid, it))
        known = {iid for iid, _ in norm}
        if len(known) != len(norm):
            raise EngineError(f"fanout hook {step.items}: duplicate item ids")
        _check_cycles(step.items, {iid: [str(b) for b in it.get("blocked_by") or []] for iid, it in norm})
        child = {iid: self.v.child_by_key(self.k(f"child:{iid}")) for iid, _ in norm}
        if any(c and c["state"] == "dropped" for c in child.values()):
            self.goto(step.on["any_dropped"], "a child goal was dropped")
            return
        if all(c and c["state"] == "done" for c in child.values()):
            self.goto(step.on["all_done"], "all child goals done")
            return
        for iid, it in norm:
            if child[iid] is not None:
                continue
            blockers = [str(b) for b in it.get("blocked_by") or []]
            unknown = [b for b in blockers if b not in known]
            if unknown:
                raise EngineError(f"fanout hook {step.items}: item {iid} blocked by unknown {unknown}")
            if step.start_all or all(child[b] and child[b]["state"] == "done" for b in blockers):
                self.out.append(CreateGoal(
                    key=self.k(f"child:{iid}"), kind=it["kind"], title=it.get("title") or iid,
                    parent=self.gid, inputs=dict(it.get("inputs") or {}),
                    links=dict(it.get("links") or {})))

    def _manager(self, step) -> None:
        """One AgentTurn per visit. After entry, a job of this goal that reaches an outcome takes
        its own step's transition, or that of its `then` hook (the manager's `retry_job` worked); a reopen, or an outcome with
        no transition, gets a further AgentTurn keyed by the event's seq. While a retried job of a
        `job` step is still active, that step's `do` hook keeps running so live watches and
        handoffs still work. An optional event hook can move the goal before the manager runs.
        """
        if step.for_:
            first = len(self.out)
            self._wait(step)
            if any(isinstance(c, Advance) for c in self.out[first:]):
                return
        v = self.v
        more: list = []
        jobs = {j["id"]: j for j in v.jobs}
        for ev in sorted(v.events, key=lambda e: e.seq or 0):
            if ev.seq is None or ev.seq <= v.entered_seq or (ev.body or {}).get("_rejected"):
                continue
            if ev.type == "goal.state" and (ev.body or {}).get("state") == "open":
                more.append(self._agent_again(ev, "reopened at the manager step"))
                continue
            if ev.type not in ("job.result", "job.lost") or ev.job not in jobs:
                continue
            job = jobs[ev.job]
            outcome = self._outcome(job)
            if outcome is None:         # retried again since
                continue
            own = self.wf.steps.get(job.get("step"))
            own = own if own is not None and own.type == "job" else None
            attempt = job.get("attempt") or 1
            if outcome == "lost" and own is not None and attempt <= own.retries:
                more.append(RetryJob(key=self.k(f"retry:{job['id']}:{attempt}"), job=job["id"]))
                continue
            if own is not None and own.then:
                self._run_job_hook(own.then, job)
                went = next((c for c in self.out if isinstance(c, Advance) and c.key == self.k("goto")), None)
                if went is not None:
                    went.via = went.via or own.id
                    return
            target = own.on.get(outcome) if own is not None else None
            if target is None or target == "manager":
                more.append(self._agent_again(ev, f"job {job['id']} {outcome}"))
                continue
            self.goto(target, f"job {job['id']} {outcome}", via=own.id if own is not None else None)
            return
        for job in v.jobs:
            if self._outcome(job) is not None:
                continue
            own = self.wf.steps.get(job.get("step"))
            if own is not None and own.type == "job" and own.do:
                self._run_job_hook(own.do, job)
        self.out.append(AgentTurn(key=self.k("agent"), agent="manager", goal=self.gid,
                                  reason=v.entered_reason or f"goal at step {v.step}"))
        self.out.extend(more)

    def _agent_again(self, ev, reason: str) -> AgentTurn:
        return AgentTurn(key=f"{self.gid}:{self.v.step}:agent:{self.v.visit}:{ev.seq}", agent="manager",
                         goal=self.gid, reason=reason)
