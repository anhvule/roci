"""Which Roci this process is (`[instance] name` of roci.toml, CONTRACTS § 17).

Two Roci instances may share one hc core and one Herdr window (a work one and a personal one).
Everything they could collide on is derived from the instance name here, so they never touch
each other's terminals or spaces:

    name "roci" (the default)       any other name, e.g. "home"
    label roci=1                    label roci=home
    terminals roci-core, g12-…      home-core, home-g12-…
    spaces roci, roci-g12, roci-dev home, home-g12, home-dev

The default keeps every name the first install has always used, so its live terminals, spaces
and stored goal spaces stay valid. State dir, API port and the Telegram Keychain item are their
own config keys (`state_dir`, `[api] port`, `[telegram] keychain`); `roci doctor` warns when a
non-default instance keeps the default of any of them.

One process serves one instance: `use()` is called once when the config file is loaded.
"""

from __future__ import annotations

import re

DEFAULT = "roci"
NAME_RE = re.compile(r"^[a-z][a-z0-9]{1,11}$")

_name = DEFAULT


def valid(name) -> bool:
    return isinstance(name, str) and bool(NAME_RE.match(name))


def use(name: str | None) -> None:
    """Set this process's instance (None = the default)."""
    global _name
    name = name or DEFAULT
    if not valid(name):
        raise ValueError(f"instance name {name!r}: 2-12 characters, a-z then a-z 0-9")
    _name = name


def name() -> str:
    return _name


def is_default() -> bool:
    return _name == DEFAULT


def label() -> str:
    """The value of the `roci` label on this instance's terminals ("1" for the default)."""
    return "1" if is_default() else _name


def selector() -> dict:
    """The label filter that lists only this instance's terminals."""
    return {"roci": label()}


def owns(labels: dict | None) -> bool:
    return bool(labels) and labels.get("roci") == label()


def prefix() -> str:
    """Space ids start with `<prefix>-` (`roci-g12`, `roci-dev`)."""
    return _name


def space(suffix: str = "") -> str:
    """`space()` = the system space; `space("g12")` = `roci-g12`."""
    return f"{_name}-{suffix}" if suffix else _name


def display() -> str:
    """The name people read in the Herdr window ("Roci")."""
    return _name[:1].upper() + _name[1:]


def terminal(base: str) -> str:
    """A job terminal's name: unchanged for the default, `<name>-<base>` otherwise."""
    return base if is_default() else f"{_name}-{base}"


def system_terminal(role: str, machine: str | None = None) -> str:
    """`core` -> `roci-core`; `runner`, `m5` -> `roci-runner-m5`; `restart` -> `roci-restart`."""
    return f"{_name}-{role}-{machine}" if machine else f"{_name}-{role}"
