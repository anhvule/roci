"""`rocid`: the core process (CONTRACTS § 2, § 6, § 15). `roci serve` calls `main()`.

    python3 -m roci.daemon --config roci/instance/roci.toml

It loads the config and the packs, opens the store, appends `core.started`, and runs the core
loop, the question router, the scheduler, the effect worker, the triggers and every service
until SIGTERM or SIGINT, then stops them in reverse order and exits 0.

Services are anything with `start()` and `stop()`:

- `daemon.register(service)` on a running `Daemon`, or the module-level `register(factory)`
  before `main()` (a factory is called with the daemon and returns a service or None);
- every module in `SERVICE_MODULES` that imports and defines `create_service(daemon)`. A module
  that is not there yet is skipped. `[services] disabled = ["roci.telegram.service"]` in
  roci.toml switches one off.

A service that fails to start is logged and the daemon keeps going, unless it sets
`required = True` (the API does: no API, no core).

What a service can use: `daemon.config`, `.store`, `.registry`, `.core`, `.loop` (`wake()`),
`.effects` (`register_effect`, `describe`), `.questions`, `.scheduler`, `.triggers`,
`.ctx` (the § 8 ctx; `ctx.child(name, pack)`), `.log` (log through it or a child of it; the
secret scrub sits on its handlers), `.scrub_handlers()` (call after adding a handler),
`.stopping` (a threading.Event).
"""

from __future__ import annotations

import argparse
import importlib
import logging
import logging.handlers
import os
import queue
import signal
import sys
import threading

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from roci import __version__, commit, ids  # noqa: E402
from roci.api import tokens  # noqa: E402
from roci.config import Config, ConfigError, default_config_path, load_config, routing_config  # noqa: E402
from roci.engine.core import Core  # noqa: E402
from roci.model import Event  # noqa: E402
from roci.packs import LoadError, load_packs, load_registry  # noqa: E402, F401 — load_packs: outside packs may import it from here
from roci.runtime.ctx import Ctx, Scrubber, ScrubFilter  # noqa: E402
from roci.runtime.effects import EffectWorker  # noqa: E402
from roci.runtime.loop import CoreLoop  # noqa: E402
from roci.runtime.questions import QuestionRouter  # noqa: E402
from roci.runtime.schedule import Scheduler  # noqa: E402
from roci.runtime.triggers import TriggerRunner  # noqa: E402
from roci.store import Store  # noqa: E402

SERVICE_MODULES = ("roci.api", "roci.telegram.service", "roci.agents", "roci.runtime.backup",
                   "roci.runner.watch", "roci.runtime.pack_rows", "roci.runtime.restart")
DEFAULT_CONFIG = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                              "instance", "roci.toml")

_factories: list = []


class _ApiService:
    """The HTTP API as a service: `roci.api.serve(store, registry, config, on_append=…)`;
    every append through the API wakes the core loop."""

    required = True

    def __init__(self, daemon, serve):
        self.daemon, self._serve, self.server = daemon, serve, None

    def start(self) -> None:
        d = self.daemon
        self.server = self._serve(d.store, d.registry, d.config, on_append=d.loop.wake, clock=d.clock)
        d.log.info("API on %s", getattr(self.server, "url", "?"))

    def stop(self) -> None:
        if self.server is not None:
            self.server.stop()


def _api_factory(serve):
    def factory(daemon):
        return _ApiService(daemon, serve)
    factory.required = True
    return factory


def register(factory) -> None:
    """Add a service factory (`factory(daemon) -> service | None`) for daemons started later."""
    _factories.append(factory)


