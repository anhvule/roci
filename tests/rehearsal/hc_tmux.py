#!/usr/bin/env python3
"""A stand-in for `hc` on a private tmux server, for the rehearsal instance.

    python3 hc_tmux.py <tmux socket> <hc arguments>

`bin/start.sh`, `bin/stop.sh` and the restart service start, look up, end and remove their system
terminals through `hc`. Where there is no Herdr, this plays the five calls they make. A terminal
is one tmux session on the server `-L <tmux socket>`:

    get --json <name>      one JSON object: name, state (running | finished), labels, pid.
                           Exit 1 and no output when there is no such terminal.
    run [options] -- <argv>   start <argv> in a new terminal. Options: --name, --cwd, --label k=v
                           (repeat), --rm (the terminal goes when its program ends); --bg,
                           --no-parent and --no-notify are taken and mean nothing here.
    kill <name>            SIGTERM to the terminal's program. The finished terminal stays.
    wait <name> [--timeout <s>]   until the program has ended. Exit 1 when the time is up.
    rm <name>              remove a finished terminal. Exit 1 when its program still runs. With
                           the last terminal the tmux server ends; tmux leaves its socket file
                           behind, so that file is removed here.

Labels are kept as the tmux backend keeps them (the session option `@roci_labels`, JSON), so the
runner sees these terminals as it sees them under hc: labelled, with no `roci.job`.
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


def tmux(socket: str, *args):
    p = subprocess.run(["tmux", "-L", socket, "-f", "/dev/null", *args], capture_output=True,
                       text=True, stdin=subprocess.DEVNULL)
    return p.returncode, p.stdout, p.stderr


def info(socket: str, name: str):
    """`{name, state, labels, pid}`, or None when there is no such terminal."""
    if tmux(socket, "has-session", "-t", f"={name}")[0] != 0:
        return None
    rc, out, _ = tmux(socket, "display-message", "-p", "-t", f"={name}:",
                      SEP.join(("#{pane_dead}", "#{pane_pid}", "#{@roci_labels}")))
    if rc != 0:
        return None
    dead, pid, raw = (out.rstrip("\n").split(SEP, 2) + ["", ""])[:3]
    try:
        labels = json.loads(raw) if raw else {}
    except ValueError:
        labels = {}
    return {"name": name, "state": "finished" if dead.strip() == "1" else "running",
            "labels": labels if isinstance(labels, dict) else {},
            "pid": int(pid) if pid.strip().isdigit() else None}


def run(socket: str, args: list) -> int:
    name, cwd, labels, remove = None, None, {}, False
    i = 0
    while i < len(args) and args[i] != "--":
        a = args[i]
        if a in ("--name", "--cwd", "--label"):
            if i + 1 >= len(args):
                return fail(f"run: {a} needs a value")
            value = args[i + 1]
            i += 1
            if a == "--name":
                name = value
            elif a == "--cwd":
                cwd = value
            else:
                k, _, v = value.partition("=")
                labels[k] = v
        elif a == "--rm":
            remove = True
        elif a not in ("--bg", "--no-parent", "--no-notify"):
            return fail(f"run: unknown option {a}")
        i += 1
    argv = args[i + 1:]
    if not name or not argv:
        return fail("run: --name and a program after -- are needed")
    if info(socket, name) is not None:
        return fail(f"run: a terminal named {name} exists")
    # One tmux call: the options are set before the program can end. Several arguments after the
    # session options are run as they are, without a shell.
    cmd = ["new-session", "-d", "-s", name, "-x", "200", "-y", "50"]
    if cwd:
        cmd += ["-c", cwd]
    cmd += [*argv, ";", "set-option", "-t", f"={name}:", "@roci_labels",
            json.dumps(labels, sort_keys=True)]
    if not remove:
        cmd += [";", "set-option", "-t", f"={name}:", "remain-on-exit", "on"]
    rc, _, err = tmux(socket, *cmd)
    if rc != 0:
        return fail(f"run: {err.strip()}")
    return 0


def wait(socket: str, name: str, timeout: float) -> int:
    end = time.monotonic() + timeout
    while True:
        t = info(socket, name)
        if t is None or t["state"] == "finished":
            return 0
        if time.monotonic() >= end:
            return fail(f"wait: {name} still runs after {timeout:g} s")
        time.sleep(0.05)


def rm(socket: str, name: str) -> int:
    t = info(socket, name)
    if t is None:
        return fail(f"rm: no terminal named {name}")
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


def fail(message: str) -> int:
    print(f"hc (tmux stand-in): {message}", file=sys.stderr)
    return 1


def main(argv) -> int:
    if len(argv) < 3:
        return fail("usage: hc_tmux.py <tmux socket> <command> ...")
    socket, cmd, args = argv[1], argv[2], argv[3:]
    if cmd == "run":
        return run(socket, args)
    names = [a for a in args if not a.startswith("--")]
    if cmd == "get" and names:
        t = info(socket, names[0])
        if t is None:
            return 1
        print(json.dumps(t))
        return 0
    if cmd == "kill" and names:
        t = info(socket, names[0])
        if t is None:
            return fail(f"kill: no terminal named {names[0]}")
        if t["state"] != "finished" and t["pid"]:
            try:
                os.kill(t["pid"], signal.SIGTERM)
            except ProcessLookupError:
                pass
        return 0
    if cmd == "wait" and names:
        timeout = 60.0
        if "--timeout" in args:
            try:
                timeout = float(args[args.index("--timeout") + 1])
            except (IndexError, ValueError):
                return fail("wait: --timeout needs a number")
            names = [a for a in names if a != args[args.index("--timeout") + 1]]
        return wait(socket, names[0], timeout) if names else fail("wait: a name is needed")
    if cmd == "rm" and names:
        return rm(socket, names[0])
    return fail(f"unknown call: {' '.join(argv[2:])}")


if __name__ == "__main__":
    sys.exit(main(sys.argv))
