"""Instance config (CONTRACTS § 17): `roci.toml` -> `Config`.

`parse_config(text, base_dir)` is pure; `load_config(path)` reads the file. `~` is expanded in
`state_dir`, pack paths and `app_host.bin`; relative pack paths resolve against the config
file's folder. The file holds no secrets; secrets come from `roci.secrets.secret()`.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field


class ConfigError(Exception):
    pass


@dataclass
class Config:
    machine: str = "local"
    state_dir: str = os.path.expanduser("~/.roci")
    api_host: str = "127.0.0.1"
    api_port: int = 7624
    pack_paths: list = field(default_factory=list)
    telegram: dict = field(default_factory=dict)     # user_id, keychain, quiet
    effects_live: list = field(default_factory=list)
    agents: dict = field(default_factory=dict)
    runner: dict = field(default_factory=dict)
    app_host: dict = field(default_factory=dict)
    path: str | None = None
    raw: dict = field(default_factory=dict)

    @property
    def instance_name(self) -> str:
        """`[instance] name` (§ 17): prefixes terminal names, labels and Herdr spaces."""
        v = self.section("instance").get("name")
        return v if isinstance(v, str) and v else "roci"

    @property
    def db_path(self) -> str:
        return os.path.join(self.state_dir, "roci.db")

    @property
    def results_dir(self) -> str:
        return os.path.join(self.state_dir, "results")

    @property
    def logs_dir(self) -> str:
        return os.path.join(self.state_dir, "logs")

    @property
    def backups_dir(self) -> str:
        return os.path.join(self.state_dir, "backups")

    @property
    def packs_dir(self) -> str:
        return os.path.join(self.state_dir, "packs")

    @property
    def owner_actor(self) -> str:
        """`[owner] actor` (§ 17): the actor stamped on the owner's own events."""
        v = self.section("owner").get("actor")
        return v if isinstance(v, str) and v.strip() else "owner"

    @property
    def owner_name(self) -> str:
        """`[owner] name` (§ 17): used in "<name> chose …" and "<name> (via Roci): "."""
        v = self.section("owner").get("name")
        return v if isinstance(v, str) and v.strip() else "Owner"

    def section(self, name: str) -> dict:
        """Any table of the raw file (for pack or ticket specific settings)."""
        v = self.raw.get(name)
        return v if isinstance(v, dict) else {}


AUTO_MACHINE = "auto"
AUTO_AGENT = "auto"


def routing_config(cfg: Config | None) -> dict:
    """`[routing]` section of `roci.toml` (quota-aware auto-router policy)."""
    return cfg.section("routing") if cfg is not None else {}


def quota_config(cfg: Config | None) -> dict:
    """`[quotas]` section of `roci.toml` (accounts, rolling window budgets, alert thresholds, seeds)."""
    return cfg.section("quotas") if cfg is not None else {}


def delegation_config(cfg: Config | None) -> dict:
    """`[delegation]` section of `roci.toml` (role -> worker mapping and defaults)."""
    return cfg.section("delegation") if cfg is not None else {}


def machine_accounts(cfg: Config | None, machine: str) -> dict:
    """Per-agent account names for `machine`: `[quotas.accounts]` overlaid by `[machines.<m>.accounts]`."""
    out: dict = {}
    if cfg is None:
        return out
    base = quota_config(cfg).get("accounts")
    if isinstance(base, dict):
        out.update({str(k): str(v) for k, v in base.items() if isinstance(v, str) and v.strip()})
    mt = cfg.section("machines").get(machine)
    if isinstance(mt, dict) and isinstance(mt.get("accounts"), dict):
        out.update({str(k): str(v) for k, v in mt["accounts"].items() if isinstance(v, str) and v.strip()})
    return out


def worker_role_args(cfg: Config | None, worker: str, role: str | None, agent: str | None) -> list | None:
    """Optional instance-level override `[workers.<worker>.role_args.<role>] <agent> = [...]`."""
    if cfg is None or not worker or not role:
        return None
    wt = cfg.section("workers").get(worker)
    if not isinstance(wt, dict):
        return None
    ra = wt.get("role_args")
    if not isinstance(ra, dict):
        return None
    rt = ra.get(role)
    if isinstance(rt, list) and all(isinstance(x, str) for x in rt):
        return list(rt)
    if isinstance(rt, dict) and agent and isinstance(rt.get(agent), list):
        v = rt[agent]
        if all(isinstance(x, str) for x in v):
            return list(v)
    return None


def machine_names(cfg: Config) -> list:
    """The machines a job may be placed on: the core's own and each `[machines.<name>]`."""
    return [cfg.machine, *[m for m in cfg.section("machines") if m != cfg.machine]]


def machine_priority(cfg: Config, machine: str) -> int:
    """Scheduling preference for `machine = "auto"` jobs (lower = preferred; core's machine = 0,
    secondary machines = 10 unless `[machines.<m>] priority = N` overrides it)."""
    table = cfg.section("machines").get(machine)
    if isinstance(table, dict) and isinstance(table.get("priority"), int) and not isinstance(table.get("priority"), bool):
        return table["priority"]
    if machine == cfg.machine:
        p = cfg.runner.get("priority")
        if isinstance(p, int) and not isinstance(p, bool):
            return p
        return 0
    return 10


