"""The per-machine runner (CONTRACTS § 6, § 11): lease jobs, start and watch their sessions,
recover them, deliver queued input, run cleanup jobs, close sessions.
Ticket tabs show the goal ID first, including old generated titles read at runner startup.
The job environment identifies the machine and config for commands that run locally.
The runner reconciles terminal dialogs with questions and taps recorded by any client.

All state changes go through `client.append` (the API in production). `tick(now)` is one full
pass and is what the tests drive; `run_forever()` calls it whenever a backend reports a terminal
change, and at least every `tick_s` for leases, heartbeats and recovery.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, replace

from .. import commit, ids, instance, talk as talk_plan
from ..backends.base import GONE, BackendError, SessionBackend, SessionRef, SessionSpec, ours
from ..config import AUTO_MACHINE, machine_accounts, machine_priority, machine_worker_overrides, worker_role_args
from ..engine.templates import TemplateError
from ..keypress import CARD_SCREEN, CARD_SCREEN_MAX, old_press, on_card
from ..model import GOAL_FINAL, JOB_ACTIVE, JOB_CLEANABLE, JOB_HOLDS_LEASE, PICK_VIA, is_own_space
from ..once import Once
from ..quota import detect_rate_limit, job_role
from ..talk import format_answer
from . import hosts as H
from . import naming, recovery
from .client import ClientError
from .alert import NoToken
from .closing import TRIES, Closing, screen_id
from .context import read_context_tokens
from .ctx import AdapterCtx
from .native import NativeAdapter, render_text
from .scrub import scrub
from .presses import KeyPresses
from .session_ids import LOOKUP_S, SessionIds, pick
from .sleeping import WAKE_LABEL, SessionSleeper
from .sweep import sweep
from .talking import QUEUED, SENT, TYPED, UNCONFIRMED, UNSURE, TalkJobs, open_inputs, unsure_inputs

BLOCKED_SCREEN_MAX = CARD_SCREEN_MAX
NO_OUTCOME = "the runner stopped or the core did not answer"    # why typed input has no stored outcome
WAKE_MIN_S = 2.0            # at most one terminal-change tick per this many seconds
QUIET_EVENT_TYPES = frozenset({"title"})


def quiet_event(ev) -> bool:
    """A backend change event no tick acts on: a title change (`{"params": {"type": "title"}}`
    from `hc events`, or a flat `{"type": "title"}`)."""
    if not isinstance(ev, dict):
        return False
    params = ev.get("params") if isinstance(ev.get("params"), dict) else ev
    return params.get("type") in QUIET_EVENT_TYPES
ONE_SHOT_BACKENDS = ("headless",)
DEFAULT_OWNER = "Owner"
DEFAULT_OWNER_ACTOR = "owner"
# hc rule 9 asks for a preflight before every start; each start and resume runs one itself. This
# periodic check only notices a fixed problem while paused, so 30 s keeps the pause short.
PREFLIGHT_S = 30
NAME_WAIT_S = 60
NAME_EVERY_S = 2
# a core API that has not answered for this long gets one message from the runner itself
CORE_DOWN_S = 600
TELL_RETRY_S = 60
# what a worker reports through the CLI; on tmux such a report is when its queued input is typed
CLI_REPORTS = ("job.progress", "question.asked", "job.handoff")
# the fold's own `by` for a tap (§ 4 `you.tapped`), beside the configured owner actor
TAP_BY = "you"
TALK = "talk"
# a done job's session is watched (status, later input) for these modes
WATCHED_MODES = ("run", TALK)
PROMPTLESS_EVERY_S = 60         # a promptless session's id lookup, at most this often
FINISHED_LINES = 5              # different errors logged for one finished job until it goes well again
FORGET_EVERY_S = 60             # how often what was logged about jobs that are gone is forgotten
KEPT_SHELL_S = 15               # a kept shell is closed only after two readings this far apart
# on a new terminal of a resume (not of a wake): the key of its `session.resumed`, and the agent's id
RESUMED_LABEL = "roci.resumed"
AGENT_SESSION_LABEL = "roci.agent_session"


@dataclass
class _Held:
    token: str | None = None


def _owner_attr(config, attr: str, default: str) -> str:
    v = getattr(config, attr, None) if config is not None else None
    return v.strip() if isinstance(v, str) and v.strip() else default


def owner_name(config) -> str:
    """The instance owner's name for typed text (`[owner] name`); the core names no one itself."""
    return _owner_attr(config, "owner_name", DEFAULT_OWNER)


def owner_actor(config) -> str:
    """The actor on the owner's own events (`[owner] actor`)."""
    return _owner_attr(config, "owner_actor", DEFAULT_OWNER_ACTOR)


def _scrub_strings(v, known):
    """`v` with every string inside it (dict values, list items) scrubbed."""
    if isinstance(v, str):
        return scrub(v, known)
    if isinstance(v, dict):
        return {k: _scrub_strings(x, known) for k, x in v.items()}
    if isinstance(v, list):
        return [_scrub_strings(x, known) for x in v]
    return v


def _same_reading(status: str, turn, s: dict) -> bool:
    """A reading the session row already holds. A gone row keeps its last turn (the fold), so gone
    against gone is the same whatever the turn."""
    if status == "gone":
        return s.get("status") == "gone"
    return (status, turn) == (s.get("status"), s.get("turn") or 0)


def _continue_key(jid: str, att: int) -> str:
    return f"{jid}:a{att}:continue:"


