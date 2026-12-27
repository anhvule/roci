"""The HTTP API's routes (CONTRACTS § 15), independent of the socket layer.

`Api(store, registry, results_dir=…).handle(Request) -> Response`. Every state change is a
`store.record(event)`; the API never writes a projection row. The operational writes it does
make are the job-token hashes and the runner last-seen stamps in `kv`.

Callers:
- The owner's side (CLI, board, Telegram): goals, jobs, questions, effects, say, admin.
  Question views resolve the asking agent from the saved job when available.
  Goal views derive the Herdr tab name and pending owner message count from saved state.
  Machine and Usage views apply the instance's agent exclusions to saved telemetry.
  These stamp `actor = owner_actor` (the config's `[owner] actor`) and `source = via`.
- Runners: `runner/lease`, `runner/heartbeat`, and plain `POST /v1/events`.
- Sessions, with a job token (`Authorization: Bearer <token>`): `jobs/{own}/result|ask|
  handoff|progress`, files, and `POST /v1/events` for their own job (never a result or a
  question: those take the dedicated routes and their checks). `actor` comes from the token,
  never from the body. A request that carries a job token may not use the owner's routes.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import tempfile
import threading
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Callable
from urllib.parse import quote, unquote

from .. import __version__, ids
from ..config import (AUTO_AGENT, AUTO_MACHINE, delegation_config, machine_accounts,
                      machine_priority, machine_worker_overrides, routing_config)
from ..engine import ApplyError, goal_created_event
from ..engine import talk as talk_apply
from ..engine.announce import announce_text
from ..model import (GOAL_FINAL, JOB_ACTIVE, JOB_CLEANABLE, JOB_HOLDS_LEASE, TAP_VIA, VIA, WORDS_MAX, Event,
                     GoalView, validate_inputs_set, validate_question, validate_result)
from ..packs import agent_disabled, agents_fully_off, agents_off, question_view
from ..quota import QuotaTracker, job_role
from ..router import QuotaRouter
from ..runner.naming import saved_tab_title
from ..runtime.effects import self_fix_status
from ..scrub import scrub as shared_scrub
from . import files, pack_store, tokens

log = logging.getLogger("roci.api")

LEASE_S = 90
MACHINE_ONLINE_S = 120
MAX_JSON = 1024 * 1024
SCREEN_MAX_LINES = 60
ALLOWED_KEYS = {
    "y": ("y", "enter"),
    "enter": ("enter",),
    "esc": ("esc",),
    "ctrl-c": ("ctrl+c",),
}
# Core defaults for `[owner] actor` / `name` (CONTRACTS § 17); the core names no one.
DEFAULT_OWNER_ACTOR = "owner"
DEFAULT_OWNER_NAME = "Owner"

# What a session may append through `POST /v1/events` with its token. `job.result` and
# `question.asked` are left out on purpose: only `jobs/{id}/result|ask` validate them.
TOKEN_EVENT_TYPES = ("job.progress", "job.handoff", "job.waiting", "job.resumed")


class ApiError(Exception):
    def __init__(self, status: int, kind: str, message: str):
        super().__init__(message)
        self.status, self.kind, self.message = status, kind, message


def bad(msg):
    return ApiError(400, "bad_request", msg)


def not_found(msg):
    return ApiError(404, "not_found", msg)


def forbidden(msg):
    return ApiError(403, "forbidden", msg)


def conflict(msg):
    return ApiError(409, "conflict", msg)


@dataclass
class Request:
    method: str
    path: str
    query: dict = field(default_factory=dict)       # name -> last value
    headers: dict = field(default_factory=dict)     # lower-case name -> value
    body: bytes = b""
    rfile: Any = None                               # raw body stream (file upload only)
    length: int | None = None

    def header(self, name: str, default=None):
        return self.headers.get(name.lower(), default)

    def token(self) -> str | None:
        auth = self.header("authorization") or ""
        if auth.lower().startswith("bearer "):
            return auth[7:].strip() or None
        return self.header("x-roci-token") or None


@dataclass
class Response:
    status: int = 200
    data: Any = None
    raw: bytes | None = None
    ctype: str = "application/json"
    file: str | None = None          # stream this file
    stream: dict | None = None       # SSE: {after, goal, type}
    headers: dict | None = None      # optional extra HTTP response headers

    @staticmethod
    def error(e: ApiError) -> "Response":
        return Response(e.status, {"error": {"kind": e.kind, "message": e.message}})


_ID = r"[1-9][0-9]*"
ROUTES = [
    ("GET", r"/v1/health", "health"),
    ("GET", r"/v1/now", "now"),
    ("GET", r"/v1/stream", "stream"),
    ("GET", r"/v1/events", "list_events"),
    ("POST", r"/v1/events", "post_event"),
    ("GET", r"/v1/goals", "list_goals"),
    ("POST", r"/v1/goals", "create_goal"),
    ("GET", rf"/v1/goals/(?P<id>G-{_ID})", "get_goal"),
    ("POST", rf"/v1/goals/(?P<id>G-{_ID})/(?P<action>pause|resume|stop|park|clean)", "goal_action"),
    ("POST", rf"/v1/goals/(?P<id>G-{_ID})/inputs", "goal_inputs"),
    ("POST", rf"/v1/goals/(?P<id>G-{_ID})/words", "goal_words"),
    ("POST", rf"/v1/goals/(?P<id>G-{_ID})/message", "goal_message"),
    ("POST", rf"/v1/goals/(?P<id>G-{_ID})/open", "goal_open"),
    ("GET", rf"/v1/goals/(?P<id>G-{_ID})/session", "goal_session"),
    ("GET", rf"/v1/goals/(?P<id>G-{_ID})/screen", "goal_screen"),
    ("GET", r"/v1/jobs", "list_jobs"),
    ("GET", rf"/v1/jobs/(?P<id>J-{_ID})", "get_job"),
    ("GET", rf"/v1/jobs/(?P<id>J-{_ID})/screen", "job_screen"),
    ("POST", rf"/v1/jobs/(?P<id>J-{_ID})/keys", "job_keys"),
    ("POST", rf"/v1/jobs/(?P<id>J-{_ID})/(?P<action>retry|cancel|message)", "job_action"),
    ("POST", rf"/v1/jobs/(?P<id>J-{_ID})/(?P<action>result|ask|handoff|progress)", "job_write"),
    ("POST", rf"/v1/jobs/(?P<id>J-{_ID})/delegate", "job_delegate"),
    ("POST", r"/v1/delegate", "delegate"),
    ("PUT", rf"/v1/jobs/(?P<id>J-{_ID})/files/(?P<name>.*)", "put_file"),
    ("GET", rf"/v1/jobs/(?P<id>J-{_ID})/files/(?P<name>.*)", "get_file"),
    ("GET", r"/v1/questions", "list_questions"),
    ("POST", rf"/v1/questions/(?P<id>Q-{_ID})/answer", "answer"),
    ("POST", rf"/v1/effects/(?P<id>E-{_ID})/(?P<action>approve|decline)", "effect_action"),
    ("POST", r"/v1/say", "say"),
    ("GET", r"/v1/chat/recent", "chat_recent"),
    ("GET", r"/v1/workflows", "workflows"),
    ("GET", r"/v1/workers", "workers"),
    ("GET", r"/v1/agents", "agents"),
    ("GET", r"/v1/machines", "machines"),
    ("GET", r"/v1/quotas", "quotas"),
    ("POST", r"/v1/quotas/report", "quota_report"),
    ("POST", r"/v1/quotas/refresh", "quota_refresh"),
    ("GET", r"/v1/usage", "usage"),
    ("GET", r"/v1/routing/audit", "routing_audit"),
    ("GET", r"/v1/routing/preview", "routing_preview"),
    ("GET", r"/v1/rules", "list_rules"),
    ("POST", r"/v1/rules", "add_rule"),
    ("DELETE", r"/v1/rules/(?P<id>[0-9]+)", "delete_rule"),
    ("GET", r"/v1/packs/(?P<pack>[^/]+)/store", "pack_store_list"),
    ("GET", r"/v1/packs/(?P<pack>[^/]+)/store/(?P<ns>[^/]+)", "pack_store_manifest"),
    ("GET", r"/v1/packs/(?P<pack>[^/]+)/store/(?P<ns>[^/]+)/files/(?P<name>.*)", "pack_store_get"),
    ("PUT", r"/v1/packs/(?P<pack>[^/]+)/store/(?P<ns>[^/]+)/files/(?P<name>.*)", "pack_store_put"),
    ("DELETE", r"/v1/packs/(?P<pack>[^/]+)/store/(?P<ns>[^/]+)/files/(?P<name>.*)", "pack_store_delete"),
    ("POST", r"/v1/admin/(?P<action>pause|resume)", "admin"),
    ("GET", r"/v1/restart", "restart_status"),
    ("POST", r"/v1/restart", "restart_want"),
    ("POST", r"/v1/runner/lease", "lease"),
    ("POST", r"/v1/runner/heartbeat", "heartbeat"),
]
_COMPILED = [(m, re.compile(p + r"\Z"), h) for m, p, h in ROUTES]

# Routes a request carrying a job token may use; every GET is allowed too.
_TOKEN_ROUTES = {"job_write", "job_delegate", "put_file", "post_event"}
_TOKEN_REFUSAL = {
    "answer": "a job token cannot answer a question",
    "say": "a job token cannot speak for the owner",
    "effect_action": "a job token cannot approve or decline an effect",
}


def _csv(v):
    if v is None or v == "":
        return None
    parts = [p for p in str(v).split(",") if p]
    return parts[0] if len(parts) == 1 else parts


def _step_dict(s) -> dict:
    d = {k: v for k, v in asdict(s).items() if k != "raw"}
    d["for"] = d.pop("for_")
    d["enter"] = [f"{k}:{a}" if a is not None else k for k, a in s.enter]
    d["after"] = s.after[2] if s.after else None
    return d


class Api:
    def __init__(self, store, registry=None, *, results_dir: str, base_url: str = "",
                 machine: str = "local", clock: Callable[[], str] = ids.utc_now,
                 on_append: Callable[[], None] | None = None, board=None, lease_s: int = LEASE_S,
                 owner_actor: str = DEFAULT_OWNER_ACTOR, owner_name: str = DEFAULT_OWNER_NAME,
                 machines=None, state_dir: str | None = None, config=None, quota_probe=None):
        self.store, self.registry = store, registry
        # `HostProbe` of this machine for `POST /v1/quotas/refresh` (None: runners refresh alone)
        self.quota_probe = quota_probe
        self._refresh_lock = threading.Lock()
        # where a goal's `machine` input may place its jobs: the core's machine and `[machines]`
        self.machines = [machine, *[m for m in machines or () if m != machine]]
        self.owner_actor, self.owner_name = owner_actor, owner_name
        self.results_dir, self.base_url, self.machine = results_dir, base_url, machine
        self.state_dir = state_dir or os.path.dirname(os.path.abspath(os.path.expanduser(results_dir)))
        self.pack_store = pack_store.PackStore(self.state_dir)
        self.config = config
        self.clock, self.on_append, self.board, self.lease_s = clock, on_append, board, lease_s
        self.quotas = QuotaTracker(store, config, clock=clock)
        self.router = QuotaRouter(config, home_machine=machine)
        self._cond = threading.Condition()
        # One lease pass at a time, so two runners never count the same free capacity.
        self._lease_lock = threading.Lock()
        self._stopping = False
        self._bad_times: set = set()     # jobs whose unreadable times are already logged
        self._maybe_seed_usage()

    def _maybe_seed_usage(self) -> None:
        """Optional pack `[quotas] seed = "adapters.mod.fn"` hook, invoked once when
        `[quotas] seed_on_start = true` in instance config."""
        if self.config is None or self.registry is None:
            return
        qcfg = self.config.section("quotas")
        if not qcfg.get("seed_on_start"):
            return
        for p in self.registry.packs.values():
            pq = (p.raw or {}).get("quotas")
            ref = pq.get("seed") if isinstance(pq, dict) else None
            if not isinstance(ref, str) or not ref:
                continue
            try:
                fn = self.registry.load_class(ref, p.name)
                if callable(fn):
                    fn(self.store, self.config)
            except Exception:  # noqa: BLE001 — seeding never prevents startup
                log.exception("quota seeding of pack %s failed", p.name)
                continue

    # --- plumbing -------------------------------------------------------------

    def route(self, method: str, path: str):
        """`(handler name, params)`; ApiError 404/405 when no route matches."""
        allowed = []
        for m, rx, h in _COMPILED:
            mt = rx.match(path)
            if mt:
                if m == method:
                    return h, mt.groupdict()
                allowed.append(m)
        if allowed:
            raise ApiError(405, "method_not_allowed", f"{method} is not allowed on {path}")
        raise not_found(f"no route {method} {path}")

    def handle(self, req: Request) -> Response:
        try:
            if not req.path.startswith("/v1/") and req.method == "GET":
                return self._board(req)
            name, params = self.route(req.method, req.path)
            if req.token() and req.method != "GET" and name not in _TOKEN_ROUTES:
                raise forbidden(_TOKEN_REFUSAL.get(
                    name, "a job token may only write to its own job (result, ask, handoff, "
                          "progress, files, events)"))
            return getattr(self, "r_" + name)(req, **params)
        except ApiError as e:
            return Response.error(e)

    def notify(self) -> None:
        """Wake SSE streams (and the core, through `on_append`) after new events."""
        with self._cond:
            self._cond.notify_all()
        if self.on_append:
            try:
                self.on_append()
            except Exception:
                log.exception("waking the core failed")

    def wait(self, timeout: float) -> None:
        with self._cond:
            if not self._stopping:
                self._cond.wait(timeout)

    def stop(self) -> None:
        with self._cond:
            self._stopping = True
            self._cond.notify_all()

    @property
    def stopping(self) -> bool:
        return self._stopping

    def _json(self, req: Request) -> dict:
        if not req.body:
            return {}
        if len(req.body) > MAX_JSON:
            raise ApiError(413, "too_large", "a JSON body is at most 1 MB")
        try:
            data = json.loads(req.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as e:
            raise bad(f"the body is not valid JSON: {e}") from None
        if not isinstance(data, dict):
            raise bad("the body must be a JSON object")
        return data

    def _append(self, ev: Event, status: int = 200) -> Response:
        dup = False
        if ev.key:
            ev = ev.copy()
            ev.key, dup = self._free_key(ev.key)
        stored = self.store.record(ev)
        if not dup:
            self.notify()
        if stored.rejected:
            raise conflict(stored.rejected)
        return Response(status, {"seq": stored.seq, "duplicate": dup, "event": stored.to_dict()})

    def _free_key(self, key: str) -> tuple:
        """`(key to record under, duplicate?)`. An event the fold rejected must not claim its
        key for good, or one mistimed call would block that action: a rejected holder passes
        the key on to `key~1`, `key~2`, ... An accepted holder makes the call a duplicate."""
        for n in range(1000):
            k = key if n == 0 else f"{key}~{n}"
            held = self.store.event_by_key(k)
            if held is None:
                return k, False
            if not held.body.get("_rejected"):
                return k, True
        raise conflict(f"too many rejected tries under key {key}")

    @staticmethod
    def _job_key(rec: dict, key):
        """A key from a session is scoped to its own job, so it cannot take another job's key."""
        if key in (None, ""):
            return None
        if not isinstance(key, str):
            raise bad("key must be text")
        prefix = rec["job"] + ":"
        return key if key.startswith(prefix) else prefix + key

    def _you(self, type_: str, body: dict, via: str, **refs) -> Event:
        return Event(type_, body, source=via, actor=self.owner_actor, ts=self.clock(), **refs)

    @staticmethod
    def _via(data: dict, default: str = "cli") -> str:
        via = data.get("via", default)
        if via not in VIA:
            raise bad(f"via must be one of {', '.join(VIA)}")
        return via

    @staticmethod
    def _text(data: dict, name: str = "text") -> str:
        t = data.get(name)
        if not isinstance(t, str) or not t.strip():
            raise bad(f"{name} is required")
        return t

    def _goal(self, gid: str) -> dict:
        g = self.store.get_goal(gid)
        if g is None:
            raise not_found(f"unknown goal {gid}")
        return g

    def _announced(self, goals: list) -> list:
        """Goal rows with `announce`: their workflow's own announcement text, when it has one,
        while the goal is not done or dropped (a finished goal shows its plain state)."""
        for g in goals:
            if g.get("state") in GOAL_FINAL:
                continue
            wf = self.registry.workflow(g.get("workflow")) if self.registry and g.get("workflow") else None
            text = announce_text(wf, g) if wf is not None else None
            if text:
                g["announce"] = text
        return goals

    def _job(self, jid: str) -> dict:
        j = self.store.get_job(jid)
        if j is None:
            raise not_found(f"unknown job {jid}")
        return self._jv(j)

    def _jv(self, job):
        """A job as the API shows it: the worker with an alias resolved and its `agent` filled
        (an old job of `build-codex` with no agent reads as build on codex)."""
        fn = getattr(self.registry, "job_view", None)
        return fn(job) if callable(fn) and isinstance(job, dict) else job

    def _effs(self, rows) -> list:
        """Effects with the description the effect worker made for the tap (kept in kv when the
        event carried none), so the board shows what a tap sends, not only its kind (G-83)."""
        out = []
        for e in rows:
            if isinstance(e, dict):
                d = e.get("describe")
                if not d:
                    raw = self.store.kv_get("effect:describe:" + str(e.get("id")))
                    try:
                        d = json.loads(raw) if raw else None
                    except ValueError:
                        d = None
                    if isinstance(d, dict):
                        e = {**e, "describe": d}
                if e.get("state") == "waiting_tap" and isinstance(d, dict) and d.get("broken"):
                    fx = self_fix_status(self.store, e.get("goal"), since=e.get("created"))
                    if fx:
                        e = {**e, "self_fix": fx}
            out.append(e)
        return out

    def _qvs(self, questions) -> list:
        return [question_view(self.store, self.registry, q) for q in questions]

    def _jvs(self, jobs) -> list:
        return [self._jv(j) for j in jobs]

    def _token(self, req: Request, jid: str) -> dict:
        """The token record for a job-scoped write to `jid`, or 401/403."""
        tok = req.token()
        if not tok:
            raise ApiError(401, "unauthorized", "this route needs the job token (ROCI_TOKEN)")
        rec = tokens.lookup(self.store, tok)
        if rec is None:
            raise ApiError(401, "unauthorized", "unknown job token")
        if rec["job"] != jid:
            raise forbidden(f"this token is for {rec['job']}, not {jid}")
        j = self._job(jid)
        why = tokens.refusal(rec, j)
        if why:
            raise forbidden(why)
        return rec

    @staticmethod
    def _session_event(rec: dict, type_: str, body: dict, now: str, key=None) -> Event:
        return Event(type_, body, source=f"runner:{rec.get('machine') or rec.get('runner')}",
                     actor=f"worker:{rec.get('worker')}", job=rec["job"], key=key, ts=now)

    def _board(self, req: Request) -> Response:
        board = self.board
        if board is None:
            try:
                import importlib
                board = getattr(importlib.import_module("roci.board"), "handle", None)
            except ImportError:
                board = None
        if callable(board):
            out = board(self, req)
            if out is not None:
                return out
        if req.path in ("/", "/index.html"):
            html = ("<!doctype html><meta charset=utf-8><title>Roci</title>"
                    "<p>Roci is running. The board is not installed yet. "
                    "See <a href=\"v1/now\">v1/now</a>.</p>")
            return Response(200, raw=html.encode(), ctype="text/html; charset=utf-8")
        raise not_found(f"no page {req.path}")

    # --- health, now, stream, events ------------------------------------------------

    def _paused(self) -> list:
        return [k[len("fold:paused:"):] for k in self.store.kv_keys("fold:paused:")]

    def r_health(self, req):
        started = self.store.kv_get("fold:core.started")
        runners = {k[len("fold:runner:"):]: self.store.kv_get(k)
                   for k in self.store.kv_keys("fold:runner:")}
        # `runner.online` is stored once per 10 minutes; every lease and heartbeat stamps this
        for k in self.store.kv_keys("api:machine:"):
            m, ts = k[len("api:machine:"):], self.store.kv_get(k)
            if ts and ts > (runners.get(m) or ""):
                runners[m] = ts
        now = self.clock()
        return Response(200, {"ok": True, "version": __version__, "machine": self.machine,
                              "time": now, "last_seq": self.store.last_seq(),
                              "paused": self._paused(),
                              "core_started": json.loads(started) if started else None,
                              "runners": runners,
                              "machines": self._all_machines(now),
                              "cursors": [{k: c.get(k) for k in ("name", "last_poll", "fails", "last_error")}
                                          for c in self.store.list_cursors()]})

    def r_now(self, req):
        s = self.store
        goals = s.active_goals()
        parked = s.list_goals(state="parked")
        live = {g["id"] for g in goals} | {g["id"] for g in parked}
        jobs = [j for j in s.list_jobs(state=list(JOB_ACTIVE)) if j.get("goal") in live]
        return Response(200, {
            "time": self.clock(), "paused": self._paused(),
            "goals": self._announced(goals), "parked": self._announced(parked),
            "questions": self._qvs(s.list_questions(state="open", asked_of="you")),
            "effects": self._effs(s.list_effects(state="waiting_tap")),
            "jobs": self._jvs(jobs)})

    def r_stream(self, req):
        last = req.header("last-event-id") or req.query.get("after")
        try:
            after = int(last) if last not in (None, "") else self.store.last_seq()
        except ValueError:
            raise bad("Last-Event-ID must be an event seq") from None
        return Response(200, stream={"after": after, "goal": req.query.get("goal"),
                                     "type": _csv(req.query.get("type"))})

    def stream_events(self, spec: dict, after: int, limit: int = 200) -> list:
        return self.store.events(after=after, goal=spec.get("goal"), type=spec.get("type"),
                                 limit=limit)

    def r_list_events(self, req):
        q = req.query
        try:
            after = int(q.get("after") or 0)
            limit = min(int(q.get("limit") or 200), 1000)
            before = int(q["before"]) if q.get("before") not in (None, "") else None
        except ValueError:
            raise bad("after, before and limit must be numbers") from None
        order = q.get("order") or "asc"
        if order not in ("asc", "desc"):
            raise bad("order must be asc or desc")
        desc = order == "desc"
        type_ = _csv(q.get("type"))
        if q.get("goal") and not q.get("job"):
            # A goal's events include link events that touched it through body._goals.
            types = None if type_ is None else ([type_] if isinstance(type_, str) else type_)
            evs = [e for e in self.store.goal_events(q["goal"])
                   if e.seq > after and (before is None or e.seq < before)
                   and (types is None or e.type in types)]
            evs = (evs[::-1] if desc else evs)[:limit]
        else:
            evs = self.store.events(after=after, goal=q.get("goal"), type=type_,
                                    job=q.get("job"), limit=limit, before=before, desc=desc)
        return Response(200, {"events": [e.to_dict() for e in evs]})

    def r_post_event(self, req):
        data = self._json(req)
        if not isinstance(data.get("type"), str) or not data["type"]:
            raise bad("type is required")
        if not isinstance(data.get("body", {}), dict):
            raise bad("body must be an object")
        now = self.clock()
        if req.token():
            rec = tokens.lookup(self.store, req.token())
            if rec is None:
                raise ApiError(401, "unauthorized", "unknown job token")
            jid = data.get("job") or rec["job"]
            self._token(req, jid)
            if data["type"] not in TOKEN_EVENT_TYPES:
                raise forbidden(f"a job token may append only {', '.join(TOKEN_EVENT_TYPES)}")
            body = {k: v for k, v in (data.get("body") or {}).items() if not k.startswith("_")}
            return self._append(self._session_event(rec, data["type"], body, now,
                                                    self._job_key(rec, data.get("key"))))
        d = {k: data.get(k) for k in ("type", "body", "goal", "job", "question", "actor", "key", "ts")}
        d["source"] = data.get("source") or "api"
        d["ts"] = d["ts"] or now
        d["body"] = {k: v for k, v in (d["body"] or {}).items() if k not in ("_rejected", "_goals")}
        try:
            ev = Event.from_dict(d)
        except (TypeError, ValueError) as e:
            raise bad(str(e)) from None
        resp = self._append(ev)
        self._after_event_telemetry(ev, now)
        return resp

    def _after_event_telemetry(self, ev: Event, now: str) -> None:
        """Update rolling usage ledger, routing audit actuals, and reactive rate-limit state."""
        t = ev.type
        b = ev.body or {}
        if t == "quota.rate_limited" and isinstance(b.get("agent"), str) and b.get("cooldown_until"):
            self.quotas.record_rate_limit(
                b.get("account"), b["agent"], machine=b.get("machine"),
                cooldown_until=b["cooldown_until"], reason=str(b.get("reason") or "rate limited"),
                job=ev.job or b.get("job"), now=now,
            )
            return
        if t in ("job.result", "job.lost", "job.cancelled") and ev.job:
            j = self.store.get_job(ev.job)
            if j is None:
                return
            outcome = (b.get("verdict") or "ok") if t == "job.result" else t.split(".", 1)[1]
            self.quotas.record_job_completion(
                self._jv(j), self.store.list_sessions(job=ev.job),
                b if t == "job.result" else None, outcome, now=now,
            )
            return
        if t == "job.usage" and ev.job and isinstance(b.get("usage"), dict):
            j = self.store.get_job(ev.job)
            if j is None:
                return
            res = j.get("result") if isinstance(j.get("result"), dict) else {}
            outcome = b.get("verdict") or res.get("verdict") or j.get("state") or "ok"
            self.quotas.record_job_completion(
                self._jv(j), self.store.list_sessions(job=ev.job),
                {"usage": b["usage"]}, outcome, now=now,
            )

    # --- goals ----------------------------------------------------------------------

    def r_list_goals(self, req):
        q = req.query
        return Response(200, {"goals": self._announced(self.store.list_goals(
            state=_csv(q.get("state")), parent=q.get("parent"), pack=q.get("pack"), kind=q.get("kind"),
            since=q.get("since") or None))})

    _ORIGIN_INPUT_KEYS = (
        "permalink", "url", "start", "source", "kind", "channel", "channel_name",
        "author", "asked_by", "repo", "ticket", "mc", "slug",
    )
    _DOC_PRIORITY = {
        "findings.md": 0, "decisions.md": 1, "index.md": 2, "handoff.md": 3,
        "plan.md": 4, "summary.md": 5, "report.html": 6,
    }

    @classmethod
    def _origin_inputs(cls, inp: dict | None) -> dict:
        if not isinstance(inp, dict):
            return {}
        out = {}
        for k in cls._ORIGIN_INPUT_KEYS:
            v = inp.get(k)
            if isinstance(v, str) and v.strip():
                out[k] = v.strip()[:600]
        if isinstance(inp.get("count"), int):
            out["count"] = inp["count"]
        excerpt = inp.get("text_excerpt")
        if isinstance(excerpt, str) and excerpt.strip():
            out["text_excerpt"] = excerpt.strip()[:4000]
        return out

    def _goal_store_namespace(self, g: dict, jobs: list) -> str | None:
        pack = g.get("pack")
        if not pack or not self.pack_store:
            return None
        cands = []
        inp = g.get("inputs") or {}
        for k in ("mc", "slug", "namespace"):
            v = inp.get(k)
            if isinstance(v, str) and v.strip():
                cands.append(v.strip())
        for j in reversed(jobs):
            res = j.get("result")
            if isinstance(res, dict):
                for item in res.get("next") or ():
                    if isinstance(item, dict):
                        ni = item.get("inputs") or {}
                        for k in ("mc", "slug", "namespace"):
                            v = ni.get(k)
                            if isinstance(v, str) and v.strip():
                                cands.append(v.strip())
        seen = set()
        for ns in cands:
            if ns in seen:
                continue
            seen.add(ns)
            try:
                safe_ns = pack_store.safe_part(ns, "namespace")
            except pack_store.StoreError:
                continue
            if self.pack_store.manifest(pack, safe_ns) is not None:
                return safe_ns
        gid = str(g.get("id") or "")
        m = re.fullmatch(r"G-(\d+)", gid, re.I)
        if m:
            suffix = f"-g{m.group(1)}"
            for rec in self.pack_store.list_namespaces(pack):
                name = str(rec.get("namespace") or "")
                if name.lower().endswith(suffix):
                    return name
        return None

    def _goal_files(self, g: dict, jobs: list) -> list:
        out = []
        pack = g.get("pack")
        ns = self._goal_store_namespace(g, jobs)
        if pack and ns:
            manifest = self.pack_store.manifest(pack, ns) or {}
            fmap = manifest.get("files") if isinstance(manifest.get("files"), dict) else {}
            store_rows = []
            for rel, meta in fmap.items():
                if not isinstance(rel, str) or not rel or any(p.startswith(".") for p in rel.split("/")):
                    continue
                low = rel.lower()
                prio = self._DOC_PRIORITY.get(low, 10 if low.startswith("tickets/") else 20)
                store_rows.append((prio, rel, meta if isinstance(meta, dict) else {}))
            store_rows.sort(key=lambda x: (x[0], x[1]))
            for _, rel, meta in store_rows[:50]:
                out.append({
                    "name": rel,
                    "source": "store",
                    "pack": pack,
                    "namespace": ns,
                    "size": meta.get("size"),
                    "url": f"v1/packs/{quote(pack, safe='')}/store/{quote(ns, safe='')}/files/{quote(rel, safe='/')}",
                })
        if self.results_dir:
            for j in jobs:
                jdir = files.job_dir(self.results_dir, j["id"])
                if not os.path.isdir(jdir):
                    continue
                found = []
                for root, dirs, names in os.walk(jdir):
                    dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                    for fn in sorted(names):
                        if fn.startswith("."):
                            continue
                        full = os.path.join(root, fn)
                        rel = os.path.relpath(full, jdir).replace(os.sep, "/")
                        try:
                            sz = os.path.getsize(full)
                        except OSError:
                            sz = None
                        found.append((rel, sz))
                        if len(found) >= 40:
                            break
                    if len(found) >= 40:
                        break
                for rel, sz in found:
                    out.append({
                        "name": rel,
                        "source": "job",
                        "job": j["id"],
                        "size": sz,
                        "url": f"v1/jobs/{quote(j['id'], safe='')}/files/{quote(rel, safe='/')}",
                    })
        return out

    def _goal_usage(self, goal_id: str, jobs: list) -> dict | None:
        rows = self.store.list_usage(goal=goal_id)
        dur_s = 0.0
        for j in jobs:
            if j.get("created") and j.get("updated") and j.get("state") not in JOB_ACTIVE:
                try:
                    dt = ids.seconds_between(j["created"], j["updated"])
                    if dt > 0:
                        dur_s += dt
                except Exception as e:  # noqa: BLE001
                    if j["id"] not in self._bad_times:      # the board asks again and again
                        self._bad_times.add(j["id"])
                        log.warning("%s: run time not counted: %s: %s", j["id"], type(e).__name__, e)
        if not rows:
            return {"duration_s": round(dur_s, 1), "turns": 0} if dur_s > 0 else None
        cost = sum(float(r.get("cost_usd") or 0) for r in rows)
        in_tok = sum(int(r.get("input_tokens") or 0) for r in rows)
        out_tok = sum(int(r.get("output_tokens") or 0) for r in rows)
        models = sorted({str(r["model"]) for r in rows if r.get("model")})
        agents = sorted({str(r["agent"]) for r in rows if r.get("agent")})
        led_dur = sum(float(r.get("duration_s") or 0) for r in rows)
        return {
            "cost_usd": round(cost, 4),
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "models": models,
            "agents": agents,
            "turns": len(rows),
            "duration_s": round(max(dur_s, led_dur), 1),
        }

    def r_get_goal(self, req, id):
        g = self._announced([self._goal(id)])[0]
        jobs = self.store.list_jobs(goal=id)
        sessions = [{**s, "tab_title": saved_tab_title(s, j)}
                    for j in jobs for s in self.store.list_sessions(job=j["id"])]
        children = self.store.list_goals(parent=id)
        out = {"goal": g, "jobs": self._jvs(jobs), "questions": self._qvs(self.store.list_questions(goal=id)),
               "effects": self._effs(self.store.list_effects(goal=id)),
               "timers": self.store.list_timers(goal=id),
               "children": children, "sessions": sessions}
        out["pending_messages"] = sum(
            item["sender"] == self.owner_actor
            for job in jobs if job["state"] in JOB_ACTIVE or job["state"] == "done"
            for item in self.store.inbox(job=job["id"])
        ) if g["state"] not in GOAL_FINAL else 0
        worker = self.goal_worker(id)
        if worker:
            out["worker"] = worker
        pg = self.store.get_goal(g["parent"]) if g.get("parent") else None
        if pg:
            out["parent_goal"] = {
                "id": pg["id"], "title": pg.get("title"), "kind": pg.get("kind"),
                "workflow": pg.get("workflow"), "state": pg.get("state"),
                "links": pg.get("links") or {}, "inputs": self._origin_inputs(pg.get("inputs")),
            }
        goal_files = self._goal_files(g, jobs)
        if goal_files:
            out["files"] = goal_files
        usage = self._goal_usage(id, jobs)
        if usage:
            out["usage"] = usage
        link_vals = set(self.store.link_values(g.get("links")))
        if pg:
            link_vals |= set(self.store.link_values(pg.get("links")))
        input_urls = set()
        for src in (g.get("inputs") or {}, (pg or {}).get("inputs") or {}):
            for k in ("permalink", "url", "start"):
                v = src.get(k)
                if isinstance(v, str) and v.startswith(("http://", "https://")):
                    input_urls.add(v)
        exclude = {id, g.get("parent"), *(c["id"] for c in children)}
        related = self.store.related_goals(link_vals, input_urls=input_urls, exclude=exclude, limit=8)
        if related:
            out["related"] = related
        return Response(200, out)

    def r_create_goal(self, req):
        data = self._json(req)
        kind, title = data.get("kind"), data.get("title")
        if not isinstance(kind, str) or not kind:
            raise bad("kind is required")
        if not isinstance(title, str) or not title.strip():
            raise bad("title is required")
        for name in ("inputs", "links"):
            if not isinstance(data.get(name, {}), dict):
                raise bad(f"{name} must be an object")
        self._check_machine(data.get("inputs") or {})
        inputs = data.get("inputs")
        if isinstance(inputs, dict) and any(inputs.get(k) not in (None, "") for k in ("agent", "ai")):
            # `--agent gpt` arrives as a word: store the agent's name, refuse a word no agent has
            inputs = self._normalise_inputs({k: v for k, v in inputs.items() if not (k == "ai" and "agent" in inputs)})
            ag = inputs.get("agent")
            if ag != AUTO_AGENT and self.registry is not None and hasattr(self.registry, "agent") \
                    and self.registry.agent(ag) is None:
                known = ", ".join(sorted(getattr(self.registry, "agents", {}) or {})) or "none"
                raise bad(f"unknown agent {str(ag)[:40]!r} (known: {known}, or 'auto')")
            data = {**data, "inputs": inputs}
        via = self._via(data)
        parent = data.get("parent")
        pg = self._goal(parent) if parent else None
        if self.registry is None:
            raise ApiError(503, "unavailable", "no packs are loaded")
        try:
            ev = goal_created_event(self.registry, kind, title, inputs=data.get("inputs"),
                                    links=data.get("links"), words=data.get("words") or title,
                                    parent=parent, parent_space=pg["space"] if pg else None,
                                    source=via, actor=self.owner_actor, key=data.get("key"), ts=self.clock())
        except ApplyError as e:
            raise bad(str(e)) from None
        resp = self._append(ev, status=201)
        resp.data["goal"] = resp.data["event"]["goal"]
        return resp

    def r_goal_inputs(self, req, id):
        """`{set: {name: value | null}, via}` -> `goal.inputs`: merged into the goal's inputs (null
        removes a key). The fold refuses it while a job of the goal is leased, running or waiting
        (409). It reaches the next job the goal starts; the engine also moves a job that has not
        started, or that failed or was lost (before a retry), to the worker the new inputs route to."""
        data = self._json(req)
        via = self._via(data)
        self._goal(id)
        sets = self._normalise_inputs(data.get("set"))
        errs = validate_inputs_set(sets)
        if errs:
            raise bad("; ".join(errs))
        refusal = self._agent_refusal(id, sets) or self._auto_merge_refusal(id, sets)
        if refusal:
            raise ApiError(409, "unsupported", refusal)
        resp = self._append(self._you("goal.inputs", {"set": sets}, via, goal=id))
        resp.data["inputs"] = self.store.get_goal(id).get("inputs")
        return resp

    def r_goal_words(self, req, id):
        """`{words, title?, via}` -> `goal.words`: update a queued goal's message (and derived
        title) before any non-talk job has started. Only workflows with `allow_edit_words = true`
        allow it (409 otherwise); the fold rejects it once any job has started (409)."""
        data = self._json(req)
        via = self._via(data)
        g = self._goal(id)
        wf = self.registry.workflow(g.get("workflow")) if self.registry and g.get("workflow") else None
        if wf is not None and not getattr(wf, "allow_edit_words", False):
            raise ApiError(409, "unsupported", f"{g['workflow']} goals do not support updating their message")
        raw = data.get("words")
        if not isinstance(raw, str) or not raw.strip():
            raise bad("words must be a non-empty string")
        words = raw.strip()
        if len(words) > WORDS_MAX:
            raise bad(f"words is longer than {WORDS_MAX} characters")
        body = {"words": words}
        if isinstance(data.get("title"), str) and data["title"].strip():
            body["title"] = data["title"].strip()[:120]
        resp = self._append(self._you("goal.words", body, via, goal=id))
        ng = self.store.get_goal(id) or {}
        resp.data["words"] = ng.get("words")
        resp.data["title"] = ng.get("title")
        return resp

    def _normalise_inputs(self, sets):
        """`ai` is the old word for `agent`: `ai=x` arrives as `agent=x`; an agent word the owner
        uses (`gpt`, `opus`) becomes the agent's name. Anything else passes unchanged."""
        if not isinstance(sets, dict):
            return sets
        out = dict(sets)
        if "ai" in out and "agent" not in out:
            out["agent"] = out.pop("ai")
        v = out.get("agent")
        if isinstance(v, str) and self.registry is not None and hasattr(self.registry, "agent"):
            a = self.registry.agent(v)
            out["agent"] = a.name if a is not None else v.strip().lower()
        if "agent" in out and "ai" not in out and out["agent"] is None:
            out["ai"] = None                    # removing the agent removes the old key too
        return out

    def goal_worker(self, gid: str):
        """The worker a goal runs on, when known: its newest job's, `inputs.worker`, or its
        workflow's `route` hook."""
        jobs = [j for j in self.store.list_jobs(goal=gid) if j.get("mode") not in ("cleanup", "talk")] or \
            self.store.list_jobs(goal=gid)
        if jobs:
            return jobs[-1].get("worker")
        g = self.store.get_goal(gid) or {}
        w = (g.get("inputs") or {}).get("worker")
        if isinstance(w, str) and w:
            return w
        reg = self.registry
        if reg is not None and g.get("workflow"):
            fn = getattr(reg.hooks_for(g["workflow"]), "route", None)
            if callable(fn):
                try:
                    routed = fn(self.store.goal_view(gid))
                except Exception as e:      # normal while the hook cannot decide for this goal yet
                    log.debug("route hook gave no worker for %s: %s: %s", gid, type(e).__name__, e)
                    routed = None
                if isinstance(routed, str) and routed:
                    return routed
        return None

    def _auto_merge_refusal(self, gid: str, sets: dict) -> str | None:
        """Enabling `auto_merge` is allowed only on workflows and workers that declare
        `allow_auto_merge = true`. Disabling is always allowed."""
        reg = self.registry
        if not isinstance(sets, dict) or sets.get("auto_merge") is not True or reg is None:
            return None
        g = self.store.get_goal(gid) or {}
        wf = reg.workflows.get(g.get("workflow")) if g.get("workflow") else None
        if wf is not None and not getattr(wf, "allow_auto_merge", False):
            return f"{gid}: workflow {wf.name} does not support auto-merge."
        worker = self.goal_worker(gid)
        if worker and hasattr(reg, "resolve"):
            w = reg.resolve(worker)[0]
            if w is not None and not getattr(w, "allow_auto_merge", False):
                return f"{gid}: {w.name} does not support auto-merge."
        return None

    def _agent_refusal(self, gid: str, sets: dict) -> str | None:
        """`roci set G-n agent=codex` on a goal whose worker is known and does not run on Codex:
        the refusal text at once (the gate says it later when routing learns the worker)."""
        reg = self.registry
        if not isinstance(sets, dict) or sets.get("agent") in (None, "") or reg is None \
                or not hasattr(reg, "pick_agent"):
            return None
        worker = self.goal_worker(gid)
        if not worker or reg.resolve(worker)[0] is None:
            return None
        g = self.store.get_goal(gid) or {}
        _, why = reg.pick_agent(worker, {**(g.get("inputs") or {}), "agent": sets["agent"]})
        return f"{gid}: {why}" if why else None

    def _check_machine(self, inputs: dict) -> None:
        """A `machine` input at goal creation must name a known machine or `auto`."""
        m = inputs.get("machine")
        if m is None:
            return
        if not isinstance(m, str) or (m.strip() not in self.machines and m.strip() != AUTO_MACHINE):
            raise bad(f"unknown machine {m!r} (known: {', '.join(self.machines)})")

    def r_goal_action(self, req, id, action):
        data = self._json(req)
        via = self._via(data)
        g = self._goal(id)
        reason = data.get("reason") or f"{action} by {self.owner_actor} via {via}"
        if action == "pause":
            return self._append(self._you("core.paused", {"scope": id}, via))
        if action == "stop":
            return self._append(self._you("goal.state", {"state": "dropped", "reason": reason}, via, goal=id))
        if action == "park":
            return self._append(self._you("goal.state", {"state": "parked", "reason": reason}, via, goal=id))
        if action == "resume":
            out = []
            if self.store.kv_get(f"fold:paused:{id}") is not None:
                out.append(self._append(self._you("core.resumed", {"scope": id}, via)).data)
            if g["state"] == "parked":
                out.append(self._append(self._you("goal.state", {"state": "open", "reason": reason},
                                                  via, goal=id)).data)
            if not out:
                raise conflict(f"{id} is neither paused nor parked")
            return Response(200, {"events": [o["event"] for o in out], "seq": out[-1]["seq"]})
        # clean: stop the goal's active jobs; the runner closes their sessions.
        cancelled = []
        for j in self.store.list_jobs(goal=id, state=list(JOB_ACTIVE)):
            self._append(self._you("job.cancelled", {"reason": reason}, via, job=j["id"]))
            cancelled.append(j["id"])
        # A finished goal has nothing left to say: its finished jobs become cleaned, so the runner's
        # sweep closes their terminals too (a later reply resumes the agent session by id).
        cleaned = []
        if g["state"] in GOAL_FINAL:
            for j in self.store.list_jobs(goal=id):
                if j.get("state") in JOB_CLEANABLE and j["id"] not in cancelled:
                    self._append(self._you("job.cleaned", {"reason": reason}, via, job=j["id"]))
                    cleaned.append(j["id"])
        open_sessions = [s["id"] for j in self.store.list_jobs(goal=id)
                         for s in self.store.list_sessions(job=j["id"], open_only=True)]
        return Response(200, {"cancelled": cancelled, "cleaned": cleaned, "open_sessions": open_sessions})

    # --- jobs -----------------------------------------------------------------------

    def r_list_jobs(self, req):
        q = req.query
        jobs = self._jvs(self.store.list_jobs(state=_csv(q.get("state")), goal=q.get("goal"),
                                              machine=q.get("machine")))
        if q.get("worker"):
            canon = getattr(self.registry, "canonical", None) or (lambda n: n)
            jobs = [j for j in jobs if j.get("worker") in (q["worker"], canon(q["worker"]))]
        return Response(200, {"jobs": jobs})

    def r_get_job(self, req, id):
        j = self._job(id)
        kids = [self._jv(x) for x in self.store.list_jobs(goal=j.get("goal")) if x.get("parent_job") == id]
        return Response(200, {"job": j, "sessions": self.store.list_sessions(job=id),
                              "inbox": self.store.inbox(job=id),
                              "questions": self._qvs(self.store.list_questions(job=id)),
                              "delegates": kids})

    def r_job_action(self, req, id, action):
        data = self._json(req)
        via = self._via(data)
        j = self._job(id)
        if action == "retry":
            attempt = (j["attempt"] or 1) + 1
            return self._append(self._you("job.retry", {"attempt": attempt}, via, job=id,
                                          key=f"{id}:manual-retry:{attempt}"))
        if action == "cancel":
            reason = data.get("reason") or f"cancelled by {self.owner_actor} via {via}"
            return self._append(self._you("job.cancelled", {"reason": reason}, via, job=id))
        text = self._text(data)
        if j["state"] not in JOB_ACTIVE:
            # a finished job: the words go where the goal's talk plan says (its open session, a
            # resumed agent session or a fresh talk job)
            return self._talk(j["goal"], text, via, "message", data.get("key"))
        return self._append(self._you("session.input.queued",
                                      {"job": id, "text": f"{self.owner_name} (via Roci): {text}",
                                       "from": self.owner_actor}, via, job=id))

    # --- talk: prompt any goal (roci.talk, engine/talk.py) ----------------------------------

    def _talk(self, gid: str, text, via: str, reason: str, key=None) -> Response:
        """Plan and carry out; `{plan, job, sent, seq}`. A refusal (`plan.how = refuse`) changes
        nothing and still answers 200 with the plan, so every caller can show its text."""
        self._goal(gid)
        if key is not None and not isinstance(key, str):
            raise bad("key must be text")
        key = f"talk:{gid}:{key}" if key else f"talk:{gid}:{uuid.uuid4().hex[:16]}"
        shown = f"{self.owner_name} (via Roci): {text}" if text is not None else None
        p, job, queued = talk_apply.message(self.store, self.registry, gid, shown, sender=self.owner_actor,
                                            key=key, now=self.clock(), reason=reason,
                                            actor=self.owner_actor, source=via)
        if p.how != "refuse":
            self.notify()
        if queued is not None and queued.rejected:
            raise conflict(queued.rejected)
        return Response(200, {"plan": p.to_dict(), "job": job, "sent": queued is not None,
                              "seq": queued.seq if queued is not None else None})

    def r_goal_message(self, req, id):
        """`{text, via}`: the owner's words to a goal, through its talk plan."""
        data = self._json(req)
        return self._talk(id, self._text(data), self._via(data), "message", data.get("key"))

    def r_goal_open(self, req, id):
        """`{via}`: show where the goal's session is, starting a talk job only when it has no live
        session. `{plan, job, terminal, space}`."""
        data = self._json(req)
        resp = self._talk(id, None, self._via(data), "open", data.get("key"))
        p = resp.data["plan"]
        resp.data.update(terminal=p.get("terminal"), space=p.get("space"))
        return resp

    def r_goal_session(self, req, id):
        """The talk plan a message would follow now (nothing changes), plus the goal's current
        session, terminal, agent and worker (for the board)."""
        self._goal(id)
        p = talk_apply.plan_for(self.store, self.registry, id, "message")
        cur = self.store.get_session(p.session) if p.session else None
        if cur is not None and cur.get("closed"):
            cur = None
        return Response(200, {"plan": p.to_dict(), "session": cur, "terminal": p.terminal, "space": p.space,
                              "agent": p.agent, "agent_title": p.agent_title, "worker": p.worker})

    def _hc_bin(self) -> str:
        if self.config is not None and hasattr(self.config, "section"):
            r = self.config.section("runner")
            hc = r.get("hc") if isinstance(r, dict) else None
            if isinstance(hc, dict) and hc.get("bin"):
                return str(hc["bin"])
        return os.environ.get("HC") or "hc"

    def _read_hc_screen(self, target: str, lines: int) -> str | None:
        if not target or str(target).startswith("-"):
            return None
        try:
            p = subprocess.run([self._hc_bin(), "read", "--lines", str(int(lines)), str(target)],
                               capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return None
        if p.returncode != 0:
            return None
        return p.stdout

    def _send_hc_keys(self, target: str, keys: list[str]) -> bool:
        if not target or str(target).startswith("-"):
            return False
        try:
            p = subprocess.run([self._hc_bin(), "keys", str(target), *[str(k) for k in keys]],
                               capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return False
        return p.returncode == 0

    def _screen_for(self, goal: dict | None, job: dict | None, lines: int) -> dict:
        lines = max(1, min(int(lines), SCREEN_MAX_LINES))
        s = None
        if job is not None:
            s = self.store.session_for_job(job["id"])
            if s is None:
                all_s = self.store.list_sessions(job=job["id"])
                s = all_s[-1] if all_s else None
        target = (s.get("terminal_address") or s.get("terminal_name")) if s else None
        mach = (s.get("machine") if s else None) or (job.get("machine") if job else None)
        backend = (s.get("backend") or "hc") if s else None
        raw = None
        source = "fallback"
        if s and not s.get("closed") and backend == "hc" and (mach or self.machine) == self.machine and target:
            raw = self._read_hc_screen(target, lines)
            if raw is not None:
                source = "hc"
        if raw is not None:
            cleaned = shared_scrub(raw).rstrip()
            tail = "\n".join(cleaned.splitlines()[-lines:])
        else:
            bits = []
            if goal:
                bits.append(f"Goal {goal['id']}: {goal.get('state')} (step {goal.get('step') or '-'})")
            if job:
                bits.append(f"Job {job['id']}: {job.get('state')} (worker {job.get('worker') or '-'})")
            if s:
                st = s.get("status") or ("closed" if s.get("closed") else "unknown")
                bits.append(f"Session {s['id']} ({s.get('terminal_name') or target or '-'} on {mach or '-'}): "
                            f"{st}, turn {s.get('turn') or 0}")
            if job and job.get("progress"):
                bits.append(f"Progress: {job['progress']}")
            res = (job or {}).get("result") or {}
            if isinstance(res, dict) and res.get("summary"):
                bits.append(f"Summary: {res['summary']}")
            tail = shared_scrub("\n".join(bits) or "No screen or session data available.")
            tail = "\n".join(tail.splitlines()[-lines:])
        return {
            "goal": (goal or {}).get("id") or (job or {}).get("goal"),
            "job": (job or {}).get("id"),
            "session": (s or {}).get("id"),
            "terminal": (s or {}).get("terminal_name") or target,
            "machine": mach,
            "source": source,
            "status": (s or {}).get("status") or (job or {}).get("state") or (goal or {}).get("state"),
            "lines": lines,
            "screen": tail,
        }

    def _parse_lines(self, req: Request) -> int:
        raw = req.query.get("lines")
        if raw in (None, ""):
            return SCREEN_MAX_LINES
        try:
            n = int(raw)
        except ValueError:
            raise bad("lines must be a number") from None
        return max(1, min(n, SCREEN_MAX_LINES))

    def r_goal_screen(self, req, id):
        g = self._goal(id)
        lines = self._parse_lines(req)
        jobs = self.store.list_jobs(goal=id)
        active = [j for j in jobs if j.get("state") in JOB_ACTIVE]
        with_open = [j for j in jobs if self.store.session_for_job(j["id"]) is not None]
        work = [j for j in jobs if j.get("mode") != "cleanup"]
        job = (active or with_open or work or jobs)[-1] if jobs else None
        return Response(200, self._screen_for(g, job, lines))

    def r_job_screen(self, req, id):
        j = self._job(id)
        lines = self._parse_lines(req)
        g = self.store.get_goal(j["goal"]) if j.get("goal") else None
        return Response(200, self._screen_for(g, j, lines))

    def r_job_keys(self, req, id):
        data = self._json(req)
        raw_key = data.get("keys")
        if not isinstance(raw_key, str) or raw_key.strip().lower() not in ALLOWED_KEYS:
            raise bad(f"keys must be one of {', '.join(ALLOWED_KEYS)}")
        key_name = raw_key.strip().lower()
        via = self._via(data, default="board")
        j = self._job(id)
        if j["state"] not in JOB_ACTIVE:
            raise conflict(f"{id} is {j['state']}")
        s = self.store.session_for_job(id)
        target = (s.get("terminal_address") or s.get("terminal_name")) if s else None
        mach = (s.get("machine") if s else None) or j.get("machine")
        backend = (s.get("backend") or "hc") if s else None
        if s and not s.get("closed") and backend == "hc" and (mach or self.machine) == self.machine and target:
            if self._send_hc_keys(target, list(ALLOWED_KEYS[key_name])):
                return Response(200, {"ok": True, "job": id, "session": s["id"], "terminal": target,
                                      "sent": key_name, "queued": False})
        text = "y" if key_name == "y" else ""
        self._append(self._you("session.input.queued",
                               {"job": id, "text": text, "keys": key_name, "from": self.owner_actor},
                               via, job=id))
        return Response(200, {"ok": True, "job": id, "session": s["id"] if s else None,
                              "sent": key_name, "queued": True})

    def r_job_write(self, req, id, action):
        rec = self._token(req, id)
        data = self._json(req)
        now = self.clock()
        if action == "result":
            result = {k: v for k, v in data.items() if not k.startswith("_")}
            errs = validate_result(result)
            for name in ("answer", "source"):
                if name in result and (not isinstance(result[name], str) or not result[name].strip()):
                    errs.append(f"{name} must be non-empty text")
            if errs:
                raise bad("; ".join(errs))
            resp = self._append(self._session_event(rec, "job.result", result, now,
                                                    key=f"{id}:result:{rec['attempt']}"))
            j = self.store.get_job(id)
            if j is not None:
                self.quotas.record_job_completion(
                    self._jv(j), self.store.list_sessions(job=id),
                    result, result.get("verdict") or "ok", now=now,
                )
            return resp
        if action == "ask":
            q = {k: v for k, v in data.items() if not k.startswith("_") and k != "key"}
            errs = validate_question(q)
            if errs:
                raise bad("; ".join(errs))
            if q.get("blocking") is False and not q.get("assumed"):
                raise bad("a non-blocking question needs assumed")
            resp = self._append(self._session_event(rec, "question.asked", q, now,
                                                    self._job_key(rec, data.get("key"))),
                                status=201)
            resp.data["question"] = resp.data["event"]["question"]
            return resp
        if action == "handoff":
            if not isinstance(data.get("kind"), str) or not data["kind"]:
                raise bad("kind is required")
            if not isinstance(data.get("inputs", {}), dict):
                raise bad("inputs must be an object")
            body = {"kind": data["kind"], "inputs": data.get("inputs") or {}, "note": data.get("note") or ""}
            return self._append(self._session_event(rec, "job.handoff", body, now,
                                                    self._job_key(rec, data.get("key"))))
        return self._append(self._session_event(rec, "job.progress", {"text": self._text(data)}, now))

    # --- files ------------------------------------------------------------------------

    def _file_path(self, id, name) -> str:
        try:
            return files.job_file(self.results_dir, id, unquote(name))
        except files.BadName as e:
            raise bad(str(e)) from None

    def r_put_file(self, req, id, name):
        self._token(req, id)
        path = self._file_path(id, name)
        if req.length is None:
            raise ApiError(411, "length_required", "Content-Length is required")
        if req.length > files.MAX_BYTES:
            raise ApiError(413, "too_large", "a file is at most 20 MB")
        shown = files.safe_name(unquote(name))
        h = hashlib.sha256()
        left = req.length
        tmp = None
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            # A temp name per upload, so two uploads of one name never share a part file.
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path),
                                       prefix="." + os.path.basename(path) + ".", suffix=".part")
            with os.fdopen(fd, "wb") as f:
                if req.rfile is None:
                    data = req.body[:left]
                    f.write(data)
                    h.update(data)
                    left -= len(data)
                while left > 0 and req.rfile is not None:
                    chunk = req.rfile.read(min(65536, left))
                    if not chunk:
                        break
                    f.write(chunk)
                    h.update(chunk)
                    left -= len(chunk)
            if left:
                raise bad("the upload ended early")
            if os.path.isdir(path):
                raise conflict(f"{shown} is a folder of {id}'s files, not a file")
            os.replace(tmp, path)
            tmp = None
        except OSError as e:
            raise conflict(f"cannot store {shown}: {e.strerror or e}") from None
        finally:
            if tmp and os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
        return Response(201, {"job": id, "name": shown, "size": req.length, "sha256": h.hexdigest()})

    def r_get_file(self, req, id, name):
        if req.token():
            rec = tokens.lookup(self.store, req.token())
            if rec is not None and rec["job"] != id:
                target_job = self.store.get_job(id)
                if target_job is None or target_job.get("parent_job") != rec["job"]:
                    raise forbidden(f"this token is for {rec['job']}, not {id}")
        self._job(id)
        path = self._file_path(id, name)
        if not os.path.isfile(path):
            raise not_found(f"{id} has no file {unquote(name)}")
        return Response(200, file=path, ctype="application/octet-stream")

    # --- questions, effects, say -----------------------------------------------------------

    def r_list_questions(self, req):
        q = req.query
        return Response(200, {"questions": self._qvs(self.store.list_questions(
            state=_csv(q.get("state")), goal=q.get("goal"), job=q.get("job"), asked_of=q.get("asked_of"),
            since=q.get("since") or None))})

    def r_answer(self, req, id):
        data = self._json(req)
        via = self._via(data)
        q = self.store.get_question(id)
        if q is None:
            raise not_found(f"unknown question {id}")
        if q["state"] != "open":
            raise conflict(f"{id} is already {q['state']}")
        if data.get("option") not in (None, ""):
            opt = str(data["option"])
            ids_ = [o.get("id") for o in q.get("options") or []]
            if opt not in ids_:
                raise bad(f"{id} has no option {opt!r} (options: {', '.join(ids_) or 'none'})")
            return self._append(self._you("you.tapped", {"ref": id, "option": opt, "via": via}, via))
        if isinstance(data.get("text"), str) and data["text"].strip():
            if not q.get("allow_text"):
                raise bad(f"{id} takes an option, not text")
            return self._append(self._you("question.answered", {"answer": data["text"], "by": "you",
                                                                "source": via}, via, question=id))
        raise bad("option or text is required")

    def r_effect_action(self, req, id, action):
        data = self._json(req)
        via = data.get("via")
        if via not in TAP_VIA:
            raise forbidden(f"an effect is approved or declined only via {' or '.join(TAP_VIA)}")
        if self.store.get_effect(id) is None:
            raise not_found(f"unknown effect {id}")
        return self._append(self._you("you.tapped", {"ref": id, "option": action, "via": via}, via))

    def r_say(self, req):
        data = self._json(req)
        via = self._via(data)
        body = {"text": self._text(data), "via": via}
        if data.get("reply_to") not in (None, ""):
            body["reply_to"] = data["reply_to"]
        return self._append(self._you("you.said", body, via))

    def r_chat_recent(self, req):
        raw_lim = req.query.get("limit")
        try:
            limit = max(1, min(int(raw_lim or 20), 100))
        except ValueError:
            raise bad("limit must be a number") from None
        items = []
        for ev in self.store.events(type=["you.said", "effect.requested"], limit=limit * 4, desc=True):
            if ev.rejected:
                continue
            b = ev.body or {}
            if ev.type == "you.said":
                ref = b.get("reply_to")
                pending = self.store.kv_get(f"agents:fd:{ev.seq}") is not None
                items.append({
                    "id": f"said:{ev.seq}",
                    "seq": ev.seq,
                    "role": "owner",
                    "ts": ev.ts,
                    "text": shared_scrub(str(b.get("text") or "")),
                    "via": b.get("via"),
                    "reply_to": ref,
                    "goal": ev.goal or (ref if isinstance(ref, str) and ids.is_id(ref, "G") else None),
                    "job": ev.job or (ref if isinstance(ref, str) and ids.is_id(ref, "J") else None),
                    "status": "pending" if pending else "done",
                })
            elif ev.type == "effect.requested" and b.get("kind") == "telegram.send":
                p = b.get("payload") or {}
                if p.get("kind") != "reply":
                    continue
                eid = b.get("effect")
                eff = self.store.get_effect(eid) if eid else None
                items.append({
                    "id": eid or f"reply:{ev.seq}",
                    "seq": ev.seq,
                    "role": "roci",
                    "ts": ev.ts,
                    "text": shared_scrub(str(p.get("text") or "")),
                    "reply_to": p.get("reply_to"),
                    "goal": ev.goal or p.get("goal"),
                    "job": ev.job,
                    "status": (eff or {}).get("state") or "sent",
                })
            if len(items) >= limit:
                break
        return Response(200, {"messages": list(reversed(items))})

    # --- registry, admin ---------------------------------------------------------------------

    def r_workflows(self, req):
        out = []
        for wf in (self.registry.workflows.values() if self.registry else []):
            out.append({"name": wf.name, "pack": wf.pack, "handles": wf.handles, "start": wf.start,
                        "manager_may": wf.manager_may, "announce": wf.announce, "manager": wf.manager,
                        "allow_auto_merge": bool(getattr(wf, "allow_auto_merge", False)),
                        "allow_edit_words": bool(getattr(wf, "allow_edit_words", False)),
                        "title": wf.title, "description": wf.description, "starts": wf.starts,
                        "steps": [_step_dict(s) for s in wf.steps.values()]})
        return Response(200, {"workflows": out, "packs": self._packs(), "effects": self._effects()})

    def _packs(self) -> list:
        """What the board says about each pack and about what starts its workflows (read only)."""
        out = []
        for p in (self.registry.packs.values() if self.registry else []):
            raw = p.raw or {}
            rows = [r for r in (raw.get("on_event") or []) if isinstance(r, dict)]
            idle = [r for r in (raw.get("idle_ask") or []) if isinstance(r, dict)]
            out.append({
                "name": p.name, "title": raw.get("title"), "description": raw.get("description"),
                "answerer": p.answerer,
                "intake": [{k: it.get(k) for k in ("kind", "workflow", "describe")} for it in p.intake],
                "schedules": [{"name": s.get("name"), "cron": s.get("cron"), "goal_kind": s.get("goal_kind"),
                               "enabled": s.get("enabled", True) is not False} for s in p.schedules],
                "on_event": [{"name": r.get("name"), "type": r.get("type"), "goal_kind": r.get("goal_kind")}
                             for r in rows if r.get("goal_kind")],
                "idle_ask": [{"worker": r.get("worker"), "days": r.get("days"), "goal_kind": r.get("end_kind")}
                             for r in idle if r.get("end_kind")]})
        return out

    def _effects(self) -> list:
        """Every effect kind with its policy: `tap` needs the owner's tap, `auto` does not."""
        reg = self.registry
        titles = {}
        for p in (reg.packs.values() if reg else []):
            t = (p.raw or {}).get("effect_titles")
            titles.update({k: v for k, v in (t.items() if isinstance(t, dict) else []) if isinstance(v, str)})
        return [{"kind": k, "policy": e.get("policy"), "pack": e.get("pack"), "title": titles.get(k)}
                for k, e in sorted((reg.effects if reg else {}).items())]

    def r_workers(self, req):
        """Each worker with its agents (default first), args per agent, cap, live and aliases."""
        out = []
        for w in (self.registry.workers.values() if self.registry else []):
            d = {k: v for k, v in asdict(w).items() if k != "raw"}
            d["default_agent"] = w.default_agent
            d["args"] = dict(w.agent_args) if w.agents else list(w.args)
            d.pop("agent_args", None)
            out.append(d)
        return Response(200, {"workers": out})

    def r_agents(self, req):
        """The agent registry (data only, no secrets)."""
        out = []
        for a in (getattr(self.registry, "agents", {}) or {}).values():
            out.append({k: v for k, v in asdict(a).items() if k != "path"})
        return Response(200, {"agents": sorted(out, key=lambda a: a["name"])})

    # --- machines (capability matrix) --------------------------------------------------------

    def _save_caps(self, machine: str, caps, now: str) -> None:
        if not isinstance(caps, dict):
            return
        rec = dict(caps)
        rec["machine"] = machine
        rec["ts"] = now
        self.store.kv_set(f"api:caps:{machine}", json.dumps(rec, sort_keys=True))
        qmap = caps.get("quotas")
        if isinstance(qmap, dict):
            for ag, probe in qmap.items():
                if isinstance(ag, str) and isinstance(probe, dict):
                    self.quotas.ingest_probe(machine, ag, probe, now)
        rls = caps.get("rate_limits")
        if isinstance(rls, list):
            for rl in rls:
                if isinstance(rl, dict) and rl.get("agent") and rl.get("cooldown_until"):
                    self.quotas.record_rate_limit(
                        rl.get("account"), str(rl["agent"]), machine=machine,
                        cooldown_until=str(rl["cooldown_until"]),
                        reason=str(rl.get("reason") or "rate limited"),
                        job=rl.get("job"), now=now,
                    )

    def _load_caps(self, machine: str) -> dict:
        raw = self.store.kv_get(f"api:caps:{machine}")
        if not raw:
            return {}
        try:
            d = json.loads(raw)
        except ValueError:
            return {}
        return d if isinstance(d, dict) else {}

    def _machine_priority(self, machine: str, caps: dict | None = None) -> int:
        c = caps if isinstance(caps, dict) else self._load_caps(machine)
        p = c.get("priority")
        if isinstance(p, int) and not isinstance(p, bool):
            return p
        if self.config is not None:
            return machine_priority(self.config, machine)
        return 0 if machine == self.machine else 10

    def _all_machines(self, now: str | None = None) -> list[dict]:
        now = now or self.clock()
        seen: dict[str, str] = {}
        for k in self.store.kv_keys("fold:runner:"):
            m, ts = k[len("fold:runner:"):], self.store.kv_get(k)
            if ts:
                seen[m] = ts
        for k in self.store.kv_keys("api:machine:"):
            m, ts = k[len("api:machine:"):], self.store.kv_get(k)
            if ts and ts > seen.get(m, ""):
                seen[m] = ts
        names = list(self.machines)
        for k in self.store.kv_keys("api:caps:"):
            m = k[len("api:caps:"):]
            if m not in names:
                names.append(m)
        for m in sorted(seen):
            if m not in names:
                names.append(m)
        fully_off = set(agents_fully_off(self.config))
        any_off = set(agents_off(self.config))
        out = []
        for m in names:
            caps = self._load_caps(m)
            last = seen.get(m) or caps.get("ts")
            online = bool(last and ids.seconds_between(now, last) <= MACHINE_ONLINE_S)
            accts = {a: v for a, v in machine_accounts(self.config, m).items() if a not in fully_off}
            ag_dict = caps.get("agents") if isinstance(caps.get("agents"), dict) else {}
            ag_dict = {a: v for a, v in ag_dict.items() if a not in fully_off}
            workers = caps.get("workers") if isinstance(caps.get("workers"), dict) else {}
            if any_off:
                workers = {
                    name: {**w, "agents": [a for a in (w.get("agents") or []) if not agent_disabled(self.config, a, name)],
                           "blocked": {a: v for a, v in (w.get("blocked") or {}).items()
                                       if not agent_disabled(self.config, a, name)}}
                    for name, w in workers.items() if isinstance(w, dict)
                }
            q_summary = {}
            for ag in sorted((set(ag_dict) | set(accts) | set(getattr(self.registry, "agents", {}) or {})) - fully_off):
                acct = accts.get(ag) or self.quotas.account_for(m, ag)
                eff = self.quotas.effective_quota(acct, ag, now)
                q_summary[ag] = {
                    "account": acct,
                    "status": eff["status"],
                    "remaining_pct": eff["effective_remaining_pct"],
                    "source": eff["source"],
                    "resets_at": eff["resets_at"],
                    "resets_in": eff["resets_in"],
                    "cooldown_until": eff["cooldown_until"],
                    "cooldown_in": eff["cooldown_in"],
                }
            out.append({
                "machine": m,
                "home": m == self.machine,
                "online": online,
                "last_seen": last,
                "paused": bool(self.store.paused("all", m) or caps.get("paused")),
                "turned_off": self.store.kv_get(f"fold:paused:{m}") is not None,
                "until_back": bool(self.store.kv_get(f"api:pause_until_back:{m}")),
                "status": caps.get("status") if isinstance(caps.get("status"), dict) else None,
                "priority": self._machine_priority(m, caps),
                "workers": workers,
                "agents": ag_dict,
                "accounts": accts,
                "quotas": q_summary,
            })
        out.sort(key=lambda x: (x["priority"], 0 if x["home"] else 1, x["machine"]))
        self._compare_status(out, now)
        return out

    def _compare_status(self, machines: list, now: str) -> None:
        """Turn each status check's `compare` value (a version hash, a commit, a key fingerprint)
        into `match` (same on every machine that has the check / differs / None when only one
        has it) and drop the value, so no reader ever sees a fingerprint. Adds `age_s` and
        `stale` (older than two probe intervals, or the machine is offline)."""
        every = self.config.section("status").get("interval_s") if self.config is not None else None
        every = every if isinstance(every, int) else 300
        seen: dict = {}
        for m in machines:
            st = m.get("status")
            if not isinstance(st, dict):
                continue
            st = m["status"] = json.loads(json.dumps(st))     # a copy: never touch the stored caps
            for c in st.get("checks") or []:
                if isinstance(c, dict) and c.get("compare") not in (None, ""):
                    seen.setdefault((c.get("group"), c.get("name")), set()).add(str(c["compare"]))
        for m in machines:
            st = m.get("status")
            if not isinstance(st, dict):
                continue
            ts = st.get("ts")
            age = ids.seconds_between(now, ts) if isinstance(ts, str) and ts else None
            st["age_s"] = age
            st["stale"] = (not m.get("online")) or age is None or age > 2 * every + 60
            for c in st.get("checks") or []:
                if not isinstance(c, dict):
                    continue
                cmp_v = c.pop("compare", None)
                vals = seen.get((c.get("group"), c.get("name")))
                c["match"] = None if cmp_v in (None, "") or not vals or len(
                    [x for x in machines if isinstance(x.get("status"), dict) and any(
                        isinstance(k, dict) and (k.get("group"), k.get("name")) == (c.get("group"), c.get("name"))
                        for k in x["status"].get("checks") or [])]) < 2 else len(vals) == 1

    def r_machines(self, req):
        return Response(200, {"machines": self._all_machines(self.clock())})

    # --- quotas, routing audit & delegation --------------------------------------------------

    def r_quotas(self, req):
        now = self.clock()
        snap = self.quotas.snapshot(now, registry=self.registry)
        snap["policy"] = routing_config(self.config)
        return Response(200, snap)

    def r_quota_report(self, req):
        """Report a quota probe reading or reactive rate-limit cooldown for `(account, agent)`."""
        data = self._json(req)
        agent = str(data.get("agent") or "").strip().lower()
        if not agent:
            raise bad("agent is required")
        machine = str(data.get("machine") or self.machine)
        account = str(data.get("account") or "").strip() or None
        now = self.clock()
        if data.get("rate_limited") or (data.get("cooldown_until") and not any(
                k in data for k in ("remaining_pct", "used_pct"))):
            cu = data.get("cooldown_until")
            if not isinstance(cu, str) or not cu.strip():
                cu = ids.add_seconds(now, int(data.get("cooldown_s") or 1800))
            eff = self.quotas.record_rate_limit(
                account, agent, machine=machine, cooldown_until=cu,
                reason=str(data.get("reason") or "reported rate limit"),
                job=data.get("job"), now=now,
            )
        else:
            eff = self.quotas.ingest_probe(machine, agent, data, now, account=account)
        self.notify()
        return Response(200, {"quota": eff})

    def _worker_models(self, w, role: str = "build") -> dict:
        """`{agent: model}` a worker pins per agent (its role args first): the router weighs the
        quota windows that bind that model (a model-scoped weekly limit, a model group's bucket)."""
        from ..runner.hosts import pinned_model
        out = {}
        reg_agents = getattr(self.registry, "agents", None) or {}
        role_args = (getattr(w, "role_args", None) or {}).get(role)
        for ag in getattr(w, "agents", None) or []:
            args = None
            if isinstance(role_args, dict):
                args = role_args.get(ag)
            if args is None:
                args = (getattr(w, "agent_args", None) or {}).get(ag)
            if args is None and ag == getattr(w, "host", None):
                args = w.args
            m = pinned_model(reg_agents.get(ag) or ag, args or [])
            if m:
                out[ag] = m
        return out

    def _probe_hosts(self) -> list:
        """`(agent, CLI strategy)` of every registry agent this machine's probe can ask."""
        from ..runner.hosts import HOSTS
        out = []
        agents = getattr(self.registry, "agents", None) or {}
        for name, a in sorted(agents.items()):
            strat = getattr(a, "login_check", None) or name
            strat = strat if strat in HOSTS else (name if name in HOSTS else None)
            if strat:
                out.append((name, strat))
        return out

    def r_quota_refresh(self, req):
        """Fresh quota readings now: this machine's agent CLIs are asked inline (when the core has
        a probe); every other machine's runner is asked on its next heartbeat. Returns the
        snapshot and which machines still owe a reading."""
        data = self._json(req) if req.body else {}
        want = str(data.get("machine") or "").strip() or None
        now = self.clock()
        probed, failed = [], []
        machines = [m["machine"] for m in self._all_machines(now)] or [self.machine]
        if self.machine not in machines:
            machines.append(self.machine)
        inline = self.quota_probe is not None and want in (None, self.machine)
        if inline:
            import concurrent.futures as cf
            hosts = self._probe_hosts()
            with self._refresh_lock:
                with cf.ThreadPoolExecutor(max_workers=max(1, len(hosts))) as ex:
                    futs = {ex.submit(self.quota_probe.quota, strat, now, force=True): name for name, strat in hosts}
                    for f, name in futs.items():
                        try:
                            q = f.result()
                        except Exception as e:  # noqa: BLE001 — one CLI's failure never fails the refresh
                            log.warning("%s: quota probe failed: %s: %s", name, type(e).__name__, e)
                            q = None
                        if isinstance(q, dict) and q.get("windows"):
                            self.quotas.ingest_probe(self.machine, name, {**q, "agent": name}, now)
                            probed.append(name)
                        else:
                            failed.append(name)
        pending = [m for m in machines if (want in (None, m)) and not (inline and m == self.machine)]
        for m in pending:
            self.store.kv_set(f"quota:refresh:{m}", now)
        self.notify()
        snap = self.quotas.snapshot(self.clock(), registry=self.registry)
        snap["policy"] = routing_config(self.config)
        snap["refresh"] = {"requested_at": now, "probed": probed, "failed": failed, "pending": pending,
                           "machine": self.machine}
        return Response(200, snap)

    def r_usage(self, req):
        """Spend and tokens from the usage ledger: per (agent, account) over 24 h, 7 d and 30 d, per
        (worker, role, agent), and per machine; `machine` / `agent` narrow it."""
        q = req.query
        now = self.clock()
        m_f = (q.get("machine") or "").strip() or None
        a_f = (q.get("agent") or "").strip().lower() or None
        spans = {"24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400}
        since30 = ids.add_seconds(now, -spans["30d"])
        off = agents_fully_off(self.config)
        rows = [r for r in self.store.list_usage(since=since30, agent=a_f, limit=20000, exclude_agents=off)
                if m_f is None or r.get("machine") == m_f]
        cut = {k: ids.add_seconds(now, -v) for k, v in spans.items()}

        def blank():
            d = {f"{k}_{s}": 0 for k in ("jobs", "cost_usd", "tokens") for s in spans}
            d.update({"input_tokens": 0, "output_tokens": 0, "actual_jobs": 0, "estimated_jobs": 0,
                      "actual_tokens": 0, "duration_s": 0.0})
            return d

        def add(d, r):
            for s_, since in cut.items():
                if (r.get("ts") or "") >= since:
                    d[f"jobs_{s_}"] += 1
                    d[f"cost_usd_{s_}"] = round(d[f"cost_usd_{s_}"] + float(r.get("cost_usd") or 0), 4)
                    d[f"tokens_{s_}"] += int(r.get("tokens") or 0)
            actual = r.get("source") == "actual"
            d["actual_jobs" if actual else "estimated_jobs"] += 1
            if actual:
                d["actual_tokens"] += int(r.get("tokens") or 0)
                d["input_tokens"] += int(r.get("input_tokens") or 0)
                d["output_tokens"] += int(r.get("output_tokens") or 0)
            d["duration_s"] = round(d["duration_s"] + float(r.get("duration_s") or 0), 1)

        by_agent: dict = {}
        by_worker: dict = {}
        by_machine: dict = {}
        total = blank()
        for r in rows:
            add(total, r)
            add(by_agent.setdefault((r.get("agent") or "?", r.get("account") or "default"), blank()), r)
            add(by_worker.setdefault((r.get("worker") or "?", r.get("role") or "build", r.get("agent") or "?"), blank()), r)
            add(by_machine.setdefault(r.get("machine") or "?", blank()), r)
        ests = [e for e in self.quotas.estimator.all_estimates(exclude_agents=off)
                if a_f is None or e.get("agent") == a_f]
        return Response(200, {
            "time": now, "since": since30, "machine": m_f, "agent": a_f,
            "total": total,
            "by_agent": [{"agent": a, "account": acct, **d} for (a, acct), d in sorted(by_agent.items())],
            "by_worker": [{"worker": w, "role": rl, "agent": a, **d} for (w, rl, a), d in sorted(by_worker.items())],
            "by_machine": [{"machine": m, **d} for m, d in sorted(by_machine.items())],
            "estimates": ests,
            # one point per finished job, oldest first, for the board's trend charts
            "jobs": [{"ts": r.get("ts"), "worker": r.get("worker") or "?", "role": r.get("role") or "build",
                      "agent": r.get("agent") or "?", "job": r.get("job"),
                      "cost_usd": round(float(r.get("cost_usd") or 0), 4), "tokens": int(r.get("tokens") or 0),
                      "duration_s": round(float(r.get("duration_s") or 0), 1),
                      "actual": r.get("source") == "actual"} for r in reversed(rows)],
        })

    def r_routing_audit(self, req):
        """Routing history. Board views request `active=1` to omit disabled agents."""
        q = req.query
        off = set(agents_fully_off(self.config)) if q.get("active") == "1" else set()
        try:
            limit = min(max(int(q.get("limit") or 50), 1), 500)
        except ValueError:
            raise bad("limit must be a number") from None
        rows = self.store.list_routing_audit(
            limit=limit,
            worker=q.get("worker") or None,
            role=q.get("role") or None,
            agent=q.get("agent") or None,
            goal=q.get("goal") or None,
            job=q.get("job") or None,
            exclude_agents=off,
        )
        if off:
            for r in rows:
                r["candidates"] = [c for c in (r.get("candidates") or []) if c.get("agent") not in off]
        if q.get("format") == "jsonl":
            raw = ("\n".join(json.dumps(r, sort_keys=True) for r in rows) + ("\n" if rows else "")).encode("utf-8")
            return Response(200, raw=raw, ctype="application/x-ndjson; charset=utf-8")
        by_agent: dict[str, int] = {}
        by_wr: dict[str, dict] = {}
        blocked = 0
        for r in rows:
            sa = r.get("selected_agent")
            if sa:
                by_agent[sa] = by_agent.get(sa, 0) + 1
            else:
                blocked += 1
            key = f"{r.get('worker')}/{r.get('role')}"
            st = by_wr.setdefault(key, {"count": 0, "completed": 0, "actual_cost_usd": 0.0, "est_cost_usd": 0.0})
            st["count"] += 1
            if isinstance(r.get("est_cost_usd"), (int, float)):
                st["est_cost_usd"] = round(st["est_cost_usd"] + float(r["est_cost_usd"]), 4)
            if r.get("outcome"):
                st["completed"] += 1
            if isinstance(r.get("actual_cost_usd"), (int, float)):
                st["actual_cost_usd"] = round(st["actual_cost_usd"] + float(r["actual_cost_usd"]), 4)
        return Response(200, {
            "records": rows,
            "summary": {"total": len(rows), "by_agent": by_agent, "by_worker_role": by_wr, "blocked": blocked},
        })

    def _kind_worker(self, kind: str, inputs: dict) -> tuple:
        """`(worker name or None, workflow name)` of the first job a new goal of `kind` would start:
        the workflow's first job step, and for `@route` the pack's route hook on a goal not yet
        made (a hook that cannot decide gives None). Nothing is written."""
        wf = self.registry.workflow_for_kind(kind) if self.registry else None
        if wf is None:
            raise not_found(f"no workflow handles goal kind {kind!r}")
        steps = list(wf.steps.values())
        steps.sort(key=lambda st_: 0 if st_.id == wf.start else 1)
        step = next((st_ for st_ in steps if st_.type == "job" and st_.mode != "cleanup"), None)
        if step is None or not step.worker or step.worker == "@same":
            return None, wf.name
        if step.worker != "@route":
            return step.worker, wf.name
        fn = getattr(self.registry.hooks_for(wf.name), "route", None)
        if not callable(fn):
            return None, wf.name
        goal = {"id": "G-0", "kind": kind, "workflow": wf.name, "state": "open", "step": wf.start,
                "inputs": dict(inputs or {}), "links": {}, "facts": {}}
        try:
            name = fn(GoalView(goal=goal, registry=self.registry))
        except Exception as e:  # a route hook that cannot decide for this goal yet
            log.debug("route hook of %s gave no worker for a preview: %s: %s", wf.name, type(e).__name__, e)
            return None, wf.name
        return (name if isinstance(name, str) and name and name != "manager" else None), wf.name

    def r_routing_preview(self, req):
        """Where a job would run now (nothing changes). `worker=` names it, or `kind=` (with
        optional `inputs=` JSON) asks for the worker a new goal of that kind would start on."""
        q = req.query
        worker = str(q.get("worker") or "").strip()
        kind = str(q.get("kind") or "").strip()
        if not worker and kind:
            try:
                inputs = json.loads(q.get("inputs") or "{}")
            except ValueError:
                raise bad("inputs must be JSON") from None
            if not isinstance(inputs, dict):
                raise bad("inputs must be a JSON object")
            worker, wf_name = self._kind_worker(kind, inputs)
            if not worker:
                return Response(200, {"worker": None, "kind": kind, "workflow": wf_name, "winner": None,
                                      "role": str(q.get("role") or "build"), "candidates": [],
                                      "reason": "the pack picks the worker when the goal starts"})
        if not worker:
            raise bad("worker or kind is required")
        w = self.registry.worker(worker) if self.registry else None
        if w is None:
            raise not_found(f"unknown worker {worker!r}")
        role = str(q.get("role") or "build").strip().lower()
        agent = str(q.get("agent") or AUTO_AGENT).strip().lower()
        machine = str(q.get("machine") or AUTO_MACHINE).strip()
        excl_raw = q.get("exclude_agents") or ""
        excl = [x.strip().lower() for x in excl_raw.split(",") if x.strip()]
        now = self.clock()
        qmap = {(x["account"], x["agent"]): x for x in self.quotas.all_effective(now, registry=self.registry)}
        dec = self.router.route(
            w.name, role=role, requested_agent=agent, requested_machine=machine,
            exclude_agents=excl, worker_agents=list(w.agents),
            machines=self._all_machines(now), quotas=qmap,
            estimator=self.quotas.estimator, now=now, worker_models=self._worker_models(w, role),
        )
        out = dec.to_dict()
        if kind:
            out["kind"] = kind
        return Response(200, out)

    # --- standing rules (agents/rules.py) ----------------------------------------------------

    def _rules_changed(self) -> None:
        from ..agents import rules as rules_mod
        rules_mod.write_file(self.store, self.state_dir)
        self.notify()

    def r_restart_status(self, req):
        """Is a restart safe now, what would it lose, and is one asked for (runtime/restart.py)."""
        from ..runtime import restart
        return Response(200, restart.status(self.store))

    def r_restart_want(self, req):
        """`{reason?, goal?, now?}`: ask the core to restart itself once nothing in flight would be
        lost. `now: true` also overrides `[restart] auto = false` (it still waits for a safe moment)."""
        from ..runtime import restart
        data = self._json(req) if req.body else {}
        w = restart.want(self.store, goal=str(data.get("goal") or "") or None,
                         reason=str(data.get("reason") or "asked through the API")[:300], now=self.clock())
        if data.get("now") is True:
            w["now"] = True
            self.store.kv_set(restart.WANTED_KV, json.dumps(w))
        return Response(200, restart.status(self.store))

    def r_list_rules(self, req):
        from ..agents import rules as rules_mod
        return Response(200, {"rules": rules_mod.current(self.store)})

    def r_add_rule(self, req):
        """`{text, via}`: the owner adds a standing rule in their own words. Typed on the board
        or the CLI, it counts like the Add tap on a proposed rule (`rule:owner:` key)."""
        from ..agents import rules as rules_mod
        data = self._json(req)
        via = self._via(data)
        text = rules_mod.clean(self._text(data))
        if not text:
            raise bad("text is required")
        same = next((r for r in rules_mod.current(self.store) if r["text"] == text), None)
        if same is not None:
            return Response(200, {"rule": same, "added": False})
        key = f"rule:owner:{hashlib.sha256(text.encode()).hexdigest()[:16]}:{self.store.last_seq()}"
        resp = self._append(self._you("rule.added", {"text": text, "via": via}, via, key=key), status=201)
        self._rules_changed()
        resp.data.update(rule={"id": resp.data["event"]["seq"], "text": text}, added=True)
        return resp

    def r_delete_rule(self, req, id):
        from ..agents import rules as rules_mod
        data = self._json(req) if req.body else {}
        via = self._via(data, "board") if data else "board"
        rid = int(id)
        r = next((x for x in rules_mod.current(self.store) if x["id"] == rid), None)
        if r is None:
            raise not_found(f"no standing rule {rid}")
        resp = self._append(self._you("rule.deleted", {"rule": rid, "text": r["text"], "via": via}, via,
                                      key=f"rule:deleted:{rid}"))
        self._rules_changed()
        resp.data["rule"] = r
        return resp

    def _resolve_delegate_worker(self, role: str, explicit_worker: str | None):
        if self.registry is None:
            raise ApiError(503, "unavailable", "no packs are loaded")
        if explicit_worker:
            w = self.registry.worker(explicit_worker)
            if w is None:
                raise bad(f"unknown worker {explicit_worker!r}")
            if not w.live:
                raise bad(f"worker {w.name!r} is not live")
            return w
        dcfg = delegation_config(self.config)
        wmap = dcfg.get("workers") if isinstance(dcfg.get("workers"), dict) else {}
        mapped = wmap.get(role) or wmap.get("default")
        if isinstance(mapped, str) and mapped.strip():
            w = self.registry.worker(mapped.strip())
            if w is not None and w.live:
                return w
        fn = getattr(self.registry, "delegate_worker", None)
        w = fn(role, live_only=True) if callable(fn) else None
        if w is None:
            raise bad(f"no live worker handles delegation role {role!r}")
        return w

    def _goal_source_worker(self, gid: str) -> str | None:
        """The canonical non-delegate, non-cleanup worker of a goal, if known."""
        canon = getattr(self.registry, "canonical", None) or (lambda n: n)
        jobs = [j for j in self.store.list_jobs(goal=gid)
                if j.get("mode") not in ("cleanup", "delegate")]
        if jobs:
            w = jobs[-1].get("worker")
            return canon(w) if isinstance(w, str) and w.strip() else None
        g = self.store.get_goal(gid) or {}
        w = (g.get("inputs") or {}).get("worker")
        return canon(w) if isinstance(w, str) and w.strip() else None

    def _create_delegated_job(self, *, goal_id: str, parent_job: dict | None, data: dict,
                              source: str, actor: str, key: str | None = None) -> Response:
        role = str(data.get("role") or "review").strip().lower()
        if not role:
            raise bad("role is required")
        w = self._resolve_delegate_worker(role, data.get("worker"))
        req_agent = str(data.get("agent") or AUTO_AGENT).strip().lower()
        if req_agent != AUTO_AGENT:
            picked, why = self.registry.pick_agent(w.name, {"agent": req_agent})
            if why:
                raise bad(why)
            req_agent = picked
        excl_in = data.get("exclude_agents") or []
        if isinstance(excl_in, str):
            excl_in = [x.strip() for x in excl_in.split(",") if x.strip()]
        if not isinstance(excl_in, list):
            raise bad("exclude_agents must be a list of agent names")
        parent_agent = self.registry.job_agent(parent_job) if parent_job else None
        canon = getattr(self.registry, "canonical", None) or (lambda n: n)
        parent_worker = None
        if parent_job:
            p_inputs = parent_job.get("inputs") if isinstance(parent_job.get("inputs"), dict) else {}
            raw_pw = p_inputs.get("parent_worker") if parent_job.get("mode") == "delegate" else parent_job.get("worker")
            if isinstance(raw_pw, str) and raw_pw.strip():
                parent_worker = canon(raw_pw.strip())
        else:
            parent_worker = self._goal_source_worker(goal_id)
        exclude_agents: list[str] = []
        for x in excl_in:
            xs = str(x).strip().lower()
            if not xs:
                continue
            if xs == "self":
                if parent_agent and parent_agent not in exclude_agents:
                    exclude_agents.append(parent_agent)
            else:
                a = self.registry.agent(xs)
                aname = a.name if a is not None else xs
                if aname not in exclude_agents:
                    exclude_agents.append(aname)
        if data.get("exclude_self") and parent_agent and parent_agent not in exclude_agents:
            exclude_agents.append(parent_agent)

        req_machine = data.get("machine")
        if req_machine is not None:
            req_machine = str(req_machine).strip()
            if req_machine and req_machine != AUTO_MACHINE and req_machine not in self.machines:
                raise bad(f"unknown machine {req_machine!r} (known: {', '.join(self.machines)}, or 'auto')")
        else:
            # Default to parent job's machine so local paths (--run-dir / --root) stay on the same filesystem.
            req_machine = (parent_job.get("machine") if parent_job else None) or self.machine

        inputs = data.get("inputs") or {}
        if not isinstance(inputs, dict):
            raise bad("inputs must be an object")
        merged_inputs = {**inputs, "role": role}
        explicit_src = str(data.get("source_worker") or data.get("harness") or "").strip()
        if explicit_src:
            merged_inputs["harness"] = explicit_src
        if parent_job:
            merged_inputs["parent_job"] = parent_job["id"]
            if parent_agent:
                merged_inputs["parent_agent"] = parent_agent
            if parent_worker:
                merged_inputs["parent_worker"] = parent_worker
        elif parent_worker and not merged_inputs.get("parent_worker"):
            merged_inputs["parent_worker"] = parent_worker
        if exclude_agents:
            merged_inputs["exclude_agents"] = exclude_agents

        now = self.clock()
        body = {
            "step": f"delegate:{role}",
            "kind": role,
            "worker": w.name,
            "mode": "delegate",
            "inputs": merged_inputs,
            "attempt": 1,
            "agent": req_agent,
            "machine": req_machine,
        }
        if parent_job:
            body["parent_job"] = parent_job["id"]
        ev = Event("job.created", body, source=source, actor=actor, goal=goal_id, key=key, ts=now)
        resp = self._append(ev, status=201)
        child_id = resp.data["event"]["job"]
        if parent_job:
            self.store.record(Event(
                "job.delegated",
                {"child_job": child_id, "parent_job": parent_job["id"],
                 "parent_worker": merged_inputs.get("parent_worker"), "role": role,
                 "worker": w.name, "agent": req_agent, "exclude_agents": exclude_agents,
                 "machine": req_machine},
                source=source, actor=actor, goal=goal_id, job=parent_job["id"],
                key=f"{parent_job['id']}:delegated:{child_id}", ts=now,
            ))
            self.notify()
        resp.data.update(
            job=child_id, goal=goal_id, parent_job=parent_job["id"] if parent_job else None,
            parent_worker=merged_inputs.get("parent_worker"),
            worker=w.name, role=role, agent=req_agent, machine=req_machine,
            exclude_agents=exclude_agents,
        )
        return resp

    def r_job_delegate(self, req, id):
        """`POST /v1/jobs/{id}/delegate` (job-token allowed): spawn a bounded delegated child job."""
        rec = self._token(req, id)
        data = self._json(req)
        parent = self._job(id)
        key = self._job_key(rec, data.get("key"))
        return self._create_delegated_job(
            goal_id=parent["goal"], parent_job=parent, data=data,
            source=f"runner:{rec.get('machine') or rec.get('runner')}",
            actor=f"worker:{rec.get('worker')}", key=key,
        )

    def r_delegate(self, req):
        """`POST /v1/delegate` (owner route): spawn a delegated job under an existing `--goal`."""
        data = self._json(req)
        via = self._via(data)
        gid = data.get("goal")
        if not isinstance(gid, str) or not gid.strip():
            raise bad("goal is required outside a job session (pass goal='G-n')")
        g = self._goal(gid.strip())
        if g["state"] in GOAL_FINAL:
            raise conflict(f"goal {g['id']} is {g['state']}")
        return self._create_delegated_job(
            goal_id=g["id"], parent_job=None, data=data,
            source=via, actor=self.owner_actor, key=data.get("key"),
        )

    # --- generic pack store ------------------------------------------------------------------

    def _check_pack(self, pack: str):
        try:
            p = pack_store.safe_part(pack, "pack")
        except pack_store.StoreError as e:
            raise bad(str(e)) from None
        if self.registry is not None and p not in self.registry.packs:
            raise not_found(f"unknown pack {p}")
        return p

    def _pack_fallback(self, pack: str, ns: str) -> dict | None:
        """Optional `[store] fallback = "adapters.mod.fn"` hook on a pack: imports a namespace
        into the pack store on demand when it has not been synced yet."""
        if self.registry is None:
            return None
        p = self.registry.pack(pack)
        if p is None:
            return None
        store_cfg = (p.raw or {}).get("store")
        ref = store_cfg.get("fallback") if isinstance(store_cfg, dict) else None
        if not isinstance(ref, str) or not ref:
            return None
        try:
            fn = self.registry.load_class(ref, p.name)
            if callable(fn):
                fn(ns, self.pack_store, self.config)
                return self.pack_store.manifest(pack, ns)
        except Exception:  # noqa: BLE001 — fallback miss must not fail the route
            log.exception("store fallback of pack %s failed for %s", pack, ns)
            return None
        return None

    def r_pack_store_list(self, req, pack):
        p = self._check_pack(pack)
        return Response(200, {"pack": p, "namespaces": self.pack_store.list_namespaces(p)})

    def r_pack_store_manifest(self, req, pack, ns):
        p = self._check_pack(pack)
        try:
            n = pack_store.safe_part(unquote(ns), "namespace")
        except pack_store.StoreError as e:
            raise bad(str(e)) from None
        m = self.pack_store.manifest(p, n)
        if m is None and req.query.get("fallback") != "0":
            m = self._pack_fallback(p, n)
        if m is None:
            raise not_found(f"{p} store has no namespace {n}")
        return Response(200, m)

    def r_pack_store_get(self, req, pack, ns, name):
        p = self._check_pack(pack)
        try:
            n = pack_store.safe_part(unquote(ns), "namespace")
            rel = files.safe_name(unquote(name))
        except (pack_store.StoreError, files.BadName) as e:
            raise bad(str(e)) from None
        hit = self.pack_store.get_file(p, n, rel)
        if hit is None and self.pack_store.manifest(p, n) is None:
            if self._pack_fallback(p, n) is not None:
                hit = self.pack_store.get_file(p, n, rel)
        if hit is None:
            raise not_found(f"{p}/{n} has no file {rel}")
        path, meta = hit
        headers = {}
        if meta.get("sha256"):
            headers["X-Roci-Sha256"] = str(meta["sha256"])
        if meta.get("mtime") is not None:
            headers["X-Roci-Mtime"] = str(meta["mtime"])
        return Response(200, file=path, ctype="application/octet-stream", headers=headers)

    def r_pack_store_put(self, req, pack, ns, name):
        p = self._check_pack(pack)
        try:
            n = pack_store.safe_part(unquote(ns), "namespace")
            rel = files.safe_name(unquote(name))
        except (pack_store.StoreError, files.BadName) as e:
            raise bad(str(e)) from None
        length = req.length
        if length is None:
            if req.rfile is not None:
                raise ApiError(411, "length_required", "Content-Length is required")
            length = len(req.body)
        if length > self.pack_store.max_bytes:
            raise ApiError(413, "too_large", f"a file is at most {self.pack_store.max_bytes} bytes")
        mtime_raw = req.header("x-roci-mtime") or req.query.get("mtime")
        mtime = None
        if mtime_raw not in (None, ""):
            try:
                mtime = float(mtime_raw)
            except ValueError:
                raise bad("mtime must be a number") from None
        by = req.header("x-roci-by") or req.query.get("by") or None
        exp = req.header("x-roci-expected-sha256")
        if exp is None and "expected_sha256" in req.query:
            exp = req.query.get("expected_sha256")
        try:
            res = self.pack_store.put_file(
                p, n, rel, body=req.body if req.rfile is None else None, rfile=req.rfile,
                length=length, mtime=mtime, by=by, expected_sha256=exp, now=self.clock())
        except pack_store.ConflictError as e:
            raise conflict(str(e)) from None
        except pack_store.StoreError as e:
            raise bad(str(e)) from None
        return Response(201, res)

    def r_pack_store_delete(self, req, pack, ns, name):
        p = self._check_pack(pack)
        try:
            n = pack_store.safe_part(unquote(ns), "namespace")
            rel = files.safe_name(unquote(name))
        except (pack_store.StoreError, files.BadName) as e:
            raise bad(str(e)) from None
        res = self.pack_store.delete_file(p, n, rel, now=self.clock())
        if res is None:
            raise not_found(f"{p}/{n} has no file {rel}")
        return Response(200, res)

    def r_admin(self, req, action):
        data = self._json(req)
        via = self._via(data)
        scope = data.get("scope") or None
        if scope is not None and not isinstance(scope, str):
            raise bad("scope must be text")
        body = {"scope": scope} if scope else {}
        # a machine turned off "until it is back": the first check-in after it was away (offline
        # longer than MACHINE_ONLINE_S) turns it on again (`_runner_seen`)
        if scope and scope in self._machine_names():
            key = f"api:pause_until_back:{scope}"
            if action == "pause" and data.get("until_back") is True:
                self.store.kv_set(key, self.clock())
                body["until_back"] = True
            else:
                self.store.kv_set(key, None)
        return self._append(self._you("core.paused" if action == "pause" else "core.resumed", body, via))

    def _machine_names(self) -> set:
        names = set(self.machines or ())
        names.update(k[len("api:caps:"):] for k in self.store.kv_keys("api:caps:"))
        if self.machine:
            names.add(self.machine)
        return names

    # --- runners ---------------------------------------------------------------------------

    def _runner_seen(self, runner: str, machine: str, now: str) -> None:
        prev = self.store.kv_get(f"api:machine:{machine}")
        since = self.store.kv_get(f"api:pause_until_back:{machine}")
        if since and prev and now > since and ids.seconds_between(now, prev) > MACHINE_ONLINE_S:
            self.store.kv_set(f"api:pause_until_back:{machine}", None)
            if self.store.paused(machine):
                self.store.record(Event("core.resumed", {"scope": machine, "reason": "back online"},
                                        source=f"runner:{machine}", actor="core", ts=now))
        self.store.kv_set(f"api:runner:{runner}", now)
        self.store.kv_set(f"api:machine:{machine}", now)   # the core's runner watch reads this
        self.store.record(Event("runner.online", {"machine": machine}, source=f"runner:{machine}",
                                actor="core", key=f"runner.online:{runner}:{now[:15]}", ts=now))

    def _lease_info(self, job: dict, token: str, until: str, reclaimed: bool = False) -> dict:
        """A leased job row plus what the runner needs to start it."""
        g = self.store.get_goal(job["goal"]) or {}
        try:
            w = self.registry.worker(job["worker"], agent=job.get("agent")) if self.registry else None
        except TypeError:
            w = self.registry.worker(job["worker"])
        return {**job, "token": token, "until": until, "reclaimed": reclaimed,
                "goal_info": {k: g.get(k) for k in ("id", "kind", "pack", "workflow", "title", "words",
                                                    "step", "inputs", "links", "space", "parent")},
                "worker_def": {k: v for k, v in asdict(w).items() if k != "raw"} if w else None,
                "env": {"ROCI_JOB": job["id"], "ROCI_TOKEN": token, "ROCI_URL": self.base_url}}

    def r_lease(self, req):
        data = self._json(req)
        runner = data.get("runner")
        if not isinstance(runner, str) or not runner:
            raise bad("runner is required")
        machine = data.get("machine") or runner
        workers = data.get("workers") or []
        if not isinstance(workers, list) or not all(isinstance(w, str) for w in workers):
            raise bad("workers must be a list of worker names")
        capacity = data.get("capacity") or {}
        reclaim = data.get("reclaim") or []
        if not isinstance(capacity, dict) or not isinstance(reclaim, list):
            raise bad("capacity must be an object and reclaim a list")
        agents = data.get("agents") or {}
        if not isinstance(agents, dict) or not all(isinstance(v, list) for v in agents.values()):
            raise bad("agents must be an object of worker name to a list of agents")
        now = self.clock()
        until = ids.add_seconds(now, self.lease_s)
        self._runner_seen(runner, machine, now)
        caps = data.get("capabilities")
        if isinstance(caps, dict):
            self._save_caps(machine, caps, now)
        out = {"jobs": [], "reclaimed": [], "refused": [], "skipped": [], "lease_s": self.lease_s}
        # `jobs` holds every job this runner now holds a fresh token for, reclaimed ones first.

        for jid in reclaim:
            j = self.store.get_job(jid) if isinstance(jid, str) else None
            if j is None or j["state"] not in JOB_HOLDS_LEASE or j["lease_owner"] != runner:
                out["refused"].append({"job": jid, "state": j["state"] if j else None,
                                       "reason": "not leased by this runner"})
                continue
            self.store.record(Event("job.leased", {"runner": runner, "machine": machine, "until": until},
                                    source=f"runner:{machine}", actor="core", job=jid, ts=now))
            j = self.store.get_job(jid)
            out["jobs"].append(self._lease_info(self._jv(j), tokens.mint(self.store, j, runner, machine, now),
                                                until, True))
            out["reclaimed"].append(jid)

        if self.store.paused("all", machine):
            out["skipped"].append({"job": None, "reason": "paused"})
            self.notify()
            return Response(200, out)
        with self._lease_lock:
            self._lease_ready(out, runner, machine, workers, capacity, now, until, agents,
                              talk=data.get("talk") is True,
                              caps=caps if isinstance(caps, dict) else self._load_caps(machine))
        self.notify()
        return Response(200, out)

    def _preferred_machine_free(self, machine: str, wname: str, agent: str | None, now: str) -> str | None:
        """For `machine = "auto"` jobs: returns another online, unpaused machine with free capacity
        for `(wname, agent)` that ranks before this one — lower load for the worker (busy / cap),
        then lower priority number — or None."""
        def rank(m):
            w = (m.get("workers") or {}).get(wname) or {}
            cap = int(w.get("cap") or 0)
            load = (cap - int(w.get("free") or 0)) / cap if cap > 0 else 1.0
            return (round(load, 3), m["priority"])
        machines = self._all_machines(now)
        mine = next((m for m in machines if m["machine"] == machine), None)
        my_rank = rank(mine) if mine else (1.0, self._machine_priority(machine))
        for m in sorted(machines, key=rank):
            if m["machine"] == machine or not m["online"] or m["paused"]:
                continue
            if rank(m) >= my_rank:
                continue
            w = (m.get("workers") or {}).get(wname)
            if not isinstance(w, dict) or int(w.get("free") or 0) <= 0:
                continue
            w_agents = w.get("agents")
            if agent and isinstance(w_agents, list) and agent not in w_agents:
                continue
            return m["machine"]
        return None

    @staticmethod
    def _stack_parent_id(g: dict | None) -> str | None:
        if not isinstance(g, dict):
            return None
        sp = (g.get("facts") or {}).get("stack_parent")
        if isinstance(sp, dict) and sp.get("goal"):
            return str(sp["goal"])
        inp = g.get("inputs") or {}
        if isinstance(inp, dict) and inp.get("parent_goal"):
            return str(inp["parent_goal"])
        return None

    def _stack_ancestors(self, gid: str, goals_cache: dict) -> list[str]:
        """Parent, grandparent, ... goal ids in a stacked chain (nearest first, cycle-safe)."""
        out, seen = [], {gid}
        cur = gid
        while True:
            g = goals_cache.get(cur)
            if g is None:
                g = self.store.get_goal(cur) or {}
                goals_cache[cur] = g
            pg = self._stack_parent_id(g)
            if not pg or pg in seen:
                break
            seen.add(pg)
            out.append(pg)
            cur = pg
        return out

    def _lease_ready(self, out, runner, machine, workers, capacity, now, until, agents=None,
                     talk: bool = False, caps: dict | None = None) -> None:
        # `agents` = {worker: [agents]}: that runner may start those workers' jobs only on those
        # agents (another agent is logged out there, or its pinned model is missing).
        job_agent = getattr(self.registry, "job_agent", None) or (lambda j: j.get("agent"))
        # Caps count per `(machine, cap_key)`: workers in one `cap_group` on the SAME machine share
        # one cap, while two machines have independent caps. A talk job never counts against `cap`,
        # unless the machine configures `max_active`, which caps total active work (run + non-keep talk).
        reg = self.registry
        cap_key = getattr(reg, "cap_key", None) or (lambda n: n)
        canon = getattr(reg, "canonical", None) or (lambda n: n)
        held: dict = {}
        active_work: dict = {}
        taken: dict = {}
        unsent_jobs = {i["job"] for i in self.store.inbox(unsent_only=True) if i.get("job")}
        open_sessions = self.store.list_sessions(open_only=True)
        working_jobs = {s["job"] for s in open_sessions if s.get("status") == "working" and s.get("job")}
        counted_active: set[str] = set()
        busy_goals: set[str] = set()
        for j in self.store.list_jobs(state=list(JOB_HOLDS_LEASE)):
            ck = cap_key(j["worker"])
            jm = j.get("machine") or self.machine
            is_jtalk = j.get("mode") == "talk"
            reason = (j.get("inputs") or {}).get("reason") if isinstance(j.get("inputs"), dict) else None
            is_idle_keep = is_jtalk and reason == "keep" and j["id"] not in unsent_jobs
            if not is_jtalk:
                held[(jm, ck)] = held.get((jm, ck), 0) + 1
            if not is_idle_keep and j.get("mode") != "cleanup":
                active_work[(jm, ck)] = active_work.get((jm, ck), 0) + 1
                counted_active.add(j["id"])
                if j.get("goal"):
                    busy_goals.add(j["goal"])
        # Done talk jobs whose terminal is still actively working or has queued work count too.
        for jid in (working_jobs | unsent_jobs):
            if jid in counted_active:
                continue
            jj = self.store.get_job(jid)
            if not jj or jj.get("mode") == "cleanup" or jj.get("state") != "done":
                continue
            ck = cap_key(jj["worker"])
            jm = jj.get("machine") or self.machine
            active_work[(jm, ck)] = active_work.get((jm, ck), 0) + 1
            counted_active.add(jid)
            if jj.get("goal"):
                busy_goals.add(jj["goal"])

        caps_workers = (caps or {}).get("workers") if isinstance(caps, dict) else {}
        mw_overrides = machine_worker_overrides(self.config, machine) if self.config is not None else {}
        routing_on = bool(routing_config(self.config).get("enabled"))
        quotas_map = None
        all_machines = None

        def _machines_snapshot():
            nonlocal all_machines
            if all_machines is None:
                all_machines = self._all_machines(now)
            # Overlay the polling runner's live free slots & agents for this pass.
            snaps = []
            found_self = False
            for m in all_machines:
                mc = dict(m)
                if mc["machine"] == machine:
                    found_self = True
                    mc["online"] = True
                    mc["paused"] = False
                    wmap = {k: dict(v) for k, v in (mc.get("workers") or {}).items() if isinstance(v, dict)}
                    for wn in workers:
                        wdef = self.registry.worker(wn) if self.registry else None
                        ck_w = cap_key(wn)
                        cw_i = caps_workers.get(wn) if isinstance(caps_workers, dict) else None
                        eff_c = int(cw_i["cap"]) if isinstance(cw_i, dict) and isinstance(cw_i.get("cap"), int) else (wdef.cap if wdef else 1)
                        rm = max(eff_c - held.get((machine, ck_w), 0), 0)
                        if wn in capacity:
                            try:
                                rm = min(rm, max(int(capacity[wn]) - taken.get(ck_w, 0), 0))
                            except (TypeError, ValueError):
                                pass
                        allowed_a = list(agents[wn]) if (agents and wn in agents) else (
                            list(cw_i.get("agents") or []) if isinstance(cw_i, dict) and "agents" in cw_i
                            else (list(wdef.agents) if wdef else []))
                        wmap[wn] = {**(cw_i if isinstance(cw_i, dict) else {}),
                                    "cap": eff_c, "free": rm, "agents": allowed_a,
                                    "blocked": (cw_i.get("blocked") if isinstance(cw_i, dict) else {}) or {}}
                    mc["workers"] = wmap
                snaps.append(mc)
            if not found_self:
                wmap = {}
                for wn in workers:
                    wdef = self.registry.worker(wn) if self.registry else None
                    ck_w = cap_key(wn)
                    eff_c = wdef.cap if wdef else 1
                    rm = max(eff_c - held.get((machine, ck_w), 0), 0)
                    if wn in capacity:
                        try:
                            rm = min(rm, max(int(capacity[wn]) - taken.get(ck_w, 0), 0))
                        except (TypeError, ValueError):
                            pass
                    allowed_a = list(agents[wn]) if (agents and wn in agents) else (list(wdef.agents) if wdef else [])
                    wmap[wn] = {"cap": eff_c, "free": rm, "agents": allowed_a, "blocked": {}}
                snaps.append({"machine": machine, "home": machine == self.machine, "online": True,
                              "paused": False, "priority": self._machine_priority(machine, caps),
                              "workers": wmap, "agents": {}})
            return snaps

        ready_jobs = self.store.list_jobs(state="ready")
        goals_cache: dict[str, dict] = {}
        # Mark goals that already have a ready work job so upper stack layers wait for lower layers.
        for rj in ready_jobs:
            if rj.get("mode") == "cleanup":
                continue
            r_reason = (rj.get("inputs") or {}).get("reason") if isinstance(rj.get("inputs"), dict) else None
            if rj.get("mode") == "talk" and r_reason == "keep" and rj["id"] not in unsent_jobs:
                continue
            if rj.get("goal"):
                busy_goals.add(rj["goal"])

        def _ready_sort_key(rj: dict) -> tuple[int, int]:
            gid = rj.get("goal") or ""
            depth = len(self._stack_ancestors(gid, goals_cache)) if gid else 0
            try:
                num = int(str(rj.get("id") or "0").split("-", 1)[-1])
            except ValueError:
                num = 0
            return (depth, num)

        ready_jobs.sort(key=_ready_sort_key)

        for j in ready_jobs:
            wname = canon(j["worker"])
            ck = cap_key(wname)
            jm = j.get("machine")
            is_auto = jm == AUTO_MACHINE
            # a job with no machine runs on the core's own machine; `machine = "auto"` runs on any
            # runner whose live capabilities match `(worker, agent)`
            if wname not in workers:
                continue
            if not is_auto and (jm or self.machine) != machine:
                continue
            raw_agent = j.get("agent")
            jagent = raw_agent if raw_agent == AUTO_AGENT else job_agent(j)
            is_auto_agent = jagent == AUTO_AGENT
            if agent_disabled(self.config, jagent, wname):
                out["skipped"].append({"job": j["id"], "reason": f"agent {jagent} is disabled"})
                continue
            jinputs = j.get("inputs") if isinstance(j.get("inputs"), dict) else {}
            exclude_agents = jinputs.get("exclude_agents") if isinstance(jinputs.get("exclude_agents"), list) else []
            if not is_auto_agent and agents and wname in agents and jagent not in agents[wname]:
                continue
            g = goals_cache.get(j["goal"])
            if g is None:
                g = self.store.get_goal(j["goal"]) or {}
                goals_cache[j["goal"]] = g
            w = self.registry.worker(wname) if self.registry else None
            is_talk = j.get("mode") == "talk"
            talk_reason = jinputs.get("reason")
            is_idle_keep = is_talk and talk_reason == "keep" and j["id"] not in unsent_jobs
            why = None
            chosen_agent = None if is_auto_agent else jagent
            decision = None
            ov = mw_overrides.get(wname) if isinstance(mw_overrides, dict) else None
            max_active = ov.get("max_active") if isinstance(ov, dict) else None
            if not isinstance(max_active, int) or isinstance(max_active, bool) or max_active <= 0:
                max_active = None
            if w is None:
                why = f"no loaded pack defines worker {wname}"
            elif not w.live:
                why = "worker not live"
                self.store.record(Event("job.progress", {"text": why}, source="core", actor="core",
                                        job=j["id"], key=f"{j['id']}:notlive:{j['attempt'] or 1}", ts=now))
            elif is_talk and not talk:
                why = "this runner does not run talk jobs"
            elif g.get("state") in GOAL_FINAL or (g.get("state") == "parked" and not is_talk):
                why = f"goal {g.get('id')} is {g.get('state')}"
            elif self.store.paused(g.get("pack"), g.get("id"), wname):
                why = "paused"
            elif not is_idle_keep and j.get("mode") != "cleanup":
                # Deadlock-free stack ordering: never lease an upper stack layer while an open
                # ancestor in the same stack has queued, active, or working work.
                anc_busy = None
                for aid in self._stack_ancestors(j["goal"], goals_cache):
                    ag = goals_cache.get(aid) or {}
                    if ag.get("state") in ("open", "waiting_you") and aid in busy_goals:
                        anc_busy = aid
                        break
                if anc_busy:
                    why = f"waiting for stack ancestor {anc_busy}"
                elif max_active is not None and active_work.get((machine, ck), 0) >= max_active:
                    why = f"worker at max_active ({max_active})"
            if why is None and not is_talk:
                cw = caps_workers.get(wname) if isinstance(caps_workers, dict) else None
                eff_cap = int(cw["cap"]) if isinstance(cw, dict) and isinstance(cw.get("cap"), int) else w.cap
                room = eff_cap - held.get((machine, ck), 0)
                if wname in capacity:
                    try:
                        room = min(room, int(capacity[wname]) - taken.get(ck, 0))
                    except (TypeError, ValueError):
                        raise bad(f"capacity.{wname} must be a number") from None
                if room <= 0:
                    why = "worker at capacity"
                elif w.agents and (is_auto_agent or exclude_agents or routing_on):
                    if quotas_map is None:
                        quotas_map = {(q["account"], q["agent"]): q
                                      for q in self.quotas.all_effective(now, registry=self.registry)}
                    role = job_role(j)
                    decision = self.router.route(
                        wname, role=role,
                        requested_agent=AUTO_AGENT if is_auto_agent else jagent,
                        requested_machine=jm or self.machine,
                        exclude_agents=exclude_agents,
                        worker_agents=list(w.agents),
                        machines=_machines_snapshot(),
                        quotas=quotas_map,
                        estimator=self.quotas.estimator,
                        now=now,
                        worker_models=self._worker_models(w, role),
                    )
                    if decision.winner is None:
                        why = decision.reason
                        self._record_routing_wait(j, decision, now)
                    elif decision.winner["machine"] != machine:
                        why = f"preferred machine {decision.winner['machine']} available"
                    else:
                        chosen_agent = decision.winner["agent"]
                else:
                    # Legacy/fixed path (routing disabled, fixed agent): still honor active cooldown
                    # and Phase 1 preferred-machine check for `machine = "auto"`.
                    if chosen_agent and w.agents:
                        acct = self.quotas.account_for(machine, chosen_agent)
                        eff_q = self.quotas.effective_quota(acct, chosen_agent, now)
                        if eff_q["status"] == "cooldown":
                            why = f"{chosen_agent} ({acct}) in cooldown until {eff_q.get('cooldown_in') or eff_q.get('cooldown_until')}"
                    if why is None and is_auto:
                        pref = self._preferred_machine_free(machine, wname, chosen_agent, now)
                        if pref:
                            why = f"preferred machine {pref} available"
            if why:
                out["skipped"].append({"job": j["id"], "reason": why})
                continue
            # No key: the fold refuses a second runner (job no longer ready), and a keyed
            # event would hand that runner the first runner's lease as a "duplicate".
            lease_body = {"runner": runner, "machine": machine, "until": until}
            if chosen_agent and chosen_agent != AUTO_AGENT:
                lease_body["agent"] = chosen_agent
            ev = self.store.record(Event("job.leased", lease_body,
                                         source=f"runner:{machine}", actor="core", job=j["id"], ts=now))
            j = self.store.get_job(j["id"])
            if ev.rejected or (ev.body or {}).get("runner") != runner or j["lease_owner"] != runner:
                out["skipped"].append({"job": j["id"], "reason": ev.rejected or
                                       f"leased by {j['lease_owner']}"})
                continue
            if decision is not None and decision.winner is not None:
                self._record_routing_decision(j, decision, now)
            if not is_talk:
                held[(machine, ck)] = held.get((machine, ck), 0) + 1
                taken[ck] = taken.get(ck, 0) + 1
            if not is_idle_keep and j.get("mode") != "cleanup":
                active_work[(machine, ck)] = active_work.get((machine, ck), 0) + 1
                if j.get("goal"):
                    busy_goals.add(j["goal"])
            out["jobs"].append(self._lease_info(self._jv(j), tokens.mint(self.store, j, runner, machine, now), until))

    def _record_routing_wait(self, job: dict, dec, now: str) -> None:
        jid = job["id"]
        sig = f"{job.get('attempt') or 1}:{dec.reason[:120]}"
        if self.store.kv_get(f"api:audit_wait:{jid}") == sig:
            return
        self.store.kv_set(f"api:audit_wait:{jid}", sig)
        self.store.record(Event(
            "job.progress", {"text": f"waiting: {dec.reason[:240]}"},
            source="core", actor="core", job=jid, ts=now,
        ))
        self.store.record_routing_audit({
            "ts": now, "job": jid, "goal": job.get("goal"), "parent_job": job.get("parent_job"),
            "worker": dec.worker, "role": dec.role,
            "requested_agent": dec.requested_agent, "requested_machine": dec.requested_machine,
            "selected_agent": None, "selected_machine": None, "selected_account": None,
            "reason": dec.reason, "est_cost_usd": dec.est_cost_usd, "est_pct": dec.est_pct,
            "candidates": [c.to_dict() for c in dec.candidates],
        })

    def _record_routing_decision(self, job: dict, dec, now: str) -> None:
        jid = job["id"]
        win = dec.winner
        self.store.kv_set(f"api:audit_wait:{jid}", None)
        self.store.record_routing_audit({
            "ts": now, "job": jid, "goal": job.get("goal"), "parent_job": job.get("parent_job"),
            "worker": dec.worker, "role": dec.role,
            "requested_agent": dec.requested_agent, "requested_machine": dec.requested_machine,
            "selected_agent": win["agent"], "selected_machine": win["machine"],
            "selected_account": win["account"], "reason": dec.reason,
            "est_cost_usd": win.get("est_cost_usd"), "est_pct": win.get("est_pct"),
            "candidates": [c.to_dict() for c in dec.candidates],
        })
        self.store.record(Event(
            "routing.decided",
            {"worker": dec.worker, "role": dec.role, "machine": win["machine"], "agent": win["agent"],
             "account": win["account"], "tier": win.get("tier"), "reason": dec.reason,
             "est_cost_usd": win.get("est_cost_usd"), "est_pct": win.get("est_pct"),
             "remaining_pct": win.get("remaining_pct")},
            source="core", actor="core", goal=job.get("goal"), job=jid,
            key=f"{jid}:a{job.get('attempt') or 1}:route", ts=now,
        ))

    def r_heartbeat(self, req):
        data = self._json(req)
        runner = data.get("runner")
        if not isinstance(runner, str) or not runner:
            raise bad("runner is required")
        jobs = data.get("jobs") or []
        if not isinstance(jobs, list):
            raise bad("jobs must be a list of job ids")
        machine = data.get("machine") or runner
        now = self.clock()
        until = ids.add_seconds(now, self.lease_s)
        self._runner_seen(runner, machine, now)
        if isinstance(data.get("capabilities"), dict):
            self._save_caps(machine, data["capabilities"], now)
        renewed, dropped = [], []
        for jid in jobs:
            if isinstance(jid, str) and self.store.renew_lease(jid, runner, until):
                renewed.append(jid)
                continue
            j = self.store.get_job(jid) if isinstance(jid, str) else None
            dropped.append({"job": jid, "state": j["state"] if j else None,
                            "reason": "not leased by this runner"})
        out = {"renewed": renewed, "dropped": dropped, "until": until}
        ask = self.store.kv_get(f"quota:refresh:{machine}")
        if ask:
            out["quota_refresh"] = ask      # the runner probes its agents' live limits now
        return Response(200, out)
