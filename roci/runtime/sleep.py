"""The sleep pass: an `after_step` callback that marks idle sessions of waiting goals asleep.

Every `EVERY_S` it looks at each `open` goal whose sessions run on a worker with a `[sleep]`
table and asks `roci.sleep.due` whether one may sleep; if so it appends
`session.slept{session, job, wake, after_min}` (key `<session>:slept:<n>`, n = the session's
earlier wakes, so a session sleeps once per wake). The runner that owns the terminal closes it.
Workers without `[sleep]` cost one dict lookup per goal.
"""

from __future__ import annotations

import logging

from .. import ids, sleep
from ..model import Event

EVERY_S = 60


def asleep_sessions(store, gid: str) -> set:
    return sleep.asleep_ids(store.events(goal=gid, type=[sleep.SLEPT, sleep.WOKE]))


class SleepPass:
    def __init__(self, store, registry, *, log: logging.Logger | None = None, clock=ids.utc_now):
        self.store, self.registry, self.clock = store, registry, clock
        self.log = log or logging.getLogger("roci.sleep")
        self._last: str | None = None

    def _cfg_of(self):
        reg = self.registry
        cache: dict = {}

        def cfg(name):
            if not name:
                return None
            if name not in cache:
                w = reg.worker(name) if reg is not None else None
                cache[name] = sleep.config(w) if w is not None else None
            return cache[name]
        return cfg

    def enabled(self) -> bool:
        reg = self.registry
        workers = (getattr(reg, "workers", None) or {}) if reg is not None else {}
        return any(sleep.config(w) for w in workers.values())

    def run(self, now: str | None = None, force: bool = False) -> int:
        now = now or self.clock()
        if not force and self._last is not None and ids.seconds_between(now, self._last) < EVERY_S:
            return 0
        self._last = now
        if not self.enabled():
            return 0
        cfg_of = self._cfg_of()
        agents = set((getattr(self.registry, "agents", None) or {})) or None
        n = 0
        for g in self.store.list_goals(state="open"):
            try:
                n += self._goal(g, now, cfg_of, agents)
            except Exception:
                self.log.exception("sleep: goal %s failed", g.get("id"))
        return n

    def _goal(self, g, now, cfg_of, agents) -> int:
        gid = g["id"]
        jobs = self.store.list_jobs(goal=gid)
        if not any(cfg_of(j.get("worker")) for j in jobs):
            return 0
        asleep = asleep_sessions(self.store, gid)
        sessions = sorted([s for j in jobs for s in self.store.list_sessions(job=j["id"])],
                          key=lambda r: ids.id_num(r["id"]) if ids.is_id(r.get("id")) else 0)
        for s in sessions:
            s["asleep"] = s["id"] in asleep
        inbox = [i for j in jobs for i in self.store.inbox(job=j["id"], unsent_only=True)]

        def activity(jid, sid):
            return sleep.last_activity(self.store.events(job=jid), sid)
        pick = sleep.due(g, jobs, sessions, questions=self.store.list_questions(goal=gid), inbox=inbox,
                         cfg_of=cfg_of, activity=activity, now=now, agents=agents)
        if pick is None:
            return 0
        wakes = len([e for e in self.store.events(goal=gid, type=sleep.WOKE)
                     if (e.body or {}).get("session") == pick["session"] and not e.rejected])
        ev = self.store.record(Event(sleep.SLEPT, dict(pick), source="core", actor="core", goal=gid,
                                     job=pick["job"], key=f"{pick['session']}:slept:{wakes}", ts=now))
        if ev.rejected:
            return 0
        self.log.info("sleep: %s %s (%s) idle %s min: asleep, wakes %s", gid, pick["session"], pick["job"],
                      int(pick["after_min"]), pick["wake"])
        return 1
