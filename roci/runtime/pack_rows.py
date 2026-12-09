"""The daemon service that runs `[[on_event]]` rows, `[[idle_ask]]` rows and the sleep pass
(workers with a `[sleep]` table, `runtime/sleep.py`) in the core loop.

`create_service(daemon)` adds `OnEvent.run`, `IdleAsk.run` and `SleepPass.run` to the core loop's
`after_step` callbacks, so the goals and questions they append are folded and evaluated in the same round.
A pack without such rows costs nothing. A bad row is logged and switches that part off.
"""

from __future__ import annotations

import logging

from .idle import IdleAsk
from .on_event import OnEvent
from .sleep import SleepPass


class PackRowsService:
    def __init__(self, daemon):
        self.daemon = daemon
        self.log = daemon.log.getChild("pack_rows") if getattr(daemon, "log", None) else logging.getLogger("roci.pack_rows")
        self.parts = []
        from ..agents import rules
        try:
            self.parts.append(OnEvent(daemon.store, daemon.registry, config=daemon.config,
                                      rules=lambda: rules.texts(daemon.store),
                                      describe_effect=daemon.effects.describe,
                                      log=self.log, clock=daemon.clock))
        except ValueError as e:
            self.log.error("on_event rows are off: %s", e)
        try:
            self.parts.append(IdleAsk(daemon.store, daemon.registry, log=self.log, clock=daemon.clock))
        except ValueError as e:
            self.log.error("idle_ask rows are off: %s", e)
        self.parts.append(SleepPass(daemon.store, daemon.registry, log=self.log, clock=daemon.clock))

    def start(self) -> None:
        for p in self.parts:
            if p.run not in self.daemon.loop.after_step:
                self.daemon.loop.after_step.append(p.run)

    def stop(self) -> None:
        for p in self.parts:
            if p.run in self.daemon.loop.after_step:
                self.daemon.loop.after_step.remove(p.run)


def create_service(daemon):
    return PackRowsService(daemon)
