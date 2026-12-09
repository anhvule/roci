"""The same session interface on tmux, for people without Herdr.

Limits, by design: tmux knows nothing about agents. Status is only `working` (the pane's program
runs) or `done` (it exited; with `keep` the dead pane stays so recovery can respawn it in place)
or `gone` (no such session). There are no turns, no `idle`, `blocked` or `error`: what a worker
reports through the CLI (`roci progress`, `roci ask`, `roci result`) is the rest of the picture.
So an agent on tmux is never at rest and never nudged. Its queued input (§ 12) is typed while the
pane's program runs, when the job's question is answered or the worker reports through the CLI
(`rest_status = False` tells the runner so).
Sessions run on a separate tmux server (`-L roci`), so a person's own tmux sessions are never
seen or touched. Labels live in the session option `@roci_labels` (JSON).

Every target is exact (`=name`, `=name:` for the pane): a plain `-t name` falls back to a prefix
match, so `g1-agent-j1` would hit `g1-agent-j12`. tmux 3.x prints a tab in a format as `_`, so
fields are split on `|` (terminal names are only a-z, 0-9, `-` and `_`).
"""

from __future__ import annotations

import json
import subprocess

from .base import (GONE, BackendError, SessionBackend, SessionInfo, SessionRef, SessionSpec,
                   drop_env_file, env_wrap, ours)

_SEP = "|"


def _sess(name: str) -> str:
    return f"={name}"


def _pane(name: str) -> str:
    return f"={name}:"


class TmuxBackend(SessionBackend):
    name = "tmux"
    rest_status = False

    def __init__(self, machine: str = "local", *, tmux_bin: str = "tmux", socket: str = "roci",
                 run=subprocess.run, env_dir: str | None = None, log=None, timeout: int = 30):
        self.machine = machine
        self.bin = tmux_bin
        self.socket = socket
        self._run_fn = run
        self.env_dir = env_dir
        self.log = log or (lambda msg: None)
        self.timeout = timeout

    def _tmux(self, *args, check: bool = True):
        argv = [self.bin, "-L", self.socket, *args]
        try:
            p = self._run_fn(argv, capture_output=True, text=True, timeout=self.timeout,
                             stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise BackendError(f"tmux {args[0]} timed out", "timeout") from None
        except OSError as e:
            raise BackendError(f"tmux: {e.strerror or e}", "spawn") from None
        if check and p.returncode != 0:
            raise BackendError(f"tmux {args[0]}: {(p.stderr or p.stdout or '').strip()[:300]}",
                               "error")
        return p.returncode, p.stdout or ""

    def start(self, spec: SessionSpec) -> SessionRef:
        if self.info(SessionRef(self.name, self.machine, spec.name)).exists:
            raise BackendError(f"tmux session {spec.name} exists", "name_taken")
        argv = env_wrap(spec.argv, spec.env, self.env_dir)
        msg_args = ([spec.prompt_flag, spec.first_message] if spec.prompt_flag else [spec.first_message]) if spec.first_message else []
        try:
            self._tmux("new-session", "-d", "-s", spec.name, "-c", spec.cwd, *argv, *msg_args)
        except BackendError:
            drop_env_file(argv)
            raise
        labels = dict(spec.labels)
        if spec.space and "herdr.space" not in labels:
            labels["herdr.space"] = spec.space
        self._tmux("set-option", "-t", _pane(spec.name), "@roci_labels", json.dumps(labels, sort_keys=True))
        if spec.keep:
            self._tmux("set-option", "-t", _pane(spec.name), "remain-on-exit", "on")
        return SessionRef(self.name, self.machine, spec.name, spec.name)

    def info(self, ref: SessionRef) -> SessionInfo:
        name = ref.terminal_name or ref.target
        # display-message on a missing exact target prints nothing and still exits 0
        if not name or self._tmux("has-session", "-t", _sess(name), check=False)[0] != 0:
            return GONE
        rc, out = self._tmux("display-message", "-p", "-t", _pane(name),
                             f"#{{pane_dead}}{_SEP}#{{@roci_labels}}", check=False)
        if rc != 0:
            return GONE
        dead, _, raw = out.rstrip("\n").partition(_SEP)
        try:
            labels = json.loads(raw) if raw else {}
        except ValueError:
            labels = {}
        running = dead.strip() != "1"
        return SessionInfo(status="working" if running else "done", alive=True, agent=running,
                           exists=True, address=ref.terminal_name, name=ref.terminal_name,
                           labels=labels if isinstance(labels, dict) else {})

    def send(self, ref: SessionRef, text: str, only_if: str | None = None) -> int:
        if only_if and self.info(ref).status != only_if:
            raise BackendError(f"{ref.target} is not {only_if}", "status_mismatch")
        self._tmux("send-keys", "-t", _pane(ref.target), "-l", text)
        self._tmux("send-keys", "-t", _pane(ref.target), "Enter")
        return 0

    def send_line(self, ref: SessionRef, argv: list, env: dict) -> int:
        """In place: respawn the dead pane with the program (tmux keeps no shell to type into)."""
        self._tmux("respawn-pane", "-k", "-t", _pane(ref.target), *env_wrap(argv, env, self.env_dir))
        return 0

    def read(self, ref: SessionRef, lines: int = 0) -> str:
        args = ["capture-pane", "-p", "-t", _pane(ref.target)]
        if lines:
            args += ["-S", f"-{int(lines)}"]
        return self._tmux(*args)[1]

    def interrupt(self, ref: SessionRef) -> None:
        self._tmux("send-keys", "-t", _pane(ref.target), "C-c")

    def stop(self, ref: SessionRef) -> None:
        info = self.info(ref)
        if not info.exists:
            return
        if not ours(info.labels):
            raise BackendError(f"{ref.target} carries no roci.job or roci.role label; left alone",
                               "refused")
        self._tmux("kill-session", "-t", _sess(ref.target))

    def list(self, labels: dict) -> list:
        rc, out = self._tmux("list-sessions", "-F", f"#{{session_name}}{_SEP}#{{@roci_labels}}",
                             check=False)
        if rc != 0:
            return []
        refs = []
        for line in out.splitlines():
            name, _, raw = line.partition(_SEP)
            try:
                have = json.loads(raw) if raw else {}
            except ValueError:
                have = {}
            if isinstance(have, dict) and all(have.get(k) == v for k, v in (labels or {}).items()):
                refs.append(SessionRef(self.name, self.machine, name, name))
        return refs
