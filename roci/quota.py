"""Per-(account, agent) quota state, reactive rate-limit capture, rolling usage ledger,
historical cost estimation, and low-quota alerting. In `[quotas]`, `warn_alerts = false`
silences warn-level alerts while quota status is still tracked.
`[packs] agents_off` excludes disabled agents from quota and usage summaries.

100% generic: knows no specific repo, person or install. All thresholds, window budgets,
account mappings and baseline estimates come from `[quotas]` in `roci.toml` (plus optional
pack seed hooks).
"""

from __future__ import annotations

import bisect
import datetime as dt
import re
import statistics
import threading
from typing import Any

from . import ids
from .config import machine_accounts, quota_config
from .model import Event
from .packs import agents_fully_off

DEFAULT_ACCOUNT = "default"
DEFAULT_COOLDOWN_S = 1800        # 30m fallback when a rate limit states no reset time
DEFAULT_WINDOW_HOURS = 24.0
DEFAULT_WARN_PCT = 20.0
DEFAULT_CRITICAL_PCT = 10.0
DEFAULT_STALE_S = 1200           # a live window reading older than this is shown as stale

DEFAULT_ROLE_ESTIMATES = {
    "build": {"cost_usd": 6.0, "tokens": 2_500_000, "duration_s": 900.0, "turns": 25},
    "review": {"cost_usd": 1.2, "tokens": 450_000, "duration_s": 180.0, "turns": 8},
    "fresh-eyes": {"cost_usd": 1.0, "tokens": 350_000, "duration_s": 150.0, "turns": 6},
    "design": {"cost_usd": 1.5, "tokens": 500_000, "duration_s": 240.0, "turns": 10},
    "plan-critique": {"cost_usd": 1.0, "tokens": 350_000, "duration_s": 150.0, "turns": 6},
    "screen": {"cost_usd": 0.4, "tokens": 120_000, "duration_s": 60.0, "turns": 4},
}
FALLBACK_ESTIMATE = {"cost_usd": 2.0, "tokens": 600_000, "duration_s": 300.0, "turns": 10}

# --- job role --------------------------------------------------------------------

KNOWN_ROLES = ("build", "review", "fresh-eyes", "design", "plan-critique", "screen", "triage",
               "clarify", "cleanup", "talk")


def job_role(job: dict | None) -> str:
    """Resolve the semantic role of a job (`build`, `review`, `fresh-eyes`, etc.) for
    per-role args, cost estimation, and quota-aware routing."""
    if not isinstance(job, dict):
        return "build"
    inputs = job.get("inputs") if isinstance(job.get("inputs"), dict) else {}
    role = inputs.get("role")
    if isinstance(role, str) and role.strip():
        return role.strip().lower()
    if str(job.get("mode") or "").strip().lower() == "cleanup":
        return "cleanup"
    if str(job.get("mode") or "").strip().lower() == "talk":
        return "talk"
    imode = str(inputs.get("mode") or "").strip().lower()
    if imode == "review":
        return "review"
    kind = str(job.get("kind") or "").strip().lower()
    if kind in KNOWN_ROLES:
        return kind
    step = str(job.get("step") or "").strip().lower()
    if step in KNOWN_ROLES:
        return step
    if step.startswith("delegate:"):
        r = step.split(":", 1)[1].strip()
        if r:
            return r
    return "build"


# --- reactive rate-limit detection (pure) ----------------------------------------

_RATE_LIMIT_RE = re.compile(
    r"(?:\brate[\s-]+limit(?:\s+has\s+been)?\s+(?:exceeded|reached|hit)\b|"
    r"\brate_limit_error\b|"
    r"\byou(?:'ve|\s+have)?\s+(?:been\s+)?rate[\s-]+limited\b|"
    r"\b(?:error|api|request|provider|upstream|server|http|status)\s*[:=\-—]?\s*(?:429\s*[:\-—]?\s*)?rate[\s-]+limited\b|"
    r"\busage[\s-]+limit(?:\s+has\s+been)?\s+(?:reached|exceeded|hit)\b|"
    r"\bquota[\s_-]*(?:exceeded|exhausted|reached)\b|"
    r"\bhit\s+your\s+(?:usage\s+|rate\s+)?limit\b|"
    r"\bout\s+of\s+(?:extra\s+)?usage\b|"
    r"\bRESOURCE_EXHAUSTED\b|"
    r"\b429\s+too\s+many\s+requests\b|"
    r"\b(?:error|http(?:/\d(?:\.\d)?)?|status(?:\s+code)?)\s*[:=]?\s*429\s*(?:[:\-—]\s*\S|too\s+many\s+requests|rate[\s-]+limit|quota|retry)|"
    r"\b(?:error|failed|rejected|returned|received|got)\s*[:=]?\s*(?:http\s+)?429\b|"
    r"\b(?:error|failed|status(?:\s+code)?)\s*[:=]\s*too\s+many\s+requests\b|"
    r"\btoo\s+many\s+requests\b\s*(?:[.,;:\-—]\s*)?(?:quota|rate[\s-]+limit|retry[\s-]+after|try\s+again|please\s+wait|resets?\s+(?:at|in))|"
    r"\bcredit\s+balance\s+is\s+too\s+low\b|"
    r"\bcapacity\s+(?:exhausted|exceeded)\b)",
    re.I,
)

_ISO_TS_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)\b")
_EPOCH_RE = re.compile(r"(?:resets?_at|retry_after_ts|reset_epoch)[\s:=]+(1[6-9]\d{8}|2\d{9})\b", re.I)
_REL_COMPOUND_RE = re.compile(
    r"(?:in|after|wait(?:ing)?|for|resets?\s+in)\s+"
    r"(?:(?P<d>\d+)\s*(?:d|days?)\s*)?"
    r"(?:(?P<h>\d+)\s*(?:h|hrs?|hours?)\s*)?"
    r"(?:(?P<m>\d+)\s*(?:m|mins?|minutes?)\s*)?"
    r"(?:(?P<s>\d+)\s*(?:s|secs?|seconds?))?",
    re.I,
)
_CLOCK_RE = re.compile(
    r"(?:resets?\s+(?:at\s+)?|try\s+again\s+(?:at|after)\s+)(\d{1,2})(?::(\d{2}))?\s*(am|pm)?(?:\s*(utc|gmt))?",
    re.I,
)


