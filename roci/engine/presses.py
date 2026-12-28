"""The core's part of a queued key press (`roci.keypress`): giving up on it, and telling the owner.

- `withdraw_old(store, now)`: key presses that an older core stored as input are taken out of the inbox.
  They are never typed, and he is not told.
- `give_up(store, now)`: a press the runner has not claimed is over once it cannot be made any more.
- `tell(store, registry, events, now)`: he hears once of each press that was not made or may not have been.
"""

from __future__ import annotations

from .. import ids, keypress
from ..keypress import MISSED, QUEUED, WAIT_S
from ..model import JOB_ACTIVE, Event, RequestEffect

SETTLED = "core:settled:keys"       # kv: every press up to this event is claimed or given up


def withdraw_old(store, now: str) -> list:
    out = []
    for item in store.inbox(unsent_only=True):
        seq = item["seq"]
        if not keypress.stored_old_press(store, seq):
            continue
        store.record(Event("session.input.withdrawn", {
            "job": item["job"], "input_seq": seq, "reason": "a key press from before the update"},
            source="core", actor="core", job=item["job"], key=f"inbox:{seq}:withdrawn", ts=now))
        out.append(seq)
    return out


def _why_over(store, ev, now: str) -> str | None:
    """Why the press `ev` can never be made now, or None while it still can."""
    b, job = ev.body or {}, store.get_job(ev.job)
    if job is None or job["state"] not in JOB_ACTIVE:
        return f"{ev.job} is {(job or {}).get('state') or 'gone'}"
    sid = b.get("session")
    if not sid:
        return "no agent session was open"
    s = next((s for s in store.list_sessions(job=ev.job) if s["id"] == sid), None)
    if s is None or s.get("closed"):
        return "its session has closed"
    if ids.seconds_between(now, ev.ts) >= WAIT_S:
        return f"the runner did not get to it within {WAIT_S} s"
    return None


def give_up(store, now: str) -> list:
    """Stored under the claim's key, so a runner that comes later cannot press it. One the runner has claimed is
    the runner's to settle. Only presses after the mark `SETTLED` are read; one that still waits holds it back,
    for `WAIT_S` at most."""
    out, mark = [], int(store.kv_get(SETTLED, 0))
    waiting, last = store.unclaimed_keys_after(mark)
    for ev in waiting:
        why = _why_over(store, ev, now)
        if why:
            store.record(Event(MISSED, {"job": ev.job, "keys_seq": ev.seq, "reason": why}, source="core",
                               actor="core", job=ev.job, key=keypress.claim_key(ev.seq), ts=now))
            out.append(ev.seq)
        else:
            last = min(last, ev.seq - 1)
    if last != mark:
        store.kv_set(SETTLED, last)
    return out


def tell(store, registry, events, now: str) -> list:
    from .core import apply
    out = []
    for ev in events:
        b = ev.body or {}
        if ev.type != MISSED or ev.rejected or not isinstance(b.get("keys_seq"), int):
            continue
        n = b["keys_seq"]
        q, job = store.get_event(n), store.get_job(ev.job)
        if q is None or q.type != QUEUED or q.job != ev.job or job is None:
            continue
        name, gid = keypress.LABELS.get(str(q.body.get("keys")), "A key"), job["goal"]
        text = (f"{gid}: {name} may not have been pressed for {ev.job}. Roci could not confirm it and will not press "
                "it again. Look at the session." if b.get("unsure") else
                f"{gid}: {name} was not pressed for {ev.job}: {b.get('reason') or 'unknown'}. Roci will not press it "
                "later. Look at the session, and press it again if it is still needed.")
        out += [n] if apply(store, [RequestEffect(key=f"keys:{n}:told", goal=gid, kind="telegram.send", payload={
            "kind": "problem", "goal": gid, "text": text})], now, registry) else []
    return out
