"""Finding the session id of an agent that names its own sessions (`session = "lookup"` in its
registry entry; `backends/CODEX.md`).

Codex has no start flag that sets a session id. Each session is a row in `$CODEX_HOME/state_5.sqlite`
(default `~/.codex`), table `threads`. After a start (or a fresh resume) the runner reads it
read-only (`mode=ro`), names only, never the conversation:

    source = 'cli' AND cwd = <session cwd> AND created_at_ms >= <start> - 5 s
    AND first_user_message = <the first message sent> AND archived = 0

and takes the id only when exactly one match is not already held by another Roci session. A
session started with no first message (a talk session, opened at rest) has no row until someone
types into it (Codex writes the row with the first user message, at that message's time), so it is
matched on source, folder and start time, minus the first messages of the runner's other pending
lookups; the runner asks only after the session's turn moved, and only while it is the one such
lookup for that folder. A missing file, table or column is no match (tried again later).
"""

from __future__ import annotations

import json
import os
import sqlite3
import urllib.parse

from .. import ids

LOOKUP_S = 300          # tried on every tick for this long after the start, then given up
SLACK_MS = 5000         # a row made up to 5 s before the runner's start time still counts


def codex_db_path(env=None) -> str:
    env = os.environ if env is None else env
    home = env.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")
    return os.path.join(home, "state_5.sqlite")


def since_ms(ts: str) -> int:
    """The earliest `created_at_ms` a session started at `ts` (the runner's clock) may carry."""
    return int(ids.parse_ts(ts).timestamp() * 1000) - SLACK_MS


def codex_matches(db_path: str, *, cwd: str, since: int, first_message: str, exclude_first=()) -> list:
    """The ids of the rows that match, oldest first; [] when the file cannot be read. With no
    `first_message`, rows whose first message is one of `exclude_first` (the first messages of the
    runner's other pending lookups) do not count."""
    if not db_path or not os.path.isfile(db_path):
        return []
    cwds = list(dict.fromkeys(c for c in (cwd, os.path.realpath(cwd) if cwd else "") if c))
    if not cwds:
        return []
    uri = "file:" + urllib.parse.quote(os.path.abspath(db_path)) + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=2)
    except sqlite3.Error:
        return []
    try:
        sql = (f"SELECT id, first_user_message FROM threads WHERE source = 'cli' AND cwd IN ({','.join('?' * len(cwds))})"
               " AND created_at_ms >= ? AND coalesce(archived, 0) = 0")
        args = [*cwds, int(since)]
        if first_message:
            sql += " AND first_user_message = ?"
            args.append(first_message)
        rows = conn.execute(sql + " ORDER BY created_at_ms", args).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    skip = set(exclude_first or ())
    return [str(r[0]) for r in rows if r and r[0] and (first_message or r[1] not in skip)]


def agy_db_path(env=None) -> str:
    env = os.environ if env is None else env
    home = env.get("GEMINI_HOME") or os.path.join(os.path.expanduser("~"), ".gemini")
    return os.path.join(home, "antigravity-cli", "conversation_summaries.db")


def _agy_uri_matches(raw_uris: str, cwds: list[str]) -> bool:
    """True when `workspace_uris` is empty (untracked dir) or includes one of `cwds`."""
    if not raw_uris:
        return True
    try:
        uris = json.loads(raw_uris)
    except ValueError:
        return False
    if not isinstance(uris, list) or not uris:
        return True
    want = {os.path.normpath(c) for c in cwds}
    for u in uris:
        if not isinstance(u, str):
            continue
        p = urllib.parse.unquote(urllib.parse.urlparse(u).path) if u.startswith("file://") else u
        if p and os.path.normpath(p) in want:
            return True
    return False


def _agy_ts_ms(raw_ts: str) -> int | None:
    if not raw_ts:
        return None
    try:
        return int(ids.parse_ts(str(raw_ts)).timestamp() * 1000)
    except ValueError:
        return None


