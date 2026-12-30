"""Plain data types shared by every part of Roci (CONTRACTS § 3, § 6, § 7, § 8, § 9).

Nothing here does I/O. Rows read from the store are plain dicts with JSON columns decoded;
these classes are for the things that travel between components: events, commands, the goal
view the engine evaluates, and the parsed pack contents.
"""

from __future__ import annotations

import copy
import re
from dataclasses import asdict, dataclass, field, fields
from typing import Any

# --- states (CONTRACTS § 5) --------------------------------------------------

JOB_STATES = ("ready", "leased", "running", "waiting", "done", "failed", "lost",
              "cancelled", "cleaned")
JOB_ACTIVE = ("ready", "leased", "running", "waiting")          # "non-final": can be cancelled
JOB_HOLDS_LEASE = ("leased", "running", "waiting")
JOB_CLEANABLE = ("done", "failed", "lost", "cancelled")
GOAL_STATES = ("open", "waiting_you", "parked", "done", "dropped")
GOAL_FINAL = ("done", "dropped")
GOAL_ACTIVE = ("open", "waiting_you")
QUESTION_STATES = ("open", "answered", "withdrawn")
EFFECT_STATES = ("pending", "waiting_tap", "declined", "sent", "failed")
EFFECT_POLICIES = ("auto", "tap")
STEP_TYPES = ("job", "fanout", "wait", "ask", "effect", "manager")
END_TARGETS = ("end.done", "end.dropped", "end.parked")
JOB_OUTCOMES = ("ok", "partial", "failed", "lost")
VERDICTS = ("ok", "partial", "failed")
VIA = ("telegram", "board", "cli")
TAP_VIA = ("telegram", "board")         # the only channels that may approve an effect
# A pick the owner made in a job session's own dialog. Only the runner appends it, after it saw that
# session blocked on the dialog (CONTRACTS § 11 "Dialogs"); no API route and no CLI command takes it.
PICK_VIA = "terminal"


# --- events ------------------------------------------------------------------

@dataclass
class Event:
    """The event envelope of CONTRACTS § 3. `seq` and `ts` are set by the store when missing."""

    type: str
    body: dict = field(default_factory=dict)
    source: str = "core"
    goal: str | None = None
    job: str | None = None
    question: str | None = None
    actor: str | None = None
    key: str | None = None
    ts: str | None = None
    seq: int | None = None

    @property
    def rejected(self) -> str | None:
        """The reason the fold refused this event, or None."""
        return self.body.get("_rejected")

    def to_dict(self) -> dict:
        return {"seq": self.seq, "ts": self.ts, "type": self.type, "source": self.source,
                "goal": self.goal, "job": self.job, "question": self.question,
                "actor": self.actor, "key": self.key, "body": copy.deepcopy(self.body)}

    @classmethod
    def from_dict(cls, d: dict) -> "Event":
        if "type" not in d:
            raise ValueError("event needs a type")
        names = {f.name for f in fields(cls)}
        kw = {k: v for k, v in d.items() if k in names}
        kw["body"] = copy.deepcopy(d.get("body") or {})
        return cls(**kw)

    def copy(self) -> "Event":
        return Event.from_dict(self.to_dict())


# --- commands (CONTRACTS § 6) ------------------------------------------------

@dataclass(kw_only=True)
class Command:
    """What the engine wants to be true. `key` makes it apply at most once."""

    key: str = ""

    @property
    def type(self) -> str:
        return type(self).__name__

    def to_dict(self) -> dict:
        return {"type": self.type, **asdict(self)}


@dataclass(kw_only=True)
class StartJob(Command):
    goal: str
    step: str
    worker: str
    mode: str = "run"
    inputs: dict = field(default_factory=dict)
    machine: str | None = None
    auto_merge: bool | None = None
    kind: str | None = None          # job kind; defaults to the step id
    agent: str | None = None         # the agent the job runs on (registry `pick_agent`); None = agentless


@dataclass(kw_only=True)
class CancelJob(Command):
    job: str
    reason: str = ""


@dataclass(kw_only=True)
class RetryJob(Command):
    job: str


