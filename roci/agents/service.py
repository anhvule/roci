"""The agent service: message routing and agent turns inside the core process.

`create_service(daemon)` (in `roci.agents`) registers it with the daemon. Two threads:

- the router (every `interval_s`): each new `you.said` by § 12 (`intake.py`), answered target
  checks and proposals (`agents:confirm:<Q>` in kv), and every 60 s the manager calls the
  engine, router and runner do not make (`manager.triggers`);
- the turn thread: one agent turn at a time, front door turns first (queued by the router, kept
  in kv `agents:fd:<seq>` until done so a restart picks them up), then every `pending`
  `AgentTurn` command (manager, triage, brief). A turn that hits the hourly limit leaves its
  command `pending`; others are marked `done`, `failed` or `skipped`. A front door turn reaches
  its thread from the router's queue and from kv; one taken from the queue runs only while its
  key is still in kv, so one message gives one turn.

`run_once(now)` does all of it in the calling thread, for tests. The cursor of handled
`you.said` events is kv `agents:said`; a first start begins at the newest event. A message bound
for the front door moves the cursor in the same transaction that queues its turn in kv.
"""

from __future__ import annotations

import json
import logging
import queue
import threading

from .. import ids
from ..cli.text import format_goals, format_now
from ..engine import talk as talk_apply
from ..engine.core import apply
from ..model import GOAL_ACTIVE, JOB_ACTIVE, Ask, Event, ReframeQuestion, RequestEffect, SendInput
from ..runner.scrub import scrub
from . import frontdoor, intake, manager, reframer, rules, triage
from .check import ALLOWED, FIELDS, check, cut
from .turn import (TurnRunner, build_prompt, load_core_prompt, pack_prompt_lines, schema,
                   system_prompt)

SAID_KV = "agents:said"
FD_KV = "agents:fd:"
RETRY_KV = "agents:retry:"
CONFIRM_KV = frontdoor.CONFIRM_KV
TRIGGER_EVERY_S = 60
TRANSIENT_BACKOFF_S = (60, 180, 300, 600, 900)
TRANSIENT_ERRORS = (
    "timed out",
    "nodename nor servname",
    "temporary failure in name resolution",
    "name or service not known",
    "network is unreachable",
    "connection refused",
    "connection reset",
    "econnreset",
    "etimedout",
    "enotfound",
    "eai_again",
    "socket hang up",
    "fetch failed",
)


def _transient_turn_failure(res) -> bool:
    """Zero-cost timeout or network/DNS failure — typical while the host was asleep or offline."""
    if getattr(res, "cost_usd", 0.0) > 0:
        return False
    low = (getattr(res, "error", "") or "").lower()
    return any(m in low for m in TRANSIENT_ERRORS)


