"""Due timers become `timer.fired` (CONTRACTS § 4, § 6).

`fire_due` uses the same event key as `Core.sweep` (`<T>:fired`), so whichever runs first wins
and the other adds nothing. `seconds_until_next` tells the loop when to wake for the next timer.
"""

from __future__ import annotations

from .. import ids
from ..engine.core import due_timers
from ..model import Event


def fire_due(store, now: str) -> int:
    n = 0
    for t in due_timers(store.list_timers(fired=False), now):
        store.append(Event("timer.fired", {"timer": t["id"], "due": t["due"], "kind": t["kind"],
                                           "ref": t["ref"]},
                           source="core", actor="core", goal=t["goal"], key=f"{t['id']}:fired", ts=now))
        n += 1
    return n


def next_due(timers) -> str | None:
    """The earliest `due` of timers not yet fired. Pure."""
    dues = [t["due"] for t in timers if not t.get("fired") and t.get("due")]
    return min(dues, key=ids.parse_ts) if dues else None


def seconds_until_next(store, now: str) -> float | None:
    due = next_due(store.list_timers(fired=False))
    if due is None:
        return None
    return max(0.0, ids.seconds_between(due, now))
