"""A copy of a repo at one commit, for an agent that reads it: what the worker adapters of the built-in packs
share. The owner's repo is only read (`git archive`), and the copy has no `.git`."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tarfile
import tempfile

ARCHIVE_TIMEOUT_S = 300
OVER = ("done", "dropped")
NOT_COPIED = (".claude/settings.local.json", "CLAUDE.local.md")     # an agent would load them as its own settings


def git(repo: str, *args, timeout: int = 30) -> str | None:
    """The output of a git command in `repo`; None when it failed."""
    try:
        p = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                           timeout=timeout, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout.strip() if p.returncode == 0 else None


def copy_tree(repo: str, commit: str, dest: str) -> None:
    """Put the files of `commit` in `dest`, in place of what is there. Links are left out: they could lead
    out of the copy."""
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = tempfile.mkdtemp(prefix=".new-", dir=os.path.dirname(dest))
    try:
        with tempfile.TemporaryFile() as f:
            subprocess.run(["git", "-C", repo, "archive", "--format=tar", commit], stdout=f, stderr=subprocess.DEVNULL,
                           stdin=subprocess.DEVNULL, timeout=ARCHIVE_TIMEOUT_S, check=True)
            f.seek(0)
            with tarfile.open(fileobj=f, mode="r:") as tar:
                for m in tar:
                    path = os.path.join(tmp, m.name)
                    if m.isdir():
                        os.makedirs(path, exist_ok=True)
                    elif m.isfile() and m.name not in NOT_COPIED:
                        os.makedirs(os.path.dirname(path), exist_ok=True)
                        with tar.extractfile(m) as src, open(path, "wb") as out:
                            shutil.copyfileobj(src, out)
        shutil.rmtree(dest, ignore_errors=True)
        os.rename(tmp, dest)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def named_files(text: str) -> list:
    """The files and folders the owner named in an answer, as `Read` rules. A whole line may be a path with
    spaces. A folder that holds the home folder is not opened."""
    home, out = os.path.expanduser("~"), []
    for line in text.splitlines():
        whole = os.path.expanduser(line.strip())
        found = [whole] if os.path.isabs(whole) and os.path.exists(whole) else \
            [os.path.expanduser(w) for w in re.findall(r"(?<!\S)(?:~|/)\S*", line)]
        for p in map(os.path.normpath, found):
            if os.path.isfile(p):
                out.append(f"Read(/{p})")
            elif os.path.isdir(p) and os.path.commonpath([p, home]) != p:
                out.append(f"Read(/{p}/**)")
    return list(dict.fromkeys(out))


def drop_old_copies(root: str, pack: str, get_goal) -> None:
    """Remove the copies in `root` (one folder per goal, `<pack>-g<n>`) of goals that are over."""
    for name in os.listdir(root) if os.path.isdir(root) else []:
        m = re.fullmatch(re.escape(pack) + r"-g(\d+)", name)
        if m and (get_goal(f"G-{m.group(1)}") or {}).get("state") in OVER:
            shutil.rmtree(os.path.join(root, name), ignore_errors=True)
