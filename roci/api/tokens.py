"""Job tokens (CONTRACTS § 15): minted at lease time, checked on job-scoped routes.

Only a SHA-256 of a token is stored (kv `api:token:<hash>`), so the database never holds a
usable token. A token is valid for one job attempt; a retried job needs a new lease.

`prune` deletes the records of tokens that no write will ever accept again. A `done`, `failed` or
`lost` job keeps its records: its session may still be open, and may ask, hand off or upload a file.
"""

from __future__ import annotations

import hashlib
import json
import secrets

from .. import ids

PREFIX = "api:token:"
CLOSED = ("cancelled", "cleaned")       # job states that refuse every write with a job token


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



def refusal(rec: dict, job: dict) -> str | None:
    """Why the job a token was minted for refuses its writes, or None. Every reason is permanent: an
    attempt only grows, and no event takes a job out of `cancelled` or `cleaned` to an active state."""
    if (job.get("attempt") or 1) != rec.get("attempt"):
        return (f"this token is for attempt {rec.get('attempt')} of {job['id']}; the job is at "
                f"attempt {job.get('attempt')}")
    if job["state"] in CLOSED:
        return f"{job['id']} is {job['state']}"
    return None


def prune(store) -> int:
    """Delete the record of every token its job refuses for good (`refusal`); returns how many. A
    late request with one is then an unknown token (401). A record that cannot be read, or whose job
    is not in the store, is left alone."""
    dead = []
    with store.read():
        jobs = {j["id"]: j for j in store.list_jobs()}
        for key in store.kv_keys(PREFIX):
            try:
                rec = json.loads(store.kv_get(key))
                job = jobs.get(rec["job"])
            except (ValueError, TypeError, KeyError):
                continue
            if job is not None and refusal(rec, job):
                dead.append(key)
    if dead:
        with store.tx():
            for key in dead:
                store.kv_set(key, None)
    return len(dead)


class Sweep:
    """Runs `prune` from the core loop (an `after_step` callback): at start, then every `EVERY_S`."""

    EVERY_S = 600

    def __init__(self, store):
        self.store = store
        self._last: str | None = None

    def run(self, now: str) -> int:
        if self._last is not None and 0 <= ids.seconds_between(now, self._last) < self.EVERY_S:
            return 0
        self._last = now
        return prune(self.store)
