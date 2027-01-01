"""`roci doctor`: one line per check, exit 1 when any check fails.

Every check that reaches outside goes through an injectable callable, so the tests run on fakes:
`run(argv) -> (code, stdout)` for `hc` and `tailscale` (read-only commands only; both agent
hosts' logins and Codex's version run inside the hc core), `read_text(path)` for Codex's model
list, `secret(name)`
for the Keychain (the value is checked for presence and never printed), `getme(token, user_id)`
for Telegram (only with `--live`), `client` for the API.
"""

from __future__ import annotations

import inspect
import json
import os
import re
import sqlite3
import subprocess
import sys
from dataclasses import dataclass, field

MIN_PYTHON = (3, 11)


@dataclass
class Report:
    lines: list = field(default_factory=list)
    failed: int = 0

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        self.lines.append(f"{'ok  ' if ok else 'FAIL'} {name}{': ' + detail if detail else ''}")
        if not ok:
            self.failed += 1
        return ok

    def note(self, text: str) -> None:
        self.lines.append(f"note {text}")


TAILSCALE_APP = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"


def _run(argv: list, timeout: int = 60) -> tuple[int, str]:
    env = None
    if argv and argv[0] in ("tailscale", TAILSCALE_APP) and not os.environ.get("TERM"):
        # With no TERM (e.g. under `hc exec`) the app's binary tries to start its GUI instead.
        env = {**os.environ, "TERM": "xterm-256color"}
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL, env=env)
    except FileNotFoundError:
        # The Mac App Store Tailscale puts no `tailscale` on PATH (the MacBook has none).
        if argv and argv[0] == "tailscale":
            return _run([TAILSCALE_APP, *argv[1:]], timeout)
        return 127, ""
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)
    if p.returncode != 0 and p.stderr:
        return p.returncode, (p.stdout or "") + ("\n" if p.stdout else "") + p.stderr
    return p.returncode, p.stdout or ""


def _getme(token: str, user_id: int) -> dict:
    from ..telegram.bot import Bot, BotAPI
    return Bot(BotAPI(token), user_id).get_me()


def serve_routes(text: str) -> list:
    """`[(url, target)]` from `tailscale serve status`: each `|-- <path> proxy <target>` under
    its `https://host[:port]` header. Pure."""
    out, base = [], None
    for line in (text or "").splitlines():
        s = line.strip()
        m = re.match(r"^(https?://\S+)", s)
        if m:
            base = m.group(1).rstrip("/")
            continue
        m = re.match(r"^\|--\s+(\S+)\s+proxy\s+(\S+)", s)
        if m and base:
            path = m.group(1)
            out.append((base + ("" if path == "/" else path), m.group(2).rstrip("/")))
    return out


def board_route(text: str, port: int) -> str | None:
    """The tailnet URL that proxies to the local API port, or None. Pure."""
    want = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
    for url, target in serve_routes(text):
        if target in want:
            return url
    return None


def trigger_names(registry) -> list:
    return [f"trigger:{p.name}:{t['name']}" for p in registry.packs.values() for t in p.triggers]


