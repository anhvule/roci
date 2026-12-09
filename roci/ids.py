"""Ids (`G-12`, `J-107`, ...) and ISO-8601 UTC time helpers.

Ids come from the `counters` table inside the transaction of the event that creates them
(CONTRACTS § 2). `utc_now()` is the only clock reader in the package; pure code never calls it.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

PREFIX = {"goal": "G", "job": "J", "question": "Q", "session": "S", "effect": "E", "timer": "T"}
_ID_RE = re.compile(r"^([GJQSET])-([1-9][0-9]*)$")
_DUR_RE = re.compile(r"^\s*([0-9]+)\s*([smhd])\s*$")
_UNIT = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_id(value) -> tuple[str, int] | None:
    """`"G-12"` -> `("G", 12)`; anything else -> None."""
    if not isinstance(value, str):
        return None
    m = _ID_RE.match(value)
    return (m.group(1), int(m.group(2))) if m else None


def is_id(value, prefix: str | None = None) -> bool:
    p = parse_id(value)
    return p is not None and (prefix is None or p[0] == prefix)


def id_num(value: str) -> int:
    p = parse_id(value)
    if p is None:
        raise ValueError(f"not an id: {value!r}")
    return p[1]


def make_id(prefix: str, n: int) -> str:
    return f"{prefix}-{n}"


def next_id(conn, prefix: str) -> str:
    """Take the next id for `prefix` from `counters`. Call inside the creating transaction."""
    conn.execute(
        "INSERT INTO counters(name, value) VALUES(?, 1) "
        "ON CONFLICT(name) DO UPDATE SET value = value + 1", (prefix,))
    (n,) = conn.execute("SELECT value FROM counters WHERE name = ?", (prefix,)).fetchone()
    return make_id(prefix, n)


def bump(conn, ident: str) -> None:
    """Make sure the counter for an explicitly given id is at least its number."""
    p = parse_id(ident)
    if p is None:
        return
    conn.execute(
        "INSERT INTO counters(name, value) VALUES(?, ?) "
        "ON CONFLICT(name) DO UPDATE SET value = MAX(value, excluded.value)", p)


# --- time -----------------------------------------------------------------

def utc_now() -> str:
    """Current time as `YYYY-MM-DDTHH:MM:SSZ`. Never call this from pure code."""
    return format_ts(datetime.now(timezone.utc))


def format_ts(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(value: str) -> datetime:
    """Parse an ISO-8601 time; a value without zone is UTC."""
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def add_seconds(ts: str, seconds: float) -> str:
    return format_ts(parse_ts(ts) + timedelta(seconds=seconds))


def seconds_between(later: str, earlier: str) -> float:
    """`later - earlier` in seconds."""
    return (parse_ts(later) - parse_ts(earlier)).total_seconds()


def parse_duration(value: str) -> int:
    """`"90s"`, `"5m"`, `"2h"`, `"1d"` -> seconds. Raises ValueError otherwise."""
    m = _DUR_RE.match(value or "")
    if not m:
        raise ValueError(f"bad duration {value!r} (want <n><s|m|h|d>)")
    return int(m.group(1)) * _UNIT[m.group(2)]
