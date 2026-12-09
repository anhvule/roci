"""The `ctx` a worker adapter's `observe()` gets (CONTRACTS § 8). Adapters never open the
database: state queries go through the runner's client, read-only."""

from __future__ import annotations

import json
import subprocess
import urllib.request
from dataclasses import dataclass, field

from .. import secrets as _secrets


def run_argv(argv: list, *, cwd: str | None = None, timeout: int = 60) -> tuple:
    """One program, no shell. Returns (exit code, stdout, stderr)."""
    if isinstance(argv, str):
        raise TypeError("run() takes an argv list, never a shell line")
    try:
        p = subprocess.run(list(argv), cwd=cwd, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {timeout} s"
    except OSError as e:
        return 127, "", str(e.strerror or e)
    return p.returncode, p.stdout or "", p.stderr or ""


def http_json(url: str, *, method: str = "GET", body=None, headers=None, timeout: float = 20):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=dict(headers or {}))
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    return json.loads(raw) if raw else None


@dataclass
class AdapterCtx:
    config: object = None
    now: str = ""
    log: object = None
    client: object = None
    run: object = field(default=run_argv)
    http: object = field(default=http_json)
    machine: str = ""
    state_dir: str = ""

    def secret(self, name: str):
        return _secrets.secret(name)

    def get_job(self, jid):
        return self.client.get_job(jid) if self.client else None

    def get_goal(self, gid):
        return self.client.get_goal(gid) if self.client else None

    def events(self, **kw):
        return self.client.events(**kw) if self.client else []
