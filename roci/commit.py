"""Which commit a process was started from: the optional `commit` field of `core.started` and of
the `runner.online` a runner stores when it starts. `tests/live/instance_smoke.py` compares it with
the commit now in `core/`.
"""

from __future__ import annotations

import functools
import os
import subprocess

CORE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def head(core: str = CORE_DIR) -> str:
    """The commit checked out in the folder `core`, 12 digits (the secret scrub masks a full one).
    "" when the folder is not a git checkout of its own: a plain copy, or a copy inside its home's
    repo, whose HEAD says nothing about the core. Never raises."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        p = subprocess.run(["git", "-C", core, "rev-parse", "--show-toplevel", "--short=12", "HEAD"],
                           capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL, env=env)
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""
    lines = p.stdout.splitlines()
    if p.returncode != 0 or len(lines) != 2 or os.path.realpath(lines[0]) != os.path.realpath(core):
        return ""
    return lines[1].strip()


@functools.lru_cache(maxsize=1)
def at_start() -> str:
    """`head()` of this process's own core, read once: the checkout may move while it runs."""
    return head()