def machine_worker_overrides(cfg: Config, machine: str) -> dict:
    """Per-machine worker overrides (`cap`, `agents`, `enabled`) from `[machines.<m>.workers]`
    (and `[runner.workers]` for the core's machine)."""
    out = {}
    if machine == cfg.machine:
        rw = cfg.runner.get("workers")
        if isinstance(rw, dict):
            out.update({k: dict(v) for k, v in rw.items() if isinstance(v, dict)})
    mt = cfg.section("machines").get(machine)
    if isinstance(mt, dict) and isinstance(mt.get("workers"), dict):
        for k, v in mt["workers"].items():
            if isinstance(v, dict):
                out[k] = {**out.get(k, {}), **v}
    return out


def _expand(p: str, base_dir: str | None) -> str:
    p = os.path.expanduser(p)
    if not os.path.isabs(p) and base_dir:
        p = os.path.join(base_dir, p)
    return os.path.normpath(p)


def parse_config(text: str, base_dir: str | None = None, path: str | None = None) -> Config:
    where = path or "config"
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{where}: {e}") from None
    cfg = Config(path=path, raw=raw)
    inst = raw.get("instance")
    if inst is not None:
        from . import instance
        if not isinstance(inst, dict) or ("name" in inst and not instance.valid(inst["name"])):
            raise ConfigError(f"{where}: instance.name: 2-12 characters, a-z then a-z 0-9")
    if "machine" in raw:
        if not isinstance(raw["machine"], str) or not raw["machine"]:
            raise ConfigError(f"{where}: machine: must be a non-empty string")
        cfg.machine = raw["machine"]
    if "state_dir" in raw:
        cfg.state_dir = _expand(str(raw["state_dir"]), base_dir)
    api = raw.get("api") or {}
    cfg.api_host = str(api.get("host", cfg.api_host))
    try:
        cfg.api_port = int(api.get("port", cfg.api_port))
    except (TypeError, ValueError):
        raise ConfigError(f"{where}: api.port: must be a number") from None
    paths = (raw.get("packs") or {}).get("paths", [])
    if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
        raise ConfigError(f"{where}: packs.paths: must be a list of strings")
    cfg.pack_paths = [_expand(p, base_dir) for p in paths]
    tg = dict(raw.get("telegram") or {})
    tg.setdefault("keychain", "roci-telegram")
    if "user_id" in tg and not isinstance(tg["user_id"], int):
        raise ConfigError(f"{where}: telegram.user_id: must be a number")
    cfg.telegram = tg
    live = (raw.get("effects") or {}).get("live", [])
    if not isinstance(live, list) or not all(isinstance(k, str) for k in live):
        raise ConfigError(f"{where}: effects.live: must be a list of effect kinds")
    cfg.effects_live = list(live)
    bd = raw.get("board", {})
    if not isinstance(bd, dict):
        raise ConfigError(f"{where}: board: must be a table")
    for k in ("name", "description", "theme_color", "icons"):
        if k in bd and not (isinstance(bd[k], str) and bd[k].strip()):
            raise ConfigError(f"{where}: board.{k}: must be a non-empty string")
    if "open_terminal" in bd and not isinstance(bd["open_terminal"], bool):
        raise ConfigError(f"{where}: board.open_terminal: must be true or false")
    if "name" in bd and len(bd["name"]) > 24:
        raise ConfigError(f"{where}: board.name: 24 characters at most")
    if "theme_color" in bd and not re.match(r"^#[0-9a-fA-F]{6}$", bd["theme_color"]):
        raise ConfigError(f"{where}: board.theme_color: a #rrggbb color")
    cfg.agents = dict(raw.get("agents") or {})
    cfg.runner = dict(raw.get("runner") or {})
    app = dict(raw.get("app_host") or {})
    if isinstance(app.get("bin"), str):
        app["bin"] = os.path.expanduser(app["bin"])
    cfg.app_host = app
    return cfg


ROCI_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
SELECTOR = "~/.config/roci/instance"


def default_config_path(env=None) -> str:
    """The instance config this machine runs, in order: `ROCI_CONFIG`; the one line of the
    machine-local selector file (`ROCI_INSTANCE_FILE`, default `~/.config/roci/instance`: a path,
    relative to `roci/`, e.g. `instance/laptop.toml`); else `roci/instance/roci.toml`.
    The selector lets one git checkout serve different instances on different Macs."""
    env = os.environ if env is None else env
    if env.get("ROCI_CONFIG"):
        return os.path.abspath(os.path.expanduser(env["ROCI_CONFIG"]))
    sel = os.path.expanduser(env.get("ROCI_INSTANCE_FILE") or SELECTOR)
    try:
        with open(sel, encoding="utf-8") as f:
            line = next((ln.strip() for ln in f if ln.strip() and not ln.lstrip().startswith("#")), "")
    except OSError:
        line = ""
    if line:
        p = os.path.expanduser(line)
        return os.path.normpath(p if os.path.isabs(p) else os.path.join(ROCI_DIR, p))
    return os.path.join(ROCI_DIR, "instance", "roci.toml")


def load_config(path: str) -> Config:
    """Read the file and make its `[instance] name` this process's instance."""
    path = os.path.abspath(os.path.expanduser(path))
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        raise ConfigError(f"{path}: {e.strerror}") from None
    cfg = parse_config(text, os.path.dirname(path), path)
    from . import instance
    instance.use(cfg.instance_name)
    return cfg
