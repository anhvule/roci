"""In-memory session backend for tests. Scriptable: tests change status and turns, lose
terminals, kill the agent so only a kept shell remains, make the next start fail, or make a
`--resume` start die at once (a session that cannot be resumed), or make a resumed agent take a
while before it reports a status (`late_agent`, then `report()`)."""

from __future__ import annotations

from dataclasses import dataclass, field

from .base import BackendError, SessionBackend, SessionInfo, SessionRef, SessionSpec, ours


@dataclass
class FakeTerminal:
    address: str
    name: str
    cwd: str
    argv: list
    first_message: str
    labels: dict
    env: dict
    space: str | None
    keep: bool
    prompt_flag: str = ""
    status: str = "working"
    turn: int = 0
    alive: bool = True
    agent: bool = True
    screen: str = ""
    sent: list = field(default_factory=list)
    interrupts: int = 0


class FakeBackend(SessionBackend):
    name = "fake"

    def __init__(self, machine: str = "local", *, problems=None, rest_status: bool = True):
        self.machine = machine
        self.rest_status = rest_status
        self.preflights = 0
        self.terminals: dict[str, FakeTerminal] = {}
        self.calls: list = []
        self.groups: list = []
        self.tabs: list = []
        self.placed: list = []
        self.problems = list(problems or [])
        self.fail_next_start: Exception | None = None
        self.resume_fails = False
        self.late_agent = False
        self.watchers: list = []
        self._n = 0

    # --- scripting ---------------------------------------------------------------

    def find(self, name_or_address: str) -> FakeTerminal | None:
        t = self.terminals.get(name_or_address)
        if t:
            return t
        for t in self.terminals.values():
            if t.name == name_or_address:
                return t
        return None

    def set_status(self, name: str, status: str, turn: int | None = None, screen: str | None = None):
        t = self.find(name)
        t.status = status
        if turn is not None:
            t.turn = turn
        if screen is not None:
            t.screen = screen
        self._notify(t)

    def report(self, name: str, status: str = "working", turn: int | None = None) -> None:
        """A late agent finally reports a status."""
        t = self.find(name)
        t.agent = True
        self.set_status(name, status, turn)

    def lose(self, name: str) -> None:
        """The terminal disappears entirely."""
        t = self.find(name)
        del self.terminals[t.address]
        self._notify(t)

    def kill_agent(self, name: str) -> None:
        """The agent died; `--keep` left a shell in the terminal."""
        t = self.find(name)
        t.agent = False
        t.status = "idle"
        self._notify(t)

    def finish(self, name: str) -> None:
        t = self.find(name)
        t.alive = False
        t.agent = False
        self._notify(t)

    def move(self, name: str, new_address: str) -> None:
        t = self.find(name)
        del self.terminals[t.address]
        t.address = new_address
        self.terminals[new_address] = t

    def _notify(self, t):
        for cb in list(self.watchers):
            cb({"terminal": t.address, "name": t.name})

    # --- interface ---------------------------------------------------------------

    def start(self, spec: SessionSpec) -> SessionRef:
        self.calls.append(("start", spec))
        if self.fail_next_start is not None:
            e, self.fail_next_start = self.fail_next_start, None
            raise e
        live = self.find(spec.name)
        if live and live.alive:
            raise BackendError(f"name {spec.name} is taken", "name_taken")
        self._n += 1
        addr = f"t{self._n}"
        t = FakeTerminal(address=addr, name=spec.name, cwd=spec.cwd, argv=list(spec.argv),
                         first_message=spec.first_message, labels=dict(spec.labels),
                         env=dict(spec.env), space=spec.space, keep=spec.keep,
                         prompt_flag=spec.prompt_flag)
        if (self.resume_fails and "--resume" in spec.argv) or self.late_agent:
            t.agent = False
            t.status = "idle"
        self.terminals[addr] = t
        return SessionRef(self.name, self.machine, spec.name, addr)

    def info(self, ref: SessionRef) -> SessionInfo:
        t = self.terminals.get(ref.terminal_address) if ref.terminal_address else None
        if t is None:
            t = self.find(ref.terminal_name)
        if t is None:
            return SessionInfo(status="gone")
        if not t.alive:
            status = "done"
        elif not t.agent:
            status = "done"
        else:
            status = t.status
        return SessionInfo(status=status, turn=t.turn, alive=t.alive, agent=t.alive and t.agent,
                           exists=True, address=t.address, name=t.name, labels=dict(t.labels),
                           first_message_sent=True)

    def send(self, ref: SessionRef, text: str, only_if: str | None = None) -> int:
        t = self.find(ref.target)
        self.calls.append(("send", ref.target, text))
        if t is None or not t.alive:
            raise BackendError(f"no terminal {ref.target}", "not_found")
        if only_if and self.info(ref).status != only_if:
            raise BackendError(f"{ref.target} is not {only_if}", "status_mismatch")
        if t.status == "blocked" and t.agent:
            raise BackendError(f"{ref.target} is blocked", "blocked")
        t.sent.append(text)
        if t.agent:
            t.turn += 1
            t.status = "working"
        return t.turn

    def keys(self, ref: SessionRef, keys: list, only_if: str | None = None, kind: str | None = None) -> None:
        t = self.find(ref.target)
        self.calls.append(("keys", ref.target, list(keys)))
        if t is None or not t.alive:
            raise BackendError(f"no terminal {ref.target}", "not_found")
        if only_if and t.status != only_if:
            raise BackendError(f"{ref.target} is not {only_if}", "status_mismatch")
        if "esc" in keys and t.status == "blocked" and t.agent:
            t.status = "done"           # a closed dialog ends the turn: the agent is at rest
            t.turn += 1

    def send_line(self, ref: SessionRef, argv: list, env: dict) -> int:
        t = self.find(ref.target)
        self.calls.append(("send_line", ref.target, list(argv)))
        if t is None or not t.alive:
            raise BackendError(f"no terminal {ref.target}", "not_found")
        t.argv = list(argv)
        t.env = dict(env)
        if not (self.resume_fails and "--resume" in argv) and not self.late_agent:
            t.agent = True
            t.status = "working"
        return t.turn

    def read(self, ref: SessionRef, lines: int = 0) -> str:
        t = self.find(ref.target)
        if t is None:
            raise BackendError(f"no terminal {ref.target}", "not_found")
        return t.screen

    def interrupt(self, ref: SessionRef) -> None:
        t = self.find(ref.target)
        if t:
            t.interrupts += 1

    def stop(self, ref: SessionRef) -> None:
        self.calls.append(("stop", ref.target))
        t = self.find(ref.target)
        if t is None:
            return
        if not ours(t.labels):
            raise BackendError(f"{ref.target} carries no roci label; left alone", "refused")
        del self.terminals[t.address]

    def list(self, labels: dict) -> list:
        out = []
        for t in self.terminals.values():
            if all(t.labels.get(k) == v for k, v in (labels or {}).items()):
                out.append(SessionRef(self.name, self.machine, t.name, t.address))
        return out

    def group(self, space_id: str, name: str) -> None:
        self.groups.append((space_id, name))

    def rename_tab(self, ref, job: str, title: str, *,
                   previous_title: str | None = None) -> None:
        self.tabs.append((job, title))

    def place_tab(self, ref, job: str, family) -> None:
        self.placed.append((job, sorted(t.name for t in self.terminals.values() if family(t.name))))

    def preflight(self) -> list:
        self.preflights += 1
        return list(self.problems)

    def watch(self, labels: dict, on_change):
        self.watchers.append(on_change)
        backend = self

        class _Stop:
            def stop(self_inner):
                if on_change in backend.watchers:
                    backend.watchers.remove(on_change)
        return _Stop()
