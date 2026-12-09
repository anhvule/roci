"""The recovery table of CONTRACTS § 11, as a pure decision.

`decide()` looks at one job that should have a session, what the backend sees of its terminal,
and what the runner remembers about this attempt, and returns the actions to take plus the
updated memory. The runner runs it at start and on every tick and carries out the actions.

| Found | Action |
|---|---|
| Terminal with the job label, agent `working` | `reattach` when the address changed |
| Agent at rest (`idle`, or `done` with the agent still there), job has no result, turn count advanced since max(start, last nudge, last typed input) | `nudge` (resume text) once; second time `manager`, but only once the agent has sat at rest on that turn for `IDLE_GRACE_S` |
| Agent `working` again after that `manager` | `withdraw_idle` (the stuck question is stale), and the nudge is free again |
| Agent `error` | after 2 minutes `continue`; two tries per attempt (a working blip does not reset them), then `manager` |
| Agent `blocked` | `ask_blocked` (the owner, with the screen) once per move into `blocked`; never forced |
| Terminal alive, no agent (kept shell) | `in_place`; a `host = none` worker has no agent: its program is running, so nothing |
| No terminal with the job label | `new_terminal` (resume the agent session) |
| Agent session cannot be resumed | `in_place` / `new_terminal` with `fresh` |
| Run folder or worktree gone | `lost` (`workdir`) |

A resume keeps the job attempt; three resumes per attempt at most, then `manager`. After a
resume the runner waits up to `RESUME_WAIT_S` for the agent to show up before it calls the resume
failed: a resumed agent reports no status for a while, and judging it at the next tick would type
a second resume into the first one. A fresh start gets the same grace (`start_since`): an agent
just started has not reported itself yet, and "alive, no agent" then is not a kept shell.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field

from .. import ids

MAX_RESUMES = 3
ERROR_WAIT_S = 120
ERROR_TRIES = 2
TALK_ERROR_WAIT_S = 60
RESUME_WAIT_S = 60
# An agent at rest is often waiting on its own background work (a build or test run it started in
# the background ends its turn; the finish wakes it). Ask the manager only after this long at rest.
IDLE_GRACE_S = 20 * 60


@dataclass
class Observation:
    exists: bool
    alive: bool = False
    agent: bool = False
    status: str = "gone"
    turn: int = 0
    address: str = ""
    workdir_ok: bool = True


@dataclass
class Memory:
    """What the runner remembers about one job attempt (in memory; after a runner restart the
    resumes, block episodes and "continue" tries are recounted from events and the current turn
    counts as new).

    `start_turn`, `nudge_turn` and `input_turn` are the at-rest turns seen when the session
    started, when the nudge was typed and when input was last typed: the agent's reply to any of
    them ends on a later turn."""

    resumes: int = 0
    start_turn: int = 0
    nudges: int = 0
    nudge_turn: int | None = None
    input_turn: int = 0
    error_since: str | None = None
    error_tries: int = 0
    managed: set = field(default_factory=set)
    # one ask per block episode (a move into `blocked`); a single turn can block several times
    blocked_n: int = 0
    in_block: bool = False
    resume_pending: bool = False
    resume_since: str | None = None
    resume_failed: bool = False
    start_since: str | None = None   # set at a start: the agent has RESUME_WAIT_S to show itself
    # talk jobs (the owner's words to a goal): what the runner needs to deliver them and end the job
    talk_since: str | None = None    # the (re)start of the talk terminal, or the runner's restart
    talk_wait_first: bool = False    # a fresh start: its first (resume command) turn is not over yet
    talk_base: int = 0               # the turn that first turn must pass
    busy_seen: bool = False          # the agent was busy since the (re)start or the last typed input
    typed_here: int = 0              # inputs typed into this terminal
    restarted: bool = False          # rebuilt after a runner restart: the talk job ends only after the grace
    reported: bool = False           # the talk agent reported a status (at rest, blocked or error)
    rest_turn: int | None = None     # the at-rest turn being timed for IDLE_GRACE_S
    rest_since: str | None = None    # when the agent was first seen at rest on `rest_turn`


@dataclass
class Action:
    kind: str                   # reattach | nudge | continue | manager | withdraw_idle | ask_blocked | in_place | new_terminal | lost
    reason: str = ""
    fresh: bool = False
    address: str = ""
    seq: int = 0                # ask_blocked: the block episode number


AT_REST = ("idle", "done")


def at_rest(status: str, agent: bool) -> bool:
    """An agent waiting for input. Claude under hc reports `done` after a finished turn and stays
    `done`; `idle` is the word other agents use. A `done` terminal without an agent is a kept
    shell or a finished program, never at rest."""
    return agent and status in AT_REST


def decide(job: dict, session: dict, obs: Observation, mem: Memory, now: str, *,
           resumable: bool, pending_input: bool = False, max_resumes: int = MAX_RESUMES,
           error_wait_s: int = ERROR_WAIT_S, error_tries: int = ERROR_TRIES,
           resume_wait_s: int = RESUME_WAIT_S, agentless: bool = False, talk: bool = False,
           idle_grace_s: int = IDLE_GRACE_S, talk_error_wait_s: int = TALK_ERROR_WAIT_S):
    """`agentless`: the worker runs a plain program (`host = none`), which never reports an
    agent; an alive terminal is that program running. `talk`: a talk job (the owner's words to a
    goal) is never nudged for being at rest: the runner ends it there itself."""
    m = copy.deepcopy(mem)
    if job.get("state") not in ("running", "waiting"):
        return [], m
    if not obs.workdir_ok:
        return [Action("lost", reason="workdir")], m
    if not (obs.exists and obs.alive and obs.agent and obs.status == "blocked"):
        m.in_block = False

    if m.start_since:
        if obs.alive and obs.agent:
            m.start_since = None
        elif obs.exists and obs.alive and ids.seconds_between(now, m.start_since) < resume_wait_s:
            return [], m
        else:
            m.start_since = None

    if m.resume_pending:
        waited = ids.seconds_between(now, m.resume_since) if m.resume_since else resume_wait_s
        if obs.alive and (obs.agent or agentless):
            m.resume_pending, m.resume_since = False, None
        elif obs.exists and obs.alive and waited < resume_wait_s:
            return [], m
        else:
            m.resume_pending, m.resume_since = False, None
            m.resume_failed = True

    def manager(reason):
        if reason in m.managed:
            return []
        m.managed.add(reason)
        return [Action("manager", reason=reason)]

    def resume(kind):
        if m.resumes >= max_resumes:
            return manager("resumes used up")
        return [Action(kind, fresh=not resumable or m.resume_failed)]

    if not obs.exists or not obs.alive:
        if talk and obs.exists and not obs.alive and obs.status == "error":
            return manager("agent error"), m
        return resume("new_terminal"), m
    if not obs.agent:
        return ([] if agentless else resume("in_place")), m

    actions = []
    if obs.address and session.get("terminal_address") and obs.address != session["terminal_address"]:
        actions.append(Action("reattach", address=obs.address))

    status = obs.status
    if status != "error":
        m.error_since = None
    if status not in AT_REST:
        m.rest_turn = m.rest_since = None
    if status == "working":
        if "idle without a result" in m.managed:
            m.managed.discard("idle without a result")
            m.nudges, m.nudge_turn = 0, None
            actions.append(Action("withdraw_idle", reason="the agent is working again"))
        return actions, m

    if status == "blocked":
        if not m.in_block:
            m.in_block = True
            m.blocked_n += 1
            actions.append(Action("ask_blocked", seq=m.blocked_n))
        return actions, m

    if status == "error":
        if talk:
            if m.error_since is None:
                m.error_since = now
            elif ids.seconds_between(now, m.error_since) >= talk_error_wait_s:
                actions += manager("agent error")
            return actions, m
        if m.error_since is None:
            m.error_since = now
        elif ids.seconds_between(now, m.error_since) >= error_wait_s:
            if m.error_tries < error_tries:
                m.error_tries += 1
                m.error_since = now
                actions.append(Action("continue"))
            else:
                actions += manager("agent error")
        return actions, m

    if not at_rest(status, obs.agent) or talk:
        return actions, m
    # the agent stopped without a result; the runner undoes the nudge count if the send fails
    if job.get("state") != "running" or pending_input:
        return actions, m
    last = max(0, m.start_turn, m.nudge_turn if m.nudge_turn is not None else m.start_turn, m.input_turn)
    if obs.turn <= last:
        return actions, m
    if m.nudges == 0:
        m.nudges = 1
        m.nudge_turn = obs.turn
        actions.append(Action("nudge"))
    elif "idle without a result" not in m.managed:
        if m.rest_turn != obs.turn or not m.rest_since:
            m.rest_turn, m.rest_since = obs.turn, now
        if ids.seconds_between(now, m.rest_since) >= idle_grace_s:
            actions += manager("idle without a result")
    return actions, m


def after_resume(mem: Memory, *, new_terminal: bool, fresh: bool, turn: int = 0,
                 now: str | None = None) -> Memory:
    """Memory once a resume was carried out: count it, watch whether the agent comes back."""
    m = copy.deepcopy(mem)
    m.resumes += 1
    m.resume_pending = True
    m.resume_since = now
    if fresh:
        m.resume_failed = False
    m.start_turn = 0 if new_terminal else turn
    m.nudges = 0
    m.nudge_turn = None
    m.input_turn = 0 if new_terminal else m.input_turn
    m.error_since = None
    m.managed.discard("idle without a result")
    return m