def _parse_reset_ts(text: str, now: str) -> tuple[str | None, int | None]:
    """Extract a reset timestamp from rate-limit text; returns `(iso_utc, seconds)` or `(None, None)`."""
    now_dt = ids.parse_ts(now)
    m = _EPOCH_RE.search(text)
    if m:
        try:
            target = dt.datetime.fromtimestamp(int(m.group(1)), tz=dt.timezone.utc)
            secs = max(int((target - now_dt).total_seconds()), 60)
            return ids.add_seconds(now, secs), secs
        except (ValueError, OSError):
            pass

    m = _ISO_TS_RE.search(text)
    if m:
        raw = m.group(1).replace(" ", "T")
        if len(raw) == 16:
            raw += ":00"
        if not raw.endswith("Z") and "+" not in raw[10:] and "-" not in raw[10:]:
            raw += "Z"
        try:
            target = ids.parse_ts(raw)
            secs = int((target - now_dt).total_seconds())
            if secs > 0:
                return ids.add_seconds(now, secs), secs
        except ValueError:
            pass

    for m in _REL_COMPOUND_RE.finditer(text):
        d = int(m.group("d") or 0)
        h = int(m.group("h") or 0)
        mi = int(m.group("m") or 0)
        s = int(m.group("s") or 0)
        total = d * 86400 + h * 3600 + mi * 60 + s
        if total > 0:
            total = min(total, 14 * 86400)
            return ids.add_seconds(now, total), total

    m = _CLOCK_RE.search(text)
    if m:
        hour = int(m.group(1))
        minute = int(m.group(2) or 0)
        ampm = (m.group(3) or "").lower()
        if ampm == "pm" and 1 <= hour < 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            cand = now_dt.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if cand <= now_dt:
                cand = cand + dt.timedelta(days=1)
            secs = max(int((cand - now_dt).total_seconds()), 60)
            return ids.add_seconds(now, secs), secs

    return None, None


def detect_rate_limit(text: str, now: str, *, default_cooldown_s: int = DEFAULT_COOLDOWN_S) -> dict | None:
    """Detect a rate-limit / quota-exhaustion message in session output.
    Returns `{cooldown_until, cooldown_s, reason, parsed_reset}` or None."""
    if not isinstance(text, str) or not text.strip():
        return None
    m = _RATE_LIMIT_RE.search(text)
    if not m:
        return None
    # Pull the matching line (plus next line in case the reset time wraps).
    lines = text.splitlines()
    hit_idx = 0
    for i, ln in enumerate(lines):
        if _RATE_LIMIT_RE.search(ln):
            hit_idx = i
            break
    window_text = " ".join(lines[hit_idx: min(hit_idx + 3, len(lines))])
    until, secs = _parse_reset_ts(window_text, now)
    parsed = until is not None
    if until is None:
        secs = max(int(default_cooldown_s), 60)
        until = ids.add_seconds(now, secs)
    snippet = " ".join(window_text.split())[:240]
    return {
        "cooldown_until": until,
        "cooldown_s": int(secs),
        "reason": snippet,
        "parsed_reset": parsed,
    }


def format_countdown(seconds: float | int | None) -> str:
    """Human-readable countdown such as `2h 15m`, `18m`, `45s`, or `now`."""
    if seconds is None:
        return "unknown"
    s = int(seconds)
    if s <= 0:
        return "now"
    days, rem = divmod(s, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    if days:
        return f"{days}d {hours}h" if hours else f"{days}d"
    if hours:
        return f"{hours}h {mins}m" if mins else f"{hours}h"
    if mins:
        return f"{mins}m"
    return f"{secs}s"


# --- quota windows (pure) ---------------------------------------------------------

def _norm(name) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(name or "").lower())


def window_view(w: dict, now: str, stale_s: int = DEFAULT_STALE_S) -> dict | None:
    """One stored window as served: countdown, elapsed % of the window (the pace marker) and
    pace. A window whose reset time has passed keeps no reading (`expired`, percentages None):
    the stored numbers belong to the window before."""
    if not isinstance(w, dict) or not w.get("label"):
        return None
    out = {k: w.get(k) for k in ("bucket", "label", "group", "used_pct", "remaining_pct", "window_minutes",
                                 "resets_at", "source", "probed_at")}
    out["models"] = list(w.get("models") or [])
    out["active"] = w.get("active") is not False
    out["expired"] = False
    out["stale"] = bool(w.get("probed_at") and ids.seconds_between(now, w["probed_at"]) > stale_s)
    out["resets_in_s"] = out["resets_in"] = out["elapsed_pct"] = out["pace"] = out["pace_delta"] = None
    ra = w.get("resets_at")
    if ra:
        left = ids.seconds_between(ra, now)
        if left <= 0:
            out.update({"expired": True, "used_pct": None, "remaining_pct": None, "source": "expired"})
            return out
        out["resets_in_s"] = int(left)
        out["resets_in"] = format_countdown(left)
        wm = w.get("window_minutes")
        if isinstance(wm, (int, float)) and wm > 0:
            span = float(wm) * 60.0
            out["elapsed_pct"] = round(max(0.0, min(100.0, 100.0 * (span - left) / span)), 1)
    used, el = out.get("used_pct"), out.get("elapsed_pct")
    if isinstance(used, (int, float)) and isinstance(el, (int, float)):
        delta = round(el - used, 1)     # > 0: less used than the time gone (under pace)
        out["pace_delta"] = delta
        out["pace"] = "under" if delta > 5 else "over" if delta < -5 else "on"
    return out


def applicable_windows(windows: list, model: str | None = None) -> list:
    """The live windows (with a reading) that bind a job on `model`: the model-scoped windows
    whose models match, plus every window that names no model. With no model, or a model no
    window names, the windows that name no model; when every window is model-scoped (one quota
    per model group), all of them (the safe choice)."""
    live = [w for w in windows or [] if isinstance(w, dict) and not w.get("expired")
            and isinstance(w.get("remaining_pct"), (int, float))]
    if not live:
        return []
    general = [w for w in live if not w.get("models")]
    m = _norm(model)
    if m:
        scoped = [w for w in live if w.get("models") and any(
            _norm(x) and (_norm(x) in m or m in _norm(x)) for x in w["models"])]
        if scoped or general:
            return scoped + general
    return general or live


def applicable_remaining(q: dict, model: str | None = None) -> float | None:
    """Remaining % for a job on `model` from an `effective_quota` view: the tightest applicable
    live window; else the view's effective remaining (probe summary or ledger estimate)."""
    wins = applicable_windows((q or {}).get("windows") or [], model)
    if wins:
        return min(float(w["remaining_pct"]) for w in wins)
    if (q or {}).get("windows"):
        # windows exist but none applies with a reading (all reset since): no live number
        return (q or {}).get("estimated_remaining_pct")
    rem = (q or {}).get("effective_remaining_pct")
    return rem if rem is not None else (q or {}).get("remaining_pct")


LONG_WINDOW_MIN = 1440           # reset awareness reads day-plus windows only; a 5-hour bucket refills too soon to matter


def reset_view(q: dict, model: str | None = None) -> dict | None:
    """How close the binding long window is to its reset, for reset-aware routing: the tightest
    applicable live window of a day or more with a known reset. `left_frac` is the share of the
    window still to run; `spare_pct` is what is left beyond an even pace to the reset (quota that
    expires unused if nothing spends it). None when no such window has a reading."""
    longs = [w for w in applicable_windows((q or {}).get("windows") or [], model)
             if isinstance(w.get("window_minutes"), (int, float)) and w["window_minutes"] >= LONG_WINDOW_MIN
             and isinstance(w.get("resets_in_s"), (int, float)) and w["resets_in_s"] > 0]
    if not longs:
        return None
    w = min(longs, key=lambda x: float(x["remaining_pct"]))
    span = float(w["window_minutes"]) * 60.0
    left = max(0.0, min(1.0, float(w["resets_in_s"]) / span))
    rem = float(w["remaining_pct"])
    return {"label": w.get("label"), "remaining_pct": rem, "resets_in_s": int(w["resets_in_s"]),
            "resets_in": w.get("resets_in"), "left_frac": round(left, 4),
            "spare_pct": round(rem - 100.0 * left, 1)}