@dataclass(kw_only=True)
class Advance(Command):
    goal: str
    to: str
    reason: str = ""
    via: str | None = None           # originating workflow step when advancing from `manager`


@dataclass(kw_only=True)
class SetGoalState(Command):
    goal: str
    state: str
    reason: str = ""


@dataclass(kw_only=True)
class CreateGoal(Command):
    kind: str
    title: str
    parent: str | None = None
    inputs: dict = field(default_factory=dict)
    links: dict = field(default_factory=dict)
    words: str = ""
    by: str | None = None            # "you": the owner proposed it (§ 4 goal.created)
    step: str | None = None          # where it starts; not set: at the workflow's `start`
    facts: dict = field(default_factory=dict)       # facts it has from the start, e.g. of a goal it goes on from


@dataclass(kw_only=True)
class Ask(Command):
    goal: str
    question: dict
    job: str | None = None
    note: str = ""


@dataclass(kw_only=True)
class RouteQuestion(Command):
    question: str
    to: str
    note: str = ""


@dataclass(kw_only=True)
class WithdrawQuestion(Command):
    question: str
    reason: str = ""


@dataclass(kw_only=True)
class ReframeQuestion(Command):
    question: str
    text: str
    options: list | None = None
    note: str = ""


@dataclass(kw_only=True)
class AnswerQuestion(Command):
    question: str
    answer: str
    by: str
    source: str
    option: str | None = None


@dataclass(kw_only=True)
class RequestEffect(Command):
    goal: str
    kind: str
    payload: dict = field(default_factory=dict)
    job: str | None = None
    policy: str | None = None        # override: "tap" always; "auto" only for a `may_skip_tap` kind or an auto_merge job


@dataclass(kw_only=True)
class SetTimer(Command):
    goal: str
    due: str
    kind: str
    ref: str


@dataclass(kw_only=True)
class AgentTurn(Command):
    agent: str
    goal: str | None = None
    reason: str = ""


@dataclass(kw_only=True)
class SendInput(Command):
    job: str
    text: str
    sender: str
    only_at: str | None = None       # typed only while the job's goal is at this step; else withdrawn


@dataclass(kw_only=True)
class MessageGoal(Command):
    """Send text to a goal through its talk plan (`engine.talk.message`): queues on a live job or
    starts a talk job to wake/resume a goal with no running session."""
    goal: str
    text: str
    sender: str


@dataclass(kw_only=True)
class SetFact(Command):
    """Record a goal's own decision in `facts[name]` (event `goal.fact`); None removes it."""
    goal: str
    name: str
    value: Any = None


@dataclass(kw_only=True)
class SetLink(Command):
    """Set `links[name]` of a goal (event `goal.link`); None removes it. Events about what the link names
    reach the goal from then on, and goals that wait on the value have it as a peer."""
    goal: str
    name: str
    value: str | None = None


@dataclass(kw_only=True)
class SetJobWorker(Command):
    """Move a job that has not started (or failed/lost, before a retry) to another worker (event
    `job.worker`): the route changed after the owner changed the goal's inputs."""
    job: str
    worker: str
    agent: str | None = None         # the job's agent after the move (a reroute may change both)


COMMAND_TYPES: dict[str, type[Command]] = {c.__name__: c for c in (
    StartJob, CancelJob, RetryJob, Advance, SetGoalState, CreateGoal, Ask, RouteQuestion,
    AnswerQuestion, WithdrawQuestion, ReframeQuestion, RequestEffect, SetTimer, AgentTurn, SendInput, MessageGoal,
    SetFact, SetLink, SetJobWorker)}


def command_from_dict(d: dict) -> Command:
    """`{"type": "Advance", "goal": ..., ...}` -> `Advance(...)`. Unknown fields raise."""
    cls = COMMAND_TYPES.get(d.get("type", ""))
    if cls is None:
        raise ValueError(f"unknown command type {d.get('type')!r}")
    kw = {k: v for k, v in d.items() if k != "type"}
    names = {f.name for f in fields(cls)}
    extra = set(kw) - names
    if extra:
        raise ValueError(f"{cls.__name__}: unknown fields {sorted(extra)}")
    return cls(**copy.deepcopy(kw))


