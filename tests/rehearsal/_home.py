"""A rehearsal instance for a test: a throwaway home, the real scripts, two real processes.

    class MyTest(RehearsalCase):
        def test_it(self):
            home = Home(self)                    # builds the home; removed when the test ends
                                                 # (Home(cls) in setUpClass: when the class ends)
            home.start()                         # bin/start.sh
            home.wait_event("core.started")      # a stored event, read through the API
            home.events("job.started")           # the stored events of a type
            home.roci("now")                     # the real CLI, as the owner
            home.stub_screen("J-1")              # what the stub agent of a job shows
            goal = home.start_goal(["ask", "--text", "Ship it?"], ["wait"])   # a script for the stub
            home.record(goal)                    # what the stub agent of a goal wrote down
            with home.explained(): ...           # a failure in here shows the events and terminals
            home.stop()                          # bin/stop.sh
            home.leftovers()                     # what of the instance is still there

The home is one temp folder, and the instance reads and writes nothing outside it:

    core/            a copy of this checkout's bin/, roci/ and packs/
    instance/        <name>.toml: the tmux backend, and the hc backend on hc_tmux.py; no Telegram
                     user (the console bot); the fake agent
    packs/rehearsal  a copy of tests/rehearsal/pack
    bin/             python3 (the interpreter that runs the tests), roci, hc (hc_tmux.py),
                     stub-agent, fake-agent; first on the instance's PATH
    rehearsal/       the three scripts those wrappers run
    scripts/         what the stub agents follow, and the records they write
    state/           the state dir: database, logs, results
    user/            the instance's HOME
    tmp/             the instance's TMPDIR
    tmux-<uid>/      the private tmux server's socket (TMUX_TMPDIR is the home)

The instance's environment is built here from nothing, so a `ROCI_CONFIG`, `ROCI_MACHINE`, `HC`,
`TMUX` or proxy of the person who runs the tests never reaches it. Only `TZ` is passed on, so the
instance and the test that reads its logs are in one time zone. Each home has its own instance
name, port and tmux socket, so two rehearsals can run side by side.

When the test ends, however it ends, `close()` stops the tmux server, ends every process that
names the home and removes the folder.
"""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from unittest import mock

from roci.cli.client import Client, ClientError

REHEARSAL = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.dirname(os.path.dirname(REHEARSAL))
TMUX = shutil.which("tmux")
NO_TMUX = "tmux is not installed: a rehearsal instance runs its terminals on a private tmux server"
MACHINE = "rehearsal"
TIMEOUT_S = 20
SOCKET_PATH_MAX = 100       # a unix socket path holds 104 bytes on macOS, 108 on Linux
_SEP = "|"                  # tmux prints a tab in a format as `_`


def free_port() -> int:
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


def running() -> dict:
    """`{(pid, start time): command line}` of every running process on this machine. The start
    time tells a process from a later one that was given the same pid."""
    p = subprocess.run(["ps", "-ewwo", "pid=,stat=,lstart=,args="], capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, timeout=15, env={**os.environ, "LC_ALL": "C"})
    out = {}
    for line in p.stdout.splitlines():
        # pid, state, "Mon Dec 28 23:07:02 2026", command line
        parts = line.split(None, 7)
        if len(parts) == 8 and not parts[1].startswith("Z"):
            out[(int(parts[0]), " ".join(parts[2:7]))] = parts[7].strip()
    return out