def applicable_burn(q: dict, worker: str | None, role: str, model: str | None = None) -> float | None:
    """The learned % one `(worker, role)` job uses of the tightest window that binds `model`;
    None when that window has no learned burn (callers keep their budget estimate)."""
    wins = applicable_windows((q or {}).get("windows") or [], model)
    if not wins:
        return None
    tight = min(wins, key=lambda w: float(w["remaining_pct"]))
    return learned_burn((q or {}).get("burns") or {}, worker, role, str(tight.get("bucket") or tight.get("label")))


# --- plan-size and pace (pure) ----------------------------------------------------
# A provider reports only "% used" per window; the plan size behind it is unknown. Roci learns it
# as "% one job of this kind moves", read from the window readings before and after each finished
# job, shared between the Roci jobs that ran at the same time. Owner use outside Roci also moves the
# %, so a learned burn errs high: builds-left and run-out times err early, never late.

READING_KEEP_S = 10 * 86400
READING_MATCH_S = 900            # a reading counts as "at" a job's start/end within 15 minutes
MIN_BURN_SAMPLES = 3
MIN_PACE_ELAPSED_S = 3600        # no pace verdict in a window's first hour (one burst would dominate)
CRITICAL_RUNOUT_S = 2 * 3600
WARN_RUNOUT_S = 24 * 3600        # a run-out further away than this is a note, not an alert


def _epoch(ts: str) -> float:
    return ids.parse_ts(ts).timestamp()


def _same_window_epoch(a: float | None, b: float | None) -> bool:
    if a is None or b is None:
        return a == b
    return abs(a - b) < 3600.0


