"""The runner: `roci runner` calls `main()`."""

from __future__ import annotations

import argparse
import os
import signal
import sys
import threading

DEFAULT_CONFIG = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "..", "..",
                                               "instance", "roci.toml"))


def _logger(path: str | None):
    from .. import ids

    def log(msg: str) -> None:
        line = f"{ids.utc_now()} {msg}"
        print(line, file=sys.stderr, flush=True)
        if path:
            try:
                with open(path, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except OSError:
                pass
    return log


def for_machine(config, machine: str | None):
    """The config as a runner on `machine` sees it. Another machine than the core's (`machine`
    in roci.toml) takes its `[machines.<name>]` table: `url` (the core API as that
    machine reaches it), `app_host` (its Herdr window), `backends`, `state_dir`. Returns
    `(config, home)`: home is the core's machine, where jobs with no machine run."""
    import dataclasses
    home = config.machine
    if not machine or machine == home:
        return config, home
    over = config.section("machines").get(machine)
    if not isinstance(over, dict):
        from ..config import machine_names
        raise ValueError(f"unknown machine {machine!r} (known: {', '.join(machine_names(config))}; "
                         f"add a [machines.{machine}] table)")
    runner = dict(config.runner)
    if isinstance(over.get("backends"), list):
        runner["backends"] = list(over["backends"])
    if over.get("url"):
        runner["url"] = str(over["url"])
    app = dict(config.app_host)
    if isinstance(over.get("app_host"), dict):
        app = dict(over["app_host"])
        if isinstance(app.get("bin"), str):
            app["bin"] = os.path.expanduser(app["bin"])
    state = os.path.expanduser(over["state_dir"]) if over.get("state_dir") else config.state_dir
    return dataclasses.replace(config, machine=machine, runner=runner, app_host=app, state_dir=state), home


def build(config, *, url: str | None = None, client=None, log=None, home: str | None = None,
          hosts=None, tell=None):
    """A Runner for this machine from the instance config (packs, backends, API url)."""
    from ..backends import make_backend
    from ..packs import load_packs
    from .alert import make_tell
    from .awake import Awake
    from .client import ApiClient
    from .hosts import probe_for
    from .runner import Runner

    url = url or os.environ.get("ROCI_URL") or config.runner.get("url") \
        or f"http://{config.api_host}:{config.api_port}"
    from ..packs import load_registry
    registry = load_registry(config, import_adapters=True)
    names = config.runner.get("backends") or ["hc", "headless"]
    env_dir = os.path.join(config.state_dir, "run")
    backends = {n: make_backend(n, config.machine, app_host=config.app_host, env_dir=env_dir, log=log,
                                options=config.runner.get(n) if isinstance(config.runner.get(n), dict)
                                else None)
                for n in names}
    return Runner(client or ApiClient(url), registry, backends, machine=config.machine,
                  config=config, api_url=url, state_dir=config.state_dir, log=log,
                  tick_s=float(config.runner.get("tick_s", 10)),
                  wake_min_s=float(config.runner.get("wake_min_s", 2)),
                  hosts=hosts if hosts is not None else probe_for(config),
                  default_machine=home or config.machine,
                  tell=tell if tell is not None else make_tell(config),
                  core_down_s=int(config.runner.get("core_down_s", 600)),
                  awake=Awake(log=log) if config.runner.get("keep_awake", True) is not False else None)


def _start(runner, stop, log, *, once: bool = False) -> bool:
    """`runner.start()`. While the core does not answer (it may be down, or another machine's core
    unreachable) keep trying every tick, with the core watch running, so a runner started during
    an outage still sends the core-down message. Any other failure ends the runner."""
    from .client import ClientError
    while True:
        try:
            runner.start()
            return True
        except ClientError as e:
            if once or (e.code is not None and e.code < 500):
                log(f"runner start failed: {e}")
                return False
            log(f"runner start: the core does not answer, trying again: {e}")
        except Exception as e:  # noqa: BLE001 — say why and exit non-zero
            log(f"runner start failed: {type(e).__name__}: {e}")
            return False
        try:
            runner.watch_core()
        except Exception as e:  # noqa: BLE001
            log(f"core watch failed: {type(e).__name__}: {e}")
        if stop.wait(runner.tick_s):
            return False


def main(argv=None) -> int:
    from ..config import ConfigError, load_config
    from ..packs import LoadError

    ap = argparse.ArgumentParser(prog="roci runner", description="Lease jobs and run their sessions.")
    from ..config import default_config_path
    ap.add_argument("--config", default=default_config_path())
    ap.add_argument("--url", help="core API url (default: ROCI_URL, else [machines.<m>] url, "
                                  "else [api] in the config)")
    ap.add_argument("--machine", help="the machine this runner is on (default: machine in the config); "
                                      "it leases only jobs for that machine")
    ap.add_argument("--once", action="store_true", help="one pass, then exit")
    args = ap.parse_args(argv)
    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        print(f"roci runner: {e}", file=sys.stderr)
        return 2
    try:
        cfg, home = for_machine(cfg, args.machine)
    except ValueError as e:
        print(f"roci runner: {e}", file=sys.stderr)
        return 2
    if cfg.machine != home and not (args.url or os.environ.get("ROCI_URL") or cfg.runner.get("url")):
        print(f"roci runner: no core url for {cfg.machine}: set url in [machines.{cfg.machine}] or pass "
              "--url (the core's local address is not on this machine)", file=sys.stderr)
        return 2
    os.makedirs(cfg.logs_dir, exist_ok=True)
    log = _logger(os.path.join(cfg.logs_dir, f"runner-{cfg.machine}.log"))
    try:
        runner = build(cfg, url=args.url, log=log, home=home)
    except (LoadError, ValueError) as e:
        print(f"roci runner: {e}", file=sys.stderr)
        return 2
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: (stop.set(), runner.wake.set()))
    signal.signal(signal.SIGINT, lambda *_: (stop.set(), runner.wake.set()))
    if not _start(runner, stop, log, once=args.once):
        return 0 if stop.is_set() else 1
    if args.once:
        return 0
    log(f"runner {runner.runner_id} on {cfg.machine} running")
    runner.run_forever(stop)
    log("runner stopped")
    return 0


def __getattr__(name):
    if name == "Runner":
        from .runner import Runner
        return Runner
    raise AttributeError(name)
