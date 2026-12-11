#!/usr/bin/env python3
"""Restart an instance that runs `roci serve` and `roci runner` straight in tmux, without hc.

    python3 core/bin/restart_tmux.py [--check]

restart.sh runs this when there is no `hc`. It finds the panes whose start command is
`... roci serve|runner --config <this instance's file>` and respawns them in place, so their
session names, command and environment stay. `--check` only says whether it can find them.
Env: ROCI_CONFIG, ROCI_MACHINE (as start.sh). Exit 1, with nothing touched, when a pane is missing:
a process typed into a shell, or started without `--config`, cannot be respawned.
"""

import os
import shlex
import subprocess
import sys
import time

BIN = os.path.dirname(os.path.realpath(__file__))
if BIN not in sys.path:
    sys.path.insert(0, BIN)

FORMAT = "#{pane_id}\t#{pane_start_path}\t#{pane_start_command}"
WAIT_S = 30


def _option(args: list, name: str):
    for i, a in enumerate(args):
        if a == name and i + 1 < len(args):
            return args[i + 1]
        if a.startswith(name + "="):
            return a[len(name) + 1:]
    return None


def _words(command: str) -> list:
    try:
        words = shlex.split(command)
        # tmux quotes a command that was given as one string
        return shlex.split(words[0]) if len(words) == 1 else words
    except ValueError:
        return []


def find_panes(listing: str, config: str, machine: str, is_home: bool) -> dict:
    """`{"serve": pane, "runner": pane}` for the roles found in `list-panes` output."""
    found = {}
    for line in listing.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        pane, cwd, command = parts
        words = _words(command)
        for i, w in enumerate(words[:-1]):
            role = words[i + 1]
            if os.path.basename(w) != "roci" or role not in ("serve", "runner"):
                continue
            args = words[i + 2:]
            path = _option(args, "--config")
            if not path or os.path.realpath(os.path.join(cwd, path)) != os.path.realpath(config):
                continue
            if role == "serve" and not is_home:
                continue
            other = _option(args, "--machine")
            if role == "runner" and (other != machine if other else not is_home):
                continue
            found[role] = pane
    return found


def _core_answers(url: str) -> bool:
    return subprocess.run([sys.executable, os.path.join(BIN, "roci"), "now"],
                          env={**os.environ, "ROCI_URL": url},
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def restart(values: dict, *, check: bool = False, run=subprocess.run, answers=_core_answers,
            sleep=time.sleep) -> int:
    is_home = values["ROCI_IS_HOME"] == "1"
    try:
        listing = run(["tmux", "list-panes", "-a", "-F", FORMAT], capture_output=True, text=True)
    except OSError as e:
        print(f"no hc, and tmux cannot run: {e}", file=sys.stderr)
        return 1
    panes = find_panes(listing.stdout or "", values["ROCI_CONFIG"], values["ROCI_MACHINE"], is_home)
    roles = ["serve", "runner"] if is_home else ["runner"]
    missing = [r for r in roles if r not in panes]
    if missing:
        print(f"no hc, and no tmux pane was started as `roci {'` or `roci '.join(missing)} "
              f"--config {values['ROCI_CONFIG']}`; nothing restarted", file=sys.stderr)
        return 1
    if check:
        return 0
    for role in roles:
        r = run(["tmux", "respawn-pane", "-k", "-t", panes[role]], capture_output=True, text=True)
        if r.returncode != 0:
            print(f"roci {role}: respawn failed: {(r.stderr or '').strip()}", file=sys.stderr)
            return 1
        print(f"roci {role}: restarted in tmux pane {panes[role]}", flush=True)
        if role == "serve":
            # the runner announces itself through the API at start
            for _ in range(WAIT_S * 2):
                sleep(0.5)
                if answers(values["ROCI_URL_LOCAL"]):
                    break
            else:
                print(f"the core does not answer after {WAIT_S} s", file=sys.stderr)
    return 0


def main(argv) -> int:
    import roci_env
    return restart(roci_env.values(), check="--check" in argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv))