def _same_window(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return a == b
    try:
        return abs(ids.seconds_between(a, b)) < 3600
    except ValueError:
        return False


def _reading_series(readings: list) -> dict:
    """`{bucket: [(ts, used_pct, resets_at), …]}` oldest first."""
    out: dict = {}
    for r in readings or []:
        if isinstance(r.get("used_pct"), (int, float)) and r.get("ts"):
            out.setdefault(str(r["bucket"]), []).append((r["ts"], float(r["used_pct"]), r.get("resets_at")))
    for v in out.values():
        v.sort(key=lambda p: p[0])
    return out


def _point_before(series: list, ts: str, max_gap_s: float):
    if not series:
        return None
    target = _epoch(ts)
    # Binary search assumes `series` is oldest-first; fallback to scan only if malformed.
    lo, hi = 0, len(series)
    while lo < hi:
        mid = (lo + hi) // 2
        if _epoch(series[mid][0]) <= target:
            lo = mid + 1
        else:
            hi = mid
    if lo == 0:
        return None
    best = series[lo - 1]
    return best if (target - _epoch(best[0])) <= max_gap_s else None


def _point_after(series: list, ts: str, max_gap_s: float):
    if not series:
        return None
    target = _epoch(ts)
    lo, hi = 0, len(series)
    while lo < hi:
        mid = (lo + hi) // 2
        if _epoch(series[mid][0]) < target:
            lo = mid + 1
        else:
            hi = mid
    if lo >= len(series):
        return None
    best = series[lo]
    return best if (_epoch(best[0]) - target) <= max_gap_s else None


def measure_job_burns(jobs: list, readings: list) -> list:
    """Per finished job and window bucket, the % of that window the job used:
    `[{"worker", "role", "bucket", "pct"}]`. A job's span is `[ts - duration_s, ts]`; the window
    rise across it is shared with the other jobs in the list by estimated cost times overlap."""
    if not jobs or not readings:
        return []
    # Pre-parse reading timestamps once per bucket so lookups are O(log R) on floats.
    parsed_series: dict[str, tuple[list[float], list[tuple[float, float, float | None]]]] = {}
    for bucket, pts in _reading_series(readings).items():
        rows = []
        for ts_s, used, resets in pts:
            try:
                t_sec = _epoch(ts_s)
            except ValueError:
                continue
            r_sec = None
            if resets:
                try:
                    r_sec = _epoch(resets)
                except ValueError:
                    r_sec = float("nan")
            rows.append((t_sec, used, r_sec))
        rows.sort(key=lambda x: x[0])
        if rows:
            parsed_series[bucket] = ([x[0] for x in rows], rows)
    if not parsed_series:
        return []

    spans = []
    for j in jobs:
        try:
            dur = float(j.get("duration_s") or 0.0)
            ts_s = j.get("ts")
            if dur <= 0 or not ts_s:
                continue
            end_s = _epoch(ts_s)
            start_s = end_s - dur
            spans.append((start_s, end_s, dur, max(float(j.get("cost_usd") or 0.0), 0.01), j))
        except (TypeError, ValueError):
            continue
    if not spans:
        return []
    # Sort spans by start time + prefix max end so overlapping-job lookup prunes non-overlapping jobs.
    spans.sort(key=lambda s: s[0])
    starts = [s[0] for s in spans]
    prefix_max_end: list[float] = []
    cur_max = float("-inf")
    for s in spans:
        if s[1] > cur_max:
            cur_max = s[1]
        prefix_max_end.append(cur_max)

    out = []
    for idx, (start_s, end_s, _dur, cost, j) in enumerate(spans):
        worker = j.get("worker") or ""
        role = (j.get("role") or "build").lower()
        for bucket, (ts_list, pts) in parsed_series.items():
            ia = bisect.bisect_right(ts_list, start_s) - 1
            if ia < 0 or (start_s - ts_list[ia]) > READING_MATCH_S:
                continue
            ib = bisect.bisect_left(ts_list, end_s)
            if ib >= len(ts_list) or (ts_list[ib] - end_s) > READING_MATCH_S:
                continue
            a = pts[ia]
            b = pts[ib]
            if not _same_window_epoch(a[2], b[2]):
                continue
            rise = b[1] - a[1]
            if rise < 0:
                continue
            a_sec, b_sec = a[0], b[0]
            others = 0.0
            k = bisect.bisect_left(starts, b_sec) - 1
            while k >= 0 and prefix_max_end[k] > a_sec:
                if k != idx:
                    s2, e2, d2, c2, _ = spans[k]
                    if e2 > a_sec:
                        lo = s2 if s2 > a_sec else a_sec
                        hi = e2 if e2 < b_sec else b_sec
                        ov = hi - lo
                        if ov > 0:
                            others += c2 * (1.0 if ov >= d2 else ov / d2)
                k -= 1
            out.append({"worker": worker, "role": role,
                        "bucket": bucket, "pct": round(rise * cost / (cost + others), 3)})
    return out


def burn_table(samples: list) -> dict:
    """Median % per `"worker|role"` (and `"*|role"`) per bucket, from `measure_job_burns`; a cell
    needs `MIN_BURN_SAMPLES` jobs. Values: `{"pct": median, "n": samples}`."""
    groups: dict = {}
    for s in samples or []:
        for key in (f"{s['worker']}|{s['role']}", f"*|{s['role']}"):
            groups.setdefault(key, {}).setdefault(s["bucket"], []).append(float(s["pct"]))
    out: dict = {}
    for key, buckets in groups.items():
        for bucket, vals in buckets.items():
            if len(vals) >= MIN_BURN_SAMPLES:
                out.setdefault(key, {})[bucket] = {"pct": round(statistics.median(vals), 2), "n": len(vals)}
    return out


def learned_burn(burns: dict, worker: str | None, role: str, bucket: str) -> float | None:
    """The learned % of `bucket` one `(worker, role)` job uses; the role's median when the worker
    has too few jobs; None when nothing is learned."""
    for key in (f"{worker or ''}|{role}", f"*|{role}"):
        cell = ((burns or {}).get(key) or {}).get(bucket)
        if cell and isinstance(cell.get("pct"), (int, float)) and cell["pct"] > 0:
            return float(cell["pct"])
    return None


def window_pace(w: dict, series: list, now: str) -> dict | None:
    """Pace of one live window: % per hour (the faster of the window average and the recent
    rate), when the rest runs out, and whether that is before the reset. None while too little
    of the window has gone to judge."""
    used, rem, left_s, wm = w.get("used_pct"), w.get("remaining_pct"), w.get("resets_in_s"), w.get("window_minutes")
    if not all(isinstance(v, (int, float)) for v in (used, rem, left_s, wm)) or wm <= 0:
        return None
    span = float(wm) * 60.0
    elapsed = span - float(left_s)
    if elapsed < min(MIN_PACE_ELAPSED_S, span * 0.2):
        return None
    rate = float(used) / elapsed                       # % per second over the whole window so far
    look = max(1800.0, min(6 * 3600.0, span * 0.1))
    past = _point_before(series or [], ids.add_seconds(now, -look), look)
    if past and _same_window(past[2], w.get("resets_at")):
        gap = ids.seconds_between(now, past[0])
        if gap > 0:
            rate = max(rate, (float(used) - past[1]) / gap)
    out = {"rate_pct_h": round(rate * 3600.0, 2), "runs_out": False, "runs_out_in_s": None,
           "runs_out_in": None, "left_at_reset_pct": round(float(rem) - rate * float(left_s), 1)}
    if rate > 0:
        secs = float(rem) / rate
        out["runs_out_in_s"] = int(secs)
        out["runs_out_in"] = format_countdown(secs)
        out["runs_out"] = secs < float(left_s)
    return out


def window_status(w: dict, warn_pct: float, crit_pct: float, warn_runout_s: float = WARN_RUNOUT_S) -> str:
    """ok / warn / critical for one live window: by pace when the window has a pace verdict
    (running out before the reset within `warn_runout_s` warns; under 2h of runway or less than
    one reference job left is critical), else by the plain % thresholds."""
    rem = w.get("remaining_pct")
    if not isinstance(rem, (int, float)):
        return "unknown"
    p = w.get("pace_verdict")
    if not p:
        return "critical" if rem <= crit_pct else "warn" if rem <= warn_pct else "ok"
    bl = w.get("jobs_left")
    left_s = w.get("resets_in_s") or 0
    if isinstance(bl, (int, float)) and bl < 1 and left_s > 3600:
        return "critical"
    if p.get("runs_out"):
        secs = p.get("runs_out_in_s") or 0
        if secs <= CRITICAL_RUNOUT_S:
            return "critical"
        if secs <= warn_runout_s:
            return "warn"
    return "ok"


_RANK = {"ok": 0, "unknown": 0, "warn": 1, "critical": 2}


def _job_name(ref: dict | None) -> str:
    if not ref:
        return "jobs"
    worker = ref.get("worker") or "*"
    return f"{ref.get('role') or 'build'} jobs" if worker == "*" else f"{worker} {ref.get('role') or 'build'}s"


def alert_text(eff: dict) -> str:
    """The low-quota message: plan, the window that triggered it, jobs left, pace and reset."""
    agent, account, status = eff.get("agent"), eff.get("account"), eff.get("status")
    plan = f" {eff['plan']}" if eff.get("plan") else ""
    w = next((x for x in eff.get("windows") or [] if x.get("label") == eff.get("status_window")), None)
    if not w or not isinstance(w.get("remaining_pct"), (int, float)):
        rem = eff.get("effective_remaining_pct")
        rem_s = f"{rem:.0f}%" if isinstance(rem, (int, float)) else "unknown"
        reset = f" Resets in {eff['resets_in']}." if eff.get("resets_in") else ""
        return f"Low quota ({status}): {agent}{plan} ({account}) has {rem_s} left (source: {eff.get('source')}).{reset}"
    parts = [f"Low quota ({status}): {agent}{plan} · {w['label']} has {w['remaining_pct']:.0f}% left"]
    if isinstance(w.get("jobs_left"), (int, float)):
        parts[0] += f" (≈ {w['jobs_left']:.0f} {_job_name(eff.get('ref_job'))})"
    parts[0] += "."
    p = w.get("pace_verdict") or {}
    if p.get("runs_out_in"):
        parts.append(f"At {p['rate_pct_h']:.1f}%/h it runs out in {p['runs_out_in']}.")
    if w.get("resets_in"):
        parts.append(f"Resets in {w['resets_in']}.")
    return " ".join(parts)


# --- historical cost estimator ---------------------------------------------------

class CostEstimator:
    """Estimates expected cost/tokens/duration/quota-% per `(worker, role, agent)` from
    Roci's `usage_ledger` (including seeded rows) and `[quotas.estimates]` config."""

    def __init__(self, store, config=None):
        self.store = store
        self.config = config

    def _qcfg(self) -> dict:
        return quota_config(self.config)

    def _agent_budget_usd(self, agent: str | None) -> float | None:
        if not agent:
            return None
        agents = self._qcfg().get("agents")
        if not isinstance(agents, dict):
            return None
        ac = agents.get(agent)
        if isinstance(ac, dict) and isinstance(ac.get("window_usd_budget"), (int, float)):
            val = float(ac["window_usd_budget"])
            return val if val > 0 else None
        return None

    def _config_baseline(self, worker: str | None, role: str, agent: str | None) -> dict | None:
        ests = self._qcfg().get("estimates")
        if not isinstance(ests, dict):
            return None
        # Lookup order: [quotas.estimates.<worker>.<role>.<agent>],
        # [quotas.estimates.<worker>.<role>], [quotas.estimates.<role>.<agent>],
        # [quotas.estimates.<role>]
        candidates = []
        if worker and isinstance(ests.get(worker), dict):
            wt = ests[worker]
            if isinstance(wt.get(role), dict):
                rt = wt[role]
                if agent and isinstance(rt.get(agent), dict):
                    candidates.append(rt[agent])
                if any(k in rt for k in ("cost_usd", "tokens", "duration_s", "turns")):
                    candidates.append(rt)
        if isinstance(ests.get(role), dict):
            rt = ests[role]
            if agent and isinstance(rt.get(agent), dict):
                candidates.append(rt[agent])
            if any(k in rt for k in ("cost_usd", "tokens", "duration_s", "turns")):
                candidates.append(rt)
        return candidates[0] if candidates else None

    def _summarize(self, rows: list, source: str, worker: str, role: str, agent: str) -> dict:
        costs = [float(r["cost_usd"]) for r in rows if isinstance(r.get("cost_usd"), (int, float)) and r["cost_usd"] > 0]
        tokens = [int(r["tokens"]) for r in rows if isinstance(r.get("tokens"), (int, float)) and r["tokens"] > 0]
        durs = [float(r["duration_s"]) for r in rows if isinstance(r.get("duration_s"), (int, float)) and r["duration_s"] > 0]
        turns = [int(r["turns"]) for r in rows if isinstance(r.get("turns"), (int, float)) and r["turns"] > 0]
        med_cost = round(statistics.median(costs), 2) if costs else 0.0
        avg_cost = round(sum(costs) / len(costs), 2) if costs else 0.0
        med_tok = int(round(statistics.median(tokens))) if tokens else 0
        med_dur = round(statistics.median(durs), 1) if durs else 0.0
        med_turns = int(round(statistics.median(turns))) if turns else 0
        budget = self._agent_budget_usd(agent)
        est_pct = round(100.0 * med_cost / budget, 2) if budget and med_cost > 0 else None
        return {
            "worker": worker,
            "role": role,
            "agent": agent,
            "samples": len(rows),
            "median_cost_usd": med_cost,
            "avg_cost_usd": avg_cost,
            "est_cost_usd": med_cost,
            "median_tokens": med_tok,
            "median_duration_s": med_dur,
            "median_turns": med_turns,
            "est_pct": est_pct,
            "source": source,
        }

    def estimate(self, worker: str, role: str = "build", agent: str = "") -> dict:
        """Return historical cost/burn estimate for `(worker, role, agent)`."""
        role = (role or "build").strip().lower()
        # Exclude guessed `estimated` rows so prior fallbacks never compound into fake history.
        # 1) Exact (worker, role, agent)
        rows = (self.store.list_usage(worker=worker, role=role, agent=agent or None, limit=200,
                                      exclude_sources=("estimated",))
                if agent else [])
        if rows:
            return self._summarize(rows, "history", worker, role, agent)
        # 2) (worker, role, any agent)
        rows = self.store.list_usage(worker=worker, role=role, limit=200, exclude_sources=("estimated",))
        if rows:
            return self._summarize(rows, "history_worker_role", worker, role, agent)
        # 3) (any worker, role, agent)
        if agent:
            rows = self.store.list_usage(role=role, agent=agent, limit=200, exclude_sources=("estimated",))
            if rows:
                return self._summarize(rows, "history_role_agent", worker, role, agent)
        # 4) Configured baseline
        cfg = self._config_baseline(worker, role, agent)
        if cfg:
            cost = float(cfg.get("cost_usd", FALLBACK_ESTIMATE["cost_usd"]))
            budget = self._agent_budget_usd(agent)
            return {
                "worker": worker,
                "role": role,
                "agent": agent,
                "samples": 0,
                "median_cost_usd": round(cost, 2),
                "avg_cost_usd": round(cost, 2),
                "est_cost_usd": round(cost, 2),
                "median_tokens": int(cfg.get("tokens", FALLBACK_ESTIMATE["tokens"])),
                "median_duration_s": float(cfg.get("duration_s", FALLBACK_ESTIMATE["duration_s"])),
                "median_turns": int(cfg.get("turns", FALLBACK_ESTIMATE["turns"])),
                "est_pct": round(100.0 * cost / budget, 2) if budget and cost > 0 else None,
                "source": "config",
            }
        # 5) Built-in role default
        base = DEFAULT_ROLE_ESTIMATES.get(role, FALLBACK_ESTIMATE)
        cost = float(base["cost_usd"])
        budget = self._agent_budget_usd(agent)
        return {
            "worker": worker,
            "role": role,
            "agent": agent,
            "samples": 0,
            "median_cost_usd": round(cost, 2),
            "avg_cost_usd": round(cost, 2),
            "est_cost_usd": round(cost, 2),
            "median_tokens": int(base["tokens"]),
            "median_duration_s": float(base["duration_s"]),
            "median_turns": int(base["turns"]),
            "est_pct": round(100.0 * cost / budget, 2) if budget and cost > 0 else None,
            "source": "default",
        }

    def all_estimates(self, *, exclude_agents=()) -> list[dict]:
        """Aggregated historical estimates for every `(worker, role, agent)` observed in `usage_ledger`."""
        rows = self.store.list_usage(limit=2000, exclude_agents=exclude_agents, exclude_sources=("estimated",))
        groups: dict[tuple, list] = {}
        for r in rows:
            w = r.get("worker") or ""
            role = (r.get("role") or "build").lower()
            ag = r.get("agent") or ""
            if w and ag:
                groups.setdefault((w, role, ag), []).append(r)
        out = [self._summarize(rs, "history", w, role, ag)
               for (w, role, ag), rs in sorted(groups.items())]
        return out


# --- quota tracker & alerts ------------------------------------------------------

class QuotaTracker:
    """Manages per-(account, agent) quota state, cooldowns, rolling usage, and deduped alerts."""

    def __init__(self, store, config=None, *, clock=ids.utc_now):
        self.store = store
        self.config = config
        self.clock = clock
        self.estimator = CostEstimator(store, config)
        self._learn_lock = threading.Lock()

    def _qcfg(self) -> dict:
        return quota_config(self.config)

    def account_for(self, machine: str | None, agent: str) -> str:
        accts = machine_accounts(self.config, machine or "")
        return accts.get(agent) or DEFAULT_ACCOUNT

    def agent_cfg(self, agent: str) -> dict:
        agents = self._qcfg().get("agents")
        if isinstance(agents, dict) and isinstance(agents.get(agent), dict):
            return dict(agents[agent])
        return {}

    def _window_hours(self, agent: str, row: dict | None = None) -> float:
        ac = self.agent_cfg(agent)
        if isinstance(ac.get("window_hours"), (int, float)) and ac["window_hours"] > 0:
            return float(ac["window_hours"])
        wm = (row or {}).get("window_minutes")
        if isinstance(wm, (int, float)) and wm > 0:
            return float(wm) / 60.0
        return DEFAULT_WINDOW_HOURS

    def _warn_pct(self, agent: str) -> float:
        ac = self.agent_cfg(agent)
        v = ac.get("warn_remaining_pct", self._qcfg().get("warn_remaining_pct", DEFAULT_WARN_PCT))
        return float(v) if isinstance(v, (int, float)) else DEFAULT_WARN_PCT

    def _critical_pct(self, agent: str) -> float:
        ac = self.agent_cfg(agent)
        v = ac.get("critical_remaining_pct", self._qcfg().get("critical_remaining_pct", DEFAULT_CRITICAL_PCT))
        return float(v) if isinstance(v, (int, float)) else DEFAULT_CRITICAL_PCT

    def _warn_runout_s(self, agent: str) -> float:
        ac = self.agent_cfg(agent)
        v = ac.get("warn_runout_hours", self._qcfg().get("warn_runout_hours"))
        return float(v) * 3600.0 if isinstance(v, (int, float)) and v > 0 else WARN_RUNOUT_S

    def effective_quota(self, account: str, agent: str, now: str | None = None) -> dict:
        """Compute effective live quota view for `(account, agent)` combining probe, cooldown,
        and rolling window ledger."""
        now = now or self.clock()
        row = self.store.get_quota(account, agent) or {"account": account, "agent": agent}
        wh = self._window_hours(agent, row)
        since = ids.add_seconds(now, -int(wh * 3600))
        rolling = self.store.window_usage(account, agent, since)
        rolling["window_hours"] = round(wh, 2)

        cooldown_until = row.get("cooldown_until")
        cooldown_in_s = None
        in_cooldown = False
        if cooldown_until:
            diff = ids.seconds_between(cooldown_until, now)
            if diff > 0:
                in_cooldown = True
                cooldown_in_s = int(diff)
            else:
                cooldown_until = None

        resets_at = row.get("resets_at")
        resets_in_s = None
        probed_rem = row.get("remaining_pct")
        probed_used = row.get("used_pct")
        source = row.get("source") or "unknown"
        window_minutes = row.get("window_minutes")
        extra = row.get("extra") if isinstance(row.get("extra"), dict) else {}
        stale_s = self._qcfg().get("stale_after_s")
        stale_s = int(stale_s) if isinstance(stale_s, (int, float)) and stale_s > 0 else DEFAULT_STALE_S
        windows = [v for v in (window_view(w, now, stale_s) for w in extra.get("windows") or []) if v]
        if windows:
            # the summary is the tightest live window that names no model (else any live window)
            live = applicable_windows(windows)
            tight = min(live, key=lambda w: (w["remaining_pct"], w.get("resets_at") or "")) if live else None
            probed_rem = tight["remaining_pct"] if tight else None
            probed_used = tight["used_pct"] if tight else None
            resets_at = tight["resets_at"] if tight else None
            window_minutes = tight["window_minutes"] if tight else window_minutes
            if tight is None:
                source = "expired"
        if resets_at:
            rdiff = ids.seconds_between(resets_at, now)
            if rdiff > 0:
                resets_in_s = int(rdiff)
            else:
                # the reading is from before its window reset: it says nothing about now
                resets_in_s = 0
                if probed_rem is not None:
                    probed_rem = None
                    probed_used = None
                    source = "expired"

        # Rolling-ledger budget estimate when no live percentage probe is available.
        ac = self.agent_cfg(agent)
        budget = ac.get("window_usd_budget")
        est_rem = None
        if isinstance(budget, (int, float)) and budget > 0:
            est_rem = round(max(0.0, 100.0 * (1.0 - rolling["cost_usd"] / float(budget))), 1)

        eff_rem = probed_rem if probed_rem is not None else est_rem
        eff_source = source if probed_rem is not None else ("ledger_estimate" if est_rem is not None else source)
        probed_at = extra.get("probed_at") if isinstance(extra.get("probed_at"), str) else None
        stale = bool(probed_rem is not None and probed_at and ids.seconds_between(now, probed_at) > stale_s)

        warn_pct = self._warn_pct(agent)
        crit_pct = self._critical_pct(agent)
        burns, series, ref = self._learned(account, agent, now)
        worst = None
        for w in windows:
            if w.get("expired") or not isinstance(w.get("remaining_pct"), (int, float)):
                continue
            bucket = str(w.get("bucket") or w.get("label"))
            w["pace_verdict"] = window_pace(w, series.get(bucket) or [], now)
            per = learned_burn(burns, ref[0], ref[1], bucket) if ref else None
            if per:
                w["job_pct"] = per
                w["jobs_left"] = round(float(w["remaining_pct"]) / per, 1)
            w["status"] = window_status(w, warn_pct, crit_pct, self._warn_runout_s(agent))
        for w in applicable_windows(windows):
            if worst is None or _RANK.get(w.get("status"), 0) > _RANK.get(worst.get("status"), 0):
                worst = w
        if in_cooldown:
            status = "cooldown"
        elif worst is not None and worst.get("status") not in (None, "unknown"):
            status = worst["status"]
        elif eff_rem is None:
            status = "unknown"
        elif eff_rem <= crit_pct:
            status = "critical"
        elif eff_rem <= warn_pct:
            status = "warn"
        else:
            status = "ok"

        return {
            "account": account,
            "agent": agent,
            "machine": row.get("machine"),
            "remaining_pct": probed_rem,
            "estimated_remaining_pct": est_rem,
            "effective_remaining_pct": eff_rem,
            "used_pct": probed_used,
            "window_minutes": window_minutes or int(wh * 60),
            "resets_at": resets_at,
            "resets_in_s": resets_in_s,
            "resets_in": format_countdown(resets_in_s) if resets_in_s is not None else None,
            "cooldown_until": cooldown_until,
            "cooldown_in_s": cooldown_in_s,
            "cooldown_in": format_countdown(cooldown_in_s) if cooldown_in_s is not None else None,
            "cooldown_reason": row.get("cooldown_reason") if in_cooldown else None,
            "plan": row.get("plan") or ac.get("plan"),
            "source": eff_source,
            "status": status,
            "warn_remaining_pct": warn_pct,
            "critical_remaining_pct": crit_pct,
            "rolling_window": rolling,
            "updated": row.get("updated"),
            "probed_at": probed_at,
            "stale": stale,
            "windows": windows,
            "status_window": worst.get("label") if worst is not None else None,
            "ref_job": {"worker": ref[0], "role": ref[1]} if ref else None,
            "burns": burns,
        }

    def _learned(self, account: str, agent: str, now: str) -> tuple:
        """`(burns, series, ref)` for `(account, agent)`: the learned per-job burn table, the
        reading series per bucket, and the reference job `(worker, role)` that builds-left counts
        in (the build worker with the most measured jobs). Single-flight cached per 5 minutes."""
        cache = self.__dict__.setdefault("_learn_cache", {})
        key = (account, agent)
        hit = cache.get(key)
        if hit:
            try:
                if abs(ids.seconds_between(now, hit[0])) < 300.0:
                    return hit[1]
            except ValueError:
                pass
        lock = self.__dict__.setdefault("_learn_lock", threading.Lock())
        with lock:
            hit = cache.get(key)
            if hit:
                try:
                    if abs(ids.seconds_between(now, hit[0])) < 300.0:
                        return hit[1]
                except ValueError:
                    pass
            since = ids.add_seconds(now, -READING_KEEP_S)
            readings = self.store.list_quota_readings(account, agent, since)
            jobs = [r for r in self.store.list_usage(account=account, agent=agent, since=since)
                    if (r.get("source") or "") != "seed"]
            burns = burn_table(measure_job_burns(jobs, readings)) if readings and jobs else {}
            ref, best_n = None, 0
            for bkey, buckets in burns.items():
                worker, role = bkey.split("|", 1)
                if role != "build":
                    continue
                n = max((c.get("n") or 0) for c in buckets.values())
                if worker != "*" and n > best_n:
                    ref, best_n = (worker, role), n
            if ref is None and "*|build" in burns:
                ref = ("*", "build")
            val = (burns, _reading_series(readings), ref)
            cache[key] = (now, val)
            return val

    def _record_readings(self, account: str, agent: str, windows: list, now: str) -> None:
        added = False
        for w in windows or []:
            if not isinstance(w, dict) or not isinstance(w.get("used_pct"), (int, float)):
                continue
            if self.store.add_quota_reading(account, agent, str(w.get("bucket") or w.get("label")),
                                            w.get("probed_at") or now, float(w["used_pct"]),
                                            w.get("resets_at"), w.get("window_minutes")):
                added = True
        stamp = self.__dict__.get("_pruned_at")
        if not stamp or ids.seconds_between(now, stamp) > 3600:
            self.store.prune_quota_readings(ids.add_seconds(now, -READING_KEEP_S))
            self._pruned_at = now
        if added:
            self.__dict__.get("_learn_cache", {}).pop((account, agent), None)

    def ingest_probe(self, machine: str, agent: str, probe: dict, now: str | None = None,
                     *, account: str | None = None) -> dict:
        """Persist a runner probe or explicit quota report for `(account, agent)` and check alerts."""
        now = now or self.clock()
        acct = account or probe.get("account") or self.account_for(machine, agent)
        cur = self.store.get_quota(acct, agent) or {}
        cur_extra = cur.get("extra") if isinstance(cur.get("extra"), dict) else {}
        cur_at = cur_extra.get("probed_at")
        probe_at = probe.get("probed_at")
        wins = probe.get("windows")
        has_wins = isinstance(wins, list) and any(isinstance(w, dict) for w in wins)
        if has_wins and probe_at and cur_at and probe_at <= cur_at:
            new_wins = [w for w in wins if isinstance(w, dict) and w.get("label")]
            new_cd = bool(
                (probe.get("cooldown_until")
                 and (not cur.get("cooldown_until") or probe["cooldown_until"] > cur["cooldown_until"]))
                or (probe.get("rate_limit_reached") and probe.get("resets_at")
                    and probe["resets_at"] != cur.get("cooldown_until"))
            )
            if probe_at == cur_at and new_wins == cur_extra.get("windows") and not new_cd:
                eff = self.effective_quota(acct, agent, now)
                if cur.get("status") != eff["status"]:
                    self.store.upsert_quota(acct, agent, status=eff["status"], updated=now)
                    self._maybe_alert(acct, agent, eff, now)
                return eff
            if probe_at < cur_at:
                # an older reading than the stored one (a runner's cached probe after a fresh refresh):
                # keep only what it says about a cooldown
                probe = {k: v for k, v in probe.items() if k in ("cooldown_until", "cooldown_reason", "agent")}
                if not new_cd and cur:
                    return self.effective_quota(acct, agent, now)
        fields: dict[str, Any] = {"machine": machine, "updated": now}
        for k in ("remaining_pct", "used_pct", "window_minutes", "resets_at", "plan", "source", "extra"):
            if k in probe and probe[k] is not None:
                fields[k] = probe[k]
        extra = dict(cur_extra)
        if isinstance(probe.get("extra"), dict):
            extra.update(probe["extra"])
        wins = probe.get("windows")
        if isinstance(wins, list) and any(isinstance(w, dict) for w in wins):
            # a fresh window list replaces the old one whole (a bucket gone from the answer is gone)
            extra["windows"] = [w for w in wins if isinstance(w, dict) and w.get("label")]
            extra["probed_at"] = probe.get("probed_at") or now
            self._record_readings(acct, agent, extra["windows"], probe.get("probed_at") or now)
            extra["probe_machine"] = machine
            for k in ("reset_credits",):
                if probe.get(k) is not None:
                    extra[k] = probe[k]
        elif probe.get("remaining_pct") is not None and cur_extra.get("windows"):
            # a plain reading (no windows) replaces the window list it supersedes
            extra.pop("windows", None)
            extra["probed_at"] = probe.get("probed_at") or now
        if extra != cur_extra or "extra" in fields:
            fields["extra"] = extra
        # Never overwrite a fresher live remaining_pct with an "unknown" probe from another machine.
        if probe.get("remaining_pct") is None and cur.get("remaining_pct") is not None:
            fields.pop("remaining_pct", None)
            fields.pop("used_pct", None)
            if cur.get("source") not in (None, "unknown"):
                fields["source"] = cur["source"]
        if probe.get("cooldown_until"):
            cu = probe["cooldown_until"]
            if not cur.get("cooldown_until") or cu > cur["cooldown_until"]:
                fields["cooldown_until"] = cu
                if probe.get("cooldown_reason"):
                    fields["cooldown_reason"] = str(probe["cooldown_reason"])[:240]
        elif probe.get("rate_limit_reached") and probe.get("resets_at"):
            fields["cooldown_until"] = probe["resets_at"]
            fields["cooldown_reason"] = "provider probe reported rate limit reached"
        self.store.upsert_quota(acct, agent, **fields)
        eff = self.effective_quota(acct, agent, now)
        self.store.upsert_quota(acct, agent, status=eff["status"])
        self._maybe_alert(acct, agent, eff, now)
        return eff

    def record_rate_limit(self, account: str | None, agent: str, *, machine: str | None = None,
                          cooldown_until: str, reason: str, job: str | None = None,
                          now: str | None = None) -> dict:
        """Reactive rate-limit capture: set cooldown, emit event, alert once."""
        now = now or self.clock()
        acct = account or self.account_for(machine, agent)
        cur = self.store.get_quota(acct, agent) or {}
        prev_cu = cur.get("cooldown_until") or ""
        cu = cooldown_until if cooldown_until > prev_cu else prev_cu
        self.store.upsert_quota(
            acct, agent, machine=machine or cur.get("machine"),
            cooldown_until=cu, cooldown_reason=str(reason or "rate limited")[:240],
            status="cooldown", updated=now,
        )
        self.store.record(Event(
            "quota.rate_limited",
            {"account": acct, "agent": agent, "machine": machine, "cooldown_until": cu,
             "reason": str(reason or "rate limited")[:240], "job": job},
            source=f"runner:{machine}" if machine else "core",
            actor="core", job=job,
            key=f"quota:rl:{acct}:{agent}:{cu[:16]}", ts=now,
        ))
        eff = self.effective_quota(acct, agent, now)
        self._maybe_alert(acct, agent, eff, now)
        return eff

    def _maybe_alert(self, account: str, agent: str, eff: dict, now: str) -> None:
        """Send one deduped low-quota or cooldown alert via event + `telegram.send` effect."""
        cfg = self._qcfg()
        status = eff["status"]
        if cfg.get("alerts") is False or (status == "warn" and cfg.get("warn_alerts") is False):
            return
        row = self.store.get_quota(account, agent) or {}
        if status == "cooldown" and eff.get("cooldown_until"):
            cu = eff["cooldown_until"]
            if row.get("cooldown_alerted_until") == cu:
                return
            self.store.upsert_quota(account, agent, cooldown_alerted_until=cu)
            wait = eff.get("cooldown_in") or format_countdown(eff.get("cooldown_in_s"))
            text = (f"Quota cooldown: {agent} ({account}) hit rate limit — paused for auto-routing "
                    f"until {cu} (resets in {wait}).")
            if eff.get("cooldown_reason"):
                text += f" Reason: {eff['cooldown_reason'][:140]}"
            self._emit_alert(account, agent, "cooldown", text, cu, now)
            return
        if status in ("warn", "critical"):
            # Dedupe per reset window (or 6 hours if no reset timestamp)
            win_tag = eff.get("resets_at") or now[:13]
            last_alert = row.get("warn_alerted_at") or ""
            if last_alert == f"{status}:{win_tag}":
                return
            if last_alert and ":" in last_alert and not eff.get("resets_at"):
                # At most once per 6 hours when no reset timestamp exists
                try:
                    prev_ts = last_alert.split(":", 1)[1]
                    if len(prev_ts) == 13 and ids.seconds_between(now, prev_ts + ":00:00Z") < 6 * 3600:
                        return
                except ValueError:
                    pass
            self.store.upsert_quota(account, agent, warn_alerted_at=f"{status}:{win_tag}")
            text = alert_text(eff)
            self._emit_alert(account, agent, status, text, win_tag, now)

    def _emit_alert(self, account: str, agent: str, level: str, text: str, tag: str, now: str) -> None:
        key = f"quota:alert:{account}:{agent}:{level}:{tag}"
        self.store.record(Event(
            "quota.alert",
            {"account": account, "agent": agent, "level": level, "text": text},
            source="core", actor="core", key=key, ts=now,
        ))
        # Request an auto telegram.send effect so the owner is notified once (respects quiet hours / live list).
        self.store.record(Event(
            "effect.requested",
            {"kind": "telegram.send", "policy": "auto", "describe": {},
             "payload": {"kind": "problem" if level == "cooldown" else "brief",
                         "title": f"Quota {level}: {agent}", "text": text}},
            source="core", actor="core", key=f"{key}:tg", ts=now,
        ))

    def _job_started_at(self, job: dict, sessions: list) -> str | None:
        """Actual execution start time for a job, ignoring queue wait before start."""
        jid = job.get("id")
        if jid and hasattr(self.store, "events"):
            for ev_type in ("job.started", "session.started"):
                evs = [e for e in self.store.events(job=jid, type=ev_type) if not e.rejected and e.ts]
                if evs:
                    return evs[-1].ts
        sess_ts = [s.get("started") or s.get("created") or s.get("last_seen")
                   for s in (sessions or []) if isinstance(s, dict)
                   and (s.get("started") or s.get("created") or s.get("last_seen"))]
        if sess_ts:
            return min(sess_ts)
        return job.get("created")

    def record_job_completion(self, job: dict, sessions: list, result: dict | None,
                              outcome: str, now: str | None = None) -> dict | None:
        """Record rolling window usage and update `routing_audit` actuals when a job ends."""
        if not isinstance(job, dict) or not job.get("id"):
            return None
        now = now or self.clock()
        agent = job.get("agent")
        if not agent or agent in ("none", "auto"):
            return None
        machine = job.get("machine")
        account = self.account_for(machine, agent)
        worker = job.get("worker") or ""
        role = job_role(job)
        started = self._job_started_at(job, sessions)
        duration_s = max(0.0, ids.seconds_between(now, started)) if started else 0.0
        turns = sum(int(s.get("turn") or 0) for s in (sessions or []) if isinstance(s, dict))

        usage = (result or {}).get("usage") if isinstance(result, dict) else None
        usage = usage if isinstance(usage, dict) else {}
        in_tok = int(usage.get("input_tokens") or 0)
        out_tok = int(usage.get("output_tokens") or 0)
        tokens = int(usage.get("tokens") or (in_tok + out_tok) or 0)
        if isinstance(usage.get("turns"), int) and usage["turns"] > turns:
            turns = usage["turns"]
        cost_usd = float(usage.get("cost_usd")) if isinstance(usage.get("cost_usd"), (int, float)) else None
        source = "actual"
        if cost_usd is None:
            est = self.estimator.estimate(worker, role, agent)
            cost_usd = float(est.get("est_cost_usd") or 0.0)
            if tokens == 0:
                tokens = int(est.get("median_tokens") or 0)
            source = "estimated"
        row = {
            "ts": now,
            "account": account,
            "agent": agent,
            "machine": machine,
            "worker": worker,
            "role": role,
            "job": job["id"],
            "goal": job.get("goal"),
            "model": usage.get("model"),
            "turns": turns,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "tokens": tokens,
            "duration_s": round(duration_s, 1),
            "cost_usd": round(cost_usd, 4),
            "outcome": outcome,
            "source": source,
        }
        self.store.record_usage(row)
        self.store.complete_routing_audit(
            job["id"], outcome=outcome, actual_duration_s=round(duration_s, 1),
            actual_tokens=tokens, actual_turns=turns, actual_cost_usd=round(cost_usd, 4),
            completed_at=now,
        )
        # Refresh status & check alert thresholds after recording usage.
        eff = self.effective_quota(account, agent, now)
        self.store.upsert_quota(account, agent, status=eff["status"], updated=now)
        self._maybe_alert(account, agent, eff, now)
        return row

    def all_effective(self, now: str | None = None, registry=None) -> list[dict]:
        """All known `(account, agent)` quota states (DB rows + configured agents + registry agents)."""
        now = now or self.clock()
        keys: set[tuple[str, str]] = set()
        for r in self.store.list_quotas():
            keys.add((r["account"], r["agent"]))
        qcfg = self._qcfg()
        for a, acct in (qcfg.get("accounts") or {}).items():
            if isinstance(acct, str) and acct.strip():
                keys.add((acct.strip(), str(a)))
        for a in (qcfg.get("agents") or {}):
            keys.add((self.account_for(None, str(a)), str(a)))
        if registry is not None:
            for a in (getattr(registry, "agents", None) or {}):
                keys.add((self.account_for(None, a), a))
        off = set(agents_fully_off(self.config))
        return [self.effective_quota(acct, ag, now) for acct, ag in sorted(keys, key=lambda x: (x[1], x[0]))
                if ag not in off]

    def snapshot(self, now: str | None = None, registry=None) -> dict:
        """Full JSON payload for `GET /v1/quotas`."""
        now = now or self.clock()
        accounts = self.all_effective(now, registry=registry)
        alerts = [
            {
                "account": a["account"],
                "agent": a["agent"],
                "status": a["status"],
                "remaining_pct": a["effective_remaining_pct"],
                "cooldown_until": a["cooldown_until"],
                "cooldown_in": a["cooldown_in"],
                "resets_at": a["resets_at"],
                "resets_in": a["resets_in"],
                "reason": a.get("cooldown_reason"),
            }
            for a in accounts if a["status"] in ("warn", "critical", "cooldown")
        ]
        off = agents_fully_off(self.config)
        return {
            "time": now,
            "accounts": accounts,
            "estimates": self.estimator.all_estimates(exclude_agents=off),
            "agents_off": off,
            "alerts": alerts,
        }
