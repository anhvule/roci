"""Run each pack trigger on its interval (CONTRACTS § 3, § 8).

    runner = TriggerRunner(store, registry, ctx)    # instantiates every `[[trigger]]` row
    runner.run_due(now)                             # poll the ones that are due (tests)
    runner.start() / runner.stop()                  # one thread per trigger

A trigger is `poll(cursor, ctx) -> (events, new_cursor)`. Its cursor lives in `cursors` under
`trigger:<pack>:<name>` with `last_poll`, `fails` and `last_error`, so a restart picks up where
it stopped and `roci doctor` / the board can show a trigger that keeps failing.

Every returned event must carry a `key` (a repeated poll then adds nothing). The events are
appended with `source = trigger:<name>`; the cursor is stored only after they are all in, so a
crash in between re-polls and the keys drop the repeats. A poll that raises, or returns an event
without a type or key, counts as a failure: `fails + 1`, the error in `last_error`, the cursor
unchanged, and the next poll waits `interval * 2^fails` (at most `max_backoff_s`). One failing
trigger never stops the others.
"""

from __future__ import annotations

import inspect
import logging
import threading
from dataclasses import dataclass, field

from .. import ids
from ..model import Event


def cursor_name(pack: str, name: str) -> str:
    return f"trigger:{pack}:{name}"


def backoff_s(interval_s: float, fails: int, max_backoff_s: float) -> float:
    """Seconds between polls after `fails` failures in a row. Pure."""
    if fails <= 0:
        return float(interval_s)
    return float(min(max_backoff_s, interval_s * (2 ** min(fails, 20))))


def next_poll(cursor_row, interval_s: float, now: str, max_backoff_s: float) -> str:
    """When a trigger is due next, from its cursor row. Pure."""
    if not cursor_row or not cursor_row.get("last_poll"):
        return now
    return ids.add_seconds(cursor_row["last_poll"],
                           backoff_s(interval_s, cursor_row.get("fails") or 0, max_backoff_s))


@dataclass
class Slot:
    pack: str
    name: str
    interval_s: float
    config: dict
    instance: object = None
    load_error: str | None = None
    thread: threading.Thread | None = field(default=None, repr=False)

    @property
    def cursor(self) -> str:
        return cursor_name(self.pack, self.name)


def make_trigger(cls, name: str, config: dict):
    """Instantiate a trigger class: `cls(config=…)` when it takes `config`, else `cls()`."""
    try:
        params = inspect.signature(cls).parameters
    except (TypeError, ValueError):
        params = {}
    inst = cls(config=dict(config)) if "config" in params else cls()
    if not getattr(inst, "name", None):
        try:
            inst.name = name
        except AttributeError:
            pass
    if not hasattr(inst, "config"):
        try:
            inst.config = dict(config)
        except AttributeError:
            pass
    return inst


