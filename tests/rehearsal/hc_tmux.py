#!/usr/bin/env python3
"""A stand-in for `hc` on a private tmux server, for the rehearsal instance.

    python3 hc_tmux.py <tmux socket> <hc arguments>

`bin/start.sh`, `bin/stop.sh` and the restart service start, look up, end and remove their system
terminals through `hc`; the runner's hc backend (`roci/backends/hc.py`) and the key press route of
the API drive a worker's terminal through it. Where there is no Herdr, this plays the calls they
make. A terminal is one tmux session on the server `-L <tmux socket>`; its address is its name:

    get <name>             one JSON object: name, address, state (running | finished), labels, pid,
                           turn, and `status: {state}` once its program has reported one.
    ls [--label k=v]       `{"terminals": [...]}`: every terminal with these labels, as `get` gives it.
    run [options] -- <argv>   start <argv> in a new terminal. Options: --name, --cwd, --label k=v
                           (repeat), --rm (the terminal goes when its program ends); --bg, --keep,
                           --no-parent and --no-notify are taken and mean nothing here.
    send [--if <status>] -- <name> <text>   type the text and press Enter. With --if, nothing is
                           typed unless that is the terminal's status.
    keys <name> <key>...   press keys: enter, esc, ctrl+c, else a character as it is.
    read [--lines <n>] <name>   the screen with n lines of history; 0: all of it.
    kill <name>            SIGTERM to the terminal's program. The finished terminal stays.
    wait <name> [--timeout <s>]   until the program has ended. Exit 1 when the time is up.
    rm <name>              remove a finished terminal. Exit 1 when its program still runs. With
                           the last terminal the tmux server ends; tmux leaves its socket file
                           behind, so that file is removed here.
    exec -- <argv>         run <argv> here (the runner reads the environment with it).
    events                 the change feed: it stays open and says nothing, so the runner works on
                           its tick.
    report <status>        no call of `hc`: what an agent's hooks tell the real one. The stub agent
                           says in its own terminal: working, idle or blocked. A turn is counted
                           each time it comes to rest.

`--json` is taken everywhere. A call that fails exits 1 with `{"error": {"kind", "message"}}` on
stderr. Labels are kept as the tmux backend keeps them (the session option `@roci_labels`, JSON),
so that backend sees these terminals as it sees them under hc: labelled.
Standard library only. It reads and writes nothing but that tmux server.
"""

import json
import os
import signal
import socket as sockets
import subprocess
import sys
import time

SEP = "|"       # tmux prints a tab in a format as `_`
KEYS = {"enter": "Enter", "esc": "Escape", "ctrl+c": "C-c"}
STATUSES = ("working", "idle", "blocked")
FIELDS = SEP.join(("#{session_name}", "#{pane_dead}", "#{pane_pid}", "#{@hc_status}", "#{@hc_turn}",
                   "#{@roci_labels}"))


def tmux(socket: str, *args):
    p = subprocess.run(["tmux", "-L", socket, "-f", "/dev/null", *args], capture_output=True,
                       text=True, stdin=subprocess.DEVNULL)
    return p.returncode, p.stdout, p.stderr


def parse(line: str) -> dict:
    """One line of `FIELDS` as the object `get` prints."""
    name, dead, pid, status, turn, raw = (line.rstrip("\n").split(SEP, 5) + [""] * 5)[:6]
    try:
        labels = json.loads(raw) if raw else {}
    except ValueError:
        labels = {}
    t = {"name": name, "address": name, "state": "finished" if dead == "1" else "running",
         "labels": labels if isinstance(labels, dict) else {},
         "pid": int(pid) if pid.isdigit() else None, "turn": int(turn) if turn.isdigit() else 0}
    if status:
        t["status"] = {"state": status}
    return t


def info(socket: str, name: str):
    """The terminal `name`, or None when there is no such terminal."""
    if tmux(socket, "has-session", "-t", f"={name}")[0] != 0:
        return None
    rc, out, _ = tmux(socket, "display-message", "-p", "-t", f"={name}:", FIELDS)
    return parse(out) if rc == 0 else None


def status_of(t: dict) -> str:
    return (t.get("status") or {}).get("state") or ""