# --- the engine's input ------------------------------------------------------

@dataclass
class GoalView:
    """Everything `evaluate` may look at for one goal (CONTRACTS § 6).

    `goal`, `jobs`, `questions`, `effects`, `timers`, `children` are store rows (dicts, JSON
    decoded). Jobs, questions and children carry `key`: the key of the event that created
    them, which is the engine command key when the engine made them. `events` are the events
    touching this goal since the last evaluate. `visit` counts entries into the current step
    (1 on the first entry); `entered_seq` / `entered_ts` / `entered_reason` describe the
    event that entered it.
    """

    goal: dict
    jobs: list = field(default_factory=list)
    questions: list = field(default_factory=list)
    effects: list = field(default_factory=list)
    timers: list = field(default_factory=list)
    children: list = field(default_factory=list)
    events: list = field(default_factory=list)
    visit: int = 1
    entered_seq: int = 0
    entered_ts: str | None = None
    entered_reason: str = ""
    # Other goals (see `Workflow.peers`): `peers` = goals whose links hold a value this goal waits
    # on, `watchers` = goals that wait on a value of this goal's links (any state; each row has
    # `jobs`). `peer_events` = events of those goals since the last evaluate: a wait step's `do`
    # hook sees them, but they never take an `on` transition. `sessions` = the open sessions of
    # this goal's jobs. `workers` = `{name: worker file table}` of every loaded worker.
    peers: list = field(default_factory=list)
    watchers: list = field(default_factory=list)
    peer_events: list = field(default_factory=list)
    sessions: list = field(default_factory=list)
    inbox: list = field(default_factory=list)            # queued input of the goal's jobs (`sent` 0/1)
    asleep: list = field(default_factory=list)           # jobs whose newest session is asleep (`roci.sleep`)
    active_talk: bool = False                            # true while a talk job of this goal is active
    workers: dict = field(default_factory=dict)
    # What the jobs of this goal and of its children cost by the usage ledger: `{goal: USD}`, filled only for a
    # workflow with an `always` hook.
    spent: dict = field(default_factory=dict)
    # The loaded packs (`packs.Registry`): read-only data the engine and hooks consult for agents
    # (`pick_agent`, `resolve`, `canonical`). None in a bare unit test: then no agent is picked.
    registry: Any = None
    auto_agent_default: bool = False

    @property
    def id(self) -> str:
        return self.goal["id"]

    @property
    def step(self) -> str | None:
        return self.goal.get("step")

    @property
    def state(self) -> str:
        return self.goal.get("state")

    @property
    def kind(self) -> str:
        return self.goal.get("kind")

    @property
    def inputs(self) -> dict:
        return self.goal.get("inputs") or {}

    @property
    def links(self) -> dict:
        return self.goal.get("links") or {}

    @property
    def facts(self) -> dict:
        return self.goal.get("facts") or {}

    def _by_key(self, rows, key):
        for r in rows:
            if r.get("key") == key:
                return r
        return None

    def job_by_key(self, key):
        return self._by_key(self.jobs, key)

    def question_by_key(self, key):
        return self._by_key(self.questions, key)

    def effect_by_key(self, key):
        return self._by_key(self.effects, key)

    def child_by_key(self, key):
        return self._by_key(self.children, key)

    def timer_by_ref(self, ref):
        for t in self.timers:
            if t.get("ref") == ref:
                return t
        return None

    def last_job(self, step: str | None = None):
        rows = [j for j in self.jobs if step is None or j.get("step") == step]
        return rows[-1] if rows else None

    def result(self, step: str):
        """The result of the latest job at `step` that has one, or None."""
        for j in reversed(self.jobs):
            if j.get("step") == step and j.get("result"):
                return j["result"]
        return None

    def results(self) -> dict:
        out = {}
        for j in self.jobs:
            if j.get("result"):
                out[j["step"]] = j["result"]
        return out

    def answers(self) -> dict:
        """step -> the answers of the newest answered ask with several questions of that step:
        question id -> `{option, text}` (`text` is the option's label, or the words)."""
        out = {}
        for q in self.questions:
            goal, _, rest = (q.get("key") or "").partition(":")
            if q.get("answers") and goal == self.id and ":" in rest:
                out[rest.partition(":")[0]] = q["answers"]
        return out

    def is_peer(self, event) -> bool:
        """True for an event that reached this view only because it touched a peer goal."""
        seq = getattr(event, "seq", None)
        return seq is not None and any(e.seq == seq for e in self.peer_events)

    def key(self, what: str) -> str:
        """The deterministic command key `<goal>:<step>:<what>:<visit>` for the current step."""
        return f"{self.id}:{self.step}:{what}:{self.visit}"


