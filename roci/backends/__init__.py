"""Session backends (CONTRACTS § 11): `hc`, `tmux`, `headless`, `fake`."""

from __future__ import annotations

from .. import instance
from .base import (STATUSES, BackendError, SessionBackend, SessionInfo, SessionRef, SessionSpec,
                   ours)

NAMES = ("hc", "tmux", "headless", "fake")
NO_REST_STATUS = ("tmux",)      # those with `rest_status = False`, for the core, which builds no backend


def make_backend(name: str, machine: str, *, app_host: dict | None = None,
                 env_dir: str | None = None, log=None, options: dict | None = None):
    """Build a backend by name. `options` are that backend's table in `[runner]` (e.g. `hc_bin`)."""
    opts = dict(options or {})
    if name == "hc":
        from .hc import HcBackend
        return HcBackend(machine, hc_bin=opts.get("bin", "hc"), app_host=app_host, env_dir=env_dir,
                         log=log)
    if name == "tmux":
        from .tmux import TmuxBackend
        return TmuxBackend(machine, tmux_bin=opts.get("bin", "tmux"),
                           socket=opts.get("socket", instance.name()), env_dir=env_dir, log=log)
    if name == "headless":
        from .headless import HeadlessBackend
        return HeadlessBackend(machine, timeout=int(opts.get("timeout_s", 3600)))
    if name == "fake":
        from .fake import FakeBackend
        return FakeBackend(machine)
    raise ValueError(f"unknown backend {name!r} (want one of {', '.join(NAMES)})")


__all__ = ["STATUSES", "BackendError", "SessionBackend", "SessionInfo", "SessionRef",
           "SessionSpec", "ours", "make_backend", "NAMES", "NO_REST_STATUS"]
