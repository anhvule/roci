#!/usr/bin/env python3
"""Print this machine's Roci instance as shell assignments, for start.sh / stop.sh / restart.sh:

    eval "$(python3 core/bin/roci_env.py [--config <file>])"

Sets ROCI_CONFIG (the resolved file: --config, else ROCI_CONFIG, else the machine-local selector
~/.config/roci/instance, else instance/roci.toml), ROCI_MACHINE (this machine: env ROCI_MACHINE,
else `machine` in the file, which is the home machine where the core runs), ROCI_INSTANCE,
ROCI_CORE_TERM, ROCI_RUNNER_TERM, ROCI_LABEL (value of the `roci` label), ROCI_SPACE,
ROCI_SPACE_NAME, ROCI_URL_LOCAL (the core API on this machine), ROCI_STATE_DIR, ROCI_IS_HOME (1 when
this machine runs the core). Nothing here is a secret.
"""

import os
import shlex
import sys

_CORE = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if _CORE not in sys.path:
    sys.path.insert(0, _CORE)

from roci import instance  # noqa: E402
from roci.config import default_config_path, load_config  # noqa: E402


def values(config_path: str | None = None, env=None) -> dict:
    env = os.environ if env is None else env
    path = config_path or default_config_path(env)
    cfg = load_config(path)
    machine = (env.get("ROCI_MACHINE") or "").strip() or cfg.machine
    host = cfg.api_host if cfg.api_host not in ("0.0.0.0", "") else "127.0.0.1"
    return {
        "ROCI_CONFIG": cfg.path,
        "ROCI_MACHINE": machine,
        "ROCI_IS_HOME": "1" if machine == cfg.machine else "0",
        "ROCI_INSTANCE": instance.name(),
        "ROCI_CORE_TERM": instance.system_terminal("core"),
        "ROCI_RUNNER_TERM": instance.system_terminal("runner", machine),
        "ROCI_LABEL": instance.label(),
        "ROCI_SPACE": instance.space(),
        "ROCI_SPACE_NAME": instance.display(),
        "ROCI_URL_LOCAL": f"http://{host}:{cfg.api_port}",
        "ROCI_STATE_DIR": cfg.state_dir,
    }


def main(argv) -> int:
    path = None
    if len(argv) >= 3 and argv[1] == "--config":
        path = argv[2]
    elif len(argv) != 1:
        print("usage: roci_env.py [--config <file>]", file=sys.stderr)
        return 2
    for k, v in values(path).items():
        print(f"{k}={shlex.quote(str(v))}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
