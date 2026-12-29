"""Talk jobs on the runner's side: the owner's words sent to a goal (`roci.talk` has the plan).

`TalkJobs` starts a talk job's session (at most TALK_STARTS_PER_TICK per tick), types the owner's
queued words once its agent is at rest, ends the job once they are answered and handles a silent,
failed or lost agent. The runner holds one as `runner.talking` and calls it from its pass; starting
and resuming the terminal and typing into it stay with the runner.
"""

from __future__ import annotations

import os

from .. import ids
from ..backends.base import BackendError
from . import naming, recovery
# the rules about typed input were here before `delivery.py`; the old names stay
from .delivery import (  # noqa: F401
    QUEUED, SENT, TYPED, UNCONFIRMED, UNSURE, open_inputs, unsure_inputs)

TALK_DELIVERED = "talk turn delivered"
TALK_SILENT_S = 600             # a talk agent that reports no status this long is lost
TALK_START_TRIES = 3            # a talk start or resume that fails is tried on the next two ticks
TALK_STARTS_PER_TICK = 2


def _hc_reported(info) -> bool:
    """hc reported a status for the terminal (`status.state` present, `working` included). A
    backend without raw readings (the fake) counts an agent as reporting."""
    raw = info.raw or {}
    if not raw:
        return bool(info.agent)
    st = raw.get("status")
    return bool(st.get("state") if isinstance(st, dict) else st)


def _unsure_text(n: int, typed: int) -> str:
    if typed == 1:
        return "The message may not have reached the agent; it was not typed again"
    return f"{n} of {typed} messages may not have reached the agent; not typed again"