@unittest.skipUnless(TMUX, NO_TMUX)
class RehearsalCase(unittest.TestCase):
    """Tests on a rehearsal instance. While they run, the Roci env of the person who runs the
    tests holds values that would break a start if they reached the instance."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        theirs = mock.patch.dict(os.environ, {
            "ROCI_CONFIG": "/nowhere/instance/theirs.toml", "ROCI_MACHINE": "elsewhere",
            "HC": "/nowhere/hc", "ROCI_URL": "http://127.0.0.1:1"})
        theirs.start()
        cls.addClassCleanup(theirs.stop)


class Home:
    def __init__(self, test):
        """`test`: the test that owns the home, or its class when the tests of a class share one
        (from `setUpClass`). The home is removed when that test, or that class, ends."""
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="roci-reh-"))
        (test.addClassCleanup if isinstance(test, type) else test.addCleanup)(self.close)
        self.name = "reh" + uuid.uuid4().hex[:6]
        self.machine = MACHINE
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.core = os.path.join(self.root, "core")
        self.bin = os.path.join(self.root, "bin")
        self.state = os.path.join(self.root, "state")
        self.tmp = os.path.join(self.root, "tmp")
        self.config = os.path.join(self.root, "instance", f"{self.name}.toml")
        self.socket = self.name
        self.socket_path = os.path.join(self.root, f"tmux-{os.getuid()}", self.socket)
        self.core_terminal = f"{self.name}-core"
        self.runner_terminal = f"{self.name}-runner-{self.machine}"
        self.client = Client(self.url, timeout=5)
        self.scripts: dict = {}     # goal -> the script its stub agent follows
        self.seen: set = set()      # (pid, start time) of every process of the instance seen so far
        self._closed = False
        if len(self.socket_path.encode()) > SOCKET_PATH_MAX:
            raise AssertionError(f"the temp folder is too deep for a tmux socket: {self.socket_path}")
        self._build()

    # --- the folder ----------------------------------------------------------------------

    def _build(self) -> None:
        for part in ("bin", "roci", "packs"):
            # no __pycache__: another test run may be writing one while it is copied
            shutil.copytree(os.path.join(CORE, part), os.path.join(self.core, part),
                            ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(os.path.join(REHEARSAL, "pack"), os.path.join(self.root, "packs", "rehearsal"))
        scripts = os.path.join(self.root, "rehearsal")
        os.makedirs(scripts)
        for f in ("hc_tmux.py", "stub_agent.py", "fake_agent.py"):
            shutil.copy(os.path.join(REHEARSAL, f), scripts)
        for d in (self.bin, self.tmp, os.path.join(self.root, "user"), os.path.join(self.root, "scripts"),
                  os.path.dirname(self.config)):
            os.makedirs(d)
        self._wrapper("python3")
        self._wrapper("roci", os.path.join(self.core, "bin", "roci"))
        self._wrapper("hc", os.path.join(scripts, "hc_tmux.py"), self.socket)
        self._wrapper("stub-agent", os.path.join(scripts, "stub_agent.py"))
        self._wrapper("fake-agent", os.path.join(scripts, "fake_agent.py"))
        with open(self.config, "w", encoding="utf-8") as f:
            f.write(self.config_text())

    def _wrapper(self, name: str, *argv: str) -> None:
        path = os.path.join(self.bin, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(f'#!/bin/sh\nexec {shlex.join([sys.executable, *argv])} "$@"\n')
        os.chmod(path, 0o755)

    def config_text(self) -> str:
        """The instance config. No `[telegram] user_id`: the console bot. No headless backend: the
        core pack's one-shot workers have no runner here. The home has none of the agents that pack
        ships (`agents_off`), so its workers that need one (the daily brief, the live check with real
        agents) are not live, and neither the runner nor `roci doctor` looks for an agent CLI."""
        q = json.dumps
        return "\n".join([
            f"machine = {q(self.machine)}",
            'state_dir = "../state"',
            "", "[instance]", f"name = {q(self.name)}",
            "", "[api]", f"port = {self.port}",
            "", "[packs]", 'paths = ["../core/packs/core", "../packs/rehearsal"]',
            'agents_off = ["claude", "codex", "agy"]',
            "", "[runner]", 'backends = ["tmux", "hc"]', "tick_s = 1", "wake_min_s = 0.2",
            "keep_awake = false",
            "", "[runner.tmux]", f"socket = {q(self.socket)}",
            "", "[effects]", 'live = ["telegram.send"]',
            "", "[agents]", f"claude_bin = {q(os.path.join(self.bin, 'fake-agent'))}",
            "", "[restart]", f"hc = {q(os.path.join(self.bin, 'hc'))}", "check_s = 0.2",
            ""])

    def env(self) -> dict:
        """The whole environment of everything the home runs. Only `TZ` is taken from the person's."""
        zone = {"TZ": os.environ["TZ"]} if "TZ" in os.environ else {}
        return {**zone,
                "PATH": os.pathsep.join([self.bin, os.path.dirname(TMUX or "/usr/bin/tmux"),
                                         "/usr/bin", "/bin"]),
                "HOME": os.path.join(self.root, "user"), "TMPDIR": self.tmp,
                "TMUX_TMPDIR": self.root, "HC": os.path.join(self.bin, "hc"),
                "ROCI_CONFIG": self.config}

    # --- the scripts and the CLI ---------------------------------------------------------

    def run(self, argv: list, timeout: float = 60, **env) -> subprocess.CompletedProcess:
        cwd = self.root if os.path.isdir(self.root) else "/"        # "/" once the home is removed
        return subprocess.run(argv, env={**self.env(), **env}, cwd=cwd, capture_output=True,
                              text=True, stdin=subprocess.DEVNULL, timeout=timeout)

    def script(self, name: str) -> subprocess.CompletedProcess:
        """Run `core/bin/<name>` as a home's owner does."""
        return self.run(["/bin/sh", os.path.join(self.core, "bin", name)])

    def start(self) -> subprocess.CompletedProcess:
        """`bin/start.sh`. Fails the test, with what the instance shows, when it exits non-zero."""
        p = self.script("start.sh")
        self.processes()
        if p.returncode != 0:
            raise AssertionError(f"start.sh exited {p.returncode}:\n{p.stdout}{p.stderr}\n{self.report()}")
        return p

    def stop(self) -> subprocess.CompletedProcess:
        """`bin/stop.sh`. Fails the test when it exits non-zero."""
        self.processes()
        p = self.script("stop.sh")
        if p.returncode != 0:
            raise AssertionError(f"stop.sh exited {p.returncode}:\n{p.stdout}{p.stderr}\n{self.report()}")
        return p

    def roci(self, *args: str) -> subprocess.CompletedProcess:
        """The real `roci` CLI, as the owner: no job env."""
        return self.run([os.path.join(self.bin, "roci"), *args], ROCI_URL=self.url)

    def start_goal(self, *steps: list, kind: str = "rehearsal", title: str = "A rehearsal",
                   **inputs) -> str:
        """Start a goal of the rehearsal pack as the owner (`POST /v1/goals`); returns its id. Its
        stub agent follows `steps` (`stub_agent.py`)."""
        script = os.path.join(self.root, "scripts", f"{len(self.scripts) + 1}.json")
        with open(script, "w", encoding="utf-8") as f:
            json.dump(steps, f)
        goal = self.client.post("/v1/goals", {"kind": kind, "title": title,
                                              "inputs": {"script": script, **inputs}})["goal"]
        self.scripts[goal] = script
        return goal

    # --- what the instance stored --------------------------------------------------------

    def events(self, type: str | None = None, after: int = 0, **query) -> list:
        """Stored events with seq above `after`, oldest first, through `GET /v1/events`."""
        out = []
        while True:
            page = self.client.get("/v1/events", type=type, after=after, limit=1000, **query)["events"]
            out += page
            if len(page) < 1000:
                return out
            after = page[-1]["seq"]

    def wait_event(self, type: str, where=None, *, after: int = 0, timeout: float = TIMEOUT_S) -> dict:
        """The first stored event of `type` (with seq above `after`) that `where(event)` accepts.
        Fails the test, with the last events and the terminals, when none comes in time."""
        def find():
            try:
                found = self.events(type, after)
            except ClientError:         # the core is not up yet, or is restarting
                return None
            return next((e for e in found if where is None or where(e)), None)
        return self.until(find, f"a stored {type} event", timeout)

    def until(self, fn, what: str, timeout: float = TIMEOUT_S):
        """Poll `fn` until it returns something true, and return that."""
        end = time.monotonic() + timeout
        while True:
            v = fn()
            if v:
                return v
            if time.monotonic() >= end:
                raise AssertionError(f"timed out after {timeout:g} s waiting for {what}\n{self.report()}")
            time.sleep(0.05)

    # --- terminals -----------------------------------------------------------------------

    def tmux(self, *args: str) -> subprocess.CompletedProcess:
        return self.run(["tmux", "-L", self.socket, "-f", "/dev/null", *args], timeout=15)

    def terminals(self) -> dict:
        """`{name: {state, pid, labels}}` of every terminal on the private tmux server: the two
        system terminals and the workers' sessions. Empty when the server does not run."""
        p = self.tmux("list-panes", "-a", "-F", _SEP.join(
            ("#{session_name}", "#{pane_dead}", "#{pane_pid}", "#{@roci_labels}")))
        out = {}
        for line in p.stdout.splitlines() if p.returncode == 0 else []:
            name, dead, pid, raw = (line.split(_SEP, 3) + ["", "", ""])[:4]
            try:
                labels = json.loads(raw) if raw else {}
            except ValueError:
                labels = {}
            out[name] = {"state": "finished" if dead == "1" else "running",
                         "pid": int(pid) if pid.isdigit() else None, "labels": labels}
        return out

    def screen(self, name: str, lines: int = 200) -> str:
        """What the terminal `name` shows, with up to `lines` lines of its history."""
        p = self.tmux("capture-pane", "-p", "-t", f"={name}:", "-S", f"-{int(lines)}")
        return p.stdout.rstrip() if p.returncode == 0 else ""

    def job_terminal(self, job: str) -> str | None:
        """The name of the terminal the runner started for `job` (its `roci.job` label)."""
        return next((n for n, t in self.terminals().items() if t["labels"].get("roci.job") == job),
                    None)

    def stub_screen(self, job: str) -> str:
        """What the stub agent of `job` shows; empty while it has no terminal."""
        name = self.job_terminal(job)
        return self.screen(name) if name else ""

    # --- what the stub agent wrote down ----------------------------------------------------

    def record(self, goal: str) -> list:
        """The lines the stub agent of `goal` wrote down so far (`stub_agent.py`)."""
        try:
            with open(self.scripts[goal] + ".record", encoding="utf-8") as f:
                return f.read().splitlines()
        except FileNotFoundError:
            return []

    def wait_record(self, goal: str, line: str) -> None:
        """Until the stub agent of `goal` wrote down `line`."""
        self.until(lambda: line in self.record(goal), f"the stub agent's line {line!r}")

    def whole_record(self, goal: str, job: str) -> list:
        """The record of a stub agent at rest, with everything that reached its terminal up to now:
        a mark is typed after it (straight into tmux, not through Roci), and what was typed before
        the mark is read before it."""
        mark = f"mark {uuid.uuid4().hex[:8]}"
        pane = f"={self.job_terminal(job)}:"
        self.tmux("send-keys", "-t", pane, "-l", mark)
        self.tmux("send-keys", "-t", pane, "Enter")
        self.wait_record(goal, f"typed {mark}")
        return [x for x in self.record(goal) if not x.startswith("typed mark ")]

    def runner_pass(self) -> None:
        """Until the runner made a whole pass that began after this call, so that what it would do
        again on a later pass is done. Seen by two goals, one after the other: a pass leases and
        starts jobs first and looks at the finished ones last, so the pass that started the first
        goal's job is over once a later one started the second's."""
        for n in (1, 2):
            goal = self.start_goal(["result", "--ok", "--summary", "a runner pass"], title=f"Runner pass {n}")
            self.wait_event("job.started", lambda e: e["goal"] == goal)

    # --- processes and what is left ------------------------------------------------------

    def _processes(self) -> dict:
        """The part of `running()` that is this instance: what names the home, or was seen to."""
        panes = {t["pid"] for t in self.terminals().values()}
        now = running()
        self.seen.update(k for k, args in now.items()
                         if k[0] != os.getpid() and (self.root in args or k[0] in panes))
        return {k: args for k, args in now.items() if k in self.seen}

    def processes(self) -> dict:
        """`{pid: command line}` of every running process of the instance: the two system
        processes, the tmux server, the workers' programs and anything they started."""
        return {pid: args for (pid, _), args in self._processes().items()}

    def leftovers(self) -> list:
        """What of the instance is still there, one line each: processes, tmux sessions, the tmux
        socket, and files in its temp folder or of its job env. Empty after a clean stop."""
        out = [f"process {pid}: {args}" for pid, args in sorted(self.processes().items())]
        out += [f"tmux session {name} ({t['state']})" for name, t in sorted(self.terminals().items())]
        if os.path.exists(self.socket_path):
            out.append(f"tmux socket {self.socket_path}")
        for folder in (self.tmp, os.path.join(self.state, "run")):
            if os.path.isdir(folder):
                out += [f"temp file {os.path.join(folder, f)}" for f in sorted(os.listdir(folder))]
        return out

    def wait_gone(self, timeout: float = 5) -> list:
        """`leftovers()` once it is empty, or what is still there when the time is up. A helper
        that `start.sh` leaves in the background (it names the space) needs a moment to end."""
        end = time.monotonic() + timeout
        while True:
            left = self.leftovers()
            if not left or time.monotonic() >= end:
                return left
            time.sleep(0.05)

    @contextlib.contextmanager
    def explained(self):
        """A failure in the block also shows the last events and the terminals (`report`)."""
        try:
            yield
        except Exception as e:
            if "last events:" in str(e):        # a wait that timed out has said it
                raise
            raise AssertionError(f"{type(e).__name__}: {e}\n{self.report()}") from e

    def report(self) -> str:
        """The last events, each terminal's screen and the ends of the logs, for a failure message."""
        parts = []
        try:
            evs = self.client.get("/v1/events", order="desc", limit=30)["events"][::-1]
            parts.append("last events:\n" + "\n".join(
                f"  {e.get('seq')} {e.get('type')} {json.dumps(e.get('body'))[:200]}" for e in evs))
        except (ClientError, OSError, ValueError) as e:
            parts.append(f"events: the API does not answer: {e}")
        try:
            for name, t in sorted(self.terminals().items()):
                parts.append(f"terminal {name} ({t['state']}):\n{self.screen(name, 40)}")
        except (OSError, subprocess.SubprocessError) as e:
            parts.append(f"terminals: {e}")
        logs = os.path.join(self.state, "logs")
        for f in sorted(os.listdir(logs)) if os.path.isdir(logs) else []:
            try:
                with open(os.path.join(logs, f), encoding="utf-8", errors="replace") as fh:
                    parts.append(f"log {f}:\n" + "".join(fh.readlines()[-20:]).rstrip())
            except OSError:
                pass
        return "\n".join(parts)

    def close(self) -> None:
        """End everything the instance started and remove the home. Safe to call twice, and at
        any point of a test: it does not need `stop.sh` to work."""
        if self._closed:
            return
        self._closed = True
        try:
            self._processes()
            self.tmux("kill-server")
            for sig in (signal.SIGTERM, signal.SIGKILL):
                for pid, _ in self._processes():
                    try:
                        os.kill(pid, sig)
                    except (ProcessLookupError, PermissionError):
                        pass
                end = time.monotonic() + 5
                while self._processes() and time.monotonic() < end:
                    time.sleep(0.05)
        finally:
            shutil.rmtree(self.root, ignore_errors=True)
