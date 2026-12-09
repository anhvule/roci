"""The session backend interface (CONTRACTS § 11) and helpers every backend shares.

A backend drives terminals that hold agent sessions: start one, read its status, type into it,
stop it. `info()` is the richer form of `status()` the runner's recovery needs (turn count,
whether the terminal is alive, whether an agent or only a kept shell runs in it).
"""

from __future__ import annotations

import os
import shlex
import tempfile
from dataclasses import dataclass, field

STATUSES = ("working", "idle", "blocked", "error", "done", "gone")
SHELLS = frozenset({"sh", "bash", "zsh", "fish", "nu", "dash", "ksh", "tcsh", "csh", "login"})


class BackendError(Exception):
    """A backend call failed. `kind` is a short word (`blocked`, `not_found`, `refused`, …)."""

    def __init__(self, message: str, kind: str = "error"):
        super().__init__(message)
        self.kind = kind


@dataclass
class SessionSpec:
    name: str
    cwd: str
    argv: list
    first_message: str = ""
    prompt_flag: str = ""
    labels: dict = field(default_factory=dict)
    env: dict = field(default_factory=dict)
    space: str | None = None
    tab: str | None = None
    keep: bool = True


@dataclass
class SessionRef:
    backend: str
    machine: str
    terminal_name: str
    terminal_address: str = ""

    @property
    def target(self) -> str:
        return self.terminal_address or self.terminal_name


@dataclass
class SessionInfo:
    """What a backend sees of one terminal.

    `status` is one of STATUSES. `alive` is false for a missing or finished terminal. `agent` is
    false when the terminal lives but no agent reports status in it (a kept shell after the
    agent died, or a plain program). `first_message_sent` is None when the backend cannot tell.
    """

    status: str
    turn: int = 0
    alive: bool = False
    agent: bool = False
    exists: bool = False
    address: str = ""
    name: str = ""
    labels: dict = field(default_factory=dict)
    first_message_sent: bool | None = None
    raw: dict = field(default_factory=dict)


GONE = SessionInfo(status="gone")


def ours(labels: dict) -> bool:
    """A terminal Roci may stop: it carries `roci.job` or `roci.role` (hc rule 8, § 18 rule 4)."""
    return bool(labels and (labels.get("roci.job") or labels.get("roci.role")))


class SessionBackend:
    name = "base"
    # False for a backend that cannot tell an agent at rest (tmux): the runner then types queued
    # input on other signals (§ 12)
    rest_status = True

    def start(self, spec: SessionSpec) -> SessionRef:
        raise NotImplementedError

    def info(self, ref: SessionRef) -> SessionInfo:
        raise NotImplementedError

    def status(self, ref: SessionRef) -> str:
        return self.info(ref).status

    def send(self, ref: SessionRef, text: str, only_if: str | None = None) -> int:
        """Type `text` and press Enter. With `only_if`, the check and the send are one step: a
        terminal in another status raises BackendError kind `status_mismatch`."""
        raise NotImplementedError

    def keys(self, ref: SessionRef, keys: list, only_if: str | None = None, kind: str | None = None) -> None:
        """Press keys (`esc`, `enter`, …) without typing text. With `only_if`, nothing is pressed
        unless the terminal is in that status, and with `kind` unless the backend, where it says
        what the agent waits on, names that kind (BackendError kind `status_mismatch`). The runner
        uses it for one thing: `esc` on a question dialog the owner already answered elsewhere."""
        raise NotImplementedError

    def read(self, ref: SessionRef, lines: int = 0) -> str:
        raise NotImplementedError

    def interrupt(self, ref: SessionRef) -> None:
        raise NotImplementedError

    def stop(self, ref: SessionRef) -> None:
        raise NotImplementedError

    def list(self, labels: dict) -> list:
        raise NotImplementedError

    def list_info(self, labels: dict) -> list:
        return [self.info(r) for r in self.list(labels)]

    def send_line(self, ref: SessionRef, argv: list, env: dict) -> int:
        """Run a program in a kept shell (recovery `in_place`); env values never on screen."""
        return self.send(ref, env_shell_line(argv, env, getattr(self, "env_dir", None)))

    def group(self, space_id: str, name: str) -> None:
        return None

    def rename_tab(self, ref: SessionRef, job: str, title: str, *,
                   previous_title: str | None = None) -> None:
        """Give the job's window tab a display name, optionally only over a matching old title."""
        return None

    def place_tab(self, ref: SessionRef, job: str, family) -> None:
        """Move the job's tab right after the last tab `family(tab_id)` accepts in its space;
        backends without a window do nothing."""
        return None

    def preflight(self) -> list:
        """Problems that must pause the runner before any start (hc rule 9); empty when fine."""
        return []

    def watch(self, labels: dict, on_change):
        """Call `on_change(dict)` for each terminal change; return an object with `stop()`, or
        None when the backend has no change feed (the runner then relies on its tick)."""
        return None


# --- environment for a session without putting values on a command line ---------------

_WRAP = 'set -a; . "$0"; set +a; rm -f "$0"; exec "$@"'


def write_env_file(env: dict, env_dir: str | None) -> str:
    """Write `env` as a shell file readable only by us; the wrapper deletes it on start."""
    d = env_dir or tempfile.gettempdir()
    os.makedirs(d, mode=0o700, exist_ok=True)
    fd, path = tempfile.mkstemp(prefix="roci-env-", dir=d)
    try:
        os.fchmod(fd, 0o600)
        body = "".join(f"{k}={shlex.quote(str(v))}\n" for k, v in sorted(env.items()))
        os.write(fd, body.encode())
    finally:
        os.close(fd)
    return path


def env_wrap(argv: list, env: dict, env_dir: str | None) -> list:
    """`argv` run with `env` added. Values go through a 0600 file the program's wrapper sources
    and deletes, never through argv (§ 18 rule 2): `hc run` has no env option."""
    if not env:
        return list(argv)
    path = write_env_file(env, env_dir)
    return ["/bin/sh", "-c", _WRAP, path, *argv]


def drop_env_file(argv: list) -> None:
    """Remove the env file of a wrapped argv whose program never started."""
    if len(argv) > 3 and argv[:3] == ["/bin/sh", "-c", _WRAP]:
        try:
            os.unlink(argv[3])
        except OSError:
            pass


def env_shell_line(argv: list, env: dict, env_dir: str | None) -> str:
    """The same as one shell line, for typing into a kept shell."""
    cmd = shlex.join(argv)
    if not env:
        return f"exec {cmd}"
    path = shlex.quote(write_env_file(env, env_dir))
    return f"set -a; . {path}; set +a; rm -f {path}; exec {cmd}"


def program_name(cmd) -> str:
    """`/bin/zsh` / `-zsh` / `["zsh", "-l"]` -> `zsh`."""
    if isinstance(cmd, list):
        cmd = cmd[0] if cmd else ""
    if not isinstance(cmd, str) or not cmd:
        return ""
    first = cmd.split()[0] if " " in cmd.strip() else cmd.strip()
    return os.path.basename(first).lstrip("-")