def ls(socket: str, labels: dict) -> list:
    rc, out, _ = tmux(socket, "list-panes", "-a", "-F", FIELDS)
    rows = [parse(line) for line in out.splitlines()] if rc == 0 else []
    return [t for t in rows if all(t["labels"].get(k) == v for k, v in labels.items())]


def options(args: list, valued: tuple, flags: tuple = ()):
    """`(options, rest)` of a call: `rest` is what follows `--`, or the first word that is no
    option and all after it. A value option gives the list of its values. An unknown one raises
    ValueError."""
    got: dict = {}
    i = 0
    while i < len(args) and args[i].startswith("--"):
        a = args[i]
        i += 1
        if a == "--":
            break
        if a in valued:
            if i >= len(args):
                raise ValueError(f"{a} needs a value")
            got.setdefault(a, []).append(args[i])
            i += 1
        elif a in flags or a == "--json":
            got[a] = True
        else:
            raise ValueError(f"unknown option {a}")
    return got, args[i:]


def label_map(values: list) -> dict:
    return {k: v for k, _, v in (x.partition("=") for x in values)}


def run(socket: str, args: list) -> int:
    got, argv = options(args, ("--name", "--cwd", "--label"),
                        ("--rm", "--bg", "--keep", "--no-parent", "--no-notify"))
    name = got.get("--name", [""])[-1]
    if not name or not argv:
        return fail("run: --name and a program after -- are needed")
    if info(socket, name) is not None:
        return fail(f"run: a terminal named {name} exists", "name_taken")
    # One tmux call: the options are set before the program can end. Several arguments after the
    # session options are run as they are, without a shell.
    cmd = ["new-session", "-d", "-s", name, "-x", "200", "-y", "50"]
    if "--cwd" in got:
        cmd += ["-c", got["--cwd"][-1]]
    cmd += [*argv, ";", "set-option", "-t", f"={name}:", "@roci_labels",
            json.dumps(label_map(got.get("--label", [])), sort_keys=True)]
    if "--rm" not in got:
        cmd += [";", "set-option", "-t", f"={name}:", "remain-on-exit", "on"]
    rc, _, err = tmux(socket, *cmd)
    if rc != 0:
        return fail(f"run: {err.strip()}")
    if "--json" in got:
        print(json.dumps({"name": name, "address": name}))
    return 0


def send(socket: str, args: list) -> int:
    got, rest = options(args, ("--if",))
    if len(rest) != 2:
        return fail("send: a name and a text are needed")
    name, text = rest
    t = running(socket, name)
    if t is None:
        return missing(name)
    want = got.get("--if", [None])[-1]
    if want and status_of(t) != want:
        return fail(f"send: {name} is {status_of(t) or 'silent'}, not {want}", "status_mismatch")
    for more in (("-l", "--", text), ("Enter",)):
        rc, _, err = tmux(socket, "send-keys", "-t", f"={name}:", *more)
        if rc != 0:
            return fail(f"send: {err.strip()}")
    print(json.dumps({"turn": t["turn"]}))
    return 0


def keys(socket: str, args: list) -> int:
    _, rest = options(args, ())
    if len(rest) < 2:
        return fail("keys: a name and a key are needed")
    name = rest[0]
    if running(socket, name) is None:
        return missing(name)
    for k in rest[1:]:
        press = (KEYS[k],) if k in KEYS else ("-l", "--", k)
        rc, _, err = tmux(socket, "send-keys", "-t", f"={name}:", *press)
        if rc != 0:
            return fail(f"keys: {err.strip()}")
    print("{}")
    return 0


def read(socket: str, args: list) -> int:
    got, rest = options(args, ("--lines",))
    if len(rest) != 1:
        return fail("read: a name is needed")
    lines = int(got.get("--lines", ["0"])[-1])
    rc, out, _ = tmux(socket, "capture-pane", "-p", "-t", f"={rest[0]}:", "-S",
                      f"-{lines}" if lines else "-")
    if rc != 0:
        return missing(rest[0])
    sys.stdout.write(out)
    return 0


