#!/usr/bin/env python3
"""Give a Herdr space a readable name in the window: `name_space.py <config> <space id> <name>`.

start.sh runs it for the `roci` space of roci-core and roci-runner-<m>. It is the same app-host
call the runner uses for job spaces (`HcBackend.group`: `herdr-app ls`, then `herdr-app do
space.rename`, over ssh when `[app_host] ssh` is set). The window makes a space only when it sees
the first terminal with that `herdr.space` label, so while the space is not there yet it tries
again every 2 s until ROCI_SPACE_WAIT_S seconds (default 20) have passed; one try more can follow
(each call has ssh's 5 s connect timeout and a 25 s cap). It stops at once when the window cannot be
reached or the rename fails. Naming never blocks or fails a start (start.sh runs this in the
background). Without an `[app_host]` table (no window configured) it does nothing.
"""

import os
import sys
import time

_CORE = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if _CORE not in sys.path:
    sys.path.insert(0, _CORE)

from roci.backends.hc import HcBackend  # noqa: E402
from roci.config import load_config  # noqa: E402


def main(argv) -> int:
    if len(argv) != 4:
        print("usage: name_space.py <config> <space id> <name>", file=sys.stderr)
        return 2
    cfg = load_config(argv[1])
    space, name = argv[2], argv[3]
    if not cfg.app_host:
        print(f"name_space: no [app_host] in the config; space {space} keeps the window's name")
        return 0
    logs = []
    backend = HcBackend(cfg.machine, app_host=cfg.app_host, log=logs.append)
    deadline = time.monotonic() + float(os.environ.get("ROCI_SPACE_WAIT_S", "20"))
    while True:
        if backend.group(space, name):
            return _say(cfg, f"space {space} is named {name!r}")
        hard = next((m for m in logs if "not reachable" in m or "rename failed" in m), None)
        if hard:
            return _say(cfg, f"space {space} not named ({hard}); the window keeps its own name")
        if time.monotonic() >= deadline:
            why = logs[-1] if logs else "the window has no such space yet"
            return _say(cfg, f"space {space} not named ({why}); the window keeps its own name")
        time.sleep(2)


def _say(cfg, text: str) -> int:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S')} name_space: {text}"
    print(line)
    try:
        logs = os.path.join(cfg.state_dir, "logs")
        os.makedirs(logs, exist_ok=True)
        with open(os.path.join(logs, "name-space.log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
