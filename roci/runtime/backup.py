"""Daily database backup inside the core (no outside scheduler): `VACUUM INTO
<state>/backups/roci-<date>.db`, keeping the newest `KEEP`.

`backup_name(day)`, `to_remove(names, keep)` are pure. `daily_backup(store, dir, day)` writes
the day's file once (a file already there for that day is left alone) and rotates.
`BackupService` is a daemon service: it checks at start and then every `CHECK_S`; the date is
local to `[schedule] tz` (else the machine's zone), like the schedules. `roci backup` uses
`write_backup` (always writes, replacing the day's file).
"""

from __future__ import annotations

import logging
import os
import re
import threading

from .. import ids
from .schedule import local_tz, to_local

KEEP = 14
CHECK_S = 3600
NAME = re.compile(r"^roci-(\d{4}-\d{2}-\d{2})\.db$")


def backup_name(day: str) -> str:
    return f"roci-{day}.db"


def to_remove(names, keep: int = KEEP) -> list:
    """Backup file names beyond the newest `keep` (by date in the name). Other files are never
    listed. Pure."""
    ours = sorted((n for n in names if NAME.match(n)), reverse=True)
    return ours[keep:]


def local_day(now: str, tz=None) -> str:
    return to_local(ids.parse_ts(now), tz).strftime("%Y-%m-%d")


def rotate(folder: str, keep: int = KEEP) -> list:
    try:
        names = os.listdir(folder)
    except FileNotFoundError:
        return []
    gone = to_remove(names, keep)
    for n in gone:
        try:
            os.remove(os.path.join(folder, n))
        except OSError:
            pass
    return gone


def write_backup(store, folder: str, day: str, keep: int = KEEP) -> str:
    path = store.vacuum_into(os.path.join(folder, backup_name(day)))
    rotate(folder, keep)
    return path


def daily_backup(store, folder: str, day: str, keep: int = KEEP) -> str | None:
    """The day's backup, written only when it is not there yet. Returns its path when written."""
    if os.path.exists(os.path.join(folder, backup_name(day))):
        return None
    return write_backup(store, folder, day, keep)


class BackupService:
    def __init__(self, store, config, *, clock=ids.utc_now, log: logging.Logger | None = None,
                 check_s: float = CHECK_S, keep: int = KEEP):
        self.store, self.config, self.clock = store, config, clock
        self.folder = config.backups_dir
        self.tz = local_tz(config)
        self.log = log or logging.getLogger("roci.backup")
        self.check_s, self.keep = check_s, keep
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def run_once(self, now: str | None = None) -> str | None:
        day = local_day(now or self.clock(), self.tz)
        try:
            path = daily_backup(self.store, self.folder, day, self.keep)
        except Exception as e:
            self.log.error("backup for %s failed: %s: %s", day, type(e).__name__, e)
            return None
        if path:
            self.log.info("backup written: %s", path)
        return path

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="roci-backup", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(5)

    def _run(self) -> None:
        while not self._stop.is_set():
            self.run_once()
            self._stop.wait(self.check_s)


def create_service(daemon):
    return BackupService(daemon.store, daemon.config, clock=daemon.clock, log=daemon.log.getChild("backup"))
