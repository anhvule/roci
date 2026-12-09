"""Result files under `<state>/results/<job>/` (CONTRACTS § 15).

`safe_name` is pure: it refuses `..`, absolute paths, empty parts, backslashes and control
characters. `job_file` resolves the final path and checks it stays inside the job folder.
"""

from __future__ import annotations

import os

MAX_BYTES = 20 * 1024 * 1024
MAX_NAME = 200


class BadName(ValueError):
    pass


def safe_name(name: str) -> str:
    """A relative file name like `PRD.md` or `logs/run.txt`, or BadName."""
    if not isinstance(name, str) or not name:
        raise BadName("a file name is required")
    if len(name) > MAX_NAME:
        raise BadName(f"a file name is at most {MAX_NAME} characters")
    if name.startswith("/") or name.startswith("~"):
        raise BadName("absolute paths are not allowed")
    if "\\" in name or any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise BadName("backslashes and control characters are not allowed")
    if len(name) > 1 and name[1] == ":":
        raise BadName("absolute paths are not allowed")
    parts = name.split("/")
    for p in parts:
        if p in ("", ".", ".."):
            raise BadName("'..', '.' and empty path parts are not allowed")
    return "/".join(parts)


def job_dir(results_dir: str, job_id: str) -> str:
    return os.path.join(os.path.abspath(os.path.expanduser(results_dir)), job_id)


def job_file(results_dir: str, job_id: str, name: str) -> str:
    """The absolute path of a job's file; BadName when it would leave the job folder."""
    name = safe_name(name)
    base = os.path.realpath(job_dir(results_dir, job_id))
    path = os.path.realpath(os.path.join(base, *name.split("/")))
    if os.path.commonpath([base, path]) != base or path == base:
        raise BadName("the file name leaves the job folder")
    return path