# --- pack contents (CONTRACTS § 7, § 8) -------------------------------------

@dataclass
class Step:
    id: str
    type: str
    on: dict = field(default_factory=dict)
    enter: list = field(default_factory=list)        # [(kind, arg or None)]
    worker: str | None = None
    mode: str = "run"
    inputs: dict = field(default_factory=dict)
    retries: int = 0
    kind: str | None = None
    machine: str | None = None
    auto_merge: Any = None
    for_: list = field(default_factory=list)
    do: str | None = None
    after: tuple | None = None                       # (seconds, target, original text)
    text: str = ""
    tags: list = field(default_factory=list)
    options: list = field(default_factory=list)
    allow_text: bool = False
    offer: str | None = None                         # ask: hook (view) -> ids of the options to offer; not set: all
    questions: Any = None                            # ask: several questions, a list or a hook (view) -> list
    effect: str | None = None
    payload: dict = field(default_factory=dict)
    items: str | None = None
    more_inputs: str | None = None                   # job: hook (view) -> dict merged into inputs
    then: str | None = None                          # job: hook (view, job, now) -> commands, when the job is over
    start_all: bool = False                          # fanout: create every child at once
    note: str | None = None                          # one plain sentence for people (the board)
    fires: list = field(default_factory=list)        # effect kinds this step's hook may request
    moves: dict = field(default_factory=dict)        # {target: when}: where this step's hook may go
    raw: dict = field(default_factory=dict)
    resume_on_decline: bool = False                  # effect: reopen a skipped tap on Resume


@dataclass
class Workflow:
    name: str
    handles: list
    start: str
    steps: dict
    manager_may: list = field(default_factory=list)
    peers: str | None = None                         # hook (view) -> link values this goal waits on
    said: dict | None = None                         # {take, do, label}: the owner's words to a goal go to its workflow
    always: str | None = None                        # hook (view, now) -> commands, on every pass of an open goal, before its step
    announce: object = None                          # None = default, False = none, str = template
    manager: bool = True                             # False: no manager; manager targets end dropped
    close_after: list = field(default_factory=list)  # a goal done from one of these steps closes its sessions
    allow_auto_merge: bool = False                   # the owner may toggle auto-merge on a live goal
    allow_edit_words: bool = False                   # the owner may edit a queued goal's message before it starts
    title: str | None = None                         # for people (the board): a short name,
    description: str | None = None                   # what the workflow is for,
    starts: str | None = None                        # and what starts it
    pack: str | None = None
    path: str | None = None
    raw: dict = field(default_factory=dict)

    def step(self, step_id: str) -> Step | None:
        """The step; `manager` falls back to a built-in manager step when not defined."""
        s = self.steps.get(step_id)
        if s is None and step_id == "manager":
            return Step(id="manager", type="manager")
        return s


@dataclass
class AgentDef:
    """An agent program a worker can run on (`agents/<name>.toml` in a pack; CONTRACTS § 8).
    All data: `naming.agent_argv` builds the command line from it, `runner/hosts.py` holds the
    login and model check strategies it names."""
    name: str
    title: str = ""
    words: list = field(default_factory=list)        # the owner's words for it; `name` always counts
    program: str = ""
    base_args: list = field(default_factory=list)    # always first after the program (interactive)
    prefix: str = "/"                                # how a harness command starts in a kickoff
    session: str = "none"                            # assign | lookup | none
    start_session_args: list = field(default_factory=list)   # "{id}" = the new session id
    title_args: list = field(default_factory=list)   # "{title}"
    resume_args: list = field(default_factory=list)  # "{id}"
    headless_args: list = field(default_factory=list)
    prompt_flag: str = ""                            # e.g. "-i" when interactive initial prompt needs a flag
    login_check: str = "none"                        # strategy name in runner/hosts.py
    login_fix: str = ""
    model_check: str = "none"                        # codex_cache | none
    model_flag: str = "--model"
    pack: str | None = None
    path: str | None = None

    @property
    def shown(self) -> str:
        return self.title or self.name


