"""The core's watch on its runners (a daemon service; `create_service(daemon)`).

A runner calls the API at least every heartbeat (30 s), held jobs or not, and the API stamps
`api:machine:<machine>` in `kv` each time. When a machine has a job that needs its runner (a
ready job of a live worker placed there, or a job its runner holds) and that runner has been
silent for `[runner] silent_s` (default 600 s), the watch appends one `core.paused` with scope
`runner:<machine>:silent`; the Telegram service turns it into one problem message. When the
runner is heard again, or nothing needs it any more, one `core.resumed` closes the episode (the
message is edited to say so). That scope pauses nothing: no lease or start reads it.

Silence is counted from the later of the runner's last call and the watch's own start, so a
core restart does not report a runner that only could not reach the stopped core. An open
episode closes only when the runner is heard after it began, or no job needs the runner: a core
restart alone never closes it.
"""

from __future__ import annotations

import threading

from .. import ids
from ..config import AUTO_MACHINE
from ..model import GOAL_FINAL, JOB_HOLDS_LEASE, Event

SILENT_S = 600
INTERVAL_S = 60
SUFFIX = ":silent"


class RunnerWatch:
    def __init__(self, store, registry, config, *, clock=ids.utc_now, log=None, wake=None,
                 silent_s: int | None = None, interval_s: float = INTERVAL_S):
        self.store, self.registry, self.config = store, registry, config
        self.clock = clock
        self.log = log
        self.wake = wake or (lambda: None)
        runner = getattr(config, "runner", None) or {}
        self.silent_s = int(silent_s if silent_s is not None else runner.get("silent_s", SILENT_S))
        self.interval_s = interval_s
        self.home = getattr(config, "machine", None) or "local"
        self.started: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # --- the check ---------------------------------------------------------------------------

    def _needs(self) -> dict:
        """machine -> ids of the jobs that need its runner now."""
        out: dict = {}
        for j in self.store.list_jobs(state=list(JOB_HOLDS_LEASE)):
            jm = j.get("machine")
            out.setdefault(self.home if not jm or jm == AUTO_MACHINE else jm, []).append(j["id"])
        for j in self.store.list_jobs(state="ready"):
            w = self.registry.worker(j["worker"]) if self.registry is not None else None
            if w is None or not w.live:
                continue
            g = self.store.get_goal(j["goal"]) or {}
            jm = j.get("machine")
            target = self.home if not jm or jm == AUTO_MACHINE else jm
            if g.get("state") in GOAL_FINAL or g.get("state") == "parked" or \
                    self.store.paused(g.get("pack"), g.get("id"), w.name, target):
                continue
            out.setdefault(target, []).append(j["id"])
        return out

    def _seen(self, machine: str):
        return self.store.kv_get(f"api:machine:{machine}") or self.store.kv_get(f"api:runner:{machine}")

    def check(self, now: str | None = None) -> list:
        """One pass; returns the events it appended."""
        now = now or self.clock()
        if self.started is None:
            self.started = now
        needs = self._needs()
        open_ = {k[len("fold:paused:"):] for k in self.store.kv_keys("fold:paused:runner:")
                 if k.endswith(SUFFIX)}
        out = []
        for machine in sorted(set(needs) | {s[len("runner:"):-len(SUFFIX)] for s in open_}):
            scope = f"runner:{machine}{SUFFIX}"
            seen = self._seen(machine)
            since = max(seen or "", self.started)
            silent = ids.seconds_between(now, since) >= self.silent_s
            jobs = needs.get(machine) or []
            if jobs and silent and scope not in open_:
                mins = int(ids.seconds_between(now, since) // 60)
                shown = ", ".join(jobs[:5]) + (f" and {len(jobs) - 5} more" if len(jobs) > 5 else "")
                text = (f"The runner on {machine} has not been heard for {mins} minutes "
                        f"(last seen {seen or 'never'}), and {len(jobs)} job(s) need it: {shown}. "
                        f"Nothing starts or recovers there until it runs again: start `roci runner` "
                        f"on {machine} (sessions already running keep going).")
                out.append(self._append("core.paused", {"scope": scope, "reason": text, "text": text}, now))
            elif scope in open_:
                # closed only by the runner itself being heard after the episode began (a core
                # restart's grace opens nothing, and closes nothing) or by no job needing it
                opened = self.store.kv_get(f"fold:paused:{scope}") or ""
                if not jobs or (seen and seen > opened):
                    out.append(self._append("core.resumed", {"scope": scope}, now))
        if out:
            self.wake()
        return out

    def _append(self, type_, body, now):
        return self.store.record(Event(type_, body, source="core", actor="core", ts=now))

    # --- service -----------------------------------------------------------------------------

    def start(self) -> None:
        self.started = self.clock()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="roci-runner-watch", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(self.interval_s):
            try:
                self.check()
            except Exception:  # noqa: BLE001 — a bad pass must not end the watch
                if self.log is not None:
                    self.log.exception("runner watch pass failed")

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)


def create_service(daemon):
    return RunnerWatch(daemon.store, daemon.registry, daemon.config, clock=daemon.clock,
                       log=daemon.log.getChild("runner-watch"), wake=daemon.loop.wake)