def agy_matches(db_path: str, *, cwd: str, since: int, first_message: str, exclude_first=()) -> list:
    """Matching Antigravity CLI conversation ids, oldest first; [] when unreadable."""
    if not db_path or not os.path.isfile(db_path):
        return []
    cwds = list(dict.fromkeys(c for c in (cwd, os.path.realpath(cwd) if cwd else "") if c))
    if not cwds:
        return []
    uri = "file:" + urllib.parse.quote(os.path.abspath(db_path)) + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=2)
    except sqlite3.Error:
        return []
    try:
        try:
            rows = conn.execute(
                "SELECT s.conversation_id, s.workspace_uris, s.last_modified_time, f.user_body "
                "FROM conversation_summaries s "
                "LEFT JOIN conversations_fts f ON f.conversation_id = s.conversation_id "
                "ORDER BY s.last_modified_time ASC"
            ).fetchall()
        except sqlite3.Error:
            rows = conn.execute(
                "SELECT conversation_id, workspace_uris, last_modified_time, NULL "
                "FROM conversation_summaries ORDER BY last_modified_time ASC"
            ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    want_msg = (first_message or "").strip()
    skip = {str(x).strip() for x in (exclude_first or ()) if str(x).strip()}
    by_id: dict[str, tuple[int, str, list[str]]] = {}
    for cid, uris, raw_ts, body in rows:
        if not cid:
            continue
        ms = _agy_ts_ms(raw_ts)
        if ms is None or ms < int(since):
            continue
        if not _agy_uri_matches(str(uris or ""), cwds):
            continue
        entry = by_id.setdefault(str(cid), (ms, str(uris or ""), []))
        if body is not None:
            entry[2].append(str(body).strip())
    out = []
    for cid, (_ms, _uris, bodies) in by_id.items():
        if want_msg:
            if any(b == want_msg for b in bodies):
                out.append(cid)
        else:
            if not any(b in skip for b in bodies if b):
                out.append(cid)
    return out


def pick(matches, held) -> str | None:
    """The one match no other Roci session holds; None for none or several."""
    free = [m for m in dict.fromkeys(matches) if m not in set(held or ())]
    return free[0] if len(free) == 1 else None


class SessionIds:
    """The lookup strategies by agent (registry `session = "lookup"`). `codex_db` and `agy_db`:
    paths to the SQLite files (or None for `$CODEX_HOME` / `$GEMINI_HOME` at each call)."""

    def __init__(self, codex_db: str | None = None, agy_db: str | None = None):
        self.codex_db = codex_db
        self.agy_db = agy_db

    def can_look_up(self, agent) -> bool:
        return getattr(agent, "session", None) == "lookup" and self._strategy(agent) is not None

    def _strategy(self, agent):
        for key in (getattr(agent, "name", None), os.path.basename(getattr(agent, "program", "") or "")):
            if key == "codex":
                return self._codex
            if key == "agy":
                return self._agy
        return None

    def _codex(self, *, cwd, since, first_message, exclude_first=()) -> list:
        return codex_matches(self.codex_db or codex_db_path(), cwd=cwd, since=since,
                             first_message=first_message, exclude_first=exclude_first)

    def _agy(self, *, cwd, since, first_message, exclude_first=()) -> list:
        return agy_matches(self.agy_db or agy_db_path(), cwd=cwd, since=since,
                           first_message=first_message, exclude_first=exclude_first)

    def matches(self, agent, *, cwd: str, started: str, first_message: str, exclude_first=()) -> list:
        """Every matching id for a session started at `started` (the runner's clock)."""
        fn = self._strategy(agent)
        if fn is None:
            return []
        return fn(cwd=cwd, since=since_ms(started), first_message=first_message, exclude_first=exclude_first)

    def find(self, agent, *, cwd: str, started: str, first_message: str, held=()) -> str | None:
        return pick(self.matches(agent, cwd=cwd, started=started, first_message=first_message), held)