@dataclass
class WorkerDef:
    name: str
    backend: str
    cwd: str | None = None
    cap: int = 1
    host: str = "none"               # the agent this copy is bound to (default: agents[0]), or none
    args: list = field(default_factory=list)
    kickoff: str = ""
    resume: str = ""
    cleanup: str = ""
    adapter: str = "native"
    live: bool = False
    pack: str | None = None
    path: str | None = None
    raw: dict = field(default_factory=dict)
    cap_group: str | None = None     # workers sharing one group share one cap (default: own name)
    aliases: list = field(default_factory=list)   # older names that still resolve to this worker
    agents: list = field(default_factory=list)    # agents it runs on, the default first; [] = a plain program
    agent_args: dict = field(default_factory=dict)  # agent -> args (`args` is the bound agent's)
    role_args: dict = field(default_factory=dict)   # role -> {agent -> args} (or role -> args when agentless)
    delegates: list = field(default_factory=list)   # delegation roles this worker serves (e.g. ["review"])
    allow_auto_merge: bool = False   # true when the owner may enable auto-merge on this worker's goals
    # Words for people (optional): shown on the board's Workers page, never read by the engine.
    title: str = ""                  # a plain name, e.g. "Docs builder"
    role: str = ""                   # one short sentence: what this worker does
    team: str = ""                   # workers with the same team are shown together
    icon: str = ""                   # two to four letters for its tile, e.g. "API"

    @property
    def default_agent(self) -> str | None:
        return self.agents[0] if self.agents else None


INPUT_SPACE_MAX = 48


def input_space_id(value: Any) -> str | None:
    """Turn a non-empty input value into a namespaced Herdr space id (`<instance>-s-<slug>`)."""
    if not isinstance(value, str):
        return None
    head = value.split(",", 1)[0].strip().lower()
    slug = re.sub(r"[^a-z0-9-]+", "-", head)
    slug = re.sub(r"-{2,}", "-", slug).strip("-")[:INPUT_SPACE_MAX].strip("-")
    if not slug:
        return None
    from . import instance
    return instance.space(f"s-{slug}")


def is_own_space(space: Any) -> bool:
    """True when `space` is a per-goal space id (`<instance>-g<n>`)."""
    if not isinstance(space, str) or not space:
        return False
    from . import instance
    return bool(re.fullmatch(re.escape(instance.space("")) + r"-g\d+", space))


@dataclass
class Pack:
    name: str
    version: str
    path: str
    intake: list = field(default_factory=list)       # [{kind, workflow, describe, fields?}]
    answerer: str | None = None
    space: Any = "shared"                            # "per_goal" | "shared" | {kind: policy, default: policy}
    space_by_input: str | None = None                # input key whose slug gives a shared project space
    triggers: list = field(default_factory=list)     # [{name, class, interval_s, config}]
    effects: list = field(default_factory=list)      # [{kind, class, policy}]
    schedules: list = field(default_factory=list)    # [{name, cron, goal_kind, inputs}]
    workers: dict = field(default_factory=dict)
    workflows: dict = field(default_factory=dict)
    agents: dict = field(default_factory=dict)       # name -> AgentDef (agents/*.toml)
    hooks: Any = None                                # the loaded hooks.py module, or None
    tests: list = field(default_factory=list)        # paths of tests/*.json
    prompts: dict = field(default_factory=dict)      # name -> path of prompts/*.md
    raw: dict = field(default_factory=dict)
    config: dict = field(default_factory=dict)       # `[config]` with the instance's `[pack.<name>]` on top
    roles: dict = field(default_factory=dict)        # `[settings] roles`: role -> the worker that has it here
    files: dict = field(default_factory=dict)        # `[settings] files`: config key -> the text of its file

    def space_policy(self, kind: str) -> str:
        if isinstance(self.space, dict):
            return self.space.get(kind) or self.space.get("default") or "shared"
        return self.space or "shared"

    def input_space(self, inputs: dict | None) -> str | None:
        if not self.space_by_input or not isinstance(inputs, dict):
            return None
        return input_space_id(inputs.get(self.space_by_input))


