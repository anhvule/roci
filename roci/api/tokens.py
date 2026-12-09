"""Job tokens (CONTRACTS § 15): minted at lease time, checked on job-scoped routes.

Only a SHA-256 of a token is stored (kv `api:token:<hash>`), so the database never holds a
usable token. A token is valid for one job attempt; a retried job needs a new lease.
"""

from __future__ import annotations

import hashlib
import json
import secrets

PREFIX = "api:token:"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def mint(store, job: dict, runner: str, machine: str, now: str) -> str:
    token = secrets.token_urlsafe(32)
    rec = {"job": job["id"], "attempt": job.get("attempt") or 1, "worker": job.get("worker"),
           "runner": runner, "machine": machine, "minted": now}
    store.kv_set(PREFIX + _hash(token), json.dumps(rec, sort_keys=True))
    return token


def lookup(store, token: str | None) -> dict | None:
    """The token's record `{job, attempt, worker, runner, machine, minted}`, or None."""
    if not token:
        return None
    raw = store.kv_get(PREFIX + _hash(token))
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None

