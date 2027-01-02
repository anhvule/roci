"""Open session: what a terminal window on the owner's Mac can show of a goal, and opening it.

`find(goal, jobs, sessions, registry, ...) -> View` is pure. It takes the goal's newest session that
can be shown:

- `attach`: a tmux session that is still there. The command attaches to it.
- `resume`: an ended session with an agent session id, on an agent that resumes by id. The command
  resumes that conversation in the session's folder, with none of the worker's own arguments (no model,
  no permission mode): in the window it is the owner's session. Works on a done goal too.
- `place`: Roci shows it elsewhere (Herdr), or would open it there: `POST /v1/goals/{id}/open` as before.
- `none`: nothing to open; `text` says why. A job that is at work headless counts here: a second agent
  on the same conversation would get in its way.

`open_window(command, path)` runs a command in a new Terminal window: a script file handed to `open -a
Terminal`, which needs no Automation permission (AppleScript would). Off unless the instance config
says `[board] open_terminal = true`.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass

from .model import GOAL_FINAL, JOB_ACTIVE
from .talk import GONE, unused_fresh

OPEN_TIMEOUT_S = 10
_SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")


@dataclass
class View:
    how: str                        # attach | resume | place | none
    text: str
    command: str | None = None      # attach / resume: one shell line
    job: str | None = None
    session: str | None = None
    machine: str | None = None
    terminal: str | None = None     # attach: the tmux session's name


def _ended(s: dict) -> bool:
    return bool(s.get("closed")) or s.get("status") in GONE


def _resume(s: dict, job: dict, registry) -> View | None:
    from .runner import naming
    sid, cwd = s.get("agent_session"), s.get("cwd")
    agent = registry.agent(s.get("agent_host")) if registry is not None and s.get("agent_host") else None
    if not isinstance(sid, str) or not _SESSION_ID.fullmatch(sid) or not naming.resumable(agent, sid) \
            or unused_fresh(s, job):
        return None
    line = shlex.join(naming.agent_argv(agent, [], resume_id=sid))
    if cwd:
        line = f"cd {shlex.quote(cwd)} && {line}"
    return View("resume", f"Resumes the {agent.shown} conversation of {job['id']}.", line, job["id"], s["id"],
                s.get("machine") or job.get("machine"))


def find(goal: dict, jobs: list, sessions: list, registry=None, *, tmux_bin: str = "tmux",
         tmux_socket: str = "roci", herdr: bool = False, missing=()) -> View:
    """`jobs` and `sessions` in id order, as `engine.talk.gather` gives them. `herdr`: this instance runs
    sessions in Herdr. `missing`: ids of sessions whose terminal was looked for and is not there. Pure."""
    work = {j["id"]: j for j in jobs if j.get("mode") != "cleanup"}
    rows = [s for s in reversed(sessions) if s.get("job") in work]
    active = [j for j in work.values() if j.get("state") in JOB_ACTIVE]
    if active:
        rows = [s for s in rows if work[s["job"]] in active]
    for s in rows:
        job = work[s["job"]]
        backend = s.get("backend") or "hc"
        if backend != "headless" and not _ended(s) and s["id"] not in missing:
            at = {"job": job["id"], "session": s["id"], "machine": s.get("machine") or job.get("machine")}
            name = s.get("terminal_name")
            if backend == "tmux" and name:
                return View("attach", f"Attaches to the tmux session of {job['id']}.",
                            shlex.join([tmux_bin, "-L", tmux_socket, "attach-session", "-t", f"={name}"]),
                            terminal=name, **at)
            return View("place", "Roci shows where the session is.", **at)
        if not active:
            view = _resume(s, job, registry)
            if view is not None:
                # an unfinished goal of a Herdr instance is resumed in Herdr, where the runner keeps it
                return View("place", "Roci opens the session in Herdr.") \
                    if herdr and goal.get("state") not in GOAL_FINAL else view
    if active:
        j = active[-1]
        if any(s["job"] == j["id"] and s.get("backend") == "headless" and not _ended(s) for s in rows):
            return View("none", f"{j['id']} is at work without a terminal (headless). You can open its conversation "
                                "when it has ended.", job=j["id"])
        return View("none", f"{j['id']} has no terminal open now.", job=j["id"])
    if herdr and goal.get("state") not in GOAL_FINAL:
        return View("place", "Roci opens the session in Herdr.")
    return View("none", "Nothing to open: no terminal is left, and no agent conversation was saved that can be resumed.")


def tmux_has(tmux_bin: str, socket: str, name: str, run=subprocess.run) -> bool:
    try:
        return run([tmux_bin, "-L", socket, "has-session", "-t", f"={name}"], capture_output=True,
                   stdin=subprocess.DEVNULL, timeout=OPEN_TIMEOUT_S).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def supported(platform: str | None = None) -> bool:
    return (platform or sys.platform) == "darwin"


def open_window(command: str, path: str, run=subprocess.run) -> str | None:
    """Run `command` in a new Terminal window, through the script `path` (written here; it removes itself when it
    starts). None when it opened, else why not."""
    tmp = path + ".new"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o700)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(f"#!/bin/sh\nrm -f {shlex.quote(path)}\n{command}\n")
        os.replace(tmp, path)
        p = run(["/usr/bin/open", "-a", "Terminal", path], capture_output=True, text=True,
                stdin=subprocess.DEVNULL, timeout=OPEN_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as e:
        return f"{type(e).__name__}: {e}"[:200]
    return None if p.returncode == 0 else ((p.stderr or "").strip()[:200] or f"open exited {p.returncode}")