# --- shape checks (CONTRACTS § 9) -------------------------------------------

# What the owner may change on a live goal (`goal.inputs`). An allow list on purpose: other
# inputs widen what a job may do (an auto-merge path list, the ticket, a worker or a machine), so
# they are fixed when the goal is created. null removes a key.
# The agents the core pack ships (core/packs/core/agents/). The fold has no registry, so it checks
# `agent` / `ai` against these; the API and CLI normalise words and check the loaded registry.
AUTO_AGENT = "auto"
DELEGATE_MODE = "delegate"
AGENT_HOSTS = ("claude", "codex", "agy")
SETTABLE_INPUTS = {"ai": "claude, codex, agy or auto", "agent": "claude, codex, agy or auto",
                   "mc": "a task slug (letters, digits, . _ -)", "stacked": "true or false",
                   "auto_merge": "true or false",
                   "agent_session": "an agent session id (8 to 64 letters, digits and dashes)"}
# Inputs only the owner may set (the front door may not, even from his message).
OWNER_ONLY_INPUTS = ("agent_session", "auto_merge")
# Inputs that may change even while a job of the goal holds a lease (they affect review/post-build, not the running job).
LIVE_SETTABLE_INPUTS = ("auto_merge",)
WORDS_MAX = 4000
_SLUG_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789._-")
_SESSION_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-")


def title_from_words(words: str, limit: int = 60) -> str:
    """Short one-line goal title derived from the first non-empty line of `words`."""
    text = str(words or "").strip()
    if not text:
        return ""
    first = next((line.strip() for line in text.splitlines() if line.strip()), text)
    return first if len(first) <= limit else first[:limit - 1] + "…"


def goal_auto_merge(goal, job=None) -> bool:
    """Effective auto_merge for a goal/job: an explicit boolean in `goal.inputs.auto_merge`
    overrides the job's `auto_merge` flag, so the owner can enable or disable it after start."""
    inputs = (goal or {}).get("inputs") if isinstance(goal, dict) else None
    if isinstance(inputs, dict) and isinstance(inputs.get("auto_merge"), bool):
        return inputs["auto_merge"]
    return bool(job and job.get("auto_merge"))


def goal_docs_namespace(goal: dict) -> str:
    """Where the jobs of a goal keep its documents in the document store of its pack: `<pack>-g<n>` for
    `G-<n>`. The board finds a goal's documents by the ending, and a job token writes only there."""
    return f"{goal.get('pack')}-g{str(goal.get('id') or '').rpartition('-')[2]}"


def validate_inputs_set(sets) -> list[str]:
    """Problems with a `goal.inputs` `set`; empty list when every key and value is allowed."""
    if not isinstance(sets, dict) or not sets:
        return ["set must be a non-empty object of input names to values"]
    errs = []
    for k, v in sets.items():
        if k not in SETTABLE_INPUTS:
            errs.append(f"input {k!r} cannot be changed on a live goal (only {', '.join(SETTABLE_INPUTS)})")
        elif v is None:
            continue
        elif k in ("ai", "agent") and v not in (*AGENT_HOSTS, AUTO_AGENT):
            errs.append(f"{k} must be {SETTABLE_INPUTS[k]}, not {str(v)[:40]!r}")
        elif k == "agent_session" and not (isinstance(v, str) and 8 <= len(v) <= 64 and set(v) <= _SESSION_CHARS):
            errs.append(f"agent_session must be {SETTABLE_INPUTS['agent_session']}, not {str(v)[:40]!r}")
        elif k == "mc" and not (isinstance(v, str) and 0 < len(v) <= 80 and set(v) <= _SLUG_CHARS
                                and v[0] not in "._-"):
            errs.append(f"mc must be {SETTABLE_INPUTS['mc']}, not {str(v)[:40]!r}")
        elif k in ("stacked", "auto_merge") and not isinstance(v, bool):
            errs.append(f"{k} must be {SETTABLE_INPUTS[k]}, not {str(v)[:40]!r}")
    return errs


