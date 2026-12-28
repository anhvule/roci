"""Dialogs that Roci is closing (`Runner._dialog_close`): what the runner saw before its first `esc`.

The marker in the event log (`dialog:<job>:<ask>:closed`) says that a dialog was to be closed, not whether
`esc` was pressed. So the runner keeps, until it knows, which dialog it was: `{session, turn, screen, tries, at}`,
where `screen` is a hash. Only a terminal that still shows the same is given `esc` again. `tries` counts the
presses and looks so far and `at` is the time of the last one; 0 means that `esc` was certainly not pressed.

It is one small file in this runner's state dir, so that it outlives the runner. It is no part of the event log:
without it (a marker of an older version, a lost file) nobody can tell, and `esc` is not pressed."""

from __future__ import annotations

import hashlib
import json
import os

from .. import ids

TRIES = 5           # how often `esc` is tried in all, also across restarts
KEEP = 100          # entries of jobs that ended in between are never looked at again: the oldest go


def screen_id(screen: str) -> str:
    return hashlib.sha256(screen.strip().encode("utf-8", "replace")).hexdigest()


def _usable(row) -> bool:
    if not (isinstance(row, dict) and type(row.get("tries")) is int and row["tries"] >= 0):
        return False
    try:
        return row.get("at") is None or ids.seconds_between(row["at"], row["at"]) == 0
    except (TypeError, ValueError, AttributeError):
        return False


class Closing:
    def __init__(self, path: str, log):
        self._path, self._log = path, log
        self._rows: dict | None = None      # read at the first use

    def get(self, base: str) -> dict | None:
        return self._load().get(base)

    def put(self, base: str, row: dict) -> None:
        rows = self._load()
        rows.pop(base, None)
        rows[base] = row
        self._rows = dict(list(rows.items())[-KEEP:])
        self._save()

    def drop(self, base: str) -> None:
        if self._load().pop(base, None) is not None:
            self._save()

    def _load(self) -> dict:
        if self._rows is None:
            self._rows = {}
            try:
                with open(self._path, encoding="utf-8") as f:
                    rows = json.load(f)
                self._rows = {k: r for k, r in rows.items() if _usable(r)}
            except FileNotFoundError:
                pass
            except (OSError, ValueError, AttributeError) as e:
                self._log(f"dialogs being closed not read: {type(e).__name__}: {e}")
        return self._rows

    def _save(self) -> None:
        """A file that cannot be written only means that the next runner does not know."""
        tmp = f"{self._path}.{os.getpid()}.tmp"
        try:
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._rows, f)
            os.replace(tmp, self._path)
        except OSError as e:
            self._log(f"dialogs being closed not stored: {type(e).__name__}: {e}")
            try:
                os.remove(tmp)
            except OSError:
                pass
