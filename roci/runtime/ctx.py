"""The `ctx` object adapters get (CONTRACTS § 8).

    ctx.config            the instance Config
    ctx.pack_config       the pack's `[config]` table, overlaid by `[pack.<name>]` of roci.toml
    ctx.secret(name)      Keychain, then env; the value is remembered so logs scrub it
    ctx.http(method, url, headers=, json=, data=, timeout=) -> HttpResponse
    ctx.run(argv, timeout=, cwd=, input=, env=) -> RunResult      (a list, never a shell)
    ctx.log               a logger whose records pass the secret scrub
    ctx.now               the current time (ISO-8601 UTC)
    ctx.state             read-only state queries; adapters never open the database

A `Ctx` is cheap; `ctx.child(name, pack)` gives one per adapter with its own logger name.
"""

from __future__ import annotations

import json as _json
import logging
import subprocess
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass

from .. import ids
from .. import secrets as _secrets
from ..packs import instance_tables
from ..scrub import scrub as _scrub


class Scrubber:
    """Known secret values plus credential-shaped strings become `[secret]`."""

    def __init__(self):
        self._values: set = set()
        self._lock = threading.Lock()

    def add(self, value) -> None:
        if isinstance(value, str) and len(value) >= 4:
            with self._lock:
                self._values.add(value)

    def __call__(self, text) -> str:
        if not isinstance(text, str):
            text = str(text)
        with self._lock:
            values = tuple(self._values)
        return _scrub(text, values)


class ScrubFilter(logging.Filter):
    """Rewrites every record's message through the scrubber before any handler sees it."""

    def __init__(self, scrubber: Scrubber):
        super().__init__()
        self.scrubber = scrubber

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception as e:      # logging from inside a log filter would loop: say it in this line
            msg = f"{record.msg} [log arguments not applied: {type(e).__name__}: {e}]"
        record.msg = self.scrubber(msg)
        record.args = None
        if record.exc_info:
            record.exc_text = self.scrubber(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        return True


def pack_config(config, pack) -> dict:
    """The pack's `[config]` table from pack.toml, with `[pack.<name>]` of roci.toml on top (and below
    that, the tables of its `old_names`)."""
    base = {}
    if pack is not None:
        raw = (pack.raw or {}).get("config")
        if isinstance(raw, dict):
            base.update(raw)
        for _, over in reversed(instance_tables(config.raw if config is not None else None, pack)):
            base.update(over)
    return base


class StateView:
    """Read-only store queries. Anything that writes is not reachable from here."""

    READS = ("get_goal", "list_goals", "active_goals", "get_job", "list_jobs", "get_question",
             "list_questions", "get_effect", "effect_by_key", "list_effects", "list_timers",
             "get_session", "list_sessions", "session_for_job", "inbox", "events", "get_event",
             "event_by_key", "last_seq", "goal_events", "goal_view", "paused", "cursor_get",
             "list_cursors", "kv_get", "kv_keys")

    def __init__(self, store):
        self._store = store

    def __getattr__(self, name):
        if name in StateView.READS and self._store is not None:
            return getattr(self._store, name)
        raise AttributeError(f"ctx.state has no {name!r} (adapters only read state)")


@dataclass
class HttpResponse:
    status: int
    headers: dict
    body: str

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def json(self):
        return _json.loads(self.body) if self.body else None


@dataclass
class RunResult:
    code: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.code == 0


def _urlopen(req, timeout):
    return urllib.request.urlopen(req, timeout=timeout)


class Ctx:
    def __init__(self, config=None, store=None, *, name: str = "core", pack=None,
                 clock=ids.utc_now, secret_fn=_secrets.secret, opener=_urlopen,
                 runner=subprocess.run, logger: logging.Logger | None = None,
                 scrubber: Scrubber | None = None):
        self.config = config
        self.name = name
        self.pack = pack
        self.state = StateView(store)
        self._store = store
        self._clock = clock
        self._secret_fn = secret_fn
        self._opener = opener
        self._runner = runner
        self.scrubber = scrubber or Scrubber()
        base = logger or logging.getLogger("roci")
        self.log = base.getChild(name.replace(":", "."))
        if not any(isinstance(f, ScrubFilter) for f in self.log.filters):
            self.log.addFilter(ScrubFilter(self.scrubber))
        self.effect = None          # set per call by the effect worker: the effect row

    @property
    def now(self) -> str:
        return self._clock()

    @property
    def pack_config(self) -> dict:
        return pack_config(self.config, self.pack)

    def child(self, name: str, pack=None) -> "Ctx":
        return Ctx(self.config, self._store, name=name, pack=pack if pack is not None else self.pack,
                   clock=self._clock, secret_fn=self._secret_fn, opener=self._opener,
                   runner=self._runner, logger=logging.getLogger("roci"), scrubber=self.scrubber)

    def scrub(self, text) -> str:
        return self.scrubber(text)

    def secret(self, name: str, env_var: str | None = None):
        value = self._secret_fn(name, env_var) if env_var else self._secret_fn(name)
        self.scrubber.add(value)
        return value

    def http(self, method: str, url: str, *, headers: dict | None = None, json=None,
             data: bytes | str | None = None, timeout: float = 30) -> HttpResponse:
        """One HTTP request. An HTTP error status is returned, not raised; a network error raises."""
        if not url.startswith(("https://", "http://")):
            raise ValueError("http: only http(s) URLs")
        hdrs = dict(headers or {})
        if json is not None:
            data = _json.dumps(json).encode()
            hdrs.setdefault("Content-Type", "application/json")
        elif isinstance(data, str):
            data = data.encode()
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method.upper())
        try:
            with self._opener(req, timeout) as r:
                body = r.read().decode("utf-8", "replace")
                return HttpResponse(r.status, dict(r.headers.items()), body)
        except urllib.error.HTTPError as e:
            try:
                body = e.read().decode("utf-8", "replace") if e.fp else ""
            finally:
                e.close()
            return HttpResponse(e.code, dict(e.headers.items()) if e.headers else {}, body)

    def run(self, argv, *, timeout: float = 120, cwd: str | None = None, input: str | None = None,
            env: dict | None = None) -> RunResult:
        """Run a program with an argv list (no shell). Never put a secret in argv; pass it in env."""
        if isinstance(argv, (str, bytes)) or not argv or not all(isinstance(a, str) for a in argv):
            raise ValueError("run: argv must be a non-empty list of strings (no shell)")
        p = self._runner(list(argv), capture_output=True, text=True, timeout=timeout, cwd=cwd,
                         input=input, env=env, stdin=None if input is not None else subprocess.DEVNULL)
        return RunResult(p.returncode, p.stdout or "", p.stderr or "")