class AgentService:
    def __init__(self, store, registry, config=None, *, turns: TurnRunner | None = None,
                 clock=ids.utc_now, log: logging.Logger | None = None, wake=None,
                 interval_s: float = 1.0, describe=None):
        self.store, self.registry, self.config, self.clock = store, registry, config, clock
        self.log = log or logging.getLogger("roci.agents")
        self.turns = turns or TurnRunner(store, config, clock=clock, log=self.log)
        self.owner_actor = config.owner_actor if config is not None else "owner"
        self.owner_name = config.owner_name if config is not None else "Owner"
        self._wake = wake
        self._describe = describe
        self.interval_s = interval_s
        self._fd: queue.Queue = queue.Queue()
        self._busy: set = set()
        self._limited: set = set()
        self._stop = threading.Event()
        self._threads: list = []
        self._last_triggers: str | None = None
        self._prompts: dict = {}

    # --- helpers --------------------------------------------------------------------------

    def wake(self) -> None:
        if self._wake is not None:
            try:
                self._wake()
            except Exception:
                self.log.exception("waking the core failed")

    def _apply(self, cmds, now) -> list:
        if not cmds:
            return []
        done = apply(self.store, cmds, now, self.registry)
        if done:
            self.wake()
        return done

    def _record(self, ev: Event) -> Event:
        stored = self.store.record(ev)
        self.wake()
        return stored

    def _reply(self, key: str, text: str, ref=None, now=None) -> None:
        self._apply([frontdoor.reply_effect(key, text, ref)], now or self.clock())

    def system(self, agent: str) -> str:
        if agent not in self._prompts:
            self._prompts[agent] = system_prompt(load_core_prompt(agent), self.owner_name,
                                                 pack_prompt_lines(self.registry, agent))
        return self._prompts[agent]

    def _keep_confirms(self, confirms) -> None:
        for ask_key, record in confirms:
            ev = self.store.event_by_key(ask_key)
            if ev is not None and ev.question:
                self.store.kv_set(CONFIRM_KV + ev.question, json.dumps(record))

    # --- § 12 routing -----------------------------------------------------------------------

    def route_said(self, now: str | None = None, *, enqueue=None) -> int:
        """Route every `you.said` after the cursor. Front door turns go to `enqueue` (default:
        the frontdoor thread's queue). Returns how many messages were handled."""
        now = now or self.clock()
        after = int(self.store.kv_get(SAID_KV) or 0)
        n = 0
        for ev in self.store.events(after=after, type="you.said"):
            try:
                if not ev.rejected:
                    self.handle_said(ev, now, enqueue=enqueue)
            except Exception:
                self.log.exception("routing message %s failed", ev.seq)
                break
            self.store.kv_set(SAID_KV, ev.seq)
            n += 1
        return n

    def handle_said(self, ev: Event, now: str, *, enqueue=None) -> intake.Route:
        route = intake.decide(ev.body, intake.gather(self.store, self.registry, ev))
        text = str(ev.body.get("text") or "")
        base = f"said:{ev.seq}"
        if route.kind == "answer":
            self._record(Event("question.answered", {"answer": text, "by": "you",
                                                     "source": ev.body.get("via") or "telegram"},
                               source="core", actor=self.owner_actor, question=route.question,
                               key=f"{base}:answer", ts=now))
        elif route.kind == "send":
            self._apply([SendInput(key=f"{base}:send", job=route.job,
                                   text=frontdoor.prefixed(self.owner_name, text), sender=self.owner_actor)], now)
        elif route.kind == "refuse":
            self._reply(f"{base}:refused", f"Nothing was sent: {route.reason}.", ev.seq, now)
        elif route.kind in ("goal_message", "goal_open"):
            self._talk(ev, route, base, now)
        elif route.kind == "command":
            self._command(ev, text, base, now)
        elif route.kind == "frontdoor":
            solution = intake.approval_solution(self.store, ev, self._describe)
            if solution:
                self._reply(f"{base}:solution", solution, ev.seq, now)
                return intake.Route("reply", text=solution)
            # One transaction: the queued turn and the advanced cursor, so a restart either
            # re-queues the turn from kv or routes the message afresh, never both.
            with self.store.tx():
                self.store.kv_set(FD_KV + str(ev.seq), json.dumps(route.replied_to or {}))
                self.store.kv_set(SAID_KV, max(ev.seq, int(self.store.kv_get(SAID_KV) or 0)))
            (enqueue or self._fd.put)((ev.seq, route.replied_to))
        return route

    def _talk(self, ev: Event, route: intake.Route, base: str, now: str) -> None:
        """His words to a goal (or `open G-n`) through the goal's talk plan; the reply is the plan's
        own text (`roci.talk`)."""
        if self.store.get_goal(route.goal) is None:
            self._reply(f"{base}:talk", f"Nothing was sent: there is no goal {route.goal}.", ev.seq, now)
            return
        opening = route.kind == "goal_open"
        text = None if opening else frontdoor.prefixed(self.owner_name, route.text or "")
        p, _job, _queued = talk_apply.message(self.store, self.registry, route.goal, text,
                                              sender=self.owner_actor, key=base, now=now,
                                              reason="open" if opening else "message",
                                              actor=self.owner_actor, source=ev.body.get("via") or "core")
        if p.how != "refuse":
            self.wake()
        self._reply(f"{base}:talk", p.text, ev.seq, now)

    def write_rules(self) -> None:
        rules.write_file(self.store, getattr(self.config, "state_dir", None) if self.config is not None else None)

    def _command(self, ev: Event, text: str, base: str, now: str) -> None:
        parts = text.strip()[1:].split()
        if parts and parts[0].split("@", 1)[0].lower() == "rules":
            evs, reply = rules.command(self.store, parts[1:], owner_actor=self.owner_actor,
                                       via=ev.body.get("via") or "", key=f"{base}:command", now=now)
            for e in evs:
                stored = self._record(e)
                if stored.rejected:
                    reply = f"Not done: {stored.rejected}"
            if evs:
                self.write_rules()
            self._reply(f"{base}:command:reply", reply, ev.seq, now)
            return
        res = intake.run_command(text, ev.body.get("via") or "", owner_actor=self.owner_actor,
                                 key=f"{base}:command")
        reply = res.reply
        for i, e in enumerate(res.events):
            e.ts = now
            if i:
                e.key = f"{e.key}:{i}"
            stored = self._record(e)
            if stored.rejected:
                reply = f"Not done: {stored.rejected}"
        s = self.store
        if res.show == "now":
            reply = format_now({"time": now, "paused": [k[len("fold:paused:"):] for k in s.kv_keys("fold:paused:")],
                                "goals": s.active_goals(), "parked": s.list_goals(state="parked"),
                                "questions": s.list_questions(state="open", asked_of="you"),
                                "effects": s.list_effects(state="waiting_tap"),
                                "jobs": s.list_jobs(state=list(JOB_ACTIVE))})
        elif res.show == "goals":
            reply = format_goals(s.active_goals() + s.list_goals(state="parked"))
        if reply:
            self._reply(f"{base}:command:reply", reply, ev.seq, now)

    def frontdoor_turn(self, seq: int, replied_to: dict | None = None, now: str | None = None) -> list:
        """One front door turn on message `seq`. Returns the checked actions."""
        now = now or self.clock()
        ev = self.store.get_event(seq)
        base = f"said:{seq}"
        deferred = False
        try:
            if ev is None or ev.type != "you.said":
                return []
            ctx, state = frontdoor.gather(self.store, self.registry, ev, replied_to or None)
            res = self.turns.run("frontdoor", self.system("frontdoor"), build_prompt(ctx, ev.body.get("text") or ""),
                                 schema(ALLOWED["frontdoor"], FIELDS["frontdoor"]), ref=base, now=now)
            if res.limited:
                what = "did not finish reading" if res.attempts else "did not read"
                self._reply(f"{base}:limited:reply", f"Limited ({res.error}), so I {what} that. "
                            "Reply to a message to reach its session, or send it again later.", seq, now)
                return []
            if not res.ok:
                if self._defer_transient(base, res, now):
                    deferred = True
                    return []
                self._reply(f"{base}:failed", "I could not work out what to do with that. Say it another way?",
                            seq, now)
                return []
            actions = check("frontdoor", res.out, state)
            titles = {a["job"]: frontdoor.job_title(self.store, state.jobs[a["job"]])
                      for a in actions if a["type"] == "send_to_job"}
            p = frontdoor.plan(actions, ev, state, owner_actor=self.owner_actor, owner_name=self.owner_name,
                               titles=titles, replied_to=replied_to)
            rejected_replies = {}
            extra_replies = []
            for e in p.events:
                e.ts = now
                stored = self._record(e)
                if stored.rejected:
                    rkey = p.event_reply_keys.get(e.key)
                    if rkey:
                        rejected_replies[rkey] = f"Not done: {stored.rejected}"
                    else:
                        extra_replies.append(frontdoor.reply_effect(
                            f"{e.key or base}:rejected", f"Not done: {stored.rejected}", seq))
            commands = []
            for cmd in p.commands:
                if isinstance(cmd, RequestEffect) and cmd.key in rejected_replies:
                    cmd = frontdoor.reply_effect(cmd.key, rejected_replies[cmd.key], seq)
                commands.append(cmd)
            commands.extend(extra_replies)
            self._apply(commands, now)
            self._keep_confirms(p.confirms)
            return actions
        finally:
            if not deferred:
                self.store.kv_set(FD_KV + str(seq), None)
                self.store.kv_set(RETRY_KV + base, None)

    def check_confirms(self, now: str | None = None) -> int:
        """Carry out target checks and proposals once he answered them."""
        now = now or self.clock()
        n = 0
        for key in self.store.kv_keys(CONFIRM_KV):
            qid = key[len(CONFIRM_KV):]
            q = self.store.get_question(qid)
            try:
                record = json.loads(self.store.kv_get(key) or "{}")
            except ValueError:
                record = {}
            job, goals = None, {}
            workers = frontdoor.live_workers(self.registry)
            if q is not None and q.get("state") == "withdrawn":
                self.store.kv_set(key, None)
                n += 1
                continue
            if q is not None and record.get("do") == "send":
                job = self.store.get_job(record.get("job"))
                if job:
                    g = self.store.get_goal(job["goal"])
                    goals = {g["id"]: g} if g else {}
                if q.get("state") == "open":
                    w = frontdoor.withdraw(q, record, job, goals, now, workers)
                    if w is not None:
                        self._record(w)
                        self.store.kv_set(key, None)
                        n += 1
                    continue
            if q is not None and q.get("state") != "answered":
                continue
            if q is not None and record.get("do") == "send":
                cmds, why = frontdoor.confirm_plan(q, record, job, goals, workers)
                self._apply(cmds, now)
                if why:
                    self._reply(f"{qid}:send:refused", why, qid, now)
            elif q is not None and record.get("do") == rules.CONFIRM:
                for e in rules.confirm_events(q, record, self.owner_actor, now):
                    self._record(e)
                    self.write_rules()
                    self._reply(f"{qid}:rule:reply", f"Added the rule: {e.body['text']}", qid, now)
            elif q is not None and record.get("do") == "new_goal":
                kinds = {i["kind"] for i in self.registry.intake()} if self.registry is not None else set()
                self._apply(triage.confirm_plan(q, record, kinds), now)
            self.store.kv_set(key, None)
            n += 1
        return n

    # --- agent turns ------------------------------------------------------------------------

    def triggers(self, now: str | None = None) -> list:
        now = now or self.clock()
        cmds = manager.triggers(self.store, self.registry, now, self.turns.settings.stall_hours)
        return self._apply(cmds, now)

    def restart_blockers(self) -> list:
        """For the restart service: an agent turn in flight or a front door message queued."""
        out = [f"agent turn {k} is running" for k in sorted(list(self._busy))]
        if self.store.kv_keys(FD_KV):
            out.append("a message to the front door is being answered")
        return out

    def pending_frontdoor(self, now: str | None = None) -> list:
        """Queued/deferred front door messages whose retry backoff is due."""
        t = now or self.clock()
        out = []
        for key in self.store.kv_keys(FD_KV):
            try:
                seq = int(key[len(FD_KV):])
            except ValueError:
                self.store.kv_set(key, None)
                continue
            if not self._retry_due(f"said:{seq}", t):
                continue
            try:
                replied = json.loads(self.store.kv_get(key) or "{}")
            except ValueError:
                replied = {}
            out.append((seq, replied))
        out.sort(key=lambda item: item[0])
        return out

    def _retry_due(self, key: str, now: str) -> bool:
        raw = self.store.kv_get(RETRY_KV + key)
        if not raw:
            return True
        try:
            after = json.loads(raw).get("after")
        except ValueError:
            return True
        return not after or ids.seconds_between(now, after) >= 0

    def _defer_transient(self, key: str, res, now: str) -> bool:
        """Keep a zero-cost timeout/network turn pending with backoff so reconnect recovers it."""
        if not _transient_turn_failure(res):
            return False
        tries = 0
        raw = self.store.kv_get(RETRY_KV + key)
        if raw:
            try:
                tries = int(json.loads(raw).get("tries") or 0)
            except (ValueError, TypeError):
                tries = 0
        if tries >= len(TRANSIENT_BACKOFF_S):
            self.store.kv_set(RETRY_KV + key, None)
            return False
        after = ids.add_seconds(now, TRANSIENT_BACKOFF_S[tries])
        self.store.kv_set(RETRY_KV + key, json.dumps({"tries": tries + 1, "after": after}))
        self.log.info("agent turn %s deferred after transient error (%d/%d), retry after %s: %s",
                      key, tries + 1, len(TRANSIENT_BACKOFF_S), after, cut(res.error, 120))
        return True

    def pending_turns(self, now: str | None = None) -> list:
        t = now or self.clock()
        return [r for r in self.store.commands(state="pending", type="AgentTurn")
                if r["key"] not in self._busy and self._retry_due(r["key"], t)]

    def agent_turns(self, now: str | None = None) -> int:
        """Run every pending `AgentTurn`. Stops at the hourly limit (rows stay pending)."""
        n = 0
        for row in self.pending_turns(now):
            if self._stop.is_set():
                break
            t = now or self.clock()
            why = self.turns.limited(t)
            if why:
                if row["key"] not in self._limited:
                    self._limited.add(row["key"])
                    body = row.get("body") or {}
                    self.turns.skip(body.get("agent") or "agent", row["key"], why, goal=body.get("goal"), now=t)
                continue
            self.run_agent_command(row, t)
            n += 1
        return n

    def _mark(self, row, state, now) -> str:
        if state != "pending":
            self.store.kv_set(RETRY_KV + row["key"], None)
            self.store.mark_command(row["key"], state, now)
        return state

    def run_agent_command(self, row: dict, now: str) -> str:
        """One `AgentTurn` row. Returns its new state."""
        agent = (row.get("body") or {}).get("agent")
        self._busy.add(row["key"])
        try:
            if agent == "manager":
                return self._mark(row, self._manager(row, now), now)
            if agent == "triage":
                return self._mark(row, self._triage(row, now), now)
            if agent == "brief":
                return self._mark(row, self._brief(row, now), now)
            self.log.warning("AgentTurn %s names unknown agent %r", row["key"], agent)
            return self._mark(row, "failed", now)
        except Exception:
            self.log.exception("agent turn %s failed", row["key"])
            return self._mark(row, "failed", now)
        finally:
            self._busy.discard(row["key"])

    def _manager(self, row, now) -> str:
        ctx, state, g = manager.gather(self.store, self.registry, row)
        if g is None or g.get("state") not in GOAL_ACTIVE:
            return "skipped"
        if self.store.paused(g.get("pack"), g["id"]):
            return "pending"
        res = self.turns.run("manager", self.system("manager"), build_prompt(ctx),
                             schema(ALLOWED["manager"], FIELDS["manager"]),
                             ref=row["key"], goal=g["id"], now=now)
        if res.limited:
            return "pending"
        if not res.ok:
            if self._defer_transient(row["key"], res, now):
                return "pending"
            err = cut(res.error, 200)
            self._record(Event("manager.decided", {"reason": f"turn failed: {err}",
                                                   "actions": [], "turn": row["key"]},
                               source="core", actor="agent:manager", goal=g["id"], key=f"{row['key']}:decided",
                               ts=now))
            self._apply([RequestEffect(
                key=f"{row['key']}:problem", goal=g["id"], kind="telegram.send",
                payload={"kind": "problem", "goal": g["id"],
                         "title": f"Manager failed on {g['id']}",
                         "text": f"{g['id']} ({cut(g.get('title'), 80)}): manager turn failed ({err}). "
                                 "Use Retry, Resume, or Stop."})], now)
            return "failed"
        actions = check("manager", res.out, state)
        cmds = manager.commands(actions, row, state,
                                resume=lambda job: manager.resume_text(self.registry, self.store, job))
        mgr_reason = cut(scrub(str(res.out.get("reason") or "")), 300)
        self._record(Event("manager.decided", {"reason": mgr_reason,
                                               "actions": actions, "turn": row["key"]},
                           source="core", actor="agent:manager", goal=g["id"], key=f"{row['key']}:decided", ts=now))
        use_reframer = reframer.enabled(self.turns)
        q_match = manager.QUESTION_KEY.match(row["key"] or "")
        qid = q_match.group(1) if q_match else None
        jobs = list(state.jobs.values())
        if use_reframer and qid:
            mgr_reframe = None
            non_reframe = []
            for c in cmds:
                if isinstance(c, ReframeQuestion) and c.question == qid:
                    mgr_reframe = c
                else:
                    non_reframe.append(c)
            non_reframe = self._polish_asks(non_reframe, g, row["key"], now, mgr_reason, jobs)
            self._apply(non_reframe, now)
            q_now = self.store.get_question(qid)
            if q_now is not None and q_now.get("state") == "open":
                draft = None
                if mgr_reframe is not None:
                    draft = {"text": mgr_reframe.text, "options": mgr_reframe.options, "reason": mgr_reframe.note}
                rf_cmd, _ = reframer.run_reframe(self.turns, self.registry, self.owner_name, g, q_now,
                                                 ref=f"{row['key']}:reframer", now=now,
                                                 manager_reason=mgr_reason, manager_draft=draft, jobs=jobs)
                if rf_cmd is not None:
                    self._apply([rf_cmd], now)
                elif mgr_reframe is not None:
                    self._apply([mgr_reframe], now)
            return "done"
        if use_reframer:
            cmds = self._polish_asks(cmds, g, row["key"], now, mgr_reason, jobs)
        self._apply(cmds, now)
        return "done"

    def _polish_asks(self, cmds: list, g: dict, row_key: str, now: str, mgr_reason: str, jobs: list) -> list:
        out = []
        n = 0
        for c in cmds:
            if isinstance(c, Ask):
                n += 1
                c = reframer.reframe_ask(self.turns, self.registry, self.owner_name, g, c,
                                         ref=f"{row_key}:reframer:ask:{n}", now=now,
                                         manager_reason=mgr_reason, jobs=jobs)
            out.append(c)
        return out

    def _triage(self, row, now) -> str:
        ctx, state, g = triage.gather(self.store, self.registry, row)
        if g is None or g.get("state") not in GOAL_ACTIVE:
            return "skipped"
        if self.store.paused(g.get("pack"), g["id"]):
            return "pending"
        res = self.turns.run("triage", self.system("triage"), build_prompt(ctx),
                             schema(ALLOWED["triage"], FIELDS["triage"]),
                             ref=row["key"], goal=g["id"], now=now)
        if res.limited:
            return "pending"
        if not res.ok:
            if self._defer_transient(row["key"], res, now):
                return "pending"
            return "failed"
        actions = check("triage", res.out, state)
        cmds, confirms = triage.commands(actions, row, state)
        self._apply(cmds, now)
        self._keep_confirms(confirms)
        return "done"

    def _brief(self, row, now) -> str:
        from . import brief
        text, res = brief.run(self.turns, self.store, self.registry, self.owner_name, now, ref=row["key"])
        if res.limited:
            return "pending"
        if not res.ok:
            if self._defer_transient(row["key"], res, now):
                return "pending"
            return "failed"
        if text.strip():
            gid = (row.get("body") or {}).get("goal")
            self._apply([RequestEffect(key=f"{row['key']}:send", goal=gid, kind="telegram.send",
                                       payload={"kind": "brief", "text": text, "goal": gid})], now)
        return "done"

    # --- running ----------------------------------------------------------------------------

    def run_once(self, now: str | None = None) -> None:
        """Everything, in this thread: routing, front door turns, confirms, triggers, turns."""
        now = now or self.clock()
        jobs = []
        self.route_said(now, enqueue=jobs.append)
        seen = set()
        for seq, replied in jobs:
            seen.add(seq)
            self.frontdoor_turn(seq, replied, now)
        for seq, replied in self.pending_frontdoor(now):
            if seq not in seen:
                self.frontdoor_turn(seq, replied, now)
        self.check_confirms(now)
        self.triggers(now)
        self.agent_turns(now)

    def start(self) -> None:
        try:
            rules.seed(self.store, self.registry, self.clock())
            self.write_rules()
        except Exception:
            self.log.exception("seeding the standing rules failed")
        if self.store.kv_get(SAID_KV) is None:
            last = self.store.last_seq()
            self.store.kv_set(SAID_KV, last)
            self.log.info("agents: first start; messages before seq %s are not routed", last)
        for key in self.store.kv_keys(FD_KV):
            try:
                self._fd.put((int(key[len(FD_KV):]), json.loads(self.store.kv_get(key) or "{}")))
            except ValueError:
                self.store.kv_set(key, None)
        self._stop.clear()
        self._threads = [
            threading.Thread(target=self._router_loop, name="roci-agents-router", daemon=True),
            threading.Thread(target=self._frontdoor_loop, name="roci-agents-frontdoor", daemon=True),
            threading.Thread(target=self._turn_loop, name="roci-agents-turns", daemon=True),
        ]
        for t in self._threads:
            t.start()

    def stop(self, timeout: float = 5) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout)
        self._threads = []

    def _router_loop(self) -> None:
        while not self._stop.is_set():
            now = self.clock()
            try:
                self.route_said(now)
                self.check_confirms(now)
                if self._last_triggers is None or ids.seconds_between(now, self._last_triggers) >= TRIGGER_EVERY_S:
                    self._last_triggers = now
                    self.triggers(now)
            except Exception:
                self.log.exception("agents router round failed")
            self._stop.wait(self.interval_s)

    def _frontdoor_loop(self) -> None:
        while not self._stop.is_set():
            try:
                seq, replied = self._fd.get(timeout=self.interval_s)
            except queue.Empty:
                seq, replied = None, None
            try:
                if seq is not None:
                    # A turn can reach this thread twice: from the queue and from the store (a
                    # read that timed out before the router's put, a start that queues it again).
                    # It is still to do only while its key is stored; a done turn removed it.
                    if (self.store.kv_get(FD_KV + str(seq)) is not None
                            and self._retry_due(f"said:{seq}", self.clock())):
                        self.frontdoor_turn(seq, replied)
                    continue
                for dseq, dreplied in self.pending_frontdoor():
                    if self._stop.is_set():
                        break
                    self.frontdoor_turn(dseq, dreplied)
            except Exception:
                self.log.exception("agents frontdoor round failed")

    def _turn_loop(self) -> None:
        while not self._stop.is_set():
            try:
                ran = self.agent_turns()
            except Exception:
                self.log.exception("agents turn round failed")
                ran = 0
            if not ran:
                self._stop.wait(self.interval_s)


def create_service(daemon):
    return AgentService(daemon.store, daemon.registry, daemon.config, clock=daemon.clock,
                        log=daemon.log.getChild("agents"), wake=daemon.loop.wake,
                        describe=lambda effect: daemon.effects.describe(effect, refresh=True))