class TalkJobs:
    """The talk jobs of one machine.

    Every argument is a function that asks the runner when it is called. The first eight return what
    the runner has at that moment (`mem` and `usage_reported` are its own dict and set, which this class
    writes to); the others call the runner's method of the same name, which its other code uses too
    (`delivered` is `Runner._talk_delivered`). `delivery` is the runner's `InputDelivery`; without it no input
    counts as unsure or held back."""

    def __init__(self, *, now, mem, usage_reported, max_resumes, error_wait_s, resume_wait_s,
                 talk_error_wait_s, one_shot_backends, emit, log, adapter, agent_def, heartbeat,
                 start_session, lost, delivered, pending, may_type, type_input, session_usage,
                 workdir_ok, do, delivery=None):
        self._now, self._mem, self._get_usage_reported = now, mem, usage_reported
        self._max_resumes, self._error_wait_s = max_resumes, error_wait_s
        self._resume_wait_s, self._talk_error_wait_s = resume_wait_s, talk_error_wait_s
        self._one_shot_backends = one_shot_backends
        self.emit, self.log, self.adapter = emit, log, adapter
        self._agent_def, self._heartbeat, self._start_session = agent_def, heartbeat, start_session
        self._lost, self._delivered, self._pending = lost, delivered, pending
        self._may_type, self._type_input, self._session_usage = may_type, type_input, session_usage
        self._workdir_ok, self._do = workdir_ok, do
        self._delivery = delivery
        self._talk_starts = 0               # talk starts this tick (TALK_STARTS_PER_TICK at most)
        self._talk_tick: str | None = None
        self._talk_fails: dict = {}         # (job, start | resume) -> failed tries (BackendError)
        self._type_fails: dict = {}         # job -> the first tick after its last failed typing (None: next)

    @property
    def now(self) -> str:
        return self._now()

    @property
    def mem(self) -> dict:
        return self._mem()

    @property
    def _usage_reported(self) -> set:
        return self._get_usage_reported()

    @property
    def max_resumes(self) -> int:
        return self._max_resumes()

    @property
    def error_wait_s(self) -> int:
        return self._error_wait_s()

    @property
    def resume_wait_s(self) -> int:
        return self._resume_wait_s()

    @property
    def talk_error_wait_s(self) -> int:
        return self._talk_error_wait_s()

    @property
    def one_shot_backends(self) -> tuple:
        return self._one_shot_backends()

    def new_pass(self) -> None:
        """The runner starts: a new count of talk starts, even at the clock time of the last tick."""
        self._talk_tick, self._talk_starts = self.now, 0

    def begin_tick(self) -> None:
        """A tick starts: a new count of talk starts, unless its clock time was already counted."""
        if self._talk_tick != self.now:     # `start()` and its first tick are one pass
            self._talk_tick, self._talk_starts = self.now, 0

    def start_talk(self, job, worker, goal) -> None:
        """A talk job (the owner's words to a goal, or a goal's session kept open; `roci.talk`)
        never runs the kickoff and never types a harness command. With a session id to resume
        (`inputs.resume.id`) on an agent that resumes by id, that agent session is resumed in a new
        terminal; else a fresh agent is opened in the worker's folder (a new session id when the
        agent assigns one) and the job's progress says which command reloads the run. Either way
        with NO first message: the agent is at rest within seconds and only the owner's own words
        (if any wait) are typed through the inbox."""
        if worker.backend in self.one_shot_backends:
            return self._lost(job, f"talk: worker {worker.name} runs one-shot sessions; there is "
                                   "no terminal to talk to", key_part="start")
        if self._talk_starts >= TALK_STARTS_PER_TICK:
            return              # stays leased: started on a later tick (many goals after a reboot)
        if self._talk_fails.get((job["id"], "start"), (0, None))[1] == self.now:
            return              # failed in this pass: tried again on the next tick
        if self._talk_starts:
            self._heartbeat(force=True)
        self._talk_starts += 1
        resume = (job.get("inputs") or {}).get("resume")
        resume = resume if isinstance(resume, dict) else {}
        agent = self._agent_def(worker.host)
        rid = resume.get("id") if isinstance(resume.get("id"), str) and resume.get("id") else None
        by_id = rid and naming.resumable(agent, rid) and resume.get("agent") in (None, "", agent.name)
        wake = (job.get("inputs") or {}).get("wake")
        try:
            if by_id:
                cwd = resume.get("cwd") if isinstance(resume.get("cwd"), str) else None
                cwd = os.path.expanduser(cwd) if cwd and "{" not in cwd else None
                self._start_session(job, worker, goal, "", resume_id=rid, cwd=cwd)
            elif isinstance(wake, str) and wake.strip():
                # a sleeping goal woken (`roci.sleep`): the fresh agent reloads the run from its folder
                self._start_session(job, worker, goal, wake.strip())
                self.emit("job.progress", {"text": f"Woke the sleeping session: a fresh agent typed `{wake.strip()}`."},
                          job=job["id"], key=f"{job['id']}:a{int(job.get('attempt') or 1)}:woke")
            else:
                self._start_session(job, worker, goal, "")
                self.fresh_note(job, worker)
        except BackendError as e:
            if self.talk_retry(job, "start", e):
                return
            self._lost(job, f"start: {e}"[:300], key_part="start")
        except Exception as e:  # noqa: BLE001 — a bad template loses the job, not the runner
            self._lost(job, f"start: {type(e).__name__}: {e}"[:300], key_part="start")
        else:
            self.talk_worked(job["id"], "start")

    def talk_retry(self, job, what: str, e) -> bool:
        """A talk start or resume that failed in the backend is tried again on the next ticks,
        TALK_START_TRIES in all; True while a try is left."""
        k = (job["id"], what)
        n = self._talk_fails.get(k, (0, None))[0] + 1
        self._talk_fails[k] = (n, self.now)
        if n >= TALK_START_TRIES:
            self._talk_fails.pop(k, None)
            return False
        self.log(f"{job['id']}: talk {what} failed (try {n} of {TALK_START_TRIES}), again next tick: {e}")
        return True

    def talk_worked(self, jid: str, what: str) -> None:
        """A talk start or resume worked: its failed tries no longer count."""
        self._talk_fails.pop((jid, what), None)

    def resumed(self, jid: str, mem, base: int) -> None:
        """The agent of talk job `jid` was resumed; `mem` is its new memory, `base` the turn it starts from."""
        self.talk_worked(jid, "resume")
        mem.talk_since, mem.busy_seen, mem.typed_here = self.now, False, 0
        mem.restarted, mem.reported = False, False
        mem.talk_wait_first = False     # nothing is typed at a resume, so no first turn to wait for
        mem.talk_base = base

    def resume_failed(self, job, e) -> None:
        """The resume failed in the backend: tried again on a later tick, or the job is lost."""
        if not self.talk_retry(job, "resume", e):
            self._lost(job, f"talk: resume failed: {e}"[:300], key_part="resume")

    def fresh_note(self, job, worker) -> None:
        """A fresh talk session: say how the owner reloads the run himself (nothing is typed)."""
        agent = self._agent_def(worker.host)
        try:
            cmd = self.adapter(worker).resume_text(job)
        except Exception as e:  # noqa: BLE001 — a note only
            cmd = ""
            self.log(f"{job['id']}: resume command not rendered: {type(e).__name__}: {e}")
        who = agent.shown if agent is not None else "agent"
        text = f"Fresh {who} session (no session id found)."
        if cmd.strip():
            text += f" To reload the run, type: {cmd.strip()}"
        self.emit("job.progress", {"text": text}, job=job["id"],
                  key=f"{job['id']}:a{int(job.get('attempt') or 1)}:fresh:{self.now}")

    def talk_tab(self, job, goal, agent) -> str:
        """A talk terminal's readable tab: `<goal> <ticket or short title> <agent>`."""
        inputs = job.get("inputs") or {}
        what = inputs.get("ticket") if isinstance(inputs.get("ticket"), str) and inputs.get("ticket") \
            else " ".join(str(goal.get("title") or "").split()[:4])
        return " ".join(f"{goal['id']} {what} {agent.name if agent is not None else ''}".split())[:60]

    def _talk_ready(self, mem, info) -> bool:
        """The talk agent takes typed input now: at rest, and after a fresh start only once its
        first (resume command) turn is over: it was seen busy, its turn passed the start's, or
        the start grace ran out while it sat at rest."""
        if not (info.exists and info.alive and info.agent and recovery.at_rest(info.status, info.agent)):
            return False
        if mem.talk_wait_first:
            since = mem.talk_since or self.now
            if mem.busy_seen or info.turn > mem.talk_base or \
                    ids.seconds_between(self.now, since) >= self.resume_wait_s:
                mem.talk_wait_first = False
            else:
                return False
        return True

    def _talk_over(self, mem, info) -> bool:
        """Nothing pending and the agent at rest: done once it is on a turn after the last typed
        input (or was busy since), or with nothing typed here, once the start grace is over."""
        grace = ids.seconds_between(self.now, mem.talk_since or self.now) >= self.resume_wait_s
        if mem.restarted:
            return grace        # after a runner restart: at rest, nothing pending, once the grace passed
        if mem.typed_here:
            return info.turn > mem.input_turn or mem.busy_seen
        return grace

    def _end(self, job, s) -> bool:
        """End a talk job that is over: `ok`, or `partial` with `unsure_inputs` when typing some of its
        words failed and nothing showed that they arrived. False until the start grace has passed since
        such a failure: the agent may still show that it got them. The wait counts from the first tick
        after the failed typing, because that call itself can take longer than the grace."""
        jid, att = job["id"], int(job.get("attempt") or 1)
        unsure, typed, since = self._delivery.unsure_of(job) if self._delivery else ([], 0, None)
        if since and ids.seconds_between(self.now, self._type_fails.get(jid) or since) < self.resume_wait_s:
            return False
        self._type_fails.pop(jid, None)
        rbody = {"verdict": "ok", "summary": TALK_DELIVERED}
        if unsure:
            rbody = {"verdict": "partial", "summary": _unsure_text(len(unsure), typed), "unsure_inputs": unsure}
        usage = self._session_usage(job, s)
        if usage:
            rbody["usage"] = usage
            self._usage_reported.add((jid, att))
        self.emit("job.result", rbody, job=jid,
                  key=f"{jid}:a{att}:talk:result")
        self._delivered(jid)
        self.log(f"{jid}: {rbody['summary'] if unsure else 'talk turn delivered'}; its session stays open")
        return True

    def tend_talk(self, job, s, ref, info, backend, worker, mem) -> None:
        """A talk job: type the owner's queued words when the agent is at rest, end the job once
        they are answered (`partial` when some may not have arrived), recover a lost terminal (by id,
        with no first message). Never nudged, never sent to the manager for being at rest, no adapter
        observe; blocked asks as ever."""
        jid, att = job["id"], int(job.get("attempt") or 1)
        if jid in self._type_fails and self._type_fails[jid] is None:
            self._type_fails[jid] = self.now
        if info.exists and info.alive and info.agent and info.status in ("working", "blocked", "error"):
            mem.busy_seen = True
        if info.exists and info.alive and _hc_reported(info):
            mem.reported = True
        if info.exists and info.alive and not mem.reported and \
                ids.seconds_between(self.now, mem.talk_since or self.now) >= TALK_SILENT_S:
            self.emit("job.progress", {"text": f"hc reported no status for {s.get('terminal_name')} "
                                               f"for {TALK_SILENT_S // 60} minutes; this talk job ends lost."},
                      job=jid, key=f"{jid}:a{att}:talk:silent")
            return self._lost(job, "talk: the agent never reported a status", key_part="silent")
        pending = self._pending(job)
        if self._delivery and self._delivery.held_back(jid, pending):
            return
        if pending and self._may_type(job, backend, info, pending[0]) and self._talk_ready(mem, info):
            if self._type_input(job, backend, ref, info, pending[0], s):
                mem.input_turn, mem.busy_seen = info.turn, False
                mem.typed_here += 1
            else:
                self._type_fails[jid] = None
            return
        if not pending and job["state"] == "running" and (info.labels or {}).get("roci.job") == jid \
                and self._talk_ready(mem, info) and self._talk_over(mem, info) and self._end(job, s):
            return
        obs = recovery.Observation(exists=info.exists, alive=info.alive, agent=info.agent,
                                   status=info.status, turn=info.turn, address=info.address,
                                   workdir_ok=self._workdir_ok(s))
        actions, new_mem = recovery.decide(
            job, s, obs, mem, self.now,
            resumable=naming.resumable(self._agent_def(s.get("agent_host")), s.get("agent_session")),
            pending_input=bool(pending), max_resumes=self.max_resumes, error_wait_s=self.error_wait_s,
            resume_wait_s=self.resume_wait_s, talk=True, talk_error_wait_s=self.talk_error_wait_s)
        self.mem[(jid, att)] = new_mem
        for a in actions:
            if a.kind == "manager":
                # the manager never sees talk jobs: a talk job that cannot go on is lost (the core
                # tells the owner his words were not delivered)
                if a.reason == "agent error":
                    if not info.alive:
                        note = f"Talk agent in {s.get('terminal_name')} exited with error; ending talk job."
                    else:
                        note = (f"Talk agent in {s.get('terminal_name')} stayed in error for "
                                f"{self.talk_error_wait_s}s; ending talk job.")
                    self.emit("job.progress", {"text": note}, job=jid, key=f"{jid}:a{att}:talk:error")
                return self._lost(job, f"talk: {a.reason}", key_part=a.reason.replace(" ", "-"))
            if a.kind in ("in_place", "new_terminal") and new_mem.resume_failed:
                return self._lost(job, "talk: the resumed agent did not come back", key_part="resume")
            self._do(a, job, s, ref, info, backend, worker)
