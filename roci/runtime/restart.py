"""Restart Roci itself, but only at a moment when nothing in flight would be lost.

What a restart (`bin/stop.sh && bin/start.sh` on this machine) loses, and what it keeps:

- Kept: every job whose session lives in an hc terminal (`backend = "hc"`: the norths, mc, ops),
  whether it is `running` (the agent works) or `waiting` (it asked a question). The terminal
  outlives the runner, and the restarted runner re-attaches to it. Goals, questions and taps are
  events in the store.
- Lost: a one-shot job on this machine (`backend = "headless"`: triage, readiness, pr-screen, the
  brief, delegate-review), because its `claude -p` is a child of the runner; a job the runner is
  starting (`leased`); an agent turn inside the core (front door, manager, triage turn); an effect
  being sent.

`blockers(store, registry, machine)` lists the second group in plain words (pure, over the store).
Services may add their own through `restart_blockers()` (the agent service does).

`RestartService` (a daemon service) restarts when someone asked for it (`roci.restart` effect,
`POST /v1/restart`, `roci restart`) and the list stays empty for two checks in a row. It records
what it is about to do, starts `bin/restart.sh` in its own hc terminal `roci-restart` (so it
survives the stop of `roci-core`; without hc it respawns the tmux panes,
`bin/restart_tmux.py`), and after the next start sends one note through a `notify`
goal. A restart that waits longer than `[restart] tell_after_s` tells him once what it waits on.

`[restart]` in roci.toml: `auto` (default true; false = asked restarts wait for `roci restart
--now`), `check_s` (5), `tell_after_s` (900), `hc` (default "hc").
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading

from .. import ids, instance
from ..once import Once

WANTED_KV = "restart:wanted"
STATE_KV = "restart:state"        # last check: {at, safe, blockers}
STARTED_KV = "restart:started"    # set right before the restart; told and cleared after the next start
TOLD_KV = "restart:told_wait"
TERMINAL = "roci-restart"
CORE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ROCI_DIR = os.path.dirname(CORE_DIR)   # the instance home: holds core/, instance/, packs/
ONE_SHOT = ("headless",)


def _loads(raw, default=None):
    try:
        return json.loads(raw) if raw else default
    except ValueError:
        return default


def blockers(store, registry, machine: str | None = None) -> list:
    """Plain reasons a restart now would lose work. Empty = safe. Pure over the store."""
    out = []
    for j in store.list_jobs(state=["leased", "running", "waiting"]):
        w = registry.worker(j.get("worker")) if registry is not None and j.get("worker") else None
        backend = getattr(w, "backend", None)
        if j["state"] == "leased":
            out.append(f"{j['id']} ({j.get('worker')}) is starting")
        elif backend in ONE_SHOT and (machine is None or j.get("machine") in (None, "", machine)):
            out.append(f"{j['id']} ({j.get('worker')}) runs headless and would be killed")
    for e in store.list_effects(state="pending"):
        if e.get("kind") != "roci.restart":
            out.append(f"{e['id']} ({e.get('kind')}) is being sent")
    return out


def wanted(store) -> dict | None:
    return _loads(store.kv_get(WANTED_KV))


def want(store, *, goal: str | None = None, reason: str = "", now: str | None = None) -> dict:
    """Ask for a restart (idempotent: several fixes share one restart)."""
    w = wanted(store) or {"at": now or ids.utc_now(), "goals": [], "reasons": []}
    if goal and goal not in w["goals"]:
        w["goals"].append(goal)
    if reason and reason not in w["reasons"]:
        w["reasons"].append(reason[:300])
    store.kv_set(WANTED_KV, json.dumps(w))
    return w


def status(store) -> dict:
    """What `GET /v1/restart` and `roci restart --status` show."""
    st = _loads(store.kv_get(STATE_KV), {}) or {}
    return {"wanted": wanted(store), "safe": st.get("safe"), "blockers": st.get("blockers", []),
            "checked": st.get("at"), "started": _loads(store.kv_get(STARTED_KV))}


def _git(cwd: str, *args: str) -> str:
    try:
        r = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def head_sha(cwd: str | None = None) -> str:
    """The code a restart runs: the home's HEAD, plus the core's HEAD when the core is its own
    checkout inside the home (`<home sha>+core <core sha>`). One sha when they are one repo."""
    if cwd is not None:
        return _git(cwd, "rev-parse", "--short", "HEAD")
    home = _git(ROCI_DIR, "rev-parse", "--short", "HEAD")
    if _git(CORE_DIR, "rev-parse", "--show-toplevel") in ("", _git(ROCI_DIR, "rev-parse", "--show-toplevel")):
        return home
    core = _git(CORE_DIR, "rev-parse", "--short", "HEAD")
    return f"{home}+core {core}" if home else f"core {core}"


class RestartEffect:
    """`roci.restart`: payload `{goal?, reason?}`. Records the wish; the service does the rest."""

    kind = "roci.restart"

    def __init__(self, store, clock=ids.utc_now):
        self.store, self.clock = store, clock

    def describe(self, payload: dict, ctx) -> dict:
        return {"target": "Roci on this machine",
                "draft": "Restart Roci (core and runner) once nothing in flight would be lost."}

    def send(self, payload: dict, ctx) -> dict:
        p = payload or {}
        w = want(self.store, goal=p.get("goal") or None, reason=str(p.get("reason") or ""), now=self.clock())
        return {"wanted": True, "goals": w["goals"]}


class RestartService:
    def __init__(self, store, registry, config, *, clock=ids.utc_now, log: logging.Logger | None = None,
                 extra=None, run=subprocess.run, check_s: float | None = None, popen=subprocess.Popen):
        self.store, self.registry, self.config, self.clock = store, registry, config, clock
        self.log = log or logging.getLogger("roci.restart")
        sec = config.section("restart") if config is not None else {}
        self.auto = sec.get("auto", True) is not False
        self.check_s = float(check_s if check_s is not None else sec.get("check_s", 5))
        self.tell_after_s = float(sec.get("tell_after_s", 900))
        self._wait_errors = Once()              # the last such error logged by `_maybe_tell`
        self.hc = str(sec.get("hc") or os.environ.get("HC") or "hc")
        self.machine = getattr(config, "machine", None)
        self._extra = extra or (lambda: [])
        self._run = run
        self._popen = popen
        self._safe_streak = 0
        self._last_state_json: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # --- decisions -------------------------------------------------------------------------

    def current_blockers(self) -> list:
        out = blockers(self.store, self.registry, self.machine)
        try:
            out += list(self._extra() or [])
        except Exception as e:  # a service's own check never stops the restart check
            self.log.warning("restart blockers from a service failed: %s: %s", type(e).__name__, e)
            out.append("a service could not say whether it is busy")
        return out

    def check(self, now: str | None = None, *, force: bool = False) -> str:
        """One check. Returns what happened: idle | waiting | restarting | off."""
        now = now or self.clock()
        bl = self.current_blockers()
        state_sig = json.dumps({"safe": not bl, "blockers": bl}, sort_keys=True)
        if state_sig != self._last_state_json:
            self.store.kv_set(STATE_KV, json.dumps({"at": now, "safe": not bl, "blockers": bl}))
            self._last_state_json = state_sig
        w = wanted(self.store)
        if w is None:
            self._safe_streak = 0
            return "idle"
        if not (self.auto or force or w.get("now")):
            return "off"
        if bl:
            self._safe_streak = 0
            self._maybe_tell(w, bl, now)
            return "waiting"
        self._safe_streak += 1
        if self._safe_streak < 2 and not force:
            return "waiting"
        self._restart(w, now)
        return "restarting"

    def _maybe_tell(self, w: dict, bl: list, now: str) -> None:
        if self.store.kv_get(TOLD_KV) == w["at"]:
            return
        try:
            waited = (ids.parse_ts(now) - ids.parse_ts(w["at"])).total_seconds()
        except Exception as e:
            text = f"{type(e).__name__}: {e}"
            if self._wait_errors.changed("wait", text):     # this runs every `check_s`
                self.log.warning("how long the restart has waited is not known: %s", text)
            return
        self._wait_errors.forget("wait")
        if waited < self.tell_after_s:
            return
        self.store.kv_set(TOLD_KV, w["at"])
        what = ", ".join(w.get("goals") or []) or "a restart you asked for"
        self._notify(f"Roci restart for {what} still waits. It would lose: " + "; ".join(bl[:5]) + ".",
                     key=f"restart:wait:{w['at']}", now=now)

    def _restart(self, w: dict, now: str) -> None:
        started = {"at": now, "goals": w.get("goals") or [], "reasons": w.get("reasons") or [],
                   "sha": head_sha()}
        self.store.kv_set(STARTED_KV, json.dumps(started))
        self.store.kv_set(WANTED_KV, None)
        self.store.kv_set(TOLD_KV, None)
        self._safe_streak = 0
        self.log.info("restarting Roci now (goals %s, sha %s)", started["goals"], started["sha"])
        env = {"ROCI_MACHINE": str(self.machine or getattr(self.config, "machine", "") or "local")}
        if getattr(self.config, "path", None):
            env["ROCI_CONFIG"] = self.config.path
        try:
            term = instance.system_terminal("restart")
            try:
                self._run([self.hc, "rm", term], capture_output=True, text=True, timeout=15)
            except FileNotFoundError:
                self._restart_without_hc(env)
                return
            argv = [self.hc, "run", "--bg", "--no-parent", "--no-notify", "--rm", "--name", term,
                    "--cwd", ROCI_DIR, "--label", f"roci={instance.label()}", "--label", "roci.role=system",
                    "--label", f"herdr.space={instance.space()}", "--label", f"herdr.tab={term}", "--",
                    "/usr/bin/env", *[f"{k}={v}" for k, v in env.items()],
                    "/bin/sh", os.path.join(CORE_DIR, "bin", "restart.sh")]
            r = self._run(argv, capture_output=True, text=True, timeout=30)
            if r.returncode != 0:
                raise RuntimeError((r.stderr or r.stdout or "").strip()[:300] or f"exit {r.returncode}")
        except Exception as e:
            self.log.error("restart could not start: %s: %s", type(e).__name__, e)
            self.store.kv_set(STARTED_KV, None)
            self._notify(f"Roci could not restart itself: {e}. Run core/bin/stop.sh && core/bin/start.sh in {ROCI_DIR}.",
                         key=f"restart:failed:{now}", now=now)

    def _restart_without_hc(self, env: dict) -> None:
        """No hc: the instance runs straight in tmux (bin/restart_tmux.py). Say now if its panes
        cannot be found, else run restart.sh in its own process session, which outlives the core."""
        env = {**os.environ, **env, "HC": self.hc, "ROCI_PYTHON": sys.executable}
        r = self._run([sys.executable, os.path.join(CORE_DIR, "bin", "restart_tmux.py"), "--check"],
                      env=env, capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout or "").strip()[:300] or f"exit {r.returncode}")
        self._popen(["/bin/sh", os.path.join(CORE_DIR, "bin", "restart.sh")], env=env,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    start_new_session=True)

    def after_start(self, now: str | None = None) -> None:
        """Once at start: a restart that carried goals (e.g. a self-fix) gets one silent note;
        plain routine restarts only log so Telegram stays quiet."""
        started = _loads(self.store.kv_get(STARTED_KV))
        if not started:
            return
        self.store.kv_set(STARTED_KV, None)
        sha = head_sha()
        goals = ", ".join(started.get("goals") or [])
        if not goals:
            self.log.info("restarted cleanly (at %s); no goal carried, skipping Telegram note", sha or "?")
            return
        text = f"Roci restarted with {goals}" + (f" (at {sha})" if sha else "") + "."
        self._notify(text, key=f"restart:done:{started.get('at')}", now=now or self.clock())

    def _notify(self, text: str, *, key: str, now: str) -> None:
        if self.registry is None or self.registry.workflow_for_kind("notify") is None:
            self.log.info("%s", text)
            return
        from ..engine.core import goal_created_event
        first = text.splitlines()[0]
        try:
            self.store.record(goal_created_event(self.registry, "notify", first[:60], inputs={"text": text},
                                                 words="roci restart", source="core", actor="core",
                                                 key=key, ts=now))
        except Exception as e:
            self.log.warning("restart note not sent: %s: %s", type(e).__name__, e)

    # --- service ---------------------------------------------------------------------------

    def start(self) -> None:
        self.after_start()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="roci-restart", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(5)

    def _loop(self) -> None:
        while not self._stop.wait(self.check_s):
            try:
                if self.check() == "restarting":
                    return
            except Exception as e:
                self.log.error("restart check failed: %s: %s", type(e).__name__, e)


def create_service(daemon):
    def extra():
        out = []
        for svc in list(daemon.services):
            fn = getattr(svc, "restart_blockers", None)
            if fn is not None:
                out += list(fn() or [])
        return out
    svc = RestartService(daemon.store, daemon.registry, daemon.config, clock=daemon.clock,
                         log=daemon.log.getChild("restart"), extra=extra)
    daemon.effects.register_effect(RestartEffect.kind, RestartEffect(daemon.store, daemon.clock))
    return svc


__all__ = ["blockers", "want", "wanted", "status", "RestartService", "RestartEffect"]