def _agent_shown(worker, agent) -> str:
    """An agent's name for a refusal: the job's agent, else the one its old worker name ends with
    (no registry here, so `Codex` is the name capitalised)."""
    a = agent or next((h for h in AGENT_HOSTS if str(worker or "").endswith("-" + h)), None)
    if a == "agy":
        return "Antigravity"
    return a.capitalize() if a else "its agent"


def running_refusal(job, worker, state, agent=None) -> str:
    """The refusal when the owner changes a goal's agent while one of its jobs runs (the fold's
    `goal.inputs` check, and the front door's)."""
    return (f"{job} is {state} on {_agent_shown(worker, agent)}; the new agent applies to a job not started "
            f"yet or to a retry. Stop or finish {job} first. (A follow-up message to the goal keeps "
            f"resuming the agent of its existing session.)")


def validate_result(r) -> list[str]:
    """Problems with a job result; empty list when it is valid."""
    if not isinstance(r, dict):
        return ["result must be an object"]
    errs = []
    if r.get("verdict") not in VERDICTS:
        errs.append(f"verdict must be one of {', '.join(VERDICTS)}")
    s = r.get("summary", "")
    if not isinstance(s, str):
        errs.append("summary must be text")
    elif len(s) > 600:
        errs.append("summary is longer than 600 characters")
    for name in ("outputs", "decided", "needs_you", "next"):
        if name in r and not isinstance(r[name], list):
            errs.append(f"{name} must be a list")
    return errs


QUESTION_ID = re.compile(r"[A-Za-z0-9_-]{1,40}")     # no dot: `{answers.<step>.<id>.text}` names it


def _validate_questions(q: dict) -> list[str]:
    """Problems with the `questions` of an ask that carries several (`roci.asks`)."""
    parts = q["questions"]
    if not isinstance(parts, list) or not parts:
        return ["questions must be a list of at least one question"]
    errs = ["an ask has options or questions, not both"] if q.get("options") else []
    seen = set()
    for i, p in enumerate(parts):
        if not isinstance(p, dict):
            errs.append(f"questions[{i}]: question must be an object")
            continue
        pid = p.get("id")
        if not isinstance(pid, str) or not QUESTION_ID.fullmatch(pid):
            errs.append(f"questions[{i}]: id must be 1 to 40 letters, digits, - and _")
            continue
        if pid in seen:
            errs.append(f"duplicate question id {pid!r}")
        seen.add(pid)
        if "questions" in p:
            errs.append(f"question {pid!r}: a question holds no questions of its own")
            continue
        errs += [f"question {pid!r}: {e}" for e in validate_question(p)]
        if not p.get("options") and not p.get("allow_text"):
            errs.append(f"question {pid!r}: it needs options or allow_text")
    return errs


def validate_question(q) -> list[str]:
    """Problems with a question shape; empty list when it is valid."""
    if not isinstance(q, dict):
        return ["question must be an object"]
    errs = []
    if not isinstance(q.get("text"), str) or not q["text"].strip():
        errs.append("text is required")
    opts = q.get("options") or []
    if not isinstance(opts, list):
        return errs + ["options must be a list"]
    if len(opts) > 6:
        errs.append("at most 6 options")
    ids = set()
    rec = 0
    for o in opts:
        if not isinstance(o, dict) or not o.get("id"):
            errs.append("every option needs an id")
            continue
        if o["id"] in ids:
            errs.append(f"duplicate option id {o['id']!r}")
        ids.add(o["id"])
        if o.get("recommended"):
            rec += 1
            if o.get("write"):
                errs.append(f"option {o['id']!r} names a write and cannot be recommended")
    if rec > 1:
        errs.append("at most one recommended option")
    if q.get("questions") is not None:
        errs += _validate_questions(q)
    if "tags" in q and not isinstance(q["tags"], list):
        errs.append("tags must be a list")
    if "holds_goal" in q and not isinstance(q["holds_goal"], bool):
        errs.append("holds_goal must be true or false")
    return errs
