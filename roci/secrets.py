"""Read a secret: macOS Keychain first, then an environment variable.

The value is returned to the caller only. It is never logged, printed, put in an exception
message or passed on a command line (`security ... -w` prints it to our pipe, not to argv).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess


# Env names CONTRACTS fixes that the default rule would not give.
ENV_NAMES = {"roci-telegram": "ROCI_TELEGRAM_TOKEN"}


def env_name(name: str) -> str:
    """`roci-telegram` -> `ROCI_TELEGRAM_TOKEN` (§ 14); otherwise `roci-x` -> `ROCI_X`."""
    if name in ENV_NAMES:
        return ENV_NAMES[name]
    return re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_").upper()


def keychain(name: str, *, run=subprocess.run, which=shutil.which) -> str | None:
    """The Keychain generic password with service `name`, or None."""
    if which("security") is None:
        return None
    try:
        p = run(["security", "find-generic-password", "-s", name, "-w"],
                capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode != 0:
        return None
    value = (p.stdout or "").rstrip("\n")
    return value or None


def secret(name: str, env_var: str | None = None, *, environ=None,
           run=subprocess.run, which=shutil.which) -> str | None:
    """Keychain service `name`, then env `env_var` (default `env_name(name)`); None if neither."""
    value = keychain(name, run=run, which=which)
    if value:
        return value
    env = os.environ if environ is None else environ
    value = env.get(env_var or env_name(name))
    return value or None


def redact(text: str, values) -> str:
    """Replace every known secret value in `text` with `[secret]`."""
    for v in values:
        if v and len(v) >= 4:
            text = text.replace(v, "[secret]")
    return text