class Daemon:
    def __init__(self, config: Config, *, registry=None, store=None, clock=ids.utc_now,
                 service_modules=SERVICE_MODULES, factories=None, secret_fn=None,
                 loop_interval_s: float = CoreLoop.INTERVAL_S, log: logging.Logger | None = None):
        self.config = config
        self.clock = clock
        self.log = log or logging.getLogger("roci")
        self.scrubber = Scrubber()
        self.scrub_handlers()
        self.registry = registry if registry is not None else load_registry(config,
                                                                             import_adapters=True)
        self.store = store if store is not None else Store.open(config.db_path, config.owner_actor)
        self._own_store = store is None
        kw = {"secret_fn": secret_fn} if secret_fn is not None else {}
        self.ctx = Ctx(config, self.store, name="core", clock=clock, logger=self.log,
                       scrubber=self.scrubber, **kw)
        rcfg = routing_config(config)
        self.core = Core(self.store, self.registry, tell_undelivered=True, owner_name=config.owner_name,
                         auto_agent_default=bool(rcfg.get("enabled") and rcfg.get("auto_default")))
        self.effects = EffectWorker(self.store, self.registry, config, self.ctx, clock=clock,
                                    log=self.log.getChild("effects"))
        self.questions = QuestionRouter(self.store, self.registry, config, clock=clock,
                                        log=self.log.getChild("questions"))
        self.scheduler = Scheduler(self.store, self.registry, config, clock=clock,
                                   log=self.log.getChild("schedule"))
        self.triggers = TriggerRunner(self.store, self.registry, self.ctx, clock=clock,
                                      log=self.log.getChild("triggers"))
        self.loop = CoreLoop(self.store, self.core, clock=clock, interval_s=loop_interval_s,
                             after_step=[self.questions.run, self.scheduler.check, self.effects.wake,
                                         tokens.Sweep(self.store).run],
                             log=self.log.getChild("loop"))
        self.stopping = threading.Event()
        self.services: list = []
        self._started: list = []
        disabled = set((config.section("services") or {}).get("disabled", []))
        self._service_modules = [m for m in service_modules if m not in disabled]
        self._factories = list(_factories if factories is None else factories)

    def scrub_handlers(self) -> None:
        """Put the scrub on every handler `self.log` reaches. A filter on the logger itself
        would miss records from child loggers (`roci.effects`, a service's `roci.telegram`).
        The root logger's handlers are left alone; `main()` stops `roci` propagating to them."""
        lg = self.log
        while lg is not None and lg is not logging.root:
            for h in lg.handlers:
                if not any(isinstance(f, ScrubFilter) and f.scrubber is self.scrubber for f in h.filters):
                    h.addFilter(ScrubFilter(self.scrubber))
            lg = lg.parent if lg.propagate else None

    # --- services ------------------------------------------------------------------------

    def register(self, service) -> None:
        self.services.append(service)
        if self._started and service not in self._started:
            self._start_service(service)

    def _discover(self) -> None:
        for name in self._service_modules:
            try:
                mod = importlib.import_module(name)
            except ModuleNotFoundError as e:
                if e.name and (name == e.name or name.startswith(e.name + ".")):
                    self.log.info("service %s is not installed; skipped", name)
                    continue
                self.log.exception("service module %s failed to import", name)
                continue
            except Exception:
                self.log.exception("service module %s failed to import", name)
                continue
            fn = getattr(mod, "create_service", None)
            if not callable(fn) and name == "roci.api" and callable(getattr(mod, "serve", None)):
                fn = _api_factory(mod.serve)
            if not callable(fn):
                self.log.info("service module %s has no create_service(); skipped", name)
                continue
            self._make(fn, name)
        for f in self._factories:
            self._make(f, getattr(f, "__qualname__", str(f)))

    def _make(self, factory, name) -> None:
        try:
            svc = factory(self)
        except Exception:
            self.log.exception("service %s could not be created", name)
            if getattr(factory, "required", False):
                raise
            return
        if svc is not None and svc not in self.services:
            self.services.append(svc)

    def _start_service(self, svc) -> None:
        try:
            svc.start()
            self._started.append(svc)
        except Exception:
            self.log.exception("service %s failed to start", type(svc).__name__)
            if getattr(svc, "required", False):
                raise

    # --- lifecycle -----------------------------------------------------------------------

    def start(self) -> None:
        self.scrub_handlers()
        os.makedirs(self.config.results_dir, exist_ok=True)
        self.store.append(Event("core.started", {"version": __version__, "machine": self.config.machine,
                                                 "commit": commit.at_start()},
                                source="core", actor="core", ts=self.clock()))
        # Services first: they register effect kinds (`telegram.send`). The effect worker started
        # before them failed a waiting effect at boot as "no implementation" (G-82, 2026-11-24).
        self._discover()
        self._started = [self.loop]
        self.loop.start()
        for part in (self.effects, self.triggers):
            part.start()
            self._started.append(part)
        try:
            for svc in list(self.services):
                if svc not in self._started:
                    self._start_service(svc)
        except Exception:
            self.stop()
            raise
        self.loop.wake()
        self.log.info("rocid %s started on %s with packs %s", __version__, self.config.machine,
                      ", ".join(sorted(self.registry.packs)))

    def stop(self) -> None:
        self.stopping.set()
        for part in reversed(self._started):
            try:
                part.stop()
            except Exception:
                self.log.exception("stopping %s failed", type(part).__name__)
        self._started = []
        if self._own_store:
            try:
                self.store.close()
            except Exception:
                self.log.exception("closing the database failed")
        self.log.info("rocid stopped")

    def run(self, stop_event: threading.Event | None = None) -> None:
        ev = stop_event or self.stopping
        self.start()
        try:
            while not ev.wait(1.0):
                if not self.loop.alive:
                    self.log.error("core loop died; restarting it")
                    self.loop.start()
        finally:
            self.stop()