def report(socket: str, args: list) -> int:
    pane = os.environ.get("TMUX_PANE")
    if not pane or len(args) != 1 or args[0] not in STATUSES:
        return fail(f"report: one of {', '.join(STATUSES)}, inside a terminal")
    rc, out, _ = tmux(socket, "display-message", "-p", "-t", pane, FIELDS)
    if rc != 0:
        return fail("report: this terminal is not on the server")
    t = parse(out)
    turn = t["turn"] + (args[0] == "idle" and status_of(t) != "idle")
    # one tmux call: a turn and its status are never seen apart
    rc, _, err = tmux(socket, "set-option", "-t", pane, "@hc_turn", str(turn), ";",
                      "set-option", "-t", pane, "@hc_status", args[0])
    return 0 if rc == 0 else fail(f"report: {err.strip()}")


def running(socket: str, name: str):
    t = info(socket, name)
    return t if t is not None and t["state"] == "running" else None


def wait(socket: str, args: list) -> int:
    if not args:
        return fail("wait: a name is needed")
    got, _ = options(args[1:], ("--timeout",))
    timeout = float(got.get("--timeout", ["60"])[-1])
    end = time.monotonic() + timeout
    while running(socket, args[0]) is not None:
        if time.monotonic() >= end:
            return fail(f"wait: {args[0]} still runs after {timeout:g} s", "timeout")
        time.sleep(0.05)
    return 0


def kill(socket: str, name: str) -> int:
    t = info(socket, name)
    if t is None:
        return missing(name)
    if t["state"] != "finished" and t["pid"]:
        try:
            os.kill(t["pid"], signal.SIGTERM)
        except ProcessLookupError:
            pass
    return 0


def rm(socket: str, name: str) -> int:
    t = info(socket, name)
    if t is None:
        return missing(name)
    if t["state"] != "finished":
        return fail(f"rm: {name} still runs")
    path = tmux(socket, "display-message", "-p", "#{socket_path}")[1].strip()
    tmux(socket, "kill-session", "-t", f"={name}")
    if path and not tmux(socket, "list-sessions")[1].strip():
        drop_socket(path)
    return 0


def listening(path: str) -> bool:
    s = sockets.socket(sockets.AF_UNIX)
    try:
        s.connect(path)
        return True
    except OSError:
        return False
    finally:
        s.close()


def drop_socket(path: str, wait_s: float = 5.0) -> None:
    """Remove the socket file of a server that has no session left, once nothing listens on it."""
    end = time.monotonic() + wait_s
    while listening(path):
        if time.monotonic() >= end:
            return
        time.sleep(0.02)
    try:
        os.unlink(path)
    except OSError:
        pass


def events() -> int:
    """Until the runner ends it, or is gone itself."""
    parent = os.getppid()
    while os.getppid() == parent:
        time.sleep(0.5)
    return 0


def fail(message: str, kind: str = "error") -> int:
    print(json.dumps({"error": {"kind": kind, "message": f"hc (tmux stand-in): {message}"}}),
          file=sys.stderr)
    return 1


def missing(name: str) -> int:
    return fail(f"no running terminal named {name}", "not_found")


def call(socket: str, cmd: str, args: list) -> int:
    if cmd in ("run", "send", "keys", "read", "report"):
        return {"run": run, "send": send, "keys": keys, "read": read, "report": report}[cmd](socket, args)
    if cmd == "events":
        return events()
    if cmd == "ls":
        got, _ = options(args, ("--label",), ("--all",))
        print(json.dumps({"terminals": ls(socket, label_map(got.get("--label", [])))}))
        return 0
    if cmd == "exec":
        argv = options(args, ())[1]
        return subprocess.run(argv, stdin=subprocess.DEVNULL).returncode if argv else fail("exec: no program")
    args = [a for a in args if a != "--json"]
    if cmd == "wait":
        return wait(socket, args)
    if cmd not in ("get", "kill", "rm") or len(args) != 1:
        return fail(f"unknown call: {cmd} {' '.join(args)}")
    if cmd != "get":
        return (kill if cmd == "kill" else rm)(socket, args[0])
    t = info(socket, args[0])
    if t is None:
        return missing(args[0])
    print(json.dumps(t))
    return 0


def main(argv) -> int:
    if len(argv) < 3:
        return fail("usage: hc_tmux.py <tmux socket> <command> ...")
    try:
        return call(argv[1], argv[2], argv[3:])
    except (ValueError, OSError) as e:
        return fail(f"{argv[2]}: {e}")


if __name__ == "__main__":
    sys.exit(main(sys.argv))