class TriggerRunner:
    MAX_BACKOFF_S = 3600

    def __init__(self, store, registry, ctx, *, clock=ids.utc_now,
                 max_backoff_s: float = MAX_BACKOFF_S, slots=None,
                 log: logging.Logger | None = None):
        self.store, self.registry, self.ctx, self.clock = store, registry, ctx, clock
        self.max_backoff_s = max_backoff_s
        self.log = log or logging.getLogger("roci.triggers")
        self._stop = threading.Event()
        self.slots = list(slots) if slots is not None else self._load()

    def _load(self) -> list:
        slots = []
        for pack in self.registry.packs.values():
            for row in pack.triggers:
                s = Slot(pack=pack.name, name=row["name"], interval_s=float(row.get("interval_s", 60)),
                         config=dict(row.get("config") or {}))
                try:
                    cls = self.registry.load_class(row["class"], pack.name)
                    s.instance = make_trigger(cls, row["name"], s.config)
                except Exception as e:
                    s.load_error = f"{type(e).__name__}: {e}"
                    self.log.error("trigger %s/%s did not load: %s", pack.name, row["name"], s.load_error)
                    self.store.cursor_set(s.cursor, last_error=self._msg(s.load_error),
                                          fails=(self._row(s).get("fails") or 0) + 1)
                slots.append(s)
        return slots

    def _row(self, slot) -> dict:
        return self.store.cursor_get(slot.cursor) or {}

    def _msg(self, text: str) -> str:
        return self.ctx.scrub(text)[:500] if self.ctx is not None else text[:500]

    def due(self, slot, now: str) -> bool:
        if slot.instance is None:
            return False
        return ids.seconds_between(now, next_poll(self._row(slot), slot.interval_s, now,
                                                  self.max_backoff_s)) >= 0

    def poll(self, slot, now: str | None = None) -> int:
        """Poll one trigger now. Returns the number of new events (repeats count 0)."""
        now = now or self.clock()
        row = self._row(slot)
        try:
            ctx = self.ctx.child(f"trigger:{slot.name}", self.registry.pack(slot.pack)) \
                if self.ctx is not None else None
            out = slot.instance.poll(row.get("value"), ctx)
            if not isinstance(out, (tuple, list)) or len(out) != 2:
                raise TypeError("poll must return (events, cursor)")
            events, new_cursor = out
            if new_cursor is not None and not isinstance(new_cursor, str):
                raise TypeError("the cursor must be a string or None")
            good, bad = self._check(events)
            added = self._append(slot, good, now)
            if bad:
                raise ValueError(f"{len(bad)} event(s) without a type or key, e.g. {bad[0]}")
        except Exception as e:
            fails = (row.get("fails") or 0) + 1
            msg = self._msg(f"{type(e).__name__}: {e}")
            self.store.cursor_set(slot.cursor, last_poll=now, fails=fails, last_error=msg)
            self.log.warning("trigger %s failed (%d in a row): %s", slot.name, fails, msg)
            return 0
        self.store.cursor_set(slot.cursor, new_cursor, last_poll=now, fails=0, last_error="")
        return added

    @staticmethod
    def _check(events):
        if not isinstance(events, list):
            raise TypeError("events must be a list")
        good, bad = [], []
        for e in events:
            d = e.to_dict() if isinstance(e, Event) else e
            if not isinstance(d, dict) or not isinstance(d.get("type"), str) or not d.get("key"):
                bad.append(str(d)[:120])
            else:
                good.append(d)
        return good, bad

    def _append(self, slot, events, now) -> int:
        added = 0
        for d in events:
            key = str(d["key"])
            if self.store.event_by_key(key) is not None:
                continue
            self.store.record(Event(d["type"], dict(d.get("body") or {}), source=f"trigger:{slot.name}",
                                    goal=d.get("goal"), job=d.get("job"), question=d.get("question"),
                                    actor=d.get("actor"), key=key, ts=d.get("ts") or now))
            added += 1
        return added

    def run_due(self, now: str | None = None) -> dict:
        """Poll every trigger that is due. Returns `{cursor name: new events}`."""
        now = now or self.clock()
        out = {}
        for s in self.slots:
            if self.due(s, now):
                out[s.cursor] = self.poll(s, now)
        return out

    # --- threads -------------------------------------------------------------------

    def start(self) -> None:
        self._stop.clear()
        for s in self.slots:
            if s.instance is None or (s.thread and s.thread.is_alive()):
                continue
            s.thread = threading.Thread(target=self._run, args=(s,), daemon=True,
                                        name=f"roci-trigger-{s.pack}-{s.name}")
            s.thread.start()

    def stop(self, timeout: float = 5) -> None:
        self._stop.set()
        for s in self.slots:
            if s.thread:
                s.thread.join(timeout)

    def _run(self, slot) -> None:
        while not self._stop.is_set():
            now = self.clock()
            try:
                if self.due(slot, now):
                    self.poll(slot, now)
                wait = ids.seconds_between(next_poll(self._row(slot), slot.interval_s, self.clock(),
                                                     self.max_backoff_s), self.clock())
            except Exception:
                self.log.exception("trigger thread %s", slot.name)
                wait = slot.interval_s
            self._stop.wait(max(0.5, min(wait, 60)))