# --- entry point -----------------------------------------------------------------------------

def _setup_logging(config: Config, verbose: bool) -> logging.Logger:
    log = logging.getLogger("roci")
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.propagate = False
    if not log.handlers:
        fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        os.makedirs(config.logs_dir, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(os.path.join(config.logs_dir, "rocid.log"),
                                                  maxBytes=5_000_000, backupCount=5)
        fh.setFormatter(fmt)
        log.addHandler(fh)
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        log.addHandler(sh)
    return log


def parse_args(argv):
    p = argparse.ArgumentParser(prog="rocid", description="Run the Roci core.")
    p.add_argument("--config", default=default_config_path())
    p.add_argument("--state-dir", help="override state_dir")
    p.add_argument("--pack", action="append", default=None, help="override [packs] paths (repeat)")
    p.add_argument("--port", type=int, help="override [api] port")
    p.add_argument("--no-services", action="store_true", help="run without API, Telegram and agents")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def build_config(args) -> Config:
    cfg = load_config(args.config)
    if args.state_dir:
        cfg.state_dir = os.path.abspath(os.path.expanduser(args.state_dir))
    if args.pack:
        cfg.pack_paths = [os.path.abspath(os.path.expanduser(p)) for p in args.pack]
    if args.port is not None:
        cfg.api_port = args.port
    return cfg


def main(argv=None, *, stop_event: threading.Event | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        cfg = build_config(args)
    except ConfigError as e:
        print(f"rocid: {e}", file=sys.stderr)
        return 2
    log = _setup_logging(cfg, args.verbose)
    try:
        d = Daemon(cfg, log=log, service_modules=() if args.no_services else SERVICE_MODULES,
                   factories=[] if args.no_services else None)
    except LoadError as e:
        print(f"rocid: {e}", file=sys.stderr)
        return 2
    stop = stop_event or threading.Event()
    signals = queue.SimpleQueue()
    if threading.current_thread() is threading.main_thread():
        # A handler runs in the main thread, between any two steps of it. There `stop.set()` can wait
        # for ever for the lock that `stop.wait()` holds, and a log call can raise inside another one.
        # `SimpleQueue.put` is safe in a handler; the thread does the rest.
        def _stop_on_signal():
            for signum in iter(signals.get, None):
                log.info("signal %s: stopping", signum)
                stop.set()
        threading.Thread(target=_stop_on_signal, name="roci-signals", daemon=True).start()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda signum, _frame: signals.put(signum))
    try:
        d.run(stop)
    except Exception:
        log.exception("rocid failed")
        return 1
    finally:
        signals.put(None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