def _read_text(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def _agent_uses(registry) -> dict:
    """`{agent: [live workers that run on it]}`; an agent no live worker uses is not checked.
    Without a registry: both agents the core pack ships, with no workers."""
    from ..runner import hosts as H
    workers = [w for w in (registry.workers.values() if registry is not None and
                           hasattr(registry, "workers") else []) if w.live]
    if registry is None or not hasattr(registry, "workers"):
        return {h: [] for h in H.HOSTS}
    uses: dict = {}
    for w in workers:
        for a in (getattr(w, "agents", None) or ([w.host] if w.host in H.HOSTS else [])):
            uses.setdefault(a, []).append(w)
    return uses


def _hosts(r: Report, run, prefix: list, registry, cfg, read_text) -> None:
    """Per agent a live worker runs on (its registry entry, agents/*.toml): its login inside the
    hc core, and each live worker's pinned model for it against the model list its `model_check`
    names (Codex: this Mac's Codex model list; runner/hosts.py). Read-only."""
    from ..runner import hosts as H
    uses = _agent_uses(registry)
    lookup = getattr(registry, "agent", None)
    for name in sorted(uses):
        agent = lookup(name) if callable(lookup) else None
        title = agent.shown if agent is not None else H.NAMES.get(name, name)
        check = agent.login_check if agent is not None else (name if name in H.HOSTS else "none")
        fix = (agent.login_fix if agent is not None else "") or H.LOGIN.get(check, f"log {name} in")
        if check in H.STATUS_ARGV:
            code, out = run([*prefix, *H.STATUS_ARGV[check]], timeout=15)
            ok = H.parse_login(check, code, out)
            if code == 0 and ok is None and check == "claude":
                r.check(f"{name} login", False, f"{title}: unreadable answer from {' '.join(H.STATUS_ARGV[check])}")
            else:
                r.check(f"{name} login", ok is True, f"{title} logged in" if ok else
                        f"{title} is not logged in inside the hc core: run `{fix}`")
        mcheck = agent.model_check if agent is not None else ("codex_cache" if name == "codex" else "none")
        if mcheck not in H.MODEL_CHECKS:
            continue
        models = sorted({m for m in (H.pinned_model(agent or name, (getattr(w, "agent_args", None) or {})
                                                    .get(name, w.args)) for w in uses[name]) if m})
        if not models:
            continue
        path = os.path.expanduser(cfg.runner.get("codex_models") or H.CODEX_MODELS)
        try:
            cache = json.loads(read_text(path))
        except (OSError, ValueError):
            cache = None
        code, version = run([*prefix, "codex", "--version"], timeout=15)
        for m in models:
            missing = H.model_missing(m, cache, version if code == 0 else "")
            r.check(f"{name} model {m}", missing is not True,
                    f"in this {title}'s model list" if missing is False else
                    (f"cannot be checked (no model list for this {title} version); carry on" if missing is None
                     else f"not in this {title}'s model list: update {title} by hand or change the worker args"))


def _instance(r, cfg) -> None:
    """`[instance] name` and the keys two instances must never share (state, port, bot)."""
    name = cfg.instance_name
    r.check("instance", True, f"{name} on {cfg.machine} (home), state {cfg.state_dir}, port {cfg.api_port}")
    if name == "roci":
        return
    shared = []
    if os.path.normpath(cfg.state_dir) == os.path.normpath(os.path.expanduser("~/.roci")):
        shared.append("state_dir ~/.roci")
    if cfg.api_port == 7624:
        shared.append("[api] port 7624")
    if (cfg.telegram or {}).get("keychain", "roci-telegram") == "roci-telegram":
        shared.append("[telegram] keychain roci-telegram")
    r.check("instance apart", not shared,
            "own state, port and bot" if not shared else
            "keeps the first instance's " + ", ".join(shared) + "; give it its own")


def _pack_check(r: Report, registry, pack) -> None:
    """A pack's own `[doctor] check`: a function of its config that returns what is wrong, one sentence each. One that
    takes a second argument gets the names of the loaded packs, for what it needs beside it."""
    ref = ((getattr(pack, "raw", None) or {}).get("doctor") or {}).get("check")
    if not ref:
        return
    try:
        check = registry.load_class(ref, pack.name)
        more = [sorted(registry.packs)] if len(inspect.signature(check).parameters) > 1 else []
        wrong = list(check(pack.config, *more) or [])
    except Exception as e:
        wrong = [f"its check failed: {type(e).__name__}: {e}"]
    r.check(f"pack {pack.name}", not wrong, "; ".join(wrong))


def run_doctor(cfg, *, live: bool = False, client=None, run=None, secret=None, getme=None,
               python=None, registry_loader=None, read_text=None, err=None) -> Report:
    run = run or _run
    read_text = read_text or _read_text
    getme = getme or _getme
    r = Report()
    py = python or sys.version_info
    r.check("python 3.11+", tuple(py[:2]) >= MIN_PYTHON, ".".join(str(x) for x in py[:3]))
    r.check("config", True, cfg.path or "defaults (no roci.toml)")
    _instance(r, cfg)

    db = cfg.db_path
    if not os.path.exists(db):
        r.check("database", False, f"no database at {db} (start roci serve once)")
    else:
        try:
            c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
            try:
                n = c.execute("SELECT count(*) FROM events").fetchone()[0]
            finally:
                c.close()
            r.check("database", True, f"{db}, {n} events")
        except sqlite3.Error as e:
            r.check("database", False, f"{db}: {e}")

    registry = None
    try:
        if registry_loader is None:
            from ..packs import load_registry
            registry_loader = lambda paths: load_registry(cfg, import_adapters=True, paths=paths)  # noqa: E731
        registry = registry_loader(cfg.pack_paths)
        r.check("packs", True, ", ".join(sorted(registry.packs)) or "none configured")
    except Exception as e:
        r.check("packs", False, str(e))
    for p in registry.packs.values() if registry is not None else ():
        _pack_check(r, registry, p)

    backends = cfg.runner.get("backends") or ["hc", "headless"]
    if "hc" in backends:
        hc = cfg.runner.get("hc") if isinstance(cfg.runner.get("hc"), dict) else {}
        hc_bin = hc.get("bin") or "hc"
        code, out = run([hc_bin, "exec", "--", "env"])
        if code == 127:
            r.check("hc core", False, f"{hc_bin} is not installed")
        elif code != 0:
            r.check("hc core", False, "not reachable (hc exec failed; never restart it from Roci)")
        else:
            r.check("hc core", True, "healthy")
            names = sorted({ln.split("=", 1)[0] for ln in out.splitlines() if "=" in ln})
            bad = [n for n in names if n.startswith(("CLAUDE_", "HERDR_"))]
            r.check("hc core env", not bad, "clean" if not bad else "has " + ", ".join(bad))
            _hosts(r, run, [hc_bin, "exec", "--"], registry, cfg, read_text)

    tg = cfg.telegram or {}
    item = tg.get("keychain") or "roci-telegram"
    token = None
    if tg.get("user_id") is None:
        r.note("telegram: no [telegram] user_id; the bot runs on the console")
    else:
        if secret is None:
            from ..secrets import secret as secret_fn
            secret = secret_fn
        try:
            token = secret(item)
        except Exception as e:
            from ..scrub import scrub
            print(f"roci doctor: Keychain item {item} not read: {type(e).__name__}: "
                  + scrub(" ".join(str(e).split()))[:200], file=err or sys.stderr)
            token = None
        r.check("telegram token", bool(token), f"Keychain item {item} readable" if token
                else f"Keychain item {item} not readable (nor its env variable)")
        if live and token:
            try:
                me = getme(token, tg["user_id"]) or {}
                r.check("telegram getMe", bool(me.get("is_bot")), "@" + str(me.get("username") or "?"))
            except Exception as e:
                from ..scrub import scrub
                r.check("telegram getMe", False, scrub(str(e), (token,))[:200])
        elif not live:
            r.note("telegram getMe skipped (pass --live to call Telegram)")
    token = None

    url = f"http://{cfg.api_host}:{cfg.api_port}"
    health = None
    if client is None:
        from .client import Client
        client = Client(url, timeout=5)
    try:
        health = client.get("/v1/health")
        r.check("api", bool(health.get("ok")), f"{client.url}, last event #{health.get('last_seq')}")
    except Exception as e:
        r.check("api", False, getattr(e, "message", None) or str(e))

    code, out = run(["tailscale", "serve", "status"])
    route = board_route(out, cfg.api_port) if code == 0 else None
    r.check("tailnet route", bool(route), route or
            (f"no tailscale serve path to 127.0.0.1:{cfg.api_port}" if code == 0 else "tailscale serve status failed"))
    board = str((cfg.telegram or {}).get("board_url") or "").rstrip("/")
    if route and board:
        r.check("board url", board == route.rstrip("/"),
                board if board == route.rstrip("/") else
                f"[telegram] board_url {board} is not this machine's route {route}")

    if health is not None:
        cs = health.get("core_started")
        r.check("core started", bool(cs), (cs or {}).get("ts", "") if cs else "no core.started event")
        for p in health.get("paused") or []:
            r.note(f"paused: {p}")
        for m, ts in sorted((health.get("runners") or {}).items()):
            r.note(f"runner {m} last seen {ts}")
        cursors = {c.get("name"): c for c in health.get("cursors") or []}
        for name in (trigger_names(registry) if registry is not None else []):
            c = cursors.get(name)
            if c is None or not c.get("last_poll"):
                r.check(name, False, "never polled")
            elif c.get("fails"):
                r.check(name, False, f"{c['fails']} failures in a row, last poll {c['last_poll']}: "
                        f"{(c.get('last_error') or '')[:160]}")
            else:
                r.check(name, True, f"last poll {c['last_poll']}")
    return r
