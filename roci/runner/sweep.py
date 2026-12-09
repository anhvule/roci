"""Remove terminals whose job is `cleaned`, `cancelled`, gone from the store, stale `lost`, or an
older attempt / other-machine session superseded by a retry or takeover.

Only terminals that carry `roci=1` and a `roci.job` label are looked at; one without `roci.job`
(a system or test terminal) is never touched here, and a terminal with no roci label is never
listed at all.
"""

from __future__ import annotations

from .. import ids, instance
from ..backends.base import BackendError, SessionRef
from .client import ClientError

DONE_WITH = ("cleaned", "cancelled")
LOST_GRACE_S = 300


def _matches(s: dict, info) -> bool:
    return bool(
        (info.name and s.get("terminal_name") == info.name)
        or (info.address and s.get("terminal_address") == info.address)
    )


def _sweep_reason(job: dict, info, sessions: list, *, machine: str | None = None,
                  now: str | None = None, lost_grace_s: int = LOST_GRACE_S,
                  all_sessions: list | None = None) -> str | None:
    state = job.get("state")
    if state in DONE_WITH:
        return f"job {state}"
    cur_att = int(job.get("attempt") or 1)
    all_rows = all_sessions if all_sessions is not None else sessions
    if cur_att > 1:
        for s in all_rows:
            if _matches(s, info) and int(s.get("attempt") or 1) < cur_att:
                return f"superseded by attempt {cur_att}"
    if machine:
        if state in ("leased", "running", "waiting"):
            cur_open = [s for s in sessions if int(s.get("attempt") or 1) == cur_att]
            local_cur = any(_matches(s, info) and s.get("machine") in (None, "", machine) for s in cur_open)
            other_machines = [s.get("machine") for s in cur_open
                              if s.get("machine") not in (None, "", machine) and not _matches(s, info)]
            if other_machines and not local_cur:
                return f"taken over by {other_machines[-1]}"
        if state == "lost":
            jm = job.get("machine")
            if jm not in (None, "", "auto", machine):
                return f"moved to {jm}"
            updated = job.get("updated")
            now_ts = now or ids.utc_now()
            if updated and ids.seconds_between(now_ts, updated) >= lost_grace_s:
                return "job lost"
    return None


def sweep(client, backends: dict, *, machine: str, emit, log=None,
          now: str | None = None, lost_grace_s: int = LOST_GRACE_S,
          live_info: dict | None = None) -> list:
    """Stop each finished-with or orphaned terminal and close its session row. Returns the names removed."""
    log = log or (lambda msg: None)
    removed = []
    for bname, backend in backends.items():
        if live_info is not None and bname in live_info:
            rows = live_info[bname]
            if rows is None:
                continue
        else:
            try:
                rows = backend.list_info(instance.selector())
            except BackendError as e:
                log(f"sweep: {bname}: {e}")
                continue
        for info in rows:
            jid = info.labels.get("roci.job")
            if not instance.owns(info.labels) or not jid:
                continue
            try:
                job = client.get_job(jid)
            except ClientError as e:
                log(f"sweep: {jid}: {e}")
                continue
            if job is None:
                sessions = []
                reason = "job not found"
            else:
                try:
                    sessions = client.sessions(jid)
                    all_sess = client.all_sessions(jid) if hasattr(client, "all_sessions") else sessions
                except ClientError as e:
                    log(f"sweep: {jid}: {e}")
                    continue
                reason = _sweep_reason(job, info, sessions, machine=machine, now=now,
                                       lost_grace_s=lost_grace_s, all_sessions=all_sess)
                if not reason:
                    continue
            ref = SessionRef(bname, machine, info.name, info.address)
            try:
                backend.stop(ref)
            except BackendError as e:
                if e.kind != "not_found":
                    log(f"sweep: {info.name}: {e}")
                    continue
            removed.append(info.name)
            log(f"sweep: stopped {info.name} ({jid}: {reason})")
            for s in sessions:
                if _matches(s, info):
                    emit("session.closed", {"session": s["id"], "reason": reason},
                         job=jid, key=f"{s['id']}:closed")
    return removed