class Runner:
    def __init__(self, client, registry, backends: dict, *, machine: str, runner_id: str | None = None,
                 config=None, api_url: str = "http://127.0.0.1:7624", state_dir: str | None = None,
                 clock=ids.utc_now, new_uuid=None, log=None, workdir_exists=os.path.isdir,
                 heartbeat_s: int = 30, preflight_s: int = PREFLIGHT_S, tick_s: float = 10,
                 max_resumes: int = recovery.MAX_RESUMES, error_wait_s: int = recovery.ERROR_WAIT_S,
                 resume_wait_s: int = recovery.RESUME_WAIT_S, owner: str | None = None,
                 idle_grace_s: int = recovery.IDLE_GRACE_S,
                 talk_error_wait_s: int = recovery.TALK_ERROR_WAIT_S,
                 hosts=None, default_machine: str | None = None, tell=None,
                 core_down_s: int = CORE_DOWN_S, spawn=None, sleep=time.sleep, mono=time.monotonic,
                 name_wait_s: float = NAME_WAIT_S, name_every_s: float = NAME_EVERY_S,
                 session_ids=None, wake_min_s: float = WAKE_MIN_S, context_reader=None,
                 usage_reader=None, async_preflight: bool = False, awake=None):
        self.client = client
        self.registry = registry
        self.awake = awake                  # keeps the Mac up during work (awake.py); None = off
        # a store-backed client resolves aliases and job agents with the registry (the API does itself)
        for attr in ("canonical", "job_agent"):
            if callable(getattr(registry, attr, None)) and not hasattr(client, attr):
                try:
                    setattr(client, attr, getattr(registry, attr))
                except AttributeError:
                    pass
        self.backends = dict(backends)
        self.machine = machine
        self.runner_id = runner_id or machine
        self.config = config
        self.api_url = api_url
        self.state_dir = state_dir or os.path.expanduser("~/.roci")
        self.clock = clock
        self.new_uuid = new_uuid or (lambda: str(uuid.uuid4()))
        self.log = log or (lambda msg: None)
        self._forgot_at: str | None = None  # when `_forget_gone` last ran
        self._once = Once()                 # what `_log_once` already logged, by job, config section or adapter
        self.workdir_exists = workdir_exists
        self.heartbeat_s = heartbeat_s
        self.preflight_s = preflight_s
        self.tick_s = tick_s
        self.wake_min_s = max(0.0, float(wake_min_s))
        self.max_resumes = max_resumes
        self.error_wait_s = error_wait_s
        self.resume_wait_s = resume_wait_s
        self.idle_grace_s = idle_grace_s
        self.talk_error_wait_s = talk_error_wait_s
        self._async_preflight = bool(async_preflight)
        self._preflight_lock = threading.Lock()
        self._preflight_busy = False
        self._preflight_thread: threading.Thread | None = None
        self._preflight_result: dict | None = None
        self._preflight_gen = 0
        self._quota_busy = False
        self._quota_thread: threading.Thread | None = None
        self._quota_results: dict = {}
        self._quota_report_due = False
        self.owner = owner or owner_name(config)
        self.owner_actor = owner_actor(config)
        self.source = f"runner:{machine}"
        # adapter observe() events carry their own source: a worker's CLI report comes through the
        # API with `runner:<machine>` too, so the tmux delivery rule tells them apart by this
        self.observe_source = f"{self.source}:observe"
        self.held: dict[str, _Held] = {}
        self.mem: dict[tuple, recovery.Memory] = {}
        self.adapters: dict[str, object] = {}
        self.typed: set = set()
        self._started_at: dict[str, str | None] = {}
        self._resumed_stored = Once()       # job -> `RESUMED_LABEL` keys the core is known to have
        self._resumed_found = Once()        # job -> those whose terminal was found before it was stored
        self.paused: str | None = None
        self._probe: dict | None = None     # the machine status probe's last result (`[status] probe`)
        self._probe_at = 0.0
        self._probe_busy = False
        self.wake = threading.Event()
        self._watches: dict = {}
        self._last_heartbeat: str | None = None
        self._last_preflight: str | None = None
        self._named: set = set()            # (backend, space) named or being named by this runner
        self._inq_seq = 0                   # last `session.input.queued` seen for finished jobs
        self._finished_inbox: set = set()
        self._not_withdrawn: set = set()    # jobs with left-out input whose withdrawal the core did not take
        self._finished: set = set()         # done run jobs of active goals whose sessions stay open
        self._finished_seeded = False
        self._unsure: dict = {}             # input seq -> (job, goal, since): stored as unsure, may be lost
        self._no_sign: set = set()          # input seqs not settled before a nudge: the agent's turn is no sign
        self._open: dict = {}               # input seq -> [job, goal, since, error]: no outcome stored
        self._open_seeded = False
        self._untyped: dict = {}            # input seq -> [job, goal, body to queue again, since]: `sent` was not
        #                                     answered, so this runner never typed it
        # job whose wake did not start, or a done one whose words cannot be typed (`_give_up_words`) ->
        # [(attempt, since it is over), its words to tell, why]
        self._unwoken: dict = {}
        self._outbox: dict = {}             # input seq -> emit() of an outcome the core did not take yet
        self._held_logged = Once()          # done job -> seqs of the input held back, as logged
        self._snaps: dict = {}              # per pass: backend -> {job: [SessionInfo]}
        self._live_rows: dict = {}          # per pass: backend -> [SessionInfo] | None (shared with sweep)
        # agent checks (hosts.py): None = no check (tests, a runner with no agents)
        self.hosts = hosts
        # a job with no machine belongs to this one (the core's machine)
        self.default_machine = default_machine or machine
        self.host_down: dict[str, str] = {}   # pause scope -> problem text, one episode each
        # why jobs wait (progress text): key `<worker>` (all its jobs) or `<worker>:<agent>`
        self.blocked: dict[str, str] = {}
        self._missing: dict[str, set] = {}    # agent -> models found missing (kept while unclear)
        self._hosts_at: str | None = None
        self._open_scopes: set = set()        # this machine's pause scopes the core already holds
        # the core-down alert the runner sends itself (`tell(text) -> bool`; None = log only)
        self.tell = tell
        self.core_down_s = core_down_s
        self._core_alert: str | None = None   # fail_since of the episode already told
        self._tell_try: str | None = None
        self._logged: set = set()             # what this core-watch episode already logged
        # space naming runs beside the runner (`spawn(fn)`; tests run it inline)
        self.spawn = spawn or (lambda fn: threading.Thread(target=fn, name="roci-space-name",
                                                           daemon=True).start())
        self.sleep, self.mono = sleep, mono
        self.name_wait_s, self.name_every_s = name_wait_s, name_every_s
        # agent session ids looked up after a start (`session = "lookup"`; session_ids.py)
        self.session_ids = session_ids if session_ids is not None else SessionIds()
        self._lookups: dict = {}            # session id -> {job, goal, agent, cwd, first, since, …}
        self._continue_wait: dict = {}      # job -> when it first waited for the session it continues
        self._kept_seen: dict = {}          # session id -> first time it was seen as a kept shell
        self._finished_said = Once()        # finished job id -> the lines logged about what goes wrong with it
        self._finished_terminal = None      # the terminal of the finished job now handled, for that line
        self._finished_unread: set = set()  # finished jobs watched whose status of this pass is not stored
        self._pick_logged = Once()          # job -> dialogs with a pick that was not taken, as logged
        self._dialog_left = Once()          # job -> dialogs the core refused to have closed: never tried again
        self.closing = Closing(os.path.join(self.state_dir, "dialogs.json"), lambda msg: self.log(msg))
        self._closing_logged = Once()       # job -> dialogs whose first failed close is logged
        self._agent_quotas: dict = {}       # agent -> latest local quota probe dict
        self._quota_refresh_seen: str | None = None   # the core's last quota refresh ask handled
        self._rl_checked: set = set()       # (job, attempt, status) already scanned for rate limits
        self.context_reader = context_reader or read_context_tokens
        self.usage_reader = usage_reader or H.read_session_usage
        self._usage_reported: set = set()   # (job, attempt) whose measured usage was already attached
        # each of these asks the runner at the call, so what is set on a running runner counts at once
        self.sleeping = SessionSleeper(
            now=lambda: self.now, client=lambda: self.client, backends=lambda: self.backends,
            machine=lambda: self.machine, context_reader=lambda: self.context_reader,
            emit=lambda *a, **kw: self.emit(*a, **kw), log=lambda msg: self.log(msg),
            adapter=lambda worker: self.adapter(worker), locate=lambda *a: self._locate(*a),
            drop_live_row=lambda *a: self._drop_live_row(*a), pending=lambda job: self._pending(job),
            would_type=lambda job: self._pending(job, withdraw=False),
            preflight_ok=lambda *a: self._preflight_ok(*a), resume=lambda *a, **kw: self._resume(*a, **kw),
            watching_stop=lambda jid: self._watching_stop(jid))
        self.talking = TalkJobs(
            now=lambda: self.now, mem=lambda: self.mem, usage_reported=lambda: self._usage_reported,
            max_resumes=lambda: self.max_resumes, error_wait_s=lambda: self.error_wait_s,
            resume_wait_s=lambda: self.resume_wait_s, talk_error_wait_s=lambda: self.talk_error_wait_s,
            one_shot_backends=lambda: ONE_SHOT_BACKENDS,
            emit=lambda *a, **kw: self.emit(*a, **kw), log=lambda msg: self.log(msg),
            adapter=lambda worker: self.adapter(worker), agent_def=lambda name: self._agent_def(name),
            heartbeat=lambda **kw: self._heartbeat(**kw),
            start_session=lambda *a, **kw: self._start_session(*a, **kw),
            lost=lambda *a, **kw: self._lost(*a, **kw), delivered=lambda jid: self._talk_delivered(jid),
            pending=lambda job: self._pending(job), may_type=lambda *a: self._may_type(*a),
            type_input=lambda *a: self._type_input(*a), session_usage=lambda *a: self._session_usage(*a),
            workdir_ok=lambda s: self._workdir_ok(s), do=lambda *a: self._do(*a),
            unsure=lambda job: self._talk_unsure(job), held_back=lambda *a: self._held_back(*a))
        self.presses = KeyPresses(
            now=lambda: self.now, client=lambda: self.client, emit=lambda *a, **kw: self.emit(*a, **kw),
            log=lambda msg: self.log(msg), secrets=lambda: self._secrets(), source=lambda: self.source,
            wait_s=lambda: self.resume_wait_s)
        self.now = clock()

    # --- plumbing ----------------------------------------------------------------

    def emit(self, type_: str, body: dict, *, job=None, goal=None, question=None, key=None,
             actor: str = "core") -> dict:
        ev = {"type": type_, "body": body, "source": self.source, "actor": actor, "ts": self.now,
              "job": job, "goal": goal, "question": question, "key": key}
        return self.client.append(ev)

    def _secrets(self) -> list:
        return [h.token for h in self.held.values() if h.token]

    def adapter(self, worker):
        k = (worker.name, worker.host)        # one adapter per worker and agent (its texts differ)
        a = self.adapters.get(k) or self.adapters.get(worker.name)
        if a is None:
            if not worker.adapter or worker.adapter == "native":
                a = NativeAdapter(worker, goal_lookup=self.client.get_goal)
            else:
                cls = self.registry.load_class(worker.adapter, worker.pack)
                try:
                    a = cls(worker)
                except TypeError:
                    a = cls()
            self.adapters[k] = a
        return a

    # --- agents --------------------------------------------------------------------

    def _agent_def(self, name):
        """The registry entry of an agent name; None for "none", an unknown name or no registry."""
        fn = getattr(self.registry, "agent", None)
        return fn(name) if callable(fn) and name and name != "none" else None

    def _job_agent(self, job: dict) -> str | None:
        fn = getattr(self.registry, "job_agent", None)
        return fn(job) if callable(fn) else job.get("agent")

    def _job_worker(self, job: dict, agent: str | None = None):
        """The job's worker bound to the job's agent and semantic role (applying `[role_args.<role>]`
        and any instance `[workers.<w>.role_args.<role>]` override)."""
        target_agent = agent or self._job_agent(job)
        role = job_role(job)
        try:
            w = self.registry.worker(job["worker"], agent=target_agent, role=role)
        except TypeError:
            try:
                w = self.registry.worker(job["worker"], agent=target_agent)
            except TypeError:           # a registry without agents (tests)
                w = self.registry.worker(job["worker"])
        if w is not None and self.config is not None:
            override = worker_role_args(self.config, w.name, role, w.host if w.agents else None)
            if override is not None:
                w = replace(w, args=list(override))
        return w

    def _why_blocked(self, worker, agent: str | None = None) -> str | None:
        if worker is None:
            return None
        why = self.blocked.get(worker.name)
        a = agent or getattr(worker, "host", None)
        return why or (self.blocked.get(f"{worker.name}:{a}") if a else None)

    def _ctx(self) -> AdapterCtx:
        return AdapterCtx(config=self.config, now=self.now, log=self.log, client=self.client,
                          machine=self.machine, state_dir=self.state_dir)

    def _env(self, job_id: str) -> dict:
        env = {"ROCI_JOB": job_id, "ROCI_URL": self.api_url, "ROCI_MACHINE": self.machine}
        if self.config is not None and self.config.path:
            env["ROCI_CONFIG"] = self.config.path
        h = self.held.get(job_id)
        if h and h.token:
            env["ROCI_TOKEN"] = h.token
        return env

    def _worker_overrides(self) -> dict:
        if self.config is None:
            return {}
        return machine_worker_overrides(self.config, self.machine)

    def _worker_cap(self, w) -> int:
        ov = self._worker_overrides().get(w.name) or {}
        c = ov.get("cap")
        return c if isinstance(c, int) and not isinstance(c, bool) and c >= 0 else w.cap

    def _worker_agents(self, w) -> list:
        agents = list(getattr(w, "agents", None) or [])
        ov = self._worker_overrides().get(w.name) or {}
        allow = ov.get("agents")
        if isinstance(allow, list):
            allow_set = {str(a) for a in allow}
            agents = [a for a in agents if a in allow_set]
        # `[machines.<m>] agents = [...]`: the agents installed on this machine at all
        mt = self._section("machines").get(self.machine)
        m_allow = mt.get("agents") if isinstance(mt, dict) else None
        if isinstance(m_allow, list):
            agents = [a for a in agents if a in {str(x) for x in m_allow}]
        return agents

    def _live_workers(self) -> list:
        ovs = self._worker_overrides()
        # `[machines.<m>] workers = [...]`: only these workers run on that machine
        mt = self._section("machines").get(self.machine)
        only = mt.get("workers_only") if isinstance(mt, dict) else None
        only = {str(x) for x in only} if isinstance(only, list) else None
        out = []
        for w in self.registry.workers.values():
            if not w.live or w.backend not in self.backends:
                continue
            if only is not None and w.name not in only:
                continue
            ov = ovs.get(w.name)
            if isinstance(ov, dict) and ov.get("enabled") is False:
                continue
            out.append(w)
        return out

    def _startable_workers(self) -> list:
        """Live workers whose jobs may start here now: cwd on this machine and at least one of
        their configured agents logged in with its pinned model there (`_lease_agents` narrows to those)."""
        out = []
        for w in self._live_workers():
            if w.name in self.blocked:
                continue
            agents = self._worker_agents(w)
            if getattr(w, "agents", None) and not agents:
                continue
            if agents and all(f"{w.name}:{a}" in self.blocked for a in agents):
                continue
            out.append(w)
        return out

    def _lease_agents(self, workers) -> dict:
        """`{worker: [agents it may start here]}` when a worker's agents on this machine are
        narrowed (by machine config or a blocked login/model)."""
        out = {}
        for w in workers:
            full = list(getattr(w, "agents", None) or [])
            agents = self._worker_agents(w)
            ok = [a for a in agents if f"{w.name}:{a}" not in self.blocked]
            if full and (len(ok) != len(full) or set(ok) != set(full)):
                out[w.name] = ok
        return out

    def _mine(self, job: dict) -> bool:
        jm = job.get("machine")
        return jm == AUTO_MACHINE or (jm or self.default_machine) == self.machine

    # --- life cycle --------------------------------------------------------------

    def start(self, now: str | None = None) -> None:
        self.now = now or self.clock()
        self.talking.new_pass()
        self.emit("runner.online", {"machine": self.machine, "runner": self.runner_id,
                                    "commit": commit.at_start()})
        jobs = {j["id"]: j for j in self.client.list_jobs()}
        mine = [j["id"] for j in jobs.values()
                if j.get("lease_owner") == self.runner_id and j["state"] in JOB_HOLDS_LEASE]
        for jid in mine:
            self.held.setdefault(jid, _Held())
        try:
            prefix = f"runner:{self.machine}"
            # the core's own runner watch owns `runner:<m>:silent`
            self._open_scopes = {s for s in self.client.paused_scopes()
                                 if (s == prefix or s.startswith(prefix + ":")) and not s.endswith(":silent")}
        except (ClientError, AttributeError) as e:
            self.log(f"paused scopes not read: {e}")
        self.check_preflight(force=True)
        try:
            self._seed_lookups()
        except (BackendError, ClientError) as e:
            self.log(f"session id lookups not re-found: {e}")
        self._repair_tab_titles(jobs)
        self._lease(reclaim=mine)
        self.tick(self.now)

    def tick(self, now: str | None = None) -> None:
        self.now = now or self.clock()
        self._snaps = {}
        self._live_rows = {}
        self.talking.begin_tick()
        self.check_preflight()
        self._maybe_probe()
        if not self.paused:
            self._lease()
        self._heartbeat()
        self._store_outcomes()
        self._key_presses(self.presses.load)
        for jid in list(self.held):
            try:
                self.tend(jid)
            except (BackendError, ClientError) as e:
                self.log(f"{jid}: {e}")
            except Exception as e:  # noqa: BLE001 — one bad job must not stop the others
                self.log(f"{jid}: tend failed: {type(e).__name__}: {e}")
        try:
            self._tend_finished_inputs()
        except (BackendError, ClientError) as e:
            self.log(f"finished-job input: {e}")
        except Exception as e:  # noqa: BLE001
            self.log(f"finished-job input failed: {type(e).__name__}: {e}")
        self._key_presses(self.presses.settle)
        self._tend_lookups()        # after every session's status of this pass is stored
        try:
            self.sleeping.tend_sleep()
        except (BackendError, ClientError) as e:
            self.log(f"sleep: {e}")
        except Exception as e:  # noqa: BLE001
            self.log(f"sleep failed: {type(e).__name__}: {e}")
        try:
            self._note_not_live()
            sweep(self.client, self.backends, machine=self.machine, emit=self.emit, log=self.log,
                  now=self.now, live_info=self._live_rows)
        except (BackendError, ClientError) as e:
            self.log(f"sweep: {e}")
        try:
            self._keep_awake()
        except ClientError as e:
            self.log(f"keep awake: {e}")
        try:
            self._forget_gone()
        except ClientError:
            pass                    # the core does not answer, which the rest of the pass logs: later

    def _key_presses(self, step) -> None:
        try:
            step()
        except ClientError as e:
            self.log(f"key presses: {e}")
        except Exception as e:  # noqa: BLE001 — the jobs must go on
            self.log(f"key presses failed: {type(e).__name__}: {e}")

    def _log_once(self, key: str, msg: str) -> None:
        """For an error that would come back every tick: each distinct line is logged once, until `key` is
        forgotten: a job once it is gone (`_forget_gone`), anything else once it works. Two jobs can share an
        agent session and say the same about it: that is one line too."""
        new = not self._once.anywhere(msg)
        self._once.first(key, msg)
        if new:
            self.log(msg)

    def _forget_gone(self) -> None:
        """What was logged or noted about a job goes once the job is gone: this runner neither holds nor watches
        it, and it cannot start again (a failed or lost one can, until its goal is over)."""
        if self._forgot_at is not None and ids.seconds_between(self.now, self._forgot_at) < FORGET_EVERY_S:
            return
        self._forgot_at = self.now
        noted = (self._once, self._resumed_stored, self._resumed_found, self._held_logged, self._pick_logged,
                 self._dialog_left, self._closing_logged, *self.sleeping.noted())
        jobs = {k for said in noted for k in said.keys() if ids.is_id(k, "J")}
        for jid in jobs.difference(self.held, self._finished, self._finished_inbox, self._not_withdrawn,
                                   self.sleeping.jobs()):
            job = self.client.get_job(jid)
            if job is not None and job["state"] not in ("done", "cancelled", "cleaned") \
                    and (self.client.get_goal(job["goal"]) or {}).get("state") not in GOAL_FINAL:
                continue
            for said in noted:
                said.forget(jid)

    def _keep_awake(self) -> None:
        if self.awake is not None:
            self.awake.set(any(self._in_progress(self.client.get_job(jid)) for jid in list(self.held)))

    def _in_progress(self, job) -> bool:
        """Work the machine must stay up for: not a job that waits on an answer, and not one that
        cannot start while the runner is paused."""
        state = (job or {}).get("state")
        if state == "leased":
            return not self.paused
        if state == "waiting":
            return (job.get("waiting_on") or {}).get("on") != "question"
        return state == "running"

    def run_forever(self, stop: threading.Event) -> None:
        self._async_preflight = True
        while not stop.is_set():
            self._ensure_watches()
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 — one bad pass must not end the runner
                self.log(f"tick failed: {type(e).__name__}: {e}")
            try:
                self.watch_core()
            except Exception as e:  # noqa: BLE001
                self.log(f"core watch failed: {type(e).__name__}: {e}")
            done = self.mono()
            self.wake.wait(self.tick_s)
            # A burst of terminal changes is one pass: wait out the rest of `wake_min_s` so
            # every change in it is folded into the next tick instead of a tick per change.
            rest = self.wake_min_s - (self.mono() - done)
            if rest > 0 and not stop.is_set():
                stop.wait(rest)
            self.wake.clear()
        if self.awake is not None:
            self.awake.stop()
        for w in self._watches.values():
            if w:
                w.stop()

    def _ensure_watches(self) -> None:
        for name, b in self.backends.items():
            w = self._watches.get(name)
            if w is not None and getattr(w, "alive", lambda: True)():
                continue
            self._watches[name] = b.watch(instance.selector(), self._on_terminal_event)

    def _on_terminal_event(self, ev) -> None:
        """Wake the loop for a terminal change, except noise no tick acts on (a spinner in an
        agent's title changes it many times a second)."""
        if not quiet_event(ev):
            self.wake.set()

    # --- preflight, leases, heartbeats ---------------------------------------------

    def _hosts_plan(self, now: str, *, include_quota: bool = True) -> dict:
        live = list(self._live_workers())
        cwd_checks = [(w.name, self._state_cwd(w.cwd)) for w in live]
        host_plans = []
        if self.hosts is not None:
            uses: dict = {}             # agent -> live workers that run on it
            for w in live:
                w_agents = self._worker_agents(w) if getattr(w, "agents", None) else ([w.host] if w.host in H.HOSTS else [])
                for a in w_agents:
                    uses.setdefault(a, []).append(w)
            for host in sorted(uses):
                workers = uses[host]
                agent = self._agent_def(host)
                name = agent.shown if agent is not None else H.NAMES.get(host, host)
                login_check = agent.login_check if agent is not None else (host if host in H.HOSTS else "none")
                fix = (agent.login_fix if agent is not None else "") or H.LOGIN.get(login_check) or f"log {host} in"
                model_check = agent.model_check if agent is not None else ("codex_cache" if host == "codex" else "none")
                by_model: dict = {}
                if model_check != "none":
                    for w in workers:
                        args = (getattr(w, "agent_args", None) or {}).get(host, w.args)
                        model = H.pinned_model(agent or host, args)
                        if model:
                            by_model.setdefault(model, []).append(w.name)
                scope = f"runner:{self.machine}:{host}"
                host_plans.append({
                    "host": host, "name": name, "login_check": login_check, "fix": fix,
                    "model_check": model_check, "workers": [w.name for w in workers],
                    "by_model": by_model, "login_open": self._is_open(scope),
                })
        return {"now": now, "cwd_checks": cwd_checks, "host_plans": host_plans,
                "include_quota": include_quota, "hosts_obj": self.hosts}

    def _collect_hosts(self, hplan: dict) -> dict:
        """Pure I/O half of `check_hosts`: safe to run on a background thread."""
        cwd_blocked = {}
        for wname, wd in hplan["cwd_checks"]:
            if wd and "{" not in wd and not self.workdir_exists(os.path.expanduser(wd)):
                cwd_blocked[wname] = f"waiting: {wd} is not on {self.machine}"
        hosts_obj = hplan["hosts_obj"]
        host_results = []
        if hosts_obj is not None:
            for hp in hplan["host_plans"]:
                host = hp["host"]
                lc = hp["login_check"]
                login = hosts_obj.login(lc) if lc != "none" else True
                quota = None
                if login is True and hplan["include_quota"] and hasattr(hosts_obj, "quota"):
                    strat = lc if lc in H.HOSTS else host
                    try:
                        try:
                            quota = hosts_obj.quota(strat, hplan["now"], force=False)
                        except TypeError:           # an older probe without `force`
                            quota = hosts_obj.quota(strat, hplan["now"])
                    except Exception as e:  # noqa: BLE001 — a quota probe never blocks health checks
                        quota = ("error", f"{host}: quota probe failed: {type(e).__name__}: {e}")
                models = {}
                if login is not False and not (login is None and hp["login_open"]) and hp["model_check"] != "none":
                    for model in sorted(hp["by_model"]):
                        models[model] = hosts_obj.missing_model(hp["model_check"], model)
                host_results.append({**hp, "login": login, "quota": quota, "models": models})
        return {"now": hplan["now"], "cwd_blocked": cwd_blocked, "host_results": host_results}

    def _preflight_plan(self, now: str, *, include_quota: bool = True, gen: int = 0) -> dict:
        live = list(self._live_workers())
        backends = [(name, b) for name, b in self.backends.items() if any(w.backend == name for w in live)]
        hplan = self._hosts_plan(now, include_quota=include_quota) if self._hosts_at != now else None
        return {"now": now, "backends": backends, "hplan": hplan, "gen": gen}

    def _collect_preflight(self, plan: dict) -> dict:
        """Pure I/O half of `check_preflight`: safe to run on a background thread."""
        problems = []
        for _name, b in plan["backends"]:
            problems += b.preflight()
        hres = None
        if not problems and plan["hplan"] is not None:
            hres = self._collect_hosts(plan["hplan"])
        return {"now": plan["now"], "problems": problems, "hres": hres, "gen": plan["gen"]}

    def _apply_preflight(self, res: dict) -> None:
        """Apply collected preflight results on the main runner thread (safe for emit & state)."""
        if res.get("gen", 0) < self._preflight_gen:
            # A newer synchronous check already ran; only keep any freshly probed quotas.
            hres = res.get("hres")
            if hres:
                for hr in hres.get("host_results") or []:
                    q = hr.get("quota")
                    if isinstance(q, tuple) and q and q[0] == "error":
                        self.log(q[1])
                    elif isinstance(q, dict):
                        self._store_quota(hr["host"], q, hres["now"])
            return
        problems = res["problems"]
        scope = f"runner:{self.machine}"
        if problems:
            reason = "; ".join(problems)
            if not self.paused:
                self.log(f"paused: {reason}")
            self.paused = reason                    # paused even if telling the core fails
            if scope not in self._open_scopes:      # a restart in the same episode tells nothing new
                self.emit("core.paused", {"scope": scope, "reason": reason,
                                          "text": f"Runner {self.machine} paused: {reason}"})
                self._open_scopes.add(scope)
        elif not problems and (self.paused or scope in self._open_scopes):
            self.log("preflight passes again; resuming")
            self.paused = None
            self.emit("core.resumed", {"scope": scope})
            self._open_scopes.discard(scope)
        if not self.paused and res["hres"] is not None:
            self._apply_hosts(res["hres"])

    def _drain_preflight(self) -> None:
        """Apply any completed background preflight or quota results on the main thread."""
        with self._preflight_lock:
            res = self._preflight_result
            self._preflight_result = None
            qres = self._quota_results
            self._quota_results = {}
            report_due = self._quota_report_due
            self._quota_report_due = False
        if res is not None:
            self._apply_preflight(res)
        for host, (q, probed_now) in qres.items():
            if isinstance(q, tuple) and q and q[0] == "error":
                self.log(q[1])
            elif isinstance(q, dict):
                self._store_quota(host, q, probed_now)
        if report_due:
            self._last_heartbeat = None

    def wait_preflight(self, timeout: float = 5.0) -> None:
        """Wait for any in-flight background preflight/quota thread and apply its results."""
        for attr in ("_preflight_thread", "_quota_thread"):
            th = getattr(self, attr, None)
            if th is not None and th.is_alive():
                th.join(timeout)
        self._drain_preflight()

    def check_preflight(self, force: bool = False) -> None:
        self._drain_preflight()
        if not force and self._last_preflight and \
                ids.seconds_between(self.now, self._last_preflight) < self.preflight_s:
            return
        if not force and self._async_preflight:
            with self._preflight_lock:
                if self._preflight_busy:
                    return
                self._preflight_busy = True
            self._last_preflight = self.now
            plan = self._preflight_plan(self.now, include_quota=True, gen=self._preflight_gen)

            def go():
                try:
                    res = self._collect_preflight(plan)
                    with self._preflight_lock:
                        self._preflight_result = res
                except Exception as e:  # noqa: BLE001
                    self.log(f"background preflight failed: {type(e).__name__}: {e}")
                finally:
                    with self._preflight_lock:
                        self._preflight_busy = False
                    self.wake.set()

            th = threading.Thread(target=go, name="roci-preflight", daemon=True)
            self._preflight_thread = th
            th.start()
            return
        self._last_preflight = self.now
        self._preflight_gen += 1
        plan = self._preflight_plan(self.now, include_quota=not self._async_preflight, gen=self._preflight_gen)
        res = self._collect_preflight(plan)
        self._apply_preflight(res)
        if self._async_preflight and not self.paused and self.hosts is not None:
            self._trigger_quota_bg(force=False)

    def check_hosts(self) -> None:
        """Login and pinned model per agent host (hosts.py), at most once per tick. Each problem
        is one episode: one `core.paused` (scope `runner:<machine>:<host>` for a login,
        `…:<host>:model` for a model; the Telegram service turns it into one problem message),
        then one `core.resumed` when it is fixed. Jobs of blocked workers stay where they are."""
        if self._hosts_at == self.now:
            return
        hplan = self._hosts_plan(self.now, include_quota=not self._async_preflight)
        hres = self._collect_hosts(hplan)
        self._apply_hosts(hres)

    def _apply_hosts(self, hres: dict) -> None:
        self._hosts_at = hres["now"]
        blocked = dict(hres["cwd_blocked"])
        found = {}
        m = self.machine
        for hr in hres["host_results"]:
            host, name, fix = hr["host"], hr["name"], hr["fix"]
            scope = f"runner:{m}:{host}"
            login = hr["login"]
            quota = hr["quota"]
            if isinstance(quota, tuple) and quota and quota[0] == "error":
                self.log(quota[1])
            elif isinstance(quota, dict):
                self._store_quota(host, quota, hres["now"])
            if login is False or (login is None and self._is_open(scope)):
                found[scope] = self.host_down.get(scope) or (
                    f"{name} is logged out on {m}: its jobs wait (none is started or resumed). "
                    f"Run `{fix}` on {m}; they go on by themselves after the login. "
                    f"Jobs of other agents go on.")
                for wname in hr["workers"]:
                    blocked.setdefault(f"{wname}:{host}", f"waiting: {name} is logged out on {m} (run {fix})")
                continue
            if hr["model_check"] == "none":
                continue
            by_model = hr["by_model"]
            mscope = f"{scope}:model"
            # after a restart the models of an open episode are unknown: all of them count
            was = self._missing.get(host, set(by_model)) if self._is_open(mscope) else set()
            missing = []
            for model in sorted(by_model):
                gone = hr["models"].get(model)
                if gone is True or (gone is None and model in was):
                    missing.append(model)
            self._missing[host] = set(missing)
            if not missing:
                continue
            names = sorted(wname for model in missing for wname in by_model[model])
            found[mscope] = self.host_down.get(mscope) or (
                f"{name} on {m} cannot use {', '.join(missing)} (not in its model list): jobs of "
                f"{', '.join(names)} on {name} wait. Update {name} by hand or change the model in those "
                f"workers' args; they go on by themselves once the model is there.")
            for model in missing:
                for wname in by_model[model]:
                    blocked.setdefault(f"{wname}:{host}", f"waiting: {name} on {m} cannot use {model}")
        for w, why in blocked.items():
            if self.blocked.get(w) != why:
                self.log(f"{w}: {why}")
        self.blocked = blocked
        for scope, text in found.items():
            if scope in self.host_down:
                continue
            self.log(f"{scope}: {text}")
            if scope not in self._open_scopes:      # recorded only once the core has it
                self.emit("core.paused", {"scope": scope, "reason": text, "text": text})
                self._open_scopes.add(scope)
            self.host_down[scope] = text
        prefix = f"runner:{self.machine}:"
        for scope in sorted(set(self.host_down) | {s for s in self._open_scopes if s.startswith(prefix)}):
            if scope in found:
                continue
            self.log(f"{scope}: fixed; its jobs go on")
            self.emit("core.resumed", {"scope": scope})
            self.host_down.pop(scope, None)
            self._open_scopes.discard(scope)

    def _store_quota(self, host: str, q: dict, now: str) -> None:
        q = {**q, "agent": host}
        prev = self._agent_quotas.get(host) or {}
        if prev.get("cooldown_until") and prev["cooldown_until"] > now and not q.get("cooldown_until"):
            q = {**q, "cooldown_until": prev["cooldown_until"], "cooldown_reason": prev.get("cooldown_reason")}
        self._agent_quotas[host] = q

    def _probe_quota(self, host: str, login_check: str | None = None, force: bool = False) -> None:
        """The agent CLI's live limits (hosts.py; throttled there unless `force`), kept for the
        next heartbeat. A locally detected cooldown that is still active is kept."""
        if not hasattr(self.hosts, "quota"):
            return
        strat = login_check if login_check in H.HOSTS else host
        try:
            try:
                q = self.hosts.quota(strat, self.now, force=force)
            except TypeError:           # an older probe without `force`
                q = self.hosts.quota(strat, self.now)
        except Exception as e:  # noqa: BLE001 — a quota probe never blocks health checks
            self.log(f"{host}: quota probe failed: {type(e).__name__}: {e}")
            return
        if not isinstance(q, dict):
            return
        self._store_quota(host, q, self.now)

    def _quota_targets(self) -> list:
        if self.hosts is None or not hasattr(self.hosts, "quota"):
            return []
        hosts = set()
        for w in self._live_workers():
            hosts.update(self._worker_agents(w) if getattr(w, "agents", None) else ([w.host] if w.host in H.HOSTS else []))
        targets = []
        for host in sorted(hosts):
            if f"runner:{self.machine}:{host}" in self.host_down:
                continue
            agent = self._agent_def(host)
            login_check = agent.login_check if agent is not None else host
            targets.append((host, login_check if login_check in H.HOSTS else host))
        return targets

    def _trigger_quota_bg(self, *, force: bool = False, report_after: bool = False) -> None:
        targets = self._quota_targets()
        if not targets:
            return
        hosts_obj = self.hosts
        now = self.now
        with self._preflight_lock:
            if self._quota_busy:
                if report_after:
                    self._quota_report_due = True
                return
            self._quota_busy = True

        def go():
            got = {}
            try:
                for host, strat in targets:
                    try:
                        try:
                            q = hosts_obj.quota(strat, now, force=force)
                        except TypeError:
                            q = hosts_obj.quota(strat, now)
                    except Exception as e:  # noqa: BLE001
                        got[host] = (("error", f"{host}: quota probe failed: {type(e).__name__}: {e}"), now)
                        continue
                    if isinstance(q, dict):
                        got[host] = (q, now)
            finally:
                with self._preflight_lock:
                    self._quota_results.update(got)
                    if report_after:
                        self._quota_report_due = True
                    self._quota_busy = False
                self.wake.set()

        th = threading.Thread(target=go, name="roci-quota-probe", daemon=True)
        self._quota_thread = th
        th.start()

    def refresh_quotas(self) -> None:
        """Probe every agent a live worker runs on now (the board's Refresh), then report."""
        if self.hosts is None:
            return
        for host, strat in self._quota_targets():
            self._probe_quota(host, strat, force=True)

    def _is_open(self, scope: str) -> bool:
        return scope in self.host_down or scope in self._open_scopes

    def _preflight_ok(self, worker=None, agent: str | None = None) -> bool:
        """hc rule 9: a fresh preflight right before a start or a resume (of `worker` on its
        bound agent, or on `agent`)."""
        self.check_preflight(force=True)
        return not self.paused and self._why_blocked(worker, agent) is None

    def _wait_note(self, job: dict, text: str) -> None:
        if job.get("progress") != text:
            self.emit("job.progress", {"text": text}, job=job["id"])
            job["progress"] = text

    def _busy_by_worker(self) -> dict:
        busy: dict = {}
        canon = getattr(self.registry, "canonical", None) or (lambda n: n)
        for jid in self.held:
            j = self.client.get_job(jid)
            # a talk job (the owner's own words, one turn) never counts against a cap
            if j and j["state"] in JOB_HOLDS_LEASE and j.get("mode") != TALK:
                w = canon(j["worker"])
                busy[w] = busy.get(w, 0) + 1
        return busy

    def _capacity(self) -> dict:
        busy = self._busy_by_worker()
        return {w.name: max(self._worker_cap(w) - busy.get(w.name, 0), 0) for w in self._live_workers()}

    def _section(self, name: str) -> dict:
        sec = getattr(self.config, "section", None)
        try:
            v = sec(name) if callable(sec) else {}
        except Exception as e:  # noqa: BLE001 — a test double or odd config reads as empty
            self._log_once(f"config section {name}", f"config section {name} not read: {type(e).__name__}: {e}")
            return {}
        self._once.forget(f"config section {name}")
        return v if isinstance(v, dict) else {}

    def _maybe_probe(self) -> None:
        """Every `[status] interval_s` (default 300), run `[status] probe` (a script path relative
        to the config file) in the background; its JSON goes out with the capabilities."""
        cfg = self._section("status")
        probe = cfg.get("probe")
        if not isinstance(probe, str) or not probe or self._probe_busy:
            return
        every = cfg.get("interval_s") if isinstance(cfg.get("interval_s"), int) else 300
        if time.monotonic() - self._probe_at < every and self._probe_at:
            return
        base = os.path.dirname(getattr(self.config, "path", None) or ".")
        path = os.path.normpath(os.path.join(base, os.path.expanduser(probe)))
        self._probe_busy, self._probe_at = True, time.monotonic()

        def go():
            try:
                r = subprocess.run([sys.executable, path], capture_output=True, text=True, timeout=240,
                                   stdin=subprocess.DEVNULL)
                d = json.loads(r.stdout) if r.returncode == 0 else None
                if isinstance(d, dict):
                    self._probe = d
                else:
                    self.log(f"status probe exit {r.returncode}: {(r.stderr or '')[-300:]}")
            except Exception as e:  # noqa: BLE001 — a failed probe never stops the runner
                self.log(f"status probe failed: {type(e).__name__}: {e}")
            finally:
                self._probe_busy = False
        threading.Thread(target=go, name="status-probe", daemon=True).start()

    def _capabilities(self, busy: dict | None = None) -> dict:
        """Live capability matrix for this machine: workers (cap, busy, free, live agents, blocked)
        and agent health, sent on lease and heartbeat."""
        busy = busy if busy is not None else self._busy_by_worker()
        workers_map = {}
        agents_seen: dict = {}
        for w in self._live_workers():
            cap = self._worker_cap(w)
            b = busy.get(w.name, 0)
            allowed = self._worker_agents(w)
            ok_agents = [] if w.name in self.blocked else [a for a in allowed if f"{w.name}:{a}" not in self.blocked]
            blk = {}
            if w.name in self.blocked:
                blk["worker"] = self.blocked[w.name]
            for a in allowed:
                if f"{w.name}:{a}" in self.blocked:
                    blk[a] = self.blocked[f"{w.name}:{a}"]
                agents_seen.setdefault(a, {"logged_in": f"runner:{self.machine}:{a}" not in self.host_down})
            workers_map[w.name] = {
                "cap": cap,
                "busy": b,
                "free": 0 if w.name in self.blocked else max(cap - b, 0),
                "agents": ok_agents,
                "blocked": blk,
            }
        pri = machine_priority(self.config, self.machine) if self.config is not None else (
            0 if self.machine == self.default_machine else 10)
        accts = machine_accounts(self.config, self.machine) if self.config is not None else {}
        return {"machine": self.machine, "runner": self.runner_id, "priority": pri,
                "paused": bool(self.paused), "workers": workers_map, "agents": agents_seen,
                "accounts": accts, "quotas": dict(self._agent_quotas),
                **({"status": self._probe} if self._probe else {})}

    def _lease(self, reclaim=()) -> None:
        startable = [] if self.paused else self._startable_workers()
        workers = [w.name for w in startable]
        if not workers and not reclaim:
            return
        kw = {}
        agents = self._lease_agents(startable)
        if agents:
            kw["agents"] = agents
        busy = self._busy_by_worker()
        cap = {w.name: max(self._worker_cap(w) - busy.get(w.name, 0), 0) for w in self._live_workers()}
        caps = self._capabilities(busy)
        # `talk`: this runner runs talk jobs (an older one would start the worker's kickoff)
        try:
            jobs = self.client.lease(runner=self.runner_id, machine=self.machine, workers=workers,
                                     capacity=cap, reclaim=list(reclaim), now=self.now,
                                     talk=True, capabilities=caps, **kw)
        except TypeError:
            jobs = self.client.lease(runner=self.runner_id, machine=self.machine, workers=workers,
                                     capacity=cap, reclaim=list(reclaim), now=self.now,
                                     talk=True, **kw)
        for j in jobs:
            h = self.held.setdefault(j["id"], _Held())
            if j.get("token"):
                h.token = j["token"]
            if j["state"] == "leased" and not self.paused:
                self.start_job(j)

    def _heartbeat(self, force: bool = False) -> None:
        if not force and self._last_heartbeat and \
                ids.seconds_between(self.now, self._last_heartbeat) < self.heartbeat_s:
            return
        self._last_heartbeat = self.now
        caps = self._capabilities()
        # also with no job held: the core's runner watch counts this as the runner being alive
        try:
            resp = self.client.heartbeat(runner=self.runner_id, machine=self.machine, jobs=list(self.held),
                                         now=self.now, capabilities=caps)
        except TypeError:
            resp = self.client.heartbeat(runner=self.runner_id, machine=self.machine, jobs=list(self.held),
                                         now=self.now)
        ask = resp.get("quota_refresh") if isinstance(resp, dict) else None
        if isinstance(ask, str) and ask > (self._quota_refresh_seen or ""):
            # the board asked for fresh limits: probe now and report at once
            self._quota_refresh_seen = ask
            if self._async_preflight:
                self._trigger_quota_bg(force=True, report_after=True)
            else:
                self.refresh_quotas()
                self._last_heartbeat = None
                self._heartbeat()
            return
        self._run_adapter_ticks()

    def _run_adapter_ticks(self) -> None:
        """Best-effort periodic hook on packs/adapters (e.g., draining offline sync queues)."""
        seen_cls = set()
        for w in self._live_workers():
            try:
                ad = self.adapter(w)
            except Exception as e:  # noqa: BLE001
                self._log_once(f"adapter of {w.name}", f"{w.name}: adapter not loaded: {type(e).__name__}: {e}")
                continue
            self._once.forget(f"adapter of {w.name}")
            cls = type(ad)
            if cls in seen_cls:
                continue
            seen_cls.add(cls)
            fn = getattr(ad, "on_tick", None)
            if callable(fn):
                try:
                    fn(self._ctx())
                except Exception as e:  # noqa: BLE001
                    self.log(f"{w.name}: on_tick failed: {type(e).__name__}: {e}")

    def _note_not_live(self) -> None:
        for j in self.client.list_jobs(state="ready"):
            w = self.registry.worker(j["worker"])
            if w is None or not self._mine(j):
                continue
            why = self._why_blocked(w, self._job_agent(j))
            if w.live and why:
                self._wait_note(j, why)
                continue
            if w.live:
                continue
            if j.get("progress") != "worker not live":
                self.emit("job.progress", {"text": "worker not live"}, job=j["id"],
                          key=f"{j['id']}:a{j['attempt']}:notlive")

    # --- the core watch ---------------------------------------------------------------

    def watch_core(self) -> None:
        """One message when the core API has not answered for `core_down_s` (the runner talks to
        Telegram itself: the core cannot), one when it answers again. Runs on every loop pass."""
        since = getattr(self.client, "fail_since", None)
        now = self.clock()
        if self._tell_try and ids.seconds_between(now, self._tell_try) < TELL_RETRY_S:
            return
        if not since and not self._core_alert:
            self._logged = set()                    # the episode (if any) is over
        if since and self._core_alert != since and ids.seconds_between(now, since) >= self.core_down_s:
            mins = int(ids.seconds_between(now, since) // 60)
            # from another machine the core may be fine and only the way to it broken
            if self._say("down", f"The runner on {self.machine} cannot reach Roci's core "
                         f"({self.api_url}) for {mins} minutes (since {since}). Agent sessions keep "
                         f"running in their terminals; nothing new starts there and nothing reaches "
                         f"you through Roci from them until it can. Check that roci-core runs and "
                         f"that this machine reaches it.", now):
                self._core_alert = since
        elif not since and self._core_alert:
            if self._say("back", f"The runner on {self.machine} reaches Roci's core again.", now):
                self._core_alert = None
                self._logged = set()

    def _say(self, kind: str, text: str, now: str) -> bool:
        """Log once per episode and kind; send through `tell` (False or an error: try again
        after TELL_RETRY_S). A missing token is logged once per episode, not on every try."""
        if kind not in self._logged:
            self._logged.add(kind)
            self.log(f"core watch: {text}")
        if self.tell is None:
            return True
        try:
            ok = bool(self.tell(text))
        except NoToken as e:
            if "token" not in self._logged:
                self._logged.add("token")
                self.log(f"core watch: not sent: {e}")
            ok = False
        except Exception as e:  # noqa: BLE001 — the tell's own error text is scrubbed by it
            self.log(f"core watch: Telegram send failed: {type(e).__name__}: {scrub(str(e), self._secrets())}")
            ok = False
        self._tell_try = None if ok else now
        return ok

    # --- starting a job ------------------------------------------------------------

    def _space(self, goal: dict, worker) -> tuple:
        pack = self.registry.pack(goal.get("pack") or worker.pack)
        pname = pack.name if pack else (goal.get("pack") or worker.pack or "")
        by_in = pack.input_space(goal.get("inputs")) if pack is not None and hasattr(pack, "input_space") else None
        if by_in and not is_own_space(goal.get("space")):
            return by_in, pname
        policy = pack.space_policy(goal.get("kind")) if pack else "shared"
        return naming.space_id(goal, policy, pname), pname

    def _space_name(self, space: str, goal: dict, pack: str) -> str:
        own = instance.space("")
        if space.startswith(own + "-s-") and len(space) > len(own) + 3:
            return f"{instance.display()} · {space[len(own) + 3:]}"
        m = re.fullmatch(re.escape(own) + r"-g(\d+)", space)
        if m:
            owner_gid = f"G-{m.group(1)}"
            owner = goal if owner_gid == goal.get("id") else {}
            if not owner:
                try:
                    owner = self.client.get_goal(owner_gid) or {}
                except Exception as e:  # noqa: BLE001 — naming never blocks
                    self.log(f"group {space}: {owner_gid} not read: {type(e).__name__}: {e}")
                    owner = {}
            if owner.get("id"):
                p = self.registry.pack(owner.get("pack") or pack)
                by_in = p.input_space(owner.get("inputs")) if p is not None and hasattr(p, "input_space") else None
                if by_in and by_in.startswith(own + "-s-"):
                    return f"{instance.display()} · {by_in[len(own) + 3:]}"
                return " ".join(f"{owner['id']} {owner.get('title') or ''}".split())[:40]
            return ""
        if space.startswith(own + "-") and space != instance.space(pack):
            return f"{instance.display()} · {space[len(own) + 1:]}"   # a work-type group: "Roci · builds"
        return f"{own} {pack}"

    def _group(self, backend, space: str, name: str) -> None:
        """Name the window's space (hc rule 10), after the start and in the background: the
        window makes a space only when it sees the first terminal with its label, so a space not
        there yet is asked again every `name_every_s` until `name_wait_s`. Any other answer ends
        it. A space this runner named (or is naming) is not named again when a later job joins
        it, so its name stays. Never blocks or fails a start."""
        key = (backend.name, space)
        if not space or not name or key in self._named:
            return
        self._named.add(key)
        try:
            self.spawn(lambda: self._name_loop(backend, space, name, key))
        except Exception as e:  # noqa: BLE001
            self._named.discard(key)
            self.log(f"group {space}: {type(e).__name__}: {e}")

    def _name_loop(self, backend, space: str, name: str, key) -> None:
        deadline = self.mono() + self.name_wait_s
        while True:
            try:
                ok = backend.group(space, name)
            except Exception as e:  # noqa: BLE001 — naming never blocks a start
                self.log(f"group {space}: {type(e).__name__}: {e}")
                return
            if ok is not False:          # named, or an error the backend logged: stop
                return
            if self.mono() >= deadline:
                # not there yet: a later job in this space may try again
                self._named.discard(key)
                self.log(f"group {space}: the window has no such space after {self.name_wait_s:g} s; "
                         "it keeps its own name")
                return
            self.sleep(self.name_every_s)

    def _repair_tab_titles(self, jobs: dict) -> None:
        """At startup, update existing ticket tabs that still show the old generated name."""
        for backend in self.backends.values():
            if type(backend).rename_tab is SessionBackend.rename_tab:
                continue
            try:
                terminals = backend.list_info(instance.selector())
            except BackendError as e:
                self.log(f"{backend.name}: existing tab titles not checked: {e}")
                continue
            for info in terminals:
                jid = info.labels.get("roci.job")
                job = jobs.get(jid)
                if not info.alive or not job or job["state"] in ("cancelled", "cleaned"):
                    continue
                if not instance.owns(info.labels) or info.labels.get("roci.goal") != job["goal"]:
                    continue
                old = naming.ticket_tab_text(job, info.labels.get("roci.worker") or job["worker"])
                if old:
                    ref = SessionRef(backend.name, self.machine, info.name, info.address)
                    self._name_tab(backend, ref, jid, naming.tab_title(job["goal"], old),
                                   previous_title=naming.tab_title(old))

    def _root(self, gid: str, cache: dict | None = None) -> str:
        """The goal at the top of `gid`'s parent chain (a ticket an mc goal filed -> that mc goal)."""
        cache = {} if cache is None else cache
        seen, cur = [], gid
        while cur and cur not in cache and cur not in seen and len(seen) < 10:
            seen.append(cur)
            try:
                g = self.client.get_goal(cur) or {}
            except Exception as e:  # noqa: BLE001 — placement only
                self.log(f"tab placement: {cur} not read: {type(e).__name__}: {e}")
                g = {}
            cur = g.get("parent") or None
        root = cache.get(cur) if cur in cache else (seen[-1] if seen else gid)
        for s in seen:
            cache[s] = root
        return root

    def _place_tab(self, backend, ref, jid: str, gid: str) -> None:
        """Move the job's tab right after the last tab of its goal family (same root goal), so
        an mc goal and the builds it handed off sit side by side. Tab ids are terminal names
        (`g<n>-…`). Never raises."""
        if type(backend).place_tab is SessionBackend.place_tab:
            return
        cache: dict = {}
        root = self._root(gid, cache)

        def family(tab_id: str) -> bool:
            m = re.match(r"g(\d+)-", tab_id or "")
            return bool(m) and self._root(f"G-{m.group(1)}", cache) == root
        try:
            backend.place_tab(ref, jid, family)
        except Exception as e:  # noqa: BLE001
            self.log(f"{jid}: tab not placed: {type(e).__name__}: {e}")

    def _name_tab(self, backend, ref, jid: str, title: str, gid: str | None = None, *,
                  previous_title: str | None = None) -> None:
        """Name the job's tab in the background: the window lists a tab only after it sees the
        terminal, so a refusal is asked again every `name_every_s` until `name_wait_s`. Then
        place it beside its goal family (`_place_tab`). Never blocks or fails a start."""
        if not title or type(backend).rename_tab is SessionBackend.rename_tab:
            return

        def loop():
            deadline = self.mono() + self.name_wait_s
            while True:
                try:
                    backend.rename_tab(ref, jid, title, previous_title=previous_title)
                    if gid:
                        self._place_tab(backend, ref, jid, gid)
                    return
                except BackendError as e:
                    if self.mono() >= deadline:
                        self.log(f"{jid}: tab not named after {self.name_wait_s:g} s: {e}")
                        return
                except Exception as e:  # noqa: BLE001 — naming never blocks a start
                    self.log(f"{jid}: tab not named: {type(e).__name__}: {e}")
                    return
                self.sleep(self.name_every_s)
        try:
            self.spawn(loop)
        except Exception as e:  # noqa: BLE001
            self.log(f"{jid}: tab not named: {type(e).__name__}: {e}")

    def _state_cwd(self, cwd: str | None) -> str | None:
        """`{state_dir}` in a worker's cwd is this instance's state dir, so a scratch folder of a
        core-pack worker never lands in another instance's state."""
        return cwd.replace("{state_dir}", self.state_dir) if cwd else cwd

    def _cwd(self, worker, job, goal, run_dir) -> str:
        if not worker.cwd:
            return run_dir
        return os.path.expanduser(render_text(self._state_cwd(worker.cwd), job, goal))

    def _locate(self, backend, s: dict, jid: str) -> tuple:
        """`(ref, info)` of a session's terminal. A terminal of another job at the recorded address
        (hc reused it) or under the name is not ours: then the job's own one is looked up by name,
        else the result is GONE. `ref` has the address the terminal has now: the recorded one is old
        when its `session.resumed` was not stored, and a stop there would miss it."""
        name, addr = s.get("terminal_name") or "", s.get("terminal_address") or ""
        ref = SessionRef(backend.name, self.machine, name, addr)
        info = backend.info(ref)
        if info.exists and info.labels.get("roci.job") not in (None, jid) and addr and name:
            ref = SessionRef(backend.name, self.machine, name)
            info = backend.info(ref)
        if info.exists and info.labels.get("roci.job") not in (None, jid):
            return ref, GONE
        if info.exists and info.address and info.address != ref.terminal_address:
            ref = SessionRef(backend.name, self.machine, name, info.address)    # found by name
        return ref, info

    def _drop_live_row(self, backend_name: str, name: str | None = None, address: str | None = None) -> None:
        rows = self._live_rows.get(backend_name)
        if not rows:
            return
        self._live_rows[backend_name] = [
            i for i in rows
            if not ((name and i.name == name) or (address and i.address == address))
        ]

    def _close_session(self, s: dict, reason: str, found: tuple | None = None) -> None:
        """`found`: the `(ref, info)` of its terminal when the caller has just read it."""
        backend = self.backends.get(s.get("backend"))
        if backend is not None and s.get("machine") in (None, self.machine):
            try:
                ref, info = found or self._locate(backend, s, s.get("job") or "")
                if info.exists:
                    backend.stop(ref)
                    self._drop_live_row(backend.name, info.name, info.address)
            except BackendError as e:
                self.log(f"close {s['id']}: {e}")
                if e.kind == "refused":
                    return
        self.emit("session.closed", {"session": s["id"], "reason": reason}, job=s.get("job"),
                  key=f"{s['id']}:closed")

    def start_job(self, job: dict) -> None:
        jid, att = job["id"], int(job.get("attempt") or 1)
        worker = self._job_worker(job)
        if worker is None or not worker.live or worker.backend not in self.backends:
            self.log(f"{jid}: worker {job['worker']} cannot start here")
            return
        for s in self.client.sessions(jid):
            if int(s.get("attempt") or 1) != att:
                self._close_session(s, "retry")
            else:           # started before a crash: finish the record, never start twice
                self.emit("job.started", {"session": s["id"]}, job=jid, key=f"{jid}:a{att}:started")
                return
        if not self._preflight_ok(worker):
            why = self._why_blocked(worker)
            if why:
                self._wait_note(job, why)
            return
        goal = self.client.get_goal(job["goal"]) or {"id": job["goal"], "title": "", "kind": None}
        if job.get("mode") == "cleanup":
            return self._start_cleanup(job, worker, goal)
        if job.get("mode") == TALK:
            return self.talking.start_talk(job, worker, goal)
        try:
            ad = self.adapter(worker)
            before = getattr(ad, "before_start", None)
            if callable(before):
                before(job, worker, self._ctx())
            text = ad.kickoff(job, worker)
            cwd_fn = getattr(ad, "session_cwd", None)
            ad_cwd = cwd_fn(job, worker) if callable(cwd_fn) else None
            args_fn = getattr(ad, "extra_args", None)
            ad_args = list(args_fn(job, worker, self._agent_def(worker.host)) or []) if callable(args_fn) else []
            prior = self._session_to_continue(job, worker, ad)
            if prior == "wait":
                return          # stays leased: the earlier session is still at work; started on a later tick
            if prior:
                for s in prior["open"]:
                    self._close_session(s, f"continued by {jid}")
                self._start_session(job, worker, goal, text, resume_id=prior["id"],
                                    cwd=prior.get("cwd") or ad_cwd or None, extra_args=ad_args or None)
                self.emit("job.progress", {"text": f"Continues the agent session of {prior['job']} "
                                                   f"(goal {prior['goal']}) instead of a new one."},
                          job=jid, key=f"{jid}:a{att}:continues")
                return
            self._start_session(job, worker, goal, text, cwd=ad_cwd or None, extra_args=ad_args or None)
        except Exception as e:  # noqa: BLE001 — a bad adapter or template loses the job, not the runner
            self._lost(job, f"start: {type(e).__name__}: {e}"[:300], key_part="start")

    CONTINUE_WAIT_S = 15 * 60       # how long a new job waits for the session it continues to come to rest

    def _session_to_continue(self, job, worker, adapter):
        """A worker with `continue_session = true` continues the newest earlier agent session of the
        same worker and agent on this machine instead of opening a new one, so a follow-up run of a
        goal keeps everything the earlier run learned. The goals searched, in order: the adapter's
        `continue_goals(job, worker, ctx)` when it has one, else the job's own goal. Returns None
        (start fresh), "wait" (that session is still working: try again later, at most
        CONTINUE_WAIT_S) or {"id", "cwd", "job", "goal", "open"} where "open" lists its open
        session rows, to close before the resume (one agent session never runs in two terminals)."""
        if (getattr(worker, "raw", None) or {}).get("continue_session") is not True:
            return None
        agent = self._agent_def(worker.host)
        if agent is None:
            return None
        jid = job["id"]
        goals = [job["goal"]]
        fn = getattr(adapter, "continue_goals", None)
        if callable(fn):
            try:
                goals = [g for g in (fn(job, worker, self._ctx()) or []) if isinstance(g, str) and g] or goals
            except Exception as e:  # noqa: BLE001 — a bad adapter only costs the continuation
                self.log(f"{jid}: continue_goals: {type(e).__name__}: {e}")
        for gid in goals:
            for e in reversed(self.client.events(goal=gid, type="session.started", all_pages=True)):
                b = e.get("body") or {}
                pj, rid = e.get("job") or b.get("job"), b.get("agent_session")
                if b.get("_rejected") or not pj or pj == jid or not naming.resumable(agent, rid):
                    continue
                if b.get("agent_host") != worker.host or b.get("machine") not in (None, self.machine):
                    continue
                if ((b.get("labels") or {}).get("roci.worker") or worker.name) != worker.name:
                    continue
                pjob = self.client.get_job(pj) or {}
                if pjob.get("state") in ("ready", "leased", "running", "waiting") or pjob.get("mode") == "cleanup":
                    continue
                open_rows = [s for s in self.client.sessions(pj) if s.get("agent_session") == rid]
                if any(s.get("status") == "working" for s in open_rows):
                    first = self._continue_wait.setdefault(jid, self.now)
                    if ids.seconds_between(self.now, first) < self.CONTINUE_WAIT_S:
                        return "wait"
                    self.log(f"{jid}: {pj}'s session still works after {self.CONTINUE_WAIT_S}s: a new session")
                    return None
                self._continue_wait.pop(jid, None)
                return {"id": rid, "cwd": b.get("cwd"), "job": pj, "goal": gid, "open": open_rows}
        return None

    def _start_session(self, job, worker, goal, first_message: str, *, resume_id: str | None = None,
                       cwd: str | None = None, extra_args: list | None = None) -> dict:
        """Start the job's terminal. `resume_id`: resume that agent session instead of a new one
        (a talk job; `first_message` is then empty), in `cwd` when given."""
        jid, att = job["id"], int(job.get("attempt") or 1)
        backend = self.backends[worker.backend]
        space, pack = self._space(goal, worker)
        name = naming.session_name(goal["id"], worker.name, jid, att)
        agent = self._agent_def(worker.host)
        if agent is None and worker.host not in (None, "", "none"):
            raise ValueError(f"no loaded pack defines agent {worker.host!r}")
        tab = name
        if job.get("mode") == TALK:
            # a talk job sits in the goal's work-type space (its own only for a per_goal kind)
            space = talk_plan.own_space(goal, self.registry)
            tab = self.talking.talk_tab(job, goal, agent)
        labels = naming.worker_labels(goal=goal["id"], job=jid, worker=worker.name, pack=pack,
                                      space=space, tab=tab)
        run_dir = os.path.join(self.state_dir, "results", jid)
        os.makedirs(run_dir, exist_ok=True)
        cwd = os.path.expanduser(cwd) if cwd else self._cwd(worker, job, goal, run_dir)
        title = naming.session_title(jid, goal.get("title") or "")
        w_args = list(worker.args) + list(extra_args or [])
        if resume_id:
            agent_session = resume_id
            argv = naming.agent_argv(agent, w_args, resume_id=resume_id)
        else:
            agent_session = self.new_uuid() if agent is not None and agent.session == "assign" else None
            argv = naming.agent_argv(agent, w_args, session_id=agent_session, title=title,
                                     headless=backend.name in ONE_SHOT_BACKENDS)
        stale = backend.info(SessionRef(backend.name, self.machine, name))
        if stale.exists and stale.labels.get("roci.job") == jid and ours(stale.labels):
            backend.stop(SessionRef(backend.name, self.machine, name, stale.address))
        self._close_superseded_terminals(backend, job, goal, name=name, resume_id=resume_id)
        prompt_flag = "" if (backend.name in ONE_SHOT_BACKENDS or agent is None) else agent.prompt_flag
        ref = backend.start(SessionSpec(name=name, cwd=cwd, argv=argv, first_message=first_message,
                                        prompt_flag=prompt_flag, labels=labels, env=self._env(jid),
                                        space=space, tab=tab, keep=True))
        self._group(backend, space, self._space_name(space, goal, pack))
        tab_title = naming.job_tab_title(goal["id"], job, worker.name, str(goal.get("title") or ""))
        self._name_tab(backend, ref, jid, tab_title, goal["id"])
        ev = self.emit("session.started", {
            "job": jid, "attempt": att, "machine": self.machine, "backend": backend.name,
            "terminal_name": ref.terminal_name, "terminal_address": ref.terminal_address,
            "labels": labels, "space": space, "agent_host": worker.host,
            "agent_session": agent_session, "title": title, "cwd": cwd, "run_dir": run_dir,
            "status": "starting", "turn": 0}, job=jid, key=f"{jid}:a{att}:session")
        sid = ev["body"]["session"]
        self.emit("job.started", {"session": sid}, job=jid, key=f"{jid}:a{att}:started")
        # grace: a just-started agent shows itself only after a while (never resume into it)
        mem = recovery.Memory(start_since=self.now)
        if job.get("mode") == TALK:
            mem.talk_since = self.now
            mem.talk_wait_first = bool(first_message)
        self.mem[(jid, att)] = mem
        if sid and not resume_id:
            self._look_up(job, sid, agent, cwd, first_message)
        self.log(f"{jid}: started {ref.terminal_name} ({backend.name})"
                 + (f", resuming {agent.shown} session {resume_id[:8]}" if resume_id and agent else ""))
        return ev

    def _close_superseded_terminals(self, backend, job: dict, goal: dict, *, name: str,
                                    resume_id: str | None = None) -> None:
        """Close open terminals on this goal that would lock or race the new session: an older
        attempt of the same job, a lost/failed job's lingering terminal, or any non-active job
        still holding the agent session id being resumed."""
        if backend.name in ONE_SHOT_BACKENDS:
            return
        jid, gid = job["id"], goal["id"]
        try:
            rows = backend.list_info(instance.selector())
        except BackendError as e:
            self.log(f"{jid}: list before start failed: {e}")
            return
        for info in rows:
            if not ours(info.labels) or info.labels.get("roci.goal") != gid:
                continue
            other_jid = info.labels.get("roci.job")
            if not other_jid or info.name == name:
                continue
            if other_jid == jid:
                other_state = "retry"
                sessions = self.client.sessions(jid)
            else:
                other_job = self.client.get_job(other_jid)
                if other_job is None or other_job.get("state") in JOB_ACTIVE:
                    continue
                other_state = other_job.get("state") or ""
                sessions = self.client.sessions(other_jid)
                holds_resume = bool(resume_id) and any(s.get("agent_session") == resume_id for s in sessions)
                if other_state not in ("lost", "failed") and not holds_resume:
                    continue
            ref = SessionRef(backend.name, self.machine, info.name, info.address)
            try:
                backend.stop(ref)
            except BackendError as e:
                self.log(f"{jid}: could not close superseded {info.name}: {e}")
                continue
            for s in sessions:
                if s.get("terminal_name") == info.name or s.get("terminal_address") == info.address:
                    self.emit("session.closed", {"session": s["id"], "reason": f"superseded by {jid}"},
                              job=other_jid, key=f"{s['id']}:closed")
            self._finished.discard(other_jid)
            self.log(f"{jid}: closed superseded terminal {info.name} ({other_jid}, {other_state})")

    def _lost(self, job: dict, reason: str, key_part: str) -> None:
        att = int(job.get("attempt") or 1)
        reason = scrub(reason, self._secrets())
        self.log(f"{job['id']}: lost: {reason}")
        self.emit("job.lost", {"reason": reason}, job=job["id"], key=f"{job['id']}:a{att}:lost:{key_part}")
        self.held.pop(job["id"], None)

    # --- agent session ids an agent names itself (session_ids.py) ---------------------

    def _look_up(self, job, sid: str, agent, cwd: str, first_message: str, *, since: str | None = None) -> None:
        """After a start or a fresh resume of an agent with `session = "lookup"`: find the id it
        gave its session. With a first message: each tick for LOOKUP_S, matched on that message.
        With none (a talk session opened at rest): Codex writes no row until someone types, so it is
        asked at most every PROMPTLESS_EVERY_S, only once the session's turn moved past its first
        at-rest turn after the start (a fresh promptless Codex is `idle` at turn 1 untouched),
        while the session is open and has no id, with no time limit (`_tend_lookup`). A resume by id
        keeps the id it resumed and needs none."""
        if agent is None or not self.session_ids.can_look_up(agent):
            return
        self._lookups[sid] = {"job": job["id"], "goal": job.get("goal"), "agent": agent, "cwd": cwd,
                              "first": first_message, "since": since or self.now,
                              "start_turn": None, "next": None}
        self._tend_lookup(sid)

    def _held_agent_sessions(self, but: str) -> set:
        """Agent session ids other Roci sessions hold (from the events that set them)."""
        held = set()
        for t in ("session.started", "session.resumed", "session.agent_session"):
            for e in self.client.events(type=t, all_pages=True):
                b = e.get("body") or {}
                if b.get("_rejected") or b.get("session") == but:
                    continue
                if isinstance(b.get("agent_session"), str) and b["agent_session"]:
                    held.add(b["agent_session"])
        return held

    def _tend_lookups(self) -> None:
        for sid in sorted(self._lookups):
            try:
                self._tend_lookup(sid)
            except (BackendError, ClientError) as e:
                self.log(f"{sid}: session id lookup: {e}")

    def _lookup_session(self, lk: dict, sid: str):
        return next((x for x in self.client.sessions(lk["job"]) if x.get("id") == sid), None)

    def _tend_lookup(self, sid: str) -> None:
        lk = self._lookups.get(sid)
        if lk is None:
            return
        promptless = not lk["first"]
        if promptless:
            if lk["start_turn"] is None:
                # the base: the first at-rest turn after the start (read each tick until seen)
                row = self._lookup_session(lk, sid)
                if row is None or row.get("agent_session"):
                    self._lookups.pop(sid, None)
                    return
                if row.get("status") in recovery.AT_REST:
                    lk["start_turn"] = int(row.get("turn") or 0)
                return
            if lk["next"] and ids.seconds_between(self.now, lk["next"]) < 0:
                return
            lk["next"] = ids.add_seconds(self.now, PROMPTLESS_EVERY_S)
            row = self._lookup_session(lk, sid)
            if row is None or row.get("agent_session"):
                self._lookups.pop(sid, None)        # closed, or it has an id: nothing to find
                return
            if int(row.get("turn") or 0) <= lk["start_turn"]:
                return                              # nobody typed yet: Codex has no row for it
            if any(o is not lk and not o["first"] and o["cwd"] == lk["cwd"] for o in self._lookups.values()):
                return                              # two such sessions in one folder: cannot tell them apart
        found = None
        try:
            others = {o["first"] for o in self._lookups.values() if o is not lk and o["first"]}
            rows = self.session_ids.matches(lk["agent"], cwd=lk["cwd"], started=lk["since"],
                                            first_message=lk["first"], exclude_first=others)
            # the ids other sessions hold are read only when there is a match to check
            found = pick(rows, self._held_agent_sessions(sid)) if rows else None
        except Exception as e:  # noqa: BLE001 — a lookup never stops the runner
            self.log(f"{lk['job']}: session id lookup failed: {type(e).__name__}: {e}")
        if found:
            ev = self.emit("session.agent_session", {"session": sid, "agent_session": found},
                           job=lk["job"], key=f"{sid}:agent_session:{found}")
            self._lookups.pop(sid, None)
            why = (ev.get("body") or {}).get("_rejected")
            self.log(f"{lk['job']}: {lk['agent'].shown} session id of {sid}: "
                     + (f"not recorded: {why}" if why else found))
            return
        if not promptless and ids.seconds_between(self.now, lk["since"]) >= LOOKUP_S:
            self._lookups.pop(sid, None)
            self.log(f"{lk['job']}: no single {lk['agent'].shown} session id found for {sid} after "
                     f"{LOOKUP_S // 60} minutes; a lost terminal restarts fresh")

    def _seed_lookups(self) -> None:
        """After a restart: open talk sessions of a lookup agent with no id are looked up again
        (promptless; their start time from `session.started`)."""
        for j in self.client.list_jobs():
            if j.get("mode") != TALK or j.get("state") in ("cancelled", "cleaned") or not self._mine(j):
                continue
            for srow in self.client.sessions(j["id"])[-1:]:
                agent = self._agent_def(srow.get("agent_host"))
                if srow.get("agent_session") or agent is None or not self.session_ids.can_look_up(agent) \
                        or srow.get("machine") not in (None, self.machine) or srow["id"] in self._lookups:
                    continue
                ev = next((e for e in self.client.events(goal=j["goal"], type="session.started", all_pages=True)
                           if (e.get("body") or {}).get("session") == srow["id"]), None)
                self._look_up(j, srow["id"], agent, srow.get("cwd") or "", "",
                              since=(ev or {}).get("ts") or self.now)

    # --- cleanup jobs --------------------------------------------------------------

    def _cleanup_targets(self, job: dict) -> list:
        given = (job.get("inputs") or {}).get("jobs")
        if isinstance(given, list):
            return [j for j in given if isinstance(j, str) and j != job["id"]]
        return [j["id"] for j in self.client.list_jobs()
                if j.get("goal") == job["goal"] and j["id"] != job["id"]
                and j.get("mode") != "cleanup" and j["state"] in JOB_CLEANABLE]

    def _start_cleanup(self, job, worker, goal) -> None:
        jid, att = job["id"], int(job.get("attempt") or 1)
        try:
            text = self.adapter(worker).cleanup_text(job)
        except TemplateError as e:
            return self._lost(job, f"cleanup text: {e}"[:300], key_part="start")
        if text.strip():
            try:
                self._start_session(job, worker, goal, text)
            except (BackendError, ValueError, OSError) as e:
                self._lost(job, f"start: {e}"[:300], key_part="start")
            return
        self.emit("job.started", {"session": None}, job=jid, key=f"{jid}:a{att}:started")
        n = self._clean_targets(job)
        self.emit("job.result", {"verdict": "ok", "summary": f"Closed the sessions of {n} jobs."},
                  job=jid, key=f"{jid}:a{att}:result")
        self._finish_cleanup(job)

    def _clean_targets(self, job) -> int:
        n = 0
        for t in self._cleanup_targets(job):
            tj = self.client.get_job(t)
            if tj is None or tj["state"] not in JOB_CLEANABLE:
                continue
            for s in self.client.sessions(t):
                self._close_session(s, "cleanup")
            self.emit("job.cleaned", {}, job=t, key=f"{t}:cleaned")
            n += 1
        return n

    def _finish_cleanup(self, job) -> None:
        for s in self.client.sessions(job["id"]):
            self._close_session(s, "cleanup done")
        self.emit("job.cleaned", {}, job=job["id"], key=f"{job['id']}:cleaned")
        self.held.pop(job["id"], None)

    # --- watching a job --------------------------------------------------------------

    def memory(self, job: dict, s: dict, prev_status: str | None = None) -> recovery.Memory:
        k = (job["id"], int(job.get("attempt") or 1))
        if k not in self.mem:
            resumed = [e for e in self.client.events(goal=job["goal"], type="session.resumed", all_pages=True)
                       if (e.get("body") or {}).get("session") == s["id"]
                       and (e.get("body") or {}).get("reason") != "context_limit"]
            # after a restart nothing is known about the turns already seen: a completed turn
            # counts as new (§ 11), while turn 0 (never completed a turn) stays at 0 so it never
            # triggers a spurious nudge
            turn = max(0, int(s.get("turn") or 0) - 1)
            # block episodes go on from the questions already asked (their keys stay unique), and
            # a block already recorded before the restart was already asked about; an open
            # "idle without a result" question is seeded so working again withdraws it
            qs = self.client.questions(job["id"])
            blocks = [q for q in qs if "blocked" in (q.get("tags") or [])]
            open_idle = any(
                q.get("state") == "open"
                and "recovery" in (q.get("tags") or [])
                and "idle without a result" in (q.get("text") or "")
                for q in qs
            )
            tries = [e for e in self.client.events(goal=job["goal"], type="job.progress", all_pages=True)
                     if str(e.get("key") or "").startswith(_continue_key(job["id"], k[1]))]
            m = recovery.Memory(resumes=len(resumed), start_turn=turn, input_turn=turn,
                                nudges=1 if open_idle else 0,
                                managed={"idle without a result"} if open_idle else set(),
                                blocked_n=len(blocks), error_tries=len(tries),
                                in_block=prev_status == "blocked" and bool(blocks))
            if job.get("mode") == TALK:
                # a restart: nothing is typed until the agent is at rest; a talk job that typed
                # nothing yet (mid-start) gets the start grace again
                sent = [e for e in self.client.events(goal=job["goal"], type="session.input.sent", all_pages=True)
                        if e.get("job") == job["id"] and not (e.get("body") or {}).get("_rejected")
                        and (e.get("body") or {}).get("session") in (None, s["id"])]
                m.talk_since = self.now
                m.restarted = True
                m.typed_here = len(sent)
                if not sent:
                    m.start_since = self.now
                    m.talk_wait_first = True
                    m.talk_base = int(s.get("turn") or 0)
            self.mem[k] = m
        return self.mem[k]

    @staticmethod
    def _rest_guard(backend, ref, info) -> str | None:
        """The `only_if` for a send into an agent at rest: `idle`, `""` (none), or None when it
        is not at rest. `hc send --if` knows only `idle` and `working`, so for `done` (Claude
        after a turn) the guard is a fresh look before the send. The gap is that one hc call, and for queued
        input also storing its `session.input.sent` (`_type_input`)."""
        if info.status == "idle":
            return "idle"
        now = backend.info(ref)
        if now.alive and now.status == "idle" and now.agent:
            return "idle"
        if now.alive and recovery.at_rest(now.status, now.agent):
            return ""
        return None

    def _send_at_rest(self, backend, ref, info, text: str) -> int:
        """Type into an agent at rest, never into one that turned busy."""
        guard = self._rest_guard(backend, ref, info)
        if guard is None:
            raise BackendError(f"{ref.target} is not at rest", "status_mismatch")
        return backend.send(ref, text, only_if=guard or None)

    def _may_type(self, job, backend, info, item) -> bool:
        """Queued input goes in only while the agent program runs and at rest (§ 12). A backend
        without a rest status (tmux) types it when it is the answer to the job's question, or
        once the worker reported through the CLI after it was queued (and after the last typed).
        A done job's agent may have nothing more to report: there its own result counts too, and a
        report from before the input was queued, as long as nothing was typed since."""
        if not (info.alive and info.agent):
            return False
        if (info.labels or {}).get("roci.job") != job["id"]:
            return False        # never into a terminal that does not carry this job's label
        if getattr(backend, "rest_status", True):
            return recovery.at_rest(info.status, info.agent)
        if self._is_answer(item):
            return True
        evs = [e for e in self.client.events(goal=job["goal"], all_pages=True) if e.get("job") == job["id"]]
        sent, kinds = [e for e in evs if e.get("type") == SENT], CLI_REPORTS
        if job.get("state") == "done":
            again = {e.get("key") for e in evs if e.get("type") == QUEUED}      # not typed: queued again
            sent = [e for e in sent if f"inbox:{e['body'].get('input_seq')}:again" not in again]
            kinds = (*CLI_REPORTS, "job.result")
        after = max([0 if job.get("state") == "done" else item["seq"]] + [e["seq"] for e in sent])
        return any(e["seq"] > after and e.get("type") in kinds
                   and str(e.get("actor") or "").startswith("worker:")
                   and e.get("source") != self.observe_source for e in evs)

    @staticmethod
    def _is_answer(item) -> bool:
        return str(item.get("sender") or "").startswith("answer:")

    def _next_input(self, job, backend, info, pending: list) -> dict | None:
        """The input of a run job or a done job to type now: the first in line, when it may be typed. Without a rest
        status it may wait for a report of the agent, which gives none while it waits for an answer: then the
        first answer in line goes before it. (With one, either all of them may be typed or none.)"""
        line = pending[:1] + [i for i in pending[1:] if self._is_answer(i)][:1]
        return next((i for i in line if self._may_type(job, backend, info, i)), None)

    def _pending(self, job, withdraw: bool = True) -> list:
        """The job's unsent inbox in delivery order, without what is never typed into its session. A re-queued
        item (`order` in its `session.input.queued` body) keeps the place of the item it replaces (§ 12).
        What is left out is withdrawn, unless the caller only looks (`withdraw=False`: nothing is stored)."""
        if withdraw:
            self._not_withdrawn.discard(job["id"])
        pending = self.client.inbox(job["id"])
        if not pending:
            return pending
        order, only, bodies, keys = {}, {}, {}, {}
        for e in self.client.events(goal=job["goal"], type="session.input.queued", all_pages=True):
            b = e.get("body") or {}
            keys[e.get("seq")] = e.get("key")
            o = b.get("order")
            if isinstance(o, int) and not isinstance(o, bool):
                order[e.get("seq")] = o
            if b.get("only_at"):
                only[e.get("seq")] = b["only_at"]
            bodies[e.get("seq")] = b
        for item in pending:
            item["order"] = order.get(item["seq"], item["seq"])
            item["only_at"] = only.get(item["seq"])
            item["body"] = bodies.get(item["seq"]) or {}
        pending = self._without_old_presses(job, pending, bodies, withdraw)
        pending = self._without_stale_answers(job, pending)
        pending = self._without_other_sessions_lines(job, pending, bodies, keys, withdraw)
        pending = sorted(pending, key=lambda i: (i["order"], i["seq"]))
        if any(i.get("only_at") for i in pending):
            g = self.client.get_goal(job["goal"]) or {}
            keep = []
            for i in pending:
                if i.get("only_at") and i["only_at"] != g.get("step"):
                    if withdraw:
                        self._withdraw(job, i["seq"], f"the goal left {i['only_at']} (now {g.get('step')})",
                                       f"input {i['seq']} for another step")
                    continue
                keep.append(i)
            pending = keep
        return pending

    def _withdraw(self, job, seq: int, reason: str, what: str) -> None:
        """Withdraw input that is never typed. When the core does not answer, it stays in the inbox, only left
        out, and is looked at again on the next pass (`_not_withdrawn`: also for a done job)."""
        jid = job["id"]
        try:
            self.emit("session.input.withdrawn", {"job": jid, "input_seq": seq, "reason": reason},
                      job=jid, key=f"inbox:{seq}:withdrawn")
        except ClientError as e:
            self._not_withdrawn.add(jid)
            self._log_once(jid, f"{jid}: {what} not withdrawn yet: {e}")

    def _without_old_presses(self, job, pending: list, bodies: dict, withdraw: bool) -> list:
        """A key press that a core before `session.keys.queued` stored as input is never typed. One the core
        does not take the withdrawal of is only left out, and looked at again on the next pass."""
        keep = []
        for i in pending:
            if not old_press(bodies.get, i["seq"]):
                keep.append(i)
                continue
            if withdraw:
                self._withdraw(job, i["seq"], "a key press stored by an older version", f"old key press {i['seq']}")
        return keep

    def _without_stale_answers(self, job, pending: list) -> list:
        """An answer queued before its job was started again is not for the new session, whose agent never
        asked (`_stale_question`). The core withdraws it and tells the owner (`engine.talk.undelivered`)."""
        asked = {str(i.get("sender"))[len("answer:"):] for i in pending
                 if str(i.get("sender") or "").startswith("answer:")}
        if not asked or int(job.get("attempt") or 1) <= 1:
            return pending
        sessions = self.client.all_sessions(job["id"])
        s = sessions[-1] if sessions else None
        stale = {f"answer:{q['id']}" for q in self.client.questions(job["id"])
                 if q["id"] in asked and self._stale_question(job, s, q)}
        return [i for i in pending if i.get("sender") not in stale]

    def _without_other_sessions_lines(self, job, pending: list, bodies: dict, keys: dict,
                                      withdraw: bool) -> list:
        """The line Roci queued when it closed a dialog (`_dialog_close`) is for the session that had the
        dialog: the job's newest one started before the line (`talk.session_before`). Once the job has a
        newer session, or the line was moved to another job, it is never typed, and it is withdrawn so that it
        does not wait for ever. The core withdraws it too, and earlier (`engine.talk.closed_dialogs`). One whose
        withdrawal the core does not take is only left out, and looked at again on the next pass."""
        lines = {i["seq"]: talk_plan.closed_dialog_line(lambda n: (keys.get(n), bodies.get(n)), i["seq"])
                 for i in pending}
        if not any(lines.values()):
            return pending
        jid = job["id"]
        sessions = self.client.all_sessions(jid)
        newest = sessions[-1]["id"] if sessions else None
        started = [(e.get("seq"), (e.get("body") or {}).get("session"))
                   for e in self.client.events(goal=job["goal"], type="session.started", all_pages=True)
                   if e.get("job") == jid and not (e.get("body") or {}).get("_rejected")]
        keep = []
        for i in pending:
            first = lines[i["seq"]]
            # a copy that was moved to another job is not for any session of this one
            if first is None or (newest and talk_plan.session_before(started, first) == newest
                                 and (bodies.get(first) or {}).get("job", jid) == jid):
                keep.append(i)
                continue
            if withdraw:
                self._withdraw(job, i["seq"], "not delivered: the session that had the dialog is not this one",
                               f"the line of a closed dialog ({i['seq']}) is")
        return keep

    def _type_input(self, job, backend, ref, info, item, session: dict | None = None) -> bool:
        """Type one queued input at most once: `session.input.sent` is stored before the text is
        typed, and nothing is typed when storing it fails (§ 12). Then the core may still have stored it: such
        words are queued again (`_queue_untyped`)."""
        jid, seq = job["id"], item["seq"]
        host = (session or {}).get("agent_host")
        if self.sleeping.typed_before(job, session, item, self._job_worker(job, None if host in ("", "none") else host)):
            return False
        guard = None
        if getattr(backend, "rest_status", True):
            guard = self._rest_guard(backend, ref, info)
            if guard is None:
                self.log(f"{jid}: input {seq} waits: the agent is no longer at rest")
                return False
        try:
            body = {"job": jid, "input_seq": seq, "turn": info.turn}
            if session and session.get("id"):
                body["session"] = session["id"]     # typed input counts per session (talk.unused_fresh)
            if job.get("state") in JOB_ACTIVE and job.get("mode") != TALK and item.get("text"):
                # a lost one is followed up, not only noted; true: a nudge on this turn is not answered yet
                mem = self.mem.get((jid, int(job.get("attempt") or 1)))
                body["nudged"] = mem is not None and mem.nudge_turn == info.turn
            # `tracked`: an outcome follows, so a stop before it can be told from a success
            ev = self.emit(SENT, {**body, "tracked": True}, job=jid, key=f"inbox:{seq}:sent")
        except Exception as e:  # noqa: BLE001 — not recorded means not typed
            self.log(f"{jid}: input {seq} not typed: recording it failed: {type(e).__name__}: {e}")
            self._untyped.setdefault(seq, [jid, job["goal"], self._again(job, item), None])
            self._queue_untyped()
            return False
        self._open.pop(seq, None)
        self._untyped.pop(seq, None)
        if (ev.get("body") or {}).get("_rejected"):
            self.log(f"{jid}: input {seq} not typed: {ev['body']['_rejected']}")
            return False
        try:
            backend.send(ref, item["text"], only_if=guard or None)
        except BackendError as e:
            self.log(f"{jid}: input {seq} recorded as sent but not typed: {e}")
            if e.kind == "status_mismatch":
                # the check refused it, so nothing reached the terminal: queue it again
                self._outcome(seq, QUEUED, self._again(job, item), job=jid, key=f"inbox:{seq}:again")
            else:
                # at most once: it is not typed again, but the board says it may be lost
                self._failed_typing(job, seq, body, e.kind or "error")
            return False
        except Exception as e:  # noqa: BLE001 — no backend should raise it, and it may have arrived
            self.log(f"{jid}: input {seq} recorded as sent but not typed: {type(e).__name__}: {e}")
            self._failed_typing(job, seq, body, type(e).__name__)
            return False
        self._outcome(seq, TYPED, {"job": jid, "input_seq": seq}, job=jid, key=f"inbox:{seq}:typed")
        return True

    @staticmethod
    def _again(job, item) -> dict:
        """The body that queues an input which certainly was not typed again: as it was, in its old place."""
        return {**(item.get("body") or {}), "job": job["id"], "text": item["text"],
                "from": item.get("sender") or "runner", "order": item.get("order") or item["seq"]}

    def _queue_untyped(self) -> None:
        """Input this runner did not type because the core did not answer when it stored
        `session.input.sent`. When the core did store it, it cannot be taken back, so the input is queued again
        (`inbox:<seq>:again`; the key makes a second try harmless) and typed once. When it did not, the input
        still waits in the inbox and is typed as usual; it is looked at until then, because the core may store
        it late. A runner that stops first cannot know that nothing was typed (`_seed_open`)."""
        for seq, item in sorted(self._untyped.items()):
            jid, gid, body, since = item
            try:
                # the inbox is read first, so a `sent` the core stores in between is seen in the events
                if any(i["seq"] == seq for i in self.client.inbox(jid)):
                    continue
                sent = next((e for e in self.client.events(goal=gid, type=SENT, all_pages=True)
                             if e["body"].get("input_seq") == seq and not e["body"].get("_rejected")), None)
                job = self.client.get_job(jid)
                if sent is None or sent.get("source") != self.source or job is None:
                    pass                    # withdrawn, or another machine's runner has it
                elif not self._told_when_over(job, body):
                    self.emit(QUEUED, body, job=jid, key=f"inbox:{seq}:again")
                else:
                    since = item[3] = since or self.now
                    if ids.seconds_between(self.now, since) < self.resume_wait_s:
                        continue            # the job may be retried at once: then they are typed
                    self._no_sign.add(seq)  # nothing the agent did is about them
                    self._open[seq] = [jid, gid, since, "the core did not answer"]
            except Exception as e:  # noqa: BLE001 — kept, and nothing else is typed into its job until then
                self.log(f"{jid}: untyped input {seq} is not queued again, again next tick: {type(e).__name__}: {e}")
                continue
            del self._untyped[seq]

    def _tell_unwoken(self) -> None:
        """The owner's own words to a job that is cancelled, failed or lost while its session could not be
        woken for them. They were never typed: unless the job is retried within the start grace they are
        withdrawn, so a later retry does not type them, and the core tells him (`session.input.unconfirmed`).
        The same, at once, for the words `_give_up_words` names."""
        for jid, item in sorted(self._unwoken.items()):
            try:
                if item[1] is None:
                    job = self.client.get_job(jid)
                    if job is None or job.get("state") == "done":
                        del self._unwoken[jid]
                        continue
                    if job.get("state") in JOB_ACTIVE:
                        continue
                    if item[0] is None or item[0][0] != job.get("attempt"):
                        item[0] = (job.get("attempt"), self.now)    # a retry that ended too waits again
                    if ids.seconds_between(self.now, item[0][1]) < self.resume_wait_s:
                        continue
                    item[1] = [i["seq"] for i in self.client.inbox(jid)
                               if self._told_when_over(job, {"from": i.get("sender")})]
                for seq in item[1]:
                    ev = self.emit("session.input.withdrawn", {
                        "job": jid, "input_seq": seq, "reason": f"not delivered: {item[2]}"},
                        job=jid, key=f"inbox:{seq}:withdrawn")
                    if not (ev.get("body") or {}).get("_rejected"):
                        self.emit(UNCONFIRMED, {"job": jid, "input_seq": seq}, job=jid, key=f"inbox:{seq}:unconfirmed")
            except Exception as e:  # noqa: BLE001 — kept, and the rest of the pass goes on
                self.log(f"{jid}: that its words were not typed is not stored, again next tick: "
                         f"{type(e).__name__}: {e}")
                continue
            del self._unwoken[jid]

    def _told_when_over(self, job, body: dict) -> bool:
        """Untyped input of a job that is cancelled, failed or lost, which is followed up like one that may be
        lost instead of being queued again. That is the owner's own words, because nobody would tell him about
        them in the inbox of such a job; a failed or lost talk job is the other way round (`rehome` tells him
        about everything in it, as his words). His answers are told from the inbox (`undelivered`)."""
        sender = str(body.get("from") or "")
        if job.get("state") in JOB_ACTIVE or job.get("state") == "done" or sender.startswith("answer:"):
            return False
        return (sender in (self.owner_actor, TAP_BY)) != (job.get("mode") == TALK and job["state"] != "cancelled")

    def _held_back(self, jid: str, pending: list) -> bool:
        """Whether input of job `jid` that was not typed still has to be queued again: what waits behind it is
        not typed first, and the job is neither nudged nor ended."""
        here = {i["seq"] for i in pending}
        return any(item[0] == jid and seq not in here for seq, item in self._untyped.items()) or \
            any(type_ == QUEUED and kw.get("job") == jid for type_, _, kw in self._outbox.values())

    def _outcome(self, seq: int, type_: str, body: dict, **kw) -> None:
        """Store what typing input `seq` came to. What the core does not take is stored on a later
        pass (`_store_outcomes`); a runner that stops before that finds the input open again."""
        try:
            self.emit(type_, body, **kw)
        except Exception as e:  # noqa: BLE001 — the words are typed or refused either way
            self.log(f"{kw.get('job')}: what typing input {seq} came to is not stored, again next tick: "
                     f"{type(e).__name__}: {e}")
            self._outbox[seq] = (type_, body, kw)

    def _failed_typing(self, job, seq: int, sent: dict, error: str) -> None:
        """`_note_unsure`; when the core does not take it, the input stays open (`_settle_open`)."""
        try:
            self._note_unsure(job, seq, sent, error)
        except Exception as e:  # noqa: BLE001 — the failure is kept, whatever the core said
            self.log(f"{job['id']}: that typing input {seq} failed is not stored, again next tick: "
                     f"{type(e).__name__}: {e}")
            self._open[seq] = [job["id"], job["goal"], None, error]

    def _store_outcomes(self) -> None:
        """Before anything is typed in a pass: queue untyped input again, store the outcomes the core did not
        take, and after a restart find this machine's inputs that have none, or that are unsure and not settled."""
        self._queue_untyped()
        self._tell_unwoken()
        try:
            for seq, (type_, body, kw) in sorted(self._outbox.items()):
                self.emit(type_, body, **kw)
                del self._outbox[seq]
            if not self._open_seeded:
                self._seed_open()
                self._seed_unsure()
                self._open_seeded = True
        except Exception as e:  # noqa: BLE001 — the rest of the pass goes on
            self.log(f"what typed input came to is not stored or read, again next tick: {type(e).__name__}: {e}")

    def _seed_open(self) -> None:
        """After a restart: this machine's tracked inputs with no outcome (`talking.open_inputs`)."""
        typed = {(e.get("body") or {}).get("input_seq") for e in self.client.events(type=TYPED, all_pages=True)}
        for e in self.client.events(type=SENT, all_pages=True):
            b = e.get("body") or {}
            if b.get("tracked") is True and e.get("source") == self.source and not b.get("_rejected") \
                    and b.get("input_seq") not in typed and b.get("input_seq") not in self._untyped:
                self._open.setdefault(b["input_seq"], [e.get("job"), e.get("goal"), None, None])

    def _settle_open(self, only: str | None = None, last_look: bool = False, skip=()) -> None:
        """Each input with no stored outcome gets one. The agent was seen to act on it
        (`talking.unsure_inputs`): `session.input.typed {seen}`. Else, on a job that is over:
        `session.input.unsure`, which `_settle_unsure` follows up. On an active run job what a known failure
        gets (`_note_unsure`), once the start grace has passed since the core could be asked, or now with
        `last_look` (Roci is about to nudge the agent, so the agent's next turn is no sign); that was the
        wait, so `_settle_unsure` does not wait again. An active talk job settles it when it ends
        (`TalkJobs._end`)."""
        for seq, item in sorted(self._open.items()):
            jid, gid, since, error = item
            if (only is not None and jid != only) or jid in skip:
                continue
            try:
                job = self.client.get_job(jid)
                evs = self.client.events(goal=gid, all_pages=True)
                since = item[2] = since or self.now
                waited = last_look or ids.seconds_between(self.now, since) >= self.resume_wait_s
                sent = next((e for e in evs if e.get("type") == SENT and e.get("job") == jid
                             and (e.get("body") or {}).get("input_seq") == seq), None)
                if job is None or (sent is not None and seq not in open_inputs(evs, jid)):
                    # nothing to follow up, or its outcome is stored; the core may have stored
                    # `session.input.unsure` and only its answer was lost
                    if sent is not None and self._stored(evs, UNSURE, seq) \
                            and not self._stored(evs, UNCONFIRMED, seq):
                        self._unsure.setdefault(seq, (jid, gid, since))
                elif sent is None:
                    if not waited:
                        continue            # the core may still be storing it
                elif seq not in self._no_sign and seq not in unsure_inputs(evs, jid)[0]:
                    self.emit(TYPED, {"job": jid, "input_seq": seq, "seen": True}, job=jid, key=f"inbox:{seq}:typed")
                elif job.get("state") in JOB_ACTIVE and (job.get("mode") == TALK or not waited):
                    continue
                else:
                    body = {k: v for k, v in sent["body"].items() if k != "tracked"}
                    self._note_unsure(job, seq, body, error or NO_OUTCOME, since)
            except ClientError as e:
                self.log(f"{jid}: what typing input {seq} came to is not settled, again next tick: {e}")
                continue
            del self._open[seq]
            if seq not in self._unsure:
                self._no_sign.discard(seq)

    @staticmethod
    def _stored(evs, type_: str, seq: int) -> bool:
        return any(e.get("type") == type_ and (e.get("body") or {}).get("input_seq") == seq for e in evs)

    def _note_unsure(self, job, seq: int, sent: dict, error: str, since: str | None = None) -> None:
        """Typing input `seq` failed and it may have arrived: a progress note on an active job. On an active
        run job (`nudged` in `sent`), and on a job that is over and takes no note (it may also have ended
        during the typing), `session.input.unsure`, which `_settle_unsure` follows up. `since`: when the
        wait for a sign began on an active job, else now."""
        jid = job["id"]
        followed = "nudged" in sent
        sent = {k: v for k, v in sent.items() if k != "nudged"}
        if job.get("state") in JOB_ACTIVE:
            ev = self.emit("job.progress", {"text": f"Queued input {seq} may not have reached the "
                                                    f"agent: typing it failed ({error})."},
                           job=jid, key=f"inbox:{seq}:unsure")
            if not followed and not (ev.get("body") or {}).get("_rejected"):
                return
        else:
            since = None
        self.emit(UNSURE, {**sent, "error": error}, job=jid, key=f"inbox:{seq}:unsure:done")
        # the clock, not this pass's time: the failed call itself can take longer than the wait
        self._unsure[seq] = (jid, job["goal"], since or self.clock())

    def _seed_unsure(self) -> None:
        """After a restart: this machine's unsure inputs with no outcome stored wait again."""
        over = {(e.get("body") or {}).get("input_seq") for e in self.client.events(type=UNCONFIRMED, all_pages=True)}
        for e in self.client.events(type=UNSURE, all_pages=True):
            seq = (e.get("body") or {}).get("input_seq")
            if e.get("source") == self.source and isinstance(seq, int) and seq not in over:
                self._unsure.setdefault(seq, (e.get("job"), e.get("goal"), self.now))

    def _settle_unsure(self, only: str | None = None, last_look: bool = False, skip=()) -> None:
        """Each input stored as unsure, once the start grace has passed since, or now with `last_look` (as
        in `_settle_open`): `session.input.unconfirmed` unless the agent was seen to act on it
        (`talking.unsure_inputs`). The core tells the owner about his own."""
        for seq, (jid, gid, since) in sorted(self._unsure.items()):
            if (only is not None and jid != only) or jid in skip:
                continue
            if not last_look and ids.seconds_between(self.now, since) < self.resume_wait_s:
                continue
            try:
                if seq in self._no_sign or seq in unsure_inputs(self.client.events(goal=gid, all_pages=True), jid)[0]:
                    self.emit(UNCONFIRMED, {"job": jid, "input_seq": seq}, job=jid, key=f"inbox:{seq}:unconfirmed")
            except ClientError as e:
                self.log(f"{jid}: whether input {seq} arrived is not settled, again next tick: {e}")
                continue
            del self._unsure[seq]
            self._no_sign.discard(seq)

    def _tend_finished_inputs(self) -> None:
        """A `done` run job of an active goal keeps its session watched: its `session.status` is
        still appended (a workflow may wait for the run to be at rest), and input queued for it
        (a workflow asking a delivered run to act again) is typed while the session is open,
        alive and at rest on this machine. A gone session keeps its input unsent. Input whose typing
        failed is followed up (`_settle_unsure`) after the sessions' status of this pass is stored.
        Each job is handled on its own (`_finished_step`), when it is watched and when its input is typed."""
        self._snaps = {}
        self._live_rows = {}
        if not self._finished_seeded:
            self._finished_seeded = True
            for st in ("done", "failed", "lost"):
                for j in self.client.list_jobs(state=st):
                    if self._watched(j) and j.get("session"):
                        self._finished.add(j["id"])
                        if st == "done":
                            self._finished_inbox.add(j["id"])
        failed: set = set()
        self._finished_unread = set()
        for jid in sorted(self._finished):
            self._finished_step(self._watch_finished, jid, failed)
        unread = failed & self._finished_unread     # not judged on an old status, nor read again below
        self._settle_open(skip=unread)
        self._settle_unsure(skip=unread)
        evs = self.client.events(type="session.input.queued", after=self._inq_seq, all_pages=True)
        for e in evs:
            self._inq_seq = max(self._inq_seq, int(e.get("seq") or 0))
            if e.get("job"):
                self._finished_inbox.add(e["job"])
        for jid in sorted(self._finished_inbox - unread):
            self._finished_step(self._type_finished, jid, failed)
        # a job that went well again, or is not looked at any more: what goes wrong with it next is new
        self._finished_said.keep(failed)

    def _finished_step(self, step, jid: str, failed: set) -> None:
        """`step(jid)` for one finished job. When it goes wrong (its terminal cannot be read, say) the job
        stays as it is until a later pass, and the others go on; each distinct line is logged once while it
        lasts, at most `FINISHED_LINES` of them. Only a core that does not answer (or answers 5xx) ends the pass: the others would wait too."""
        self._finished_terminal = None
        try:
            step(jid)
        except Exception as e:  # noqa: BLE001 — one bad job must not stop the others
            if isinstance(e, ClientError) and (e.code is None or e.code >= 500):
                raise
            failed.add(jid)
            line = (f"{jid}: finished-job input for {self._finished_terminal or 'its session'} failed, "
                    f"tried again later: {type(e).__name__}: {e}")
            if self._finished_said.first(jid, line, most=FINISHED_LINES):
                self.log(line)

    def _type_finished(self, jid: str) -> None:
        """Type the next input queued for the done job `jid`, when its session can take it now. A job
        with nothing more to type leaves `_finished_inbox`."""
        if jid in self.held:
            self._finished_inbox.discard(jid)
            return
        job = self.client.get_job(jid)
        if job is None or job.get("state") != "done" or (job.get("mode") or "run") not in WATCHED_MODES:
            self._finished_inbox.discard(jid)
            return
        pending = self._pending(job)
        if self._held_back(jid, pending):
            return
        if not pending:
            if jid not in self._not_withdrawn:
                self._finished_inbox.discard(jid)
            return
        sessions = self.client.sessions(jid)
        if not sessions:
            self._finished_inbox.discard(jid)
            return
        s = sessions[-1]
        self._finished_terminal = s.get("terminal_name")
        if s.get("machine") not in (None, self.machine):
            self._finished_inbox.discard(jid)
            return
        backend = self.backends.get(s.get("backend"))
        if backend is None:
            return
        ref, info = self._locate(backend, s, jid)
        if not info.exists:
            self._finished_inbox.discard(jid)
            return
        owner = self._from_owner(pending[0])
        kept = (owner or self._his_answer(pending[0], job)) and info.alive and not info.agent and ours(info.labels) \
            and info.labels.get("roci.job") == jid
        if not kept:
            self._kept_seen.pop(s["id"], None)
        elif s["id"] not in self._kept_seen or \
                ids.seconds_between(self.now, self._kept_seen[s["id"]]) < KEPT_SHELL_S:
            self._kept_seen.setdefault(s["id"], self.now)
            return                      # read twice, KEPT_SHELL_S apart, before closing it
        else:
            # a kept shell: the agent exited. Close it so the core sends his words on (rehome), or
            # tells him that his answer did not arrive (undelivered)
            self.log(f"{jid}: the agent in {s.get('terminal_name')} exited while input "
                     f"{pending[0]['seq']} waits; closing it so the words go on")
            self._close_session(s, "agent exited", found=(ref, info))
            self._finished_inbox.discard(jid)
            return
        # the "used since result" guard is for workflow input only: his own words always go in
        if not owner and self._used_since_result(job, s, info):
            # hc does not say whether someone attached; a turn Roci did not type means the
            # owner (or someone) used the session after the result: never type over that
            if self._held_logged.first(jid, pending[0]["seq"]):
                self.log(f"{jid}: queued input {pending[0]['seq']} held: the session was used after "
                         "the job's result")
            return
        item = self._next_input(job, backend, info, pending)
        if item is not None:
            self._type_input(job, backend, ref, info, item, s)
        elif not getattr(backend, "rest_status", True):
            self._give_up_words(job, backend, info, pending)

    def _give_up_words(self, job, backend, info, pending: list) -> None:
        """The owner's own words to a done job on a backend without a rest status, when the agent reported
        nothing since the last input: that may have led it into a dialog, which typed words and their Enter
        would answer. After the start grace, counted from the words and from the last input, they are withdrawn
        and he is told (`_tell_unwoken`). Workflow input goes on waiting for a report."""
        jid = job["id"]
        if not (info.alive and info.agent) or (info.labels or {}).get("roci.job") != jid:
            return                      # not typed for another reason
        evs = [e for e in self.client.events(goal=job["goal"], all_pages=True) if e.get("job") == jid]
        queued = {e["seq"]: e["ts"] for e in evs if e.get("type") == QUEUED}
        last = max((e["ts"] for e in evs if e.get("type") == SENT), default="")
        late = [i["seq"] for i in pending if self._from_owner(i) and i["seq"] in queued
                and ids.seconds_between(self.now, max(queued[i["seq"]], last)) >= self.resume_wait_s]
        if late:
            self._unwoken[jid] = [None, late, f"on {backend.name} Roci cannot see whether the agent is at rest, and "
                                              "it reported nothing since its last input"]
            self._tell_unwoken()

    def _from_owner(self, item) -> bool:
        return str(item.get("sender") or "") in (self.owner_actor, TAP_BY)

    def _his_answer(self, item, job) -> bool:
        """An answer he gave himself to a question of the job's goal."""
        sender = str(item.get("sender") or "")
        return sender.startswith("answer:") and any(
            q["id"] == sender[len("answer:"):] and q.get("answered_by") in (self.owner_actor, TAP_BY)
            for q in self.client.questions(goal=job["goal"], state="answered"))

    def _snapshot(self, backend):
        """`{job id: [SessionInfo]}` of every Roci terminal, one listing per backend and pass
        (`hc ls`), or None when the listing failed."""
        if backend.name not in self._snaps:
            try:
                rows = list(backend.list_info(instance.selector()))
                self._live_rows[backend.name] = rows
                snap: dict = {}
                for i in rows:
                    snap.setdefault(i.labels.get("roci.job"), []).append(i)
                self._snaps[backend.name] = snap
            except Exception as e:  # noqa: BLE001 — still listed once a pass; each job is then read directly
                self.log(f"finished sessions: listing failed: {type(e).__name__}: {e}")
                self._snaps[backend.name] = None
                self._live_rows[backend.name] = None
        return self._snaps[backend.name]

    def _finished_info(self, backend, s: dict, jid: str):
        snap = self._snapshot(backend)
        if snap is None:
            return self._locate(backend, s, jid)[1]
        mine = snap.get(jid) or []
        for want in ("address", "name"):
            v = s.get(f"terminal_{want}")
            hit = next((i for i in mine if v and getattr(i, want) == v), None)
            if hit is not None:
                return hit
        # not in the listing: confirm with one direct read before calling it gone (a listing
        # without labels once made every open session read gone and the keep pass doubled them)
        return self._locate(backend, s, jid)[1]

    def _watched(self, job) -> bool:
        """A finished job whose newest session stays watched: a `done` run or talk job (whatever
        its goal's state), and a failed or lost run or talk job of a goal that is not over, so a
        reboot or lost lease marks its vanished terminal gone instead of leaving it open forever."""
        mode = job.get("mode") or "run"
        if job.get("state") == "done":
            return mode in WATCHED_MODES
        if job.get("state") in ("failed", "lost") and mode in WATCHED_MODES:
            g = self.client.get_goal(job["goal"]) or {}
            return g.get("state") not in ("done", "dropped")
        return False

    def _watch_finished(self, jid: str) -> None:
        """The newest open session of a watched finished job (`_watched`): a turn Roci did not
        type shows that someone used the terminal after the job finished. One listing per backend
        per pass; an event only when status or turn changes."""
        self._finished_unread.add(jid)
        job = self.client.get_job(jid)
        if job is None or not self._watched(job):
            self._finished.discard(jid)
            return
        sessions = self.client.sessions(jid)
        if not sessions:
            self._finished.discard(jid)
            return
        s = sessions[-1]
        self._finished_terminal = s.get("terminal_name")
        if s.get("machine") not in (None, self.machine):
            self._finished.discard(jid)
            return
        backend = self.backends.get(s.get("backend"))
        if backend is None:
            return
        info = self._finished_info(backend, s, jid)
        status = info.status if info.exists else "gone"
        if not _same_reading(status, info.turn, s):
            self.emit("session.status", {"session": s["id"], "status": status, "turn": info.turn}, job=jid)
        self._finished_unread.discard(jid)
        if not info.exists:
            self._finished.discard(jid)     # after the event: one that is not stored is tried again
        if info.exists and (job.get("mode") or "run") == "run":
            ref = SessionRef(backend.name, self.machine, s.get("terminal_name") or "",
                             info.address or s.get("terminal_address") or "")
            self._tend_dialogs(job, s, ref, info, backend, self._job_worker(job))

    def _used_since_result(self, job, s, info) -> bool:
        """hc's `turn` counts finished agent turns, and the first turn may count as 0 (after a
        trust dialog) or 1 (a trusted folder). So the base is the turn of the first at-rest
        status at or after the job's result; the session was used when its turn moved past that
        base by more than the inputs Roci typed since. No at-rest status yet: not used."""
        evs = self.client.events(goal=job["goal"], all_pages=True)
        res = [e["seq"] for e in evs if e.get("type") == "job.result" and e.get("job") == job["id"]
               and not (e.get("body") or {}).get("_rejected")]
        if not res or not isinstance(info.turn, int):
            return False
        at = res[-1]
        base_ev = next((e for e in evs if e.get("type") == "session.status" and e["seq"] >= at
                        and (e.get("body") or {}).get("session") == s["id"]
                        and (e.get("body") or {}).get("status") in recovery.AT_REST
                        and isinstance((e.get("body") or {}).get("turn"), int)), None)
        if base_ev is None:
            return False
        again = {e.get("key") for e in evs if e.get("type") == QUEUED}      # not typed: queued again
        typed = sum(1 for e in evs if e.get("type") == "session.input.sent" and e.get("job") == job["id"]
                    and e["seq"] > base_ev["seq"] and not (e.get("body") or {}).get("_rejected")
                    and f"inbox:{e['body'].get('input_seq')}:again" not in again)
        return info.turn > base_ev["body"]["turn"] + typed

    def tend(self, jid: str) -> None:
        job = self.client.get_job(jid)
        if job is None:
            self.held.pop(jid, None)
            return
        state = job["state"]
        if state in ("cancelled", "cleaned"):
            for s in self.client.sessions(jid):
                self._close_session(s, f"job {state}")
            self.held.pop(jid, None)
            return
        if state == "done" and job.get("mode") == "cleanup":
            self._clean_targets(job)
            self._finish_cleanup(job)
            return
        if state in ("done", "failed", "lost", "ready"):
            if state in ("done", "failed"):
                self._maybe_report_usage(job)
                worker = self._job_worker(job)
                if worker is not None:
                    fn = getattr(self.adapter(worker), "after_finish", None)
                    if callable(fn):
                        try:
                            fn(job, worker, self._ctx())
                        except Exception as e:  # noqa: BLE001
                            self.log(f"{jid}: after_finish failed: {type(e).__name__}: {e}")
            self.held.pop(jid, None)
            if self._watched(job):
                self._finished.add(jid)
                if state == "done":
                    self._finished_inbox.add(jid)
            return
        if state == "leased":
            if not self.paused:
                self.start_job(job)
            return
        att = int(job.get("attempt") or 1)
        sessions = [s for s in self.client.sessions(jid) if int(s.get("attempt") or 1) == att]
        if not sessions and job.get("mode") != "cleanup" and hasattr(self.client, "all_sessions"):
            rows = [s for s in self.client.all_sessions(jid) if int(s.get("attempt") or 1) == att]
            if rows and rows[-1].get("closed") and self.sleeping.asleep(rows[-1], job):
                sessions = rows[-1:]
        if not sessions:
            if job.get("session") is None and job.get("mode") == "cleanup":
                return
            return self._lost(job, "no session record", key_part="session")
        s = sessions[-1]
        if s.get("machine") not in (None, self.machine):
            return
        backend = self.backends.get(s.get("backend"))
        if backend is None:
            return
        worker = self._job_worker(job, s.get("agent_host") if s.get("agent_host") not in (None, "", "none") else None)
        if s.get("closed"):
            if self.sleeping.asleep(s, job):
                return self.sleeping.tend_asleep(job, s, backend, worker)
        ref, info = self._locate(backend, s, jid)
        waking = self.sleeping.waking(job, s)
        spent = False
        if not waking:
            self._unwoken.pop(jid, None)
        if waking and not self.sleeping.woken_terminal(s, info):
            spent = self.sleeping.gave_up(waking, self.max_resumes) and bool(self._pending(job))
            if not spent:
                return self.sleeping.tend_asleep(job, s, backend, worker, waking)
            info = GONE         # what runs there, if anything, is from before the sleep
        elif waking:
            mem = self.memory(job, s)
            if not mem.resume_pending:
                mem.start_since = self.now      # its agent may not have shown itself yet
            if self.sleeping.found_started(job, s, info, worker, waking):
                return
        elif self._store_resumed(job, s, info):
            return
        if not info.exists and self.sleeping.asleep(s, job) and not self.sleeping.crashed(s, job):
            return      # closed for its sleep, not crashed: `tend_sleep` stores that
        prev_status = s.get("status")
        # not stored for a wake that did not start: after a restart it is still that wake, not a crash
        observed, emitted = (False, False) if spent else self._status(job, s, info, worker)
        if emitted:
            job = self.client.get_job(jid) or job
            if job["state"] not in ("running", "waiting"):
                return

        if backend.name in ONE_SHOT_BACKENDS and info.exists and not info.alive:
            return self._one_shot_done(job, backend, ref, info, s)

        if info.exists and info.status == "error":
            self._capture_rate_limit(job, s, backend, ref)

        # before the words: a key is for what the terminal shows now
        if self.presses.tend(job, s, ref, info, backend):
            return
        dialog_open = self._tend_dialogs(job, s, ref, info, backend, worker)
        self._queue_answers(job, s)
        mem = self.memory(job, s, prev_status)
        if self.presses.new_dialog(jid):
            mem.in_block = False        # asked about like a new block
        if job.get("mode") == TALK:
            return self.talking.tend_talk(job, s, ref, info, backend, worker, mem)
        pending = self._pending(job)
        if self._held_back(jid, pending):
            return
        if not dialog_open and self.sleeping.maybe_rotate_context(job, s, ref, info, backend, worker,
                                                                  pending):
            return
        item = self._next_input(job, backend, info, pending)
        if item is not None:
            if self._type_input(job, backend, ref, info, item, s):
                mem.input_turn = info.turn
            return

        obs = recovery.Observation(exists=info.exists, alive=info.alive, agent=info.agent,
                                   status=info.status, turn=info.turn, address=info.address,
                                   workdir_ok=self._workdir_ok(s))
        actions, new_mem = recovery.decide(
            job, s, obs, mem, self.now,
            resumable=naming.resumable(self._agent_def(s.get("agent_host")), s.get("agent_session")),
            pending_input=bool(pending), max_resumes=self.max_resumes, error_wait_s=self.error_wait_s,
            resume_wait_s=self.resume_wait_s, idle_grace_s=self.idle_grace_s,
            agentless=(s.get("agent_host") or (worker.host if worker else "")) == "none")
        # Before nudging or escalating an at-rest running job whose status did not change on this
        # tick (e.g. right after a runner restart, or when the worker updated its run files after
        # the turn ended), re-run observe so a newly recorded wait/result parks or finishes it first.
        idle_act = any(a.kind == "nudge" or (a.kind == "manager" and a.reason == "idle without a result")
                       for a in actions)
        if idle_act and not observed and self._observe(job, s, worker):
            job = self.client.get_job(jid) or job
            if job["state"] != "running":
                return
        self.mem[(jid, att)] = new_mem
        for a in actions:
            if a.kind == "ask_blocked" and dialog_open:
                continue        # blocked on a card the owner already has in Roci: no second question
            self._do(a, job, s, ref, info, backend, worker)

    def _store_resumed(self, job, s, info) -> bool:
        """`_resume` names a new terminal's `session.resumed` in its labels. When that event is not stored
        (no answer, a start that timed out, a runner that stopped), it is stored now and the terminal is
        kept: True. While the core does not take it, the pass goes on with the new agent's id in `s`: the
        row has the id of the agent before, whose context is not this one's."""
        key = info.labels.get(RESUMED_LABEL) if info.exists else None
        if not key or self._resumed_stored.has(job["id"], key) or not key.startswith(f"{s['id']}:"):
            return False
        evs = [e for e in self.client.events(goal=job["goal"], type="session.resumed", all_pages=True)
               if (e.get("body") or {}).get("session") == s["id"]]
        mine = next((e for e in evs if e.get("key") == key), None)
        if mine is not None and any(int(e["seq"]) >= int(mine["seq"]) and not e["body"].get("_rejected")
                                    for e in evs):
            self._resumed_stored.first(job["id"], key)      # it, or a later one, is in the row
            return False
        agent_session = info.labels.get(AGENT_SESSION_LABEL)
        if self._resumed_found.first(job["id"], key):
            mem = self.memory(job, s, s.get("status"))
            mem.resume_failed, mem.start_turn, mem.input_turn = False, 0, 0
            if not mem.resume_pending:
                mem.start_since = self.now      # its agent may not have shown itself yet
            self._lookups.pop(s["id"], None)
        what = f"{job['id']}: the new terminal {s.get('terminal_name')}"
        body = {"session": s["id"], "status": "starting", "agent_session": agent_session,
                "how": "new_terminal" if agent_session and agent_session == s.get("agent_session") else "fresh",
                "terminal_name": s.get("terminal_name"), "terminal_address": info.address}
        if key.startswith(f"{s['id']}:rotate:"):
            body["reason"] = "context_limit"
        try:
            ev = mine or self.emit("session.resumed", body, job=job["id"], key=key)
            if self.sleeping._taken(ev, job["id"], key, what):
                self._resumed_stored.first(job["id"], key)
                self.log(f"{what} was already started: kept")
                return True
        except ClientError as e:
            self._log_once(job["id"], f"{what} is not stored yet: {e}")
        s["agent_session"] = agent_session
        return False

    def _workdir_ok(self, s: dict) -> bool:
        return all(self.workdir_exists(p) for p in (s.get("cwd"), s.get("run_dir")) if p)

    def _session_usage(self, job: dict, s: dict | None = None) -> dict | None:
        """Best-effort read of real token/cost usage from the local interactive session log."""
        if not callable(self.usage_reader) or not isinstance(job, dict):
            return None
        try:
            if s is None:
                jid = job.get("id")
                if not jid:
                    return None
                att = int(job.get("attempt") or 1)
                rows = (self.client.all_sessions(jid) if hasattr(self.client, "all_sessions")
                        else self.client.sessions(jid)) or []
                cand = [r for r in rows if isinstance(r, dict)
                        and r.get("machine") in (None, self.machine)
                        and r.get("agent_session")]
                if not cand:
                    return None
                same_att = [r for r in cand if int(r.get("attempt") or 1) == att]
                s = (same_att or cand)[-1]
            if not isinstance(s, dict) or s.get("machine") not in (None, self.machine):
                return None
            sid = s.get("agent_session")
            agent = s.get("agent_host") or self._job_agent(job)
            if not sid or not agent or agent in ("none", "auto"):
                return None
            cwd = s.get("cwd")
            kw = {}
            if self.usage_reader is H.read_session_usage:
                kw["log"] = lambda msg: self._log_once(job.get("id"), msg)
                if self.hosts is not None and getattr(self.hosts, "codex_sessions", None):
                    kw["codex_dir"] = self.hosts.codex_sessions
            usage = self.usage_reader(agent, sid, cwd, **kw)
            if not isinstance(usage, dict) or not usage:
                return None
            return {"source": "measured", **usage}
        except Exception as e:  # noqa: BLE001 — telemetry must never slow down or fail a job
            self._log_once(job.get("id"), f"{job.get('id')}: session usage not read: {type(e).__name__}: {e}")
            return None

    def _maybe_report_usage(self, job: dict) -> None:
        """When a finished job's result carried no `usage` dict (e.g. reported directly via CLI),
        read local session usage best-effort and emit `job.usage` so the ledger stores measured rows."""
        if not isinstance(job, dict) or not job.get("id"):
            return
        res = job.get("result") if isinstance(job.get("result"), dict) else {}
        if isinstance(res.get("usage"), dict) and res["usage"]:
            return
        jid = job["id"]
        att = int(job.get("attempt") or 1)
        tag = (jid, att)
        if tag in self._usage_reported:
            return
        self._usage_reported.add(tag)
        usage = self._session_usage(job)
        if not usage:
            return
        verdict = res.get("verdict") or ("failed" if job.get("state") == "failed" else "ok")
        try:
            self.emit("job.usage", {"usage": usage, "verdict": verdict},
                      job=jid, goal=job.get("goal"), key=f"{jid}:a{att}:usage")
        except Exception as e:  # noqa: BLE001 — never fail tend() on telemetry
            self.log(f"{jid}: usage report failed: {type(e).__name__}: {e}")

    def _observe(self, job, s, worker) -> bool:
        """Run the worker adapter's `observe()` and append any returned events. True when at least
        one event was appended."""
        if worker is None or job.get("mode") == TALK:     # a talk job has no adapter observe
            return False
        try:
            ad = self.adapter(worker)
            events = ad.observe(job, s, self._ctx()) or []
        except Exception as e:  # noqa: BLE001 — an adapter bug must not stop the runner
            self.log(f"{job['id']}: observe failed: {type(e).__name__}: {e}")
            return False
        appended = False
        for ev in events:
            if not isinstance(ev, dict) or not ev.get("type"):
                continue
            body = _scrub_strings(dict(ev.get("body") or {}), self._secrets())
            if ev.get("type") == "job.result" and not isinstance(body.get("usage"), dict):
                usage = self._session_usage(job, s)
                if usage:
                    body["usage"] = usage
                    self._usage_reported.add((job["id"], int(job.get("attempt") or 1)))
            self.client.append({"actor": f"worker:{worker.name}", "ts": self.now, "job": job["id"],
                                "goal": job["goal"], **ev, "source": self.observe_source,
                                "body": body})
            appended = True
        after_obs = getattr(ad, "after_observe", None)
        if callable(after_obs):
            try:
                after_obs(job, s, events, self._ctx())
            except Exception as e:  # noqa: BLE001
                self.log(f"{job['id']}: after_observe failed: {type(e).__name__}: {e}")
        return appended

    def _status(self, job, s, info, worker) -> tuple:
        """Record `session.status` on change and run adapter `observe()`. Returns `(observed,
        emitted)`."""
        status = info.status if info.exists else "gone"
        if _same_reading(status, info.turn, s):
            return False, False
        self.emit("session.status", {"session": s["id"], "status": status, "turn": info.turn},
                  job=job["id"])
        s["status"], s["turn"] = status, info.turn
        if worker is None or job.get("mode") == TALK:
            return False, False
        return True, self._observe(job, s, worker)

    def _session_started_at(self, job, s) -> str | None:
        sid = s["id"]
        if sid not in self._started_at:
            ts = None
            for e in self.client.events(goal=job["goal"], type="session.started", all_pages=True):
                if (e.get("body") or {}).get("session") == sid:
                    ts = e.get("ts")
            self._started_at[sid] = ts
        return self._started_at[sid]

    def _stale_question(self, job, s, q) -> bool:
        """A question asked before this session started belongs to an earlier attempt: its answer
        is never typed into the fresh session of a retry (`_without_stale_answers`: nor one queued before)."""
        if s is None or int(s.get("attempt") or 1) <= 1 or not q.get("created"):
            return False
        started = self._session_started_at(job, s)
        return bool(started) and q["created"] < started

    def _queue_answers(self, job, s=None) -> None:
        jid = job["id"]
        for q in self.client.questions(jid, state="answered"):
            if q["id"] in self.typed:
                continue
            if self._stale_question(job, s, q):
                self.typed.add(q["id"])
                continue
            # an answer he picked in this session's own dialog is already there: never typed back
            if "blocked" not in (q.get("tags") or []) and q.get("source") != PICK_VIA:
                self.emit("session.input.queued", {"job": jid, "text": format_answer(q, self.owner, self.owner_actor),
                                                   "from": f"answer:{q['id']}"},
                          job=jid, key=f"{q['id']}:typed")
            waiting = job.get("waiting_on") or {}
            # A wait the watcher saw with no question linked ({"on": "you", "ref": None}) also ends
            # when an answer for this job is typed: nothing else would clear it until the run ends.
            unlinked = isinstance(waiting, dict) and waiting.get("on") == "you" and not waiting.get("ref")
            if job["state"] == "waiting" and isinstance(waiting, dict) and (waiting.get("ref") == q["id"] or unlinked):
                self.emit("job.resumed", {}, job=jid, key=f"{q['id']}:resumed")
                job["state"] = "running"
            self.typed.add(q["id"])

    # --- cards open as a dialog too (CONTRACTS § 11 "Dialogs") ---------------------------

    def _dialog_cards(self, job, s, worker) -> list:
        """The cards this job's session also opened as a dialog, from the worker's adapter
        (optional `dialogs(job, session, ctx)`): `{ask, kind: question | choice | result, since, key,
        options: [{id, write}], pick: {option} | {text} | None}`. A choice gives a question key prefix."""
        if worker is None:
            return []
        fn = getattr(self.adapter(worker), "dialogs", None)
        if fn is None:
            return []
        try:
            return [c for c in fn(job, s, self._ctx()) or [] if isinstance(c, dict) and c.get("ask")]
        except Exception as e:  # noqa: BLE001 — an adapter bug must not stop the runner
            self.log(f"{job['id']}: dialogs failed: {type(e).__name__}: {e}")
            return []

    def _dialog_target(self, job, card, evs) -> tuple:
        """What the card waits on in Roci: `("Q" | "E", row, state)` with state `open`, `settled`
        or `unknown` (not recorded yet, or not clear: nothing is done then)."""
        jid = job["id"]
        ok = [e for e in evs if not (e.get("body") or {}).get("_rejected")]
        if card.get("kind") == "choice":
            # The workflow asks this question after accepting the job's result. Ignore questions
            # from earlier visits and choices belonging to a later job's result.
            result = next((e for e in reversed(ok) if e.get("type") == "job.result"
                           and (e.get("body") or {}).get("choice")), None)
            asked = None
            if result and result.get("job") == jid:
                asked = next((e for e in ok if e["seq"] > result["seq"]
                              and e.get("type") == "question.asked"
                              and (e.get("key") or "").startswith(card["key"])), None)
            if asked is not None:
                q = next((q for q in self.client.questions(goal=job["goal"]) if q["id"] == asked["question"]), None)
                if q is not None:
                    return "Q", q, "open" if q["state"] == "open" else "settled"
            g = self.client.get_goal(job["goal"]) or {}
            return "Q", None, "settled" if g.get("state") in GOAL_FINAL else "unknown"
        if card.get("kind") != "result":
            asked = next((e for e in ok if e.get("type") == "question.asked" and e.get("key") == card.get("key")), None)
            q = next((q for q in self.client.questions(jid) if asked and q.get("id") == asked.get("question")), None)
            if q is None:
                return "Q", None, "unknown"
            return "Q", q, "open" if q.get("state") == "open" else "settled"
        res = [e["seq"] for e in ok if e.get("type") == "job.result" and e.get("job") == jid]
        if not res:
            return "E", None, "unknown"
        # the card's write is the first tap effect the goal asked for after this job's result
        asked = [(e.get("body") or {}).get("effect") for e in ok
                 if e.get("type") == "effect.requested" and e["seq"] > res[-1]
                 and (e.get("body") or {}).get("policy", "tap") == "tap"]
        rows = {e.get("id"): e for e in self.client.effects(job["goal"])}
        eff = rows.get(asked[0]) if asked else None
        if eff is None:
            g = self.client.get_goal(job["goal"]) or {}
            return "E", None, "settled" if g.get("state") in GOAL_FINAL else "unknown"
        return "E", eff, "open" if eff.get("state") == "waiting_tap" else "settled"

    @staticmethod
    def _dialog_blocked(evs, s, card) -> tuple:
        """`(seen, still)`: the session was read `blocked` after the card was written, and it has
        stayed `blocked` since. A dialog only the owner's keys can answer is the one thing that
        shows he was at this terminal; `still` keeps `esc` off any later prompt."""
        since = str(card.get("since") or "")
        st = [(e.get("body") or {}).get("status") for e in evs
              if e.get("type") == "session.status" and (e.get("body") or {}).get("session") == s["id"]
              and str(e.get("ts") or "") >= since and not (e.get("body") or {}).get("_rejected")]
        if "blocked" not in st:
            return False, False
        return True, all(x == "blocked" for x in st[st.index("blocked"):])

    def _tend_dialogs(self, job, s, ref, info, backend, worker) -> bool:
        """One card can be answered in Telegram, on the board or in the session. The dialog's pick
        updates the shared card. An answer given elsewhere closes the dialog with `esc`. True when the
        session is blocked on one of these cards, still open in Roci or being closed by Roci
        (so no "blocked" question)."""
        if job.get("mode") == TALK or not (info.exists and info.alive and info.agent):
            return False
        if (info.labels or {}).get("roci.job") != job["id"]:
            return False        # never a key into a terminal that does not carry this job's label
        cards = self._dialog_cards(job, s, worker)
        if not cards:
            return False
        jid = job["id"]
        evs = self.client.events(goal=job["goal"], all_pages=True)
        waits = closes = False
        for c in cards:
            base = f"dialog:{jid}:{c['ask']}"
            kind, row, state = self._dialog_target(job, c, evs)
            seen, still = self._dialog_blocked(evs, s, c)
            if not still:
                self.closing.drop(base)     # that dialog is gone, whoever closed it
            pick = c.get("pick") if isinstance(c.get("pick"), dict) else None
            if pick and state == "open":
                if seen:
                    self._dialog_pick(job, c, kind, row, pick, base)
                elif self._pick_logged.first(jid, base):
                    self.log(f"{jid}: a pick on {c['ask']} is not taken: the runner never saw that dialog open")
            elif not pick and state != "settled":
                waits = waits or still
            elif not pick and still and info.status == "blocked":
                closes = True
                self._dialog_close(job, s, ref, info, backend, c, kind, row, base, evs)
        return (waits or closes) and info.status == "blocked"

    def _dialog_pick(self, job, card, kind, row, pick, base) -> None:
        """His pick in the session's dialog, stored as his own tap (`via` terminal)."""
        jid, option, text = job["id"], pick.get("option"), pick.get("text")
        refs = {"goal": job["goal"], "actor": self.owner_actor, "key": base + ":pick"}
        ev = None
        if kind == "Q":
            if option is not None and str(option) in [str(o.get("id")) for o in row.get("options") or []]:
                ev = self.emit("you.tapped", {"ref": row["id"], "option": str(option), "via": PICK_VIA}, **refs)
            elif isinstance(text, str) and text.strip() and row.get("allow_text"):
                ev = self.emit("question.answered", {"answer": text.strip(), "by": "you", "source": PICK_VIA},
                               question=row["id"], **refs)
        else:
            writes = {str(o.get("id")): bool(o.get("write")) for o in card.get("options") or [] if isinstance(o, dict)}
            if option is not None and str(option) in writes:
                ev = self.emit("you.tapped", {"ref": row["id"], "via": PICK_VIA,
                                              "option": "send" if writes[str(option)] else "skip"}, **refs)
        why = "it names no option of the card" if ev is None else (ev.get("body") or {}).get("_rejected")
        if why:
            if self._pick_logged.first(jid, base):
                self.log(f"{jid}: the pick on {card['ask']} is not taken: {why}")
        else:
            self.log(f"{jid}: {card['ask']} answered in the terminal ({option if option is not None else 'his words'})")

    def _dialog_close(self, job, s, ref, info, backend, card, kind, row, base, evs) -> None:
        """The card was answered in Roci while its dialog is still open: press `esc` once. The
        marker is stored first, with what the dialog looked like (`closing`), so a try that was cut short is
        made again only into that dialog (`_dialog_again`). A question's answer is typed by the usual queue once
        the agent is at rest; a result card gets one line saying what Roci did."""
        jid, key = job["id"], base + ":closed"
        # a pick that was not taken keeps the dialog open too, although nothing refused to close it (ticket 46)
        if self._dialog_left.has(jid, base) or self._pick_logged.has(jid, base):
            return
        marker = next((e for e in evs if e.get("key") == key), None)
        if marker is not None:
            if (marker.get("body") or {}).get("_rejected"):
                return self.closing.drop(base)      # refused, and that reply was lost: left open
            return self._dialog_again(job, s, ref, info, backend, card, base)
        screen, _ = self._dialog_screen(jid, ref, backend, base)
        if screen is None:
            self.closing.drop(base)     # pressed once all the same; a later try could not tell which dialog it is
        else:
            self.closing.put(base, {"session": s["id"], "turn": info.turn, "screen": screen, "tries": 0, "at": None})
        if card.get("kind") == "choice" and row and row.get("state") == "answered":
            ev = self.emit("session.input.queued", {
                "job": jid, "from": "roci",
                "text": format_answer(row, self.owner, self.owner_actor)
                        + "\nRoci handles this result. Do not make any writes or raise the card again.",
            }, job=jid, key=key)
        elif kind == "Q":
            ev = self.emit("job.progress", {"text": f"Closed the dialog for {card['ask']}: answered in Roci."},
                           job=jid, key=key)
        else:
            state = (row or {}).get("state")
            did = {"sent": "Roci made the write", "declined": "nothing was written (skipped)",
                   "pending": "Roci is making the write", "failed": "Roci tried the write and it failed"}.get(
                       state, "the goal is over")
            ev = self.emit("session.input.queued", {
                "job": jid, "from": "roci",
                "text": f"Roci: the card {card['ask']} was answered outside this terminal and its dialog was "
                        f"closed: {did}. Write nothing for it yourself and do not raise it again."},
                job=jid, key=key)
        if (ev.get("body") or {}).get("_rejected"):
            self._dialog_left.first(jid, base)
            self.closing.drop(base)
            self.log(f"{jid}: dialog for {card['ask']} left open: {ev['body']['_rejected']}")
            return
        self._dialog_esc(jid, ref, backend, card, base, self.closing.get(base))

    def _dialog_screen(self, jid, ref, backend, base) -> tuple:
        """`(hash, None)` of what the terminal shows, or `(None, why)`. An empty screen tells nothing apart."""
        try:
            text = backend.read(ref, 0)
        except Exception as e:  # noqa: BLE001 — a read that fails in any way must not keep the dialog open
            if self._closing_logged.first(jid, base):
                self.log(f"{base}: its screen was not read: {type(e).__name__}: {e}")
            return None, f"its screen was not read: {e}"
        return (screen_id(text), None) if text and text.strip() else (None, "its screen is empty")

    def _dialog_again(self, job, s, ref, info, backend, card, base) -> None:
        """The marker is stored and the dialog may still be open: the runner stopped, the core's reply was lost,
        or the key press failed. The first `esc` may have arrived all the same, and what the terminal shows now
        may be another dialog, also one in the same turn. So `esc` is pressed only when session, turn and screen
        are those from before the first try. A press that failed gets the start grace to arrive."""
        row = self.closing.get(base)
        if row is None:
            return              # closed, given up, or a marker of an older version: it cannot be told
        if row.get("session") != s["id"] or row.get("turn") != info.turn:
            self.closing.drop(base)
            self.log(f"{job['id']}: dialog for {card['ask']} is not the one open now: no key is pressed")
            return
        if row["tries"] and row.get("at") and ids.seconds_between(self.now, row["at"]) < self.resume_wait_s:
            return
        if row["tries"] >= TRIES:
            return self._dialog_failed(job["id"], card, base, row, "the runner stopped at the last one")
        screen, why = self._dialog_screen(job["id"], ref, backend, base)
        if screen is not None and screen == row.get("screen"):
            self._dialog_esc(job["id"], ref, backend, card, base, row)
        else:
            self._dialog_failed(job["id"], card, base, {**row, "tries": row["tries"] + 1},
                                why or "its screen is not the same any more")

    def _dialog_esc(self, jid, ref, backend, card, base, row) -> None:
        """`row` is None when its screen was not read: then this is the only try."""
        if row is not None:
            row = {**row, "tries": row["tries"] + 1, "at": self.now}
            self.closing.put(base, row)     # first: a runner that stops in the press does not know what it did
        try:
            backend.keys(ref, ["esc"], only_if="blocked", kind="question")
        except (BackendError, NotImplementedError) as e:
            if row is None or isinstance(e, NotImplementedError) or e.kind == "status_mismatch":
                self.closing.drop(base)     # no keys at all, or the agent does not wait on a question any more
                self.log(f"{jid}: dialog for {card['ask']} not closed: {e}")
            else:
                self._dialog_failed(jid, card, base, row, str(e))
            return
        self.closing.drop(base)
        self.log(f"{jid}: closed the dialog for {card['ask']} (answered in Roci)")

    def _dialog_failed(self, jid, card, base, row, why: str) -> None:
        """Tried again after the start grace, `TRIES` times in all. Logged at the first failure and at the end."""
        if row["tries"] >= TRIES:
            self.closing.drop(base)
            self.log(f"{jid}: dialog for {card['ask']} not closed, given up after {row['tries']} tries: {why}")
            return
        # the clock, not this pass's time: the failed call itself can take long
        self.closing.put(base, {**row, "at": self.clock()})
        if self._closing_logged.first(jid, base):
            self.log(f"{jid}: dialog for {card['ask']} not closed yet, tried again: {why}")

    def _capture_rate_limit(self, job: dict, s: dict | None, backend, ref, text: str | None = None) -> dict | None:
        """Scan error output for a rate-limit / quota-exhaustion message; when detected, record
        `quota.rate_limited` immediately so Roci stops routing to that `(account, agent)`."""
        jid, att = job["id"], int(job.get("attempt") or 1)
        host = (s.get("agent_host") if isinstance(s, dict) else None) or self._job_agent(job)
        if not host or host in ("none", "auto"):
            return None
        tag = (jid, att, host)
        if text is None and tag in self._rl_checked:
            return None
        if text is None:
            self._rl_checked.add(tag)
            try:
                text = backend.read(ref, 40)
            except BackendError:
                return None
        hit = detect_rate_limit(text or "", self.now)
        if not hit:
            return None
        accts = machine_accounts(self.config, self.machine) if self.config is not None else {}
        acct = accts.get(host) or "default"
        reason = scrub(hit["reason"], self._secrets())
        self._agent_quotas[host] = {
            **(self._agent_quotas.get(host) or {"agent": host}),
            "cooldown_until": hit["cooldown_until"],
            "cooldown_reason": reason,
        }
        self.log(f"{jid}: reactive rate-limit captured for {host} ({acct}) until {hit['cooldown_until']}")
        self.emit("quota.rate_limited", {
            "account": acct, "agent": host, "machine": self.machine,
            "cooldown_until": hit["cooldown_until"], "reason": reason, "job": jid,
        }, job=jid, key=f"quota:rl:{acct}:{host}:{hit['cooldown_until'][:16]}")
        return hit

    def _one_shot_done(self, job, backend, ref, info, session=None) -> None:
        att = int(job.get("attempt") or 1)
        tail = scrub(backend.read(ref, 40), self._secrets()).strip()
        if info.status != "done":
            self._capture_rate_limit(job, None, backend, ref, text=tail)
        host = str((session or {}).get("agent_host") or "").strip().lower()
        # An AI-agent headless worker is always instructed to report via `roci result`; reaching
        # exit without doing so means it failed to report (never treat its raw stdout as an `ok`
        # result or slice from the end, which chops the start of the text). Plain command workers
        # (`host = "none"`) still report from their exit status and output.
        if host and host != "none" and info.status == "done":
            verdict = "failed"
            prefix = "Worker exited without calling roci result"
            summary = f"{prefix}: {tail}"[:600] if tail else f"{prefix}."
        else:
            verdict = "ok" if info.status == "done" else "failed"
            summary = tail[:600]
        self.emit("job.result", {"verdict": verdict, "summary": summary}, job=job["id"],
                  key=f"{job['id']}:a{att}:one-shot")
        self.held.pop(job["id"], None)

    # --- recovery actions -------------------------------------------------------------

    def _do(self, a: recovery.Action, job, s, ref, info, backend, worker) -> None:
        jid, att = job["id"], int(job.get("attempt") or 1)
        if a.kind == "lost":
            return self._lost(job, a.reason, key_part=a.reason)
        if a.kind == "reattach":
            self.emit("session.reattached", {"session": s["id"], "terminal_address": a.address},
                      job=jid, key=f"{s['id']}:reattach:{a.address}")
            return
        if a.kind == "manager":
            return self._ask_manager(a.reason, job, s)
        if a.kind == "withdraw_idle":
            return self._withdraw_idle(job, a.reason)
        if a.kind == "nudge":
            text = self.adapter(worker).resume_text(job) if worker else "Continue the job."
            self._settle_open(only=jid, last_look=True)
            self._settle_unsure(only=jid, last_look=True)
            # the core did not take these: what the agent does after the nudge says nothing about them
            left = {seq for d in (self._open, self._unsure) for seq, item in d.items() if item[0] == jid}
            try:
                self._send_at_rest(backend, ref, info, text)
                self._no_sign |= left
            except BackendError as e:
                if e.kind != "status_mismatch":         # else nothing was typed
                    self._no_sign |= left
                self.log(f"{jid}: nudge not sent, trying again next tick: {e}")
                m = self.mem.get((jid, att))
                if m is not None:
                    m.nudges, m.nudge_turn = 0, None
            return
        if a.kind == "continue":
            self._send(backend, ref, "continue", jid)
            # the try is recorded so a runner restart does not hand out two more
            n = (self.mem.get((jid, att)) or recovery.Memory()).error_tries
            self.emit("job.progress", {"text": f"Agent error: typed \"continue\" (try {n})."},
                      job=jid, key=f"{_continue_key(jid, att)}{n}")
            return
        if a.kind == "ask_blocked":
            return self._ask_blocked(job, s, ref, info, backend, a.seq)
        if a.kind in ("in_place", "new_terminal"):
            return self._resume(a, job, s, ref, info, backend, worker)
        self.log(f"{jid}: unknown recovery action {a.kind}")

    def _ask_manager(self, reason: str, job, s) -> None:
        """A manager turn for a stuck job. `POST /v1/runner/manager` is a proposed route (T3
        report); where the API lacks it, the runner asks a question instead, which the core's own
        question routing (§ 9) takes to the manager, and to the owner if the manager may not answer."""
        jid, att = job["id"], int(job.get("attempt") or 1)
        key = f"{job['goal']}:runner:agent:{jid}:{att}:{reason}"
        self.log(f"{jid}: asking the manager: {reason}")
        try:
            self.client.request_manager(goal=job["goal"], job=jid, reason=f"{jid}: {reason}", key=key,
                                        now=self.now)
            return
        except ClientError as e:
            if e.code not in (404, 405):
                self.log(f"{jid}: manager request failed, trying again next tick: {e}")
                m = self.mem.get((jid, att))
                if m is not None:
                    m.managed.discard(reason)
                return
        title = s.get("title") or s.get("terminal_name") or jid
        q = self.emit("question.asked", {
            "text": f"{title} ({jid}, attempt {att}) is stuck: {reason}. What should happen to it?",
            "tried": "Roci's runner recovery: the resume text, \"continue\" and resumes, as § 11 allows.",
            "tags": ["recovery"], "blocking": True, "allow_text": True, "options": []},
            job=jid, key=key)
        if not q.get("question"):
            self.log(f"{jid}: manager question not recorded: {(q.get('body') or {}).get('_rejected')}")

    def _withdraw_idle(self, job, why: str) -> None:
        """The agent works again after an "idle without a result" question: that question no longer
        needs anyone, so it is withdrawn instead of waiting on the owner."""
        jid = job["id"]
        try:
            qs = self.client.questions(jid, state="open")
        except ClientError as e:
            self.log(f"{jid}: open questions not readable, idle question left open: {e}")
            return
        for q in qs:
            if "recovery" in (q.get("tags") or []) and "idle without a result" in (q.get("text") or ""):
                self.log(f"{jid}: withdrawing {q['id']}: {why}")
                self.emit("question.withdrawn", {"reason": why}, job=jid, goal=job.get("goal"),
                          question=q["id"], key=f"{q['id']}:runner:withdraw_idle")
                fresh = self.client.get_job(jid) or {}
                waiting = fresh.get("waiting_on") or {}
                if fresh.get("state") == "waiting" and isinstance(waiting, dict) and waiting.get("ref") == q["id"]:
                    self.emit("job.resumed", {}, job=jid, key=f"{q['id']}:runner:withdraw_idle:resumed")
                    job["state"] = "running"

    def _send(self, backend, ref, text, jid, only_if: str | None = None) -> None:
        try:
            backend.send(ref, text, only_if=only_if)
        except BackendError as e:
            self.log(f"{jid}: send failed: {e}")

    def _ask_blocked(self, job, s, ref, info, backend, seq: int = 0) -> None:
        jid, att = job["id"], int(job.get("attempt") or 1)
        fresh = self.client.get_job(jid) or {}
        if fresh.get("state") not in (None, "running", "waiting"):
            # its result landed during this tick: the job no longer waits on that screen
            self.log(f"{jid}: blocked, but the job is {fresh['state']}: no question")
            return
        try:
            screen = backend.read(ref, 0)
        except BackendError as e:
            screen = f"(screen not readable: {e})"
        screen = on_card(scrub(screen, self._secrets()))
        key = f"{jid}:a{att}:blocked:{seq}"
        q = self.emit("question.asked", {
            "text": f"{s.get('title') or s.get('terminal_name')} is blocked and needs you in its "
                    f"terminal ({s.get('terminal_name')}). {CARD_SCREEN}{screen}",
            "tried": "Roci never forces a blocked session.", "tags": ["approval", "blocked"],
            "blocking": True, "allow_text": False,
            "options": [{"id": "done", "label": "I handled it in the terminal"}]},
            job=jid, key=key)
        qid = q.get("question")
        if qid:
            self.emit("question.routed", {"to": "you", "note": "blocked session"}, question=qid,
                      key=key + ":routed")

    # --- sleeping sessions (sleeping.py; roci.sleep) -----------------------------------

    @property
    def _slept_todo(self) -> dict:
        """The sleeper's own dict: session id -> the `session.slept` event still to carry out."""
        return self.sleeping._slept_todo

    def _watching_stop(self, jid: str) -> None:
        self._finished.discard(jid)
        if jid not in self._not_withdrawn:      # else the core would send on what is still to be withdrawn
            self._finished_inbox.discard(jid)

    def _talk_unsure(self, job) -> tuple:
        """What of a talk job's words may not have arrived (`talking.unsure_inputs`)."""
        return unsure_inputs(self.client.events(goal=job["goal"], all_pages=True), job["id"])

    def _talk_delivered(self, jid: str) -> None:
        """A talk job that ended: no longer held, its session watched like any finished job's."""
        self.held.pop(jid, None)
        self._finished.add(jid)
        self._finished_inbox.add(jid)

    def _resume(self, a, job, s, ref, info, backend, worker, first: str | None = None, *,
                count_resume: bool = True, resume_reason: str | None = None,
                before_emit=None) -> bool:
        jid, att = job["id"], int(job.get("attempt") or 1)
        mem = self.mem.get((jid, att)) or recovery.Memory()
        if worker is None:
            self._lost(job, "worker unknown", key_part="worker")
            return False
        host = s.get("agent_host") or worker.host
        if not self._preflight_ok(worker, host):
            blocked = self._why_blocked(worker, host)
            self.log(f"{jid}: resume waits: {self.paused or blocked}")
            if blocked:
                self._wait_note(job, blocked)
            return False
        agent = self._agent_def(host)
        ad = self.adapter(worker)
        before = getattr(ad, "before_start", None)
        if callable(before):
            try:
                before(job, worker, self._ctx())
            except Exception as e:  # noqa: BLE001
                self.log(f"{jid}: before_start (resume) failed: {type(e).__name__}: {e}")
        try:
            text = ad.resume_text(job)
        except TemplateError as e:
            text = "Continue the job where you left off."
            self.log(f"{jid}: resume text: {e}")
        agent_session = s.get("agent_session")
        one_shot = backend.name in ONE_SHOT_BACKENDS
        talk = job.get("mode") == TALK
        if a.fresh or not naming.resumable(agent, agent_session):
            agent_session = self.new_uuid() if agent is not None and agent.session == "assign" else None
            argv = naming.agent_argv(agent, worker.args, session_id=agent_session,
                                     title=s.get("title"), headless=one_shot)
            how = "fresh"
        else:
            argv = naming.agent_argv(agent, worker.args, resume_id=agent_session, headless=one_shot)
            how = a.kind
        if first is not None:
            text = first    # a sleeping session woken by queued words (`sleeping.py`)
        if talk:
            text = ""       # a talk session never gets a harness command; his words follow at rest
        woken = before_emit() if callable(before_emit) else None
        if before_emit is not None and not woken:
            return False    # nothing is started for a wake the core does not take
        if woken:
            key = f"{woken}:resumed"    # its own for each wake
        else:   # its own for each terminal: a count starts again with the runner
            key = f"{s['id']}:{'rotate' if resume_reason else 'resume'}:{att}:{uuid.uuid4().hex[:12]}"
        body = {"session": s["id"], "how": how, "agent_session": agent_session, "status": "starting"}
        if resume_reason:
            body["reason"] = resume_reason
        prompt_flag = "" if (one_shot or agent is None) else agent.prompt_flag
        started_ref = None
        stopping = False
        try:
            if a.kind == "in_place":
                line_argv = [*argv, *(([prompt_flag, text] if prompt_flag else [text]) if text else [])]
                turn = backend.send_line(ref, line_argv, self._env(jid))
                next_mem = recovery.after_resume(mem, new_terminal=False, fresh=how == "fresh",
                                                 turn=turn, now=self.now)
            else:
                if info.exists:
                    stopping = True
                    backend.stop(ref)
                    stopping = False
                    self._drop_live_row(backend.name, info.name, info.address)
                labels = dict(s.get("labels") or {})
                if before_emit:
                    labels[WAKE_LABEL] = "1"
                else:
                    labels[RESUMED_LABEL] = key
                    if agent_session:
                        labels[AGENT_SESSION_LABEL] = agent_session
                new = backend.start(SessionSpec(
                    name=s.get("terminal_name") or naming.session_name(job["goal"], worker.name, jid, att),
                    cwd=s.get("cwd") or s.get("run_dir") or self.state_dir, argv=argv,
                    first_message=text, prompt_flag=prompt_flag,
                    labels=labels,
                    env=self._env(jid), space=s.get("space"), tab=(s.get("labels") or {}).get("herdr.tab"),
                    keep=True))
                started_ref = new
                body.update(terminal_name=new.terminal_name, terminal_address=new.terminal_address)
                next_mem = recovery.after_resume(mem, new_terminal=True, fresh=how == "fresh", now=self.now)
        except BackendError as e:
            if woken and not talk:
                # the clock, not this pass's time: a start that times out can take longer than the wait
                self.sleeping.start_failed(woken, f"{jid}: the terminal {s.get('terminal_name')}", e, self.clock())
                self._unwoken.setdefault(jid, [None, None, "its session could not be woken"])
            else:
                self.log(f"{jid}: resume ({how}) failed: {e}")
            if talk:
                if self.talking.talk_retry(job, "resume", e):
                    return False
                self._lost(job, f"talk: resume failed: {e}"[:300], key_part="resume")
                return False
            if stopping and not count_resume:
                # a rotation whose old terminal still runs: what was typed into it still counts
                m = replace(mem)
            else:
                m = recovery.after_resume(mem, new_terminal=a.kind == "new_terminal", fresh=how == "fresh")
                m.resume_pending = False
            m.resume_failed = True
            self.mem[(jid, att)] = m
            return False
        if started_ref is not None:
            tab_text = naming.ticket_tab_text(job, worker.name)
            if tab_text:
                self._name_tab(backend, started_ref, jid, naming.tab_title(job["goal"], tab_text), job["goal"])
        self.mem[(jid, att)] = next_mem
        m = self.mem[(jid, att)]
        if not count_resume:
            m.resumes = mem.resumes
        if talk:
            self.talking.talk_worked(jid, "resume")
            m.talk_since, m.busy_seen, m.typed_here = self.now, False, 0
            m.restarted, m.reported = False, False
            m.talk_wait_first = False   # nothing is typed at a resume, so no first turn to wait for
            m.talk_base = 0 if a.kind == "new_terminal" else int(info.turn or 0)
        self.emit("session.resumed", body, job=jid, key=key)
        self.log(f"{jid}: resumed {s.get('terminal_name')} ({how})")
        if how == "fresh":
            self._lookups.pop(s["id"], None)
            self._look_up(job, s["id"], agent, s.get("cwd") or "", text)
            if talk:
                self.talking.fresh_note(job, worker)
        return True
