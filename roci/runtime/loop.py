"""The core thread (CONTRACTS § 6): wake on a new event or every 30 s, run `Core.step(now)`.

A `tick` is appended at most once a minute (the store also keys it per minute). Events written
by other threads of this process (API, triggers, effects) are noticed by a cheap `last_seq`
check every `poll_s`; `wake()` skips the wait. After each step the `after_step` callbacks run in
this thread (question router, scheduler, effect worker wake-up); one that raises is logged and
does not stop the loop.
"""

from __future__ import annotations

import logging
import threading
import time

from .. import ids
from ..model import Event
from . import timers as _timers


class CoreLoop:
    INTERVAL_S = 30
    SLEEP_JUMP_S = 90.0       # wall-clock leap beyond monotonic elapsed that indicates host sleep
    WAKE_GRACE_S = 180        # seconds after wake to let runners heartbeat before reaping leases

    def __init__(self, store, core, *, clock=ids.utc_now, interval_s: float = INTERVAL_S,
                 poll_s: float = 0.5, after_step=(), log: logging.Logger | None = None,
                 wake_grace_s: float = WAKE_GRACE_S, sleep_jump_s: float = SLEEP_JUMP_S,
                 mono=time.monotonic):
        self.store, self.core, self.clock = store, core, clock
        self.interval_s, self.poll_s = interval_s, poll_s
        self.after_step = list(after_step)
        self.log = log or logging.getLogger("roci.loop")
        self.wake_grace_s, self.sleep_jump_s, self.mono = wake_grace_s, sleep_jump_s, mono
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_tick: str | None = None
        self._last_wall: str | None = None
        self._last_mono: float | None = None
        self._wake_grace_until: str | None = None
        self.rounds = 0
        self.last_error: str | None = None
        self._sleep_errors: dict = {}   # what failed between rounds -> the error already logged

    # --- one round (tests call this directly) ----------------------------------

    def tick_due(self, now: str) -> bool:
        return self._last_tick != now[:16]

    def _defer_leases(self, now: str) -> bool:
        """True while inside the post-sleep wake grace window. Detects a wall-clock leap past
        monotonic time (system sleep/suspend) and defers lease expiry so live runners can renew."""
        m = self.mono()
        if self._last_wall is not None and self._last_mono is not None and self.wake_grace_s > 0:
            wall_dt = ids.seconds_between(now, self._last_wall)
            mono_dt = max(0.0, m - self._last_mono)
            if wall_dt - mono_dt >= self.sleep_jump_s:
                self._wake_grace_until = ids.add_seconds(now, int(self.wake_grace_s))
                self.log.info("clock jump of %.0fs detected (mono %.0fs); deferring lease expiry until %s",
                              wall_dt, mono_dt, self._wake_grace_until)
        self._last_wall, self._last_mono = now, m
        if self._wake_grace_until is None:
            return False
        if ids.seconds_between(now, self._wake_grace_until) < 0:
            return True
        self._wake_grace_until = None
        return False

    def run_once(self, now: str | None = None):
        now = now or self.clock()
        defer = self._defer_leases(now)
        if self.tick_due(now):
            self.store.append(Event("tick", {}, source="core", actor="core", ts=now))
            self._last_tick = now[:16]
        _timers.fire_due(self.store, now)
        rep = self.core.step(now, defer_leases=defer)
        for fn in self.after_step:
            try:
                fn(now)
            except Exception as e:       # one broken part must not stop the core
                self.last_error = f"{getattr(fn, '__qualname__', fn)}: {type(e).__name__}: {e}"
                self.log.exception("after_step failed: %s", self.last_error)
        if self.pending():               # what after_step appended is folded in the same round
            rep2 = self.core.step(now, defer_leases=defer)
            rep.events += rep2.events
            rep.applied.extend(rep2.applied)
            rep.errors.extend(rep2.errors)
        self.rounds += 1
        return rep

    def pending(self) -> bool:
        """Events the core has not seen yet."""
        return self.store.last_seq() > int(self.store.kv_get(self.core.CURSOR, 0) or 0)

    def wait_s(self, now: str) -> float:
        """How long to sleep: the interval, or less when a timer is due sooner."""
        s = float(self.interval_s)
        nxt = _timers.seconds_until_next(self.store, now)
        if nxt is not None:
            s = min(s, nxt)
        return max(0.0, s)

    # --- the thread ----------------------------------------------------------------

    def wake(self) -> None:
        self._wake.set()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="roci-core-loop", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout)

    @property
    def alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception as e:
                self.last_error = f"{type(e).__name__}: {e}"
                self.log.exception("core step failed")
            self._sleep()

    def _sleep(self) -> None:
        try:
            budget = self.wait_s(self.clock())
            self._sleep_errors.pop("wait", None)
        except Exception as e:
            self._sleep_error("wait", "reading the next timer failed", e)
            budget = float(self.interval_s)
        waited = 0.0
        while waited < budget and not self._stop.is_set():
            step = min(self.poll_s, budget - waited)
            if self._wake.wait(step):
                self._wake.clear()
                return
            waited += step
            try:
                if self.pending():
                    return
                self._sleep_errors.pop("pending", None)
            except Exception as e:
                self._sleep_error("pending", "checking for new events failed", e)

    def _sleep_error(self, key: str, what: str, e: Exception) -> None:
        """Log an error of the wait between rounds once, not every `poll_s`, until it changes or ends."""
        text = f"{type(e).__name__}: {e}"
        if self._sleep_errors.get(key) != text:
            self._sleep_errors[key] = text
            self.log.exception("%s: %s", what, text)
