"""Login and pinned-model checks per agent, before a start or a resume (§ 11 rule 9).

Each agent a live worker runs on is checked inside the hc core when the runner has the hc
backend, else on the runner's own shell. The agent's registry entry (`agents/<name>.toml`) names
the strategies held here: `login_check` (`claude`: `claude auth status --json`; `codex`: `codex
login status`; `none`) and `model_check` (`codex_cache`; `none`). While an agent is logged out, or
a worker's pinned model for it is missing, that agent's jobs (or that worker's jobs on it) are not
started or resumed; jobs on other agents go on.

Pinned model:
- Codex: the `model=` in the worker args must be in `~/.codex/models_cache.json`, the list this
  Codex version and account can use (an old Codex sees fewer models). A list written by another
  Codex version (`client_version` differs from `codex --version`) proves nothing: unsure.
- Claude: no check. Claude Code keeps no local list of the models an account can use, so the
  only proof is a paid model turn. The core's own agent turns (`[agents] model`) already run on
  the same account and show a missing model as failed turns, and a worker whose model is gone
  ends its first turn in `error`, which recovery takes to the manager.

Quota (usage limits): each agent CLI is asked for its own live limits, the way it shows them to
its user, with no token read or sent by Roci:
- Codex: `codex app-server`, JSON-RPC `account/rateLimits/read` (every limit id, primary and
  secondary window).
- Claude: `claude -p --input-format stream-json`, control request `get_usage` (no model turn): the
  5-hour, weekly and model-scoped weekly windows.
- Antigravity: `agy -p /usage --output-format json` (no model turn): each model group's 5-hour and
  weekly bucket.
Each answer becomes a list of windows (`bucket`, `label`, `used_pct`, `remaining_pct`,
`window_minutes`, `resets_at`, `models`, `source`, `probed_at`). A window whose reset time has
passed is dropped: its reading belongs to the window before. When the live call fails, Codex falls
back to the newest rollout snapshot and the others report no reading.

The parsers are pure; `HostProbe` runs the commands (read-only) and reads the cache file.
"""

from __future__ import annotations

import datetime as dt
import glob
import json
import os
import re
import subprocess
import sys
import threading

from .. import ids

HOSTS = ("claude", "codex", "agy")   # the login strategies (an agent's `login_check`)
NAMES = {"claude": "Claude", "codex": "Codex", "agy": "Antigravity"}
LOGIN = {"claude": "claude auth login", "codex": "codex login", "agy": "agy"}
STATUS_ARGV = {"claude": ["claude", "auth", "status", "--json"], "codex": ["codex", "login", "status"],
               "agy": ["agy", "models"]}
MODEL_CHECKS = ("codex_cache",)
CODEX_MODELS = "~/.codex/models_cache.json"
CODEX_SESSIONS = "~/.codex/sessions"
CLAUDE_PROJECTS = "~/.claude/projects"
MAX_USAGE_BYTES = 16 * 1024 * 1024   # bounded scan cap per interactive session file
MAX_USAGE_GLOB = 64
QUOTA_PROBE_S = 300          # a live quota probe runs at most this often per agent (unless forced)
QUOTA_TIMEOUT_S = 25
WEEK_MIN, FIVE_H_MIN = 10080, 300


def parse_login(host: str, rc, out: str, err: str = "") -> bool | None:
    """True/False from the CLI's own auth check; None when the answer is unclear (carry on)."""
    if rc is None:
        return None
    if host == "claude":
        try:
            v = json.loads(out or "")
        except ValueError:
            return None
        return v.get("loggedIn") is True if isinstance(v, dict) and "loggedIn" in v else None
    if host == "codex":
        if rc == 0:
            return True
        return False if "not logged in" in f"{out}\n{err}".lower() else None
    if host == "agy":
        if rc == 0:
            return True
        return False if "please sign in" in f"{out}\n{err}".lower() else None
    return None


def pinned_model(agent, args) -> str | None:
    """The model a worker's args pin for an agent: its `model_flag` (`model=` = a `-c model=X`
    token, `--model` = the next arg), plus `--model X`, `--model=X`, `-m X`. `agent` is the
    registry entry or a name (`codex` reads `model=`)."""
    flag = getattr(agent, "model_flag", None) or ("model=" if agent == "codex" else "--model")
    args = [str(a) for a in args or []]
    for i, a in enumerate(args):
        nxt = args[i + 1] if i + 1 < len(args) else None
        if a in ("--model", "-m", flag) and nxt and not flag.endswith("="):
            return nxt.strip('"')
        if a in ("--model", "-m") and nxt:
            return nxt.strip('"')
        if a.startswith("--model="):
            return a.split("=", 1)[1].strip('"') or None
        if flag.endswith("=") and a.startswith(flag):
            return a[len(flag):].strip('"') or None
    return None


def model_missing(model: str, cache, version_out: str) -> bool | None:
    """True when the Codex model list for this Codex version lacks `model`; None when unsure
    (no list, an empty list, or a list written by another Codex version)."""
    if not model or not isinstance(cache, dict):
        return None
    slugs = {m.get("slug") for m in cache.get("models") or [] if isinstance(m, dict)}
    version = cache.get("client_version")
    if not slugs or not version or version not in (version_out or "").split():
        return None
    return model not in slugs


def parse_claude_auth(rc, out: str) -> dict:
    """Safe non-secret account/plan metadata from `claude auth status --json`."""
    if rc is None:
        return {}
    try:
        v = json.loads(out or "")
    except ValueError:
        return {}
    if not isinstance(v, dict):
        return {}
    info = {"logged_in": v.get("loggedIn") is True}
    plan = v.get("planTier") or v.get("subscriptionType")
    if isinstance(plan, str) and plan:
        info["plan"] = plan
    if isinstance(v.get("loginExpiresAt"), str) and v["loginExpiresAt"]:
        info["login_expires_at"] = v["loginExpiresAt"]
    return info


def window_label(minutes) -> str:
    """`Weekly`, `5-hour`, `Daily`, `3-day` … from a window's length in minutes."""
    if not isinstance(minutes, (int, float)) or minutes <= 0:
        return "Quota"
    m = int(minutes)
    if m == WEEK_MIN:
        return "Weekly"
    if m == 1440:
        return "Daily"
    if m % 1440 == 0:
        return f"{m // 1440}-day"
    if m % 60 == 0:
        return f"{m // 60}-hour"
    return f"{m}-minute"


def _iso(v) -> str | None:
    """An ISO UTC timestamp from epoch seconds or an ISO string (any offset); None when unclear."""
    if isinstance(v, bool) or v is None:
        return None
    try:
        if isinstance(v, (int, float)):
            if v <= 0:
                return None
            t = dt.datetime.fromtimestamp(float(v), tz=dt.timezone.utc)
        elif isinstance(v, str) and v.strip():
            t = dt.datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
            if t.tzinfo is None:
                t = t.replace(tzinfo=dt.timezone.utc)
        else:
            return None
    except (ValueError, OverflowError, OSError):
        return None
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_window(bucket: str, label: str, used, *, window_minutes=None, resets_at=None, models=(),
                source: str, now: str, group: str | None = None, active: bool = True) -> dict | None:
    """One quota window; None when `used` is not a number or its reset time has already passed
    (a reading from before the reset says nothing about the window now)."""
    if isinstance(used, bool) or not isinstance(used, (int, float)):
        return None
    ra = _iso(resets_at)
    if ra and ra <= now:
        return None
    used = round(max(0.0, min(100.0, float(used))), 1)
    w = {"bucket": bucket, "label": label, "used_pct": used, "remaining_pct": round(100.0 - used, 1),
         "window_minutes": int(window_minutes) if isinstance(window_minutes, (int, float)) and window_minutes > 0 else None,
         "resets_at": ra, "models": [str(m) for m in models if str(m).strip()], "source": source,
         "probed_at": now}
    if group:
        w["group"] = group
    if not active:
        w["active"] = False
    return w


def summarize(agent: str, windows: list, source: str, now: str, **extra) -> dict:
    """The probe dict a runner reports: the windows plus the tightest one as the top-level
    summary (`remaining_pct`, `resets_at`, …) older readers and `roci quotas` use."""
    wins = [w for w in windows if w]
    out = {"agent": agent, "source": source, "probed_at": now, "windows": wins}
    general = [w for w in wins if not w.get("models")] or wins
    if general:
        tight = min(general, key=lambda w: (w["remaining_pct"], w.get("resets_at") or ""))
        out.update({"used_pct": tight["used_pct"], "remaining_pct": tight["remaining_pct"],
                    "window_minutes": tight["window_minutes"], "resets_at": tight["resets_at"]})
    else:
        out["remaining_pct"] = None
    out.update({k: v for k, v in extra.items() if v is not None})
    return out


def hide_windows(q: dict | None, names) -> dict | None:
    """Drop the windows whose group or label starts with one of `names` (`[runner] quota_hide`),
    then re-pick the summary; None when nothing is left."""
    if not q or not names:
        return q
    pre = tuple(str(n).strip().lower() for n in names if str(n).strip())
    keep = [w for w in q.get("windows") or []
            if not str(w.get("group") or "").lower().startswith(pre)
            and not str(w.get("label") or "").lower().startswith(pre)]
    if len(keep) == len(q.get("windows") or []):
        return q
    if not keep:
        return None
    extra = {k: v for k, v in q.items() if k not in
             ("agent", "source", "probed_at", "windows", "used_pct", "remaining_pct", "window_minutes", "resets_at")}
    return summarize(q.get("agent"), keep, q.get("source"), q.get("probed_at"), **extra)


def parse_codex_rate_limits(rl: dict, now: str) -> dict | None:
    """Pure parser for a Codex rollout `rate_limits` object (`primary`/`secondary`, snake_case).
    A window whose `resets_at` has passed is dropped; None when no window is left."""
    if not isinstance(rl, dict):
        return None
    wins = []
    for key in ("primary", "secondary"):
        w = rl.get(key)
        if not isinstance(w, dict):
            continue
        wm = w.get("window_minutes")
        wins.append(make_window(f"codex-{key}", window_label(wm), w.get("used_percent"), window_minutes=wm,
                                resets_at=w.get("resets_at"), source="codex_session_log", now=now))
    wins = [w for w in wins if w]
    if not wins:
        return None
    return summarize("codex", wins, "codex_session_log", now,
                     plan=rl.get("plan_type") if isinstance(rl.get("plan_type"), str) else None,
                     rate_limit_reached=bool(rl.get("rate_limit_reached_type")))


def parse_codex_live(result: dict, now: str) -> dict | None:
    """`account/rateLimits/read` result from `codex app-server`: every limit id's primary and
    secondary window (camelCase, `resetsAt` in epoch seconds). Account ids are not kept."""
    if not isinstance(result, dict):
        return None
    limits = result.get("rateLimitsByLimitId")
    if not isinstance(limits, dict) or not limits:
        limits = {"codex": result.get("rateLimits")} if isinstance(result.get("rateLimits"), dict) else {}
    wins, plan, reached = [], None, False
    for lid in sorted(limits, key=lambda k: (k != "codex", k)):
        lim = limits[lid]
        if not isinstance(lim, dict):
            continue
        plan = plan or (lim.get("planType") if isinstance(lim.get("planType"), str) else None)
        reached = reached or bool(lim.get("rateLimitReachedType"))
        name = lim.get("limitName") or lim.get("normalModelSlug") or (None if lid == "codex" else lid)
        models = [lim["normalModelSlug"]] if isinstance(lim.get("normalModelSlug"), str) and lid != "codex" else []
        for key in ("primary", "secondary"):
            w = lim.get(key)
            if not isinstance(w, dict):
                continue
            wm = w.get("windowDurationMins")
            base = window_label(wm)
            wins.append(make_window(f"{lid}-{key}", f"{name} · {base}" if name else base, w.get("usedPercent"),
                                    window_minutes=wm, resets_at=w.get("resetsAt"), models=models,
                                    source="live_probe", now=now, group=str(name or "Codex")))
    wins = [w for w in wins if w]
    if not wins:
        return None
    rc = result.get("rateLimitResetCredits")
    credits = rc.get("availableCount") if isinstance(rc, dict) and isinstance(rc.get("availableCount"), int) else None
    return summarize("codex", wins, "live_probe", now, plan=plan, rate_limit_reached=reached,
                     reset_credits=credits)


CLAUDE_WINDOWS = (("five_hour", "5-hour", FIVE_H_MIN, None), ("seven_day", "Weekly", WEEK_MIN, None),
                  ("seven_day_opus", "Weekly · Opus", WEEK_MIN, "Opus"),
                  ("seven_day_sonnet", "Weekly · Sonnet", WEEK_MIN, "Sonnet"))


def parse_claude_usage(resp: dict, now: str) -> dict | None:
    """The `get_usage` control response of `claude -p --input-format stream-json`: the 5-hour and
    weekly windows plus each model-scoped weekly limit (`utilization` / `percent` are 0-100)."""
    if not isinstance(resp, dict) or not resp.get("rate_limits_available"):
        return None
    rl = resp.get("rate_limits")
    if not isinstance(rl, dict):
        return None
    wins, seen = [], set()
    for key, label, mins, model in CLAUDE_WINDOWS:
        w = rl.get(key)
        if isinstance(w, dict):
            wins.append(make_window(key, label, w.get("utilization"), window_minutes=mins, resets_at=w.get("resets_at"),
                                    models=[model] if model else [], source="live_probe", now=now))
            if model:
                seen.add(model.lower())
    scoped = []
    for lim in rl.get("limits") or []:
        if not isinstance(lim, dict) or lim.get("kind") != "weekly_scoped":
            continue
        m = ((lim.get("scope") or {}).get("model") or {}) if isinstance(lim.get("scope"), dict) else {}
        name = m.get("display_name") if isinstance(m, dict) else None
        if isinstance(name, str) and name.strip():
            scoped.append((name.strip(), lim.get("percent"), lim.get("resets_at"), lim.get("is_active") is not False))
    if not scoped:
        for ms in rl.get("model_scoped") or []:
            if isinstance(ms, dict) and isinstance(ms.get("display_name"), str):
                scoped.append((ms["display_name"].strip(), ms.get("utilization"), ms.get("resets_at"), True))
    for name, used, resets, active in scoped:
        if name.lower() in seen:
            continue
        seen.add(name.lower())
        wins.append(make_window("seven_day_" + re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_"),
                                f"Weekly · {name}", used, window_minutes=WEEK_MIN, resets_at=resets, models=[name],
                                source="live_probe", now=now, active=active))
    wins = [w for w in wins if w]
    if not wins:
        return None
    plan = resp.get("subscription_type") if isinstance(resp.get("subscription_type"), str) else None
    return summarize("claude", wins, "live_probe", now, plan=plan)


def _group_family(name: str) -> str:
    """`Gemini Models` -> `Gemini`, `Claude and GPT models` -> `Claude & GPT`."""
    n = re.sub(r"\s+models?$", "", (name or "").strip(), flags=re.I)
    return re.sub(r"\s+and\s+", " & ", n) or "Quota"


def parse_agy_usage(out: dict, now: str) -> dict | None:
    """`agy -p /usage --output-format json`: each model group's buckets (`window` 5h / weekly,
    `remaining_fraction` 0-1, `reset_time`); the group's model names scope its windows."""
    data = ((out or {}).get("command") or {}).get("data") if isinstance(out, dict) else None
    if not isinstance(data, dict):
        return None
    wins = []
    for g in data.get("groups") or []:
        if not isinstance(g, dict):
            continue
        fam = _group_family(str(g.get("name") or ""))
        desc = str(g.get("description") or "")
        mm = re.search(r"models within this group:\s*(.+)$", desc, re.I)
        models = [x.strip().rstrip(".") for x in mm.group(1).split(",")] if mm else [fam]
        for b in g.get("buckets") or []:
            if not isinstance(b, dict) or b.get("disabled"):
                continue
            frac = b.get("remaining_fraction")
            if isinstance(frac, bool) or not isinstance(frac, (int, float)):
                continue
            win = str(b.get("window") or "")
            mins = WEEK_MIN if win == "weekly" else FIVE_H_MIN if win == "5h" else None
            label = window_label(mins) if mins else str(b.get("name") or "Quota")
            wins.append(make_window(str(b.get("id") or f"{fam}-{win}"), f"{fam} · {label}", 100.0 * (1.0 - float(frac)),
                                    window_minutes=mins, resets_at=b.get("reset_time"), models=models,
                                    source="live_probe", now=now, group=fam))
    wins = [w for w in wins if w]
    return summarize("agy", wins, "live_probe", now) if wins else None


def read_codex_quota(sessions_dir: str = CODEX_SESSIONS, now: str | None = None,
                     max_files: int = 8) -> dict | None:
    """Read-only scan of the newest Codex rollout JSONL files for the latest `rate_limits`
    snapshot whose windows have not reset since. Never reads auth/token files; None when
    unavailable."""
    now = now or ids.utc_now()
    root = os.path.expanduser(sessions_dir)
    if not os.path.isdir(root):
        return None
    try:
        paths = glob.glob(os.path.join(root, "*", "*", "*", "*.jsonl"))
        if not paths:
            paths = glob.glob(os.path.join(root, "*.jsonl"))
        paths.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    except OSError:
        return None
    for p in paths[:max_files]:
        latest = None
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                for line in f:
                    if "rate_limits" not in line:
                        continue
                    try:
                        d = json.loads(line)
                    except ValueError:
                        continue
                    pl = d.get("payload") if isinstance(d, dict) else None
                    if isinstance(pl, dict) and isinstance(pl.get("rate_limits"), dict):
                        latest = pl["rate_limits"]
        except OSError:
            continue
        if latest is not None:
            parsed = parse_codex_rate_limits(latest, now)
            if parsed is not None:
                return parsed
    return None


# --- interactive session usage parsing (read-only, best-effort) --------------------

def _safe_int(v) -> int:
    if isinstance(v, bool) or v is None:
        return 0
    try:
        n = int(v)
        return n if n > 0 else 0
    except (TypeError, ValueError):
        return 0


def _safe_float(v) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
        return f if f >= 0 else None
    except (TypeError, ValueError):
        return None


def _estimate_token_cost_usd(
    agent: str,
    model: str | None,
    *,
    input_tokens: int,
    output_tokens: int,
    cache_read_input_tokens: int = 0,
    cache_creation_input_tokens: int = 0,
) -> float:
    """Fallback USD estimate derived from real measured token counts when the session log
    omits an explicit cost field (per-1M-token list rates by model family)."""
    m = str(model or "").lower()
    if agent == "claude":
        if "opus" in m:
            in_r, cr_r, cw_r, out_r = 5.0, 0.5, 6.25, 25.0
        elif "haiku" in m:
            in_r, cr_r, cw_r, out_r = 1.0, 0.1, 1.25, 5.0
        else:
            in_r, cr_r, cw_r, out_r = 3.0, 0.3, 3.75, 15.0
        uncached_in = max(0, input_tokens)
    elif agent == "codex":
        if "mini" in m or "nano" in m:
            in_r, cr_r, cw_r, out_r = 0.4, 0.1, 0.4, 1.6
        else:
            in_r, cr_r, cw_r, out_r = 2.5, 0.25, 2.5, 10.0
        # Codex `input_tokens` includes `cached_input_tokens`.
        uncached_in = max(0, input_tokens - cache_read_input_tokens - cache_creation_input_tokens)
    else:
        in_r, cr_r, cw_r, out_r = 3.0, 0.3, 3.75, 15.0
        uncached_in = max(0, input_tokens)
    usd = (
        uncached_in * in_r
        + max(0, cache_read_input_tokens) * cr_r
        + max(0, cache_creation_input_tokens) * cw_r
        + max(0, output_tokens) * out_r
    ) / 1_000_000.0
    return round(usd, 4)


def _valid_session_id(sid: str | None) -> str:
    s = str(sid or "").strip()
    if not s or "/" in s or "\\" in s or ".." in s or "\x00" in s:
        return ""
    return s


def _find_claude_session_file(agent_session: str, cwd: str | None, claude_dir: str) -> str | None:
    sid = _valid_session_id(agent_session)
    if not sid:
        return None
    base = os.path.expanduser(claude_dir)
    if not os.path.isdir(base):
        return None
    if cwd:
        seen = set()
        for raw in (os.path.expanduser(cwd), os.path.realpath(os.path.expanduser(cwd))):
            if not raw or raw in seen:
                continue
            seen.add(raw)
            encoded = re.sub(r"[^A-Za-z0-9]", "-", raw)
            direct = os.path.join(base, encoded, f"{sid}.jsonl")
            if os.path.isfile(direct):
                return direct
    try:
        matches = glob.glob(os.path.join(base, "*", f"{glob.escape(sid)}.jsonl"))[:MAX_USAGE_GLOB]
        if not matches:
            return None
        matches.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        return matches[0]
    except OSError:
        return None


def _find_codex_session_file(agent_session: str, codex_dir: str) -> str | None:
    sid = _valid_session_id(agent_session)
    if not sid:
        return None
    base = os.path.expanduser(codex_dir)
    if not os.path.isdir(base):
        return None
    esc = glob.escape(sid)
    try:
        matches = glob.glob(os.path.join(base, "*", "*", "*", f"*{esc}*.jsonl"))[:MAX_USAGE_GLOB]
        if not matches:
            matches = glob.glob(os.path.join(base, f"*{esc}*.jsonl"))[:MAX_USAGE_GLOB]
        if not matches:
            return None
        matches.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        return matches[0]
    except OSError:
        return None


def _read_bounded_lines(path: str, max_bytes: int = MAX_USAGE_BYTES, *, head_tail: bool = False) -> list[str]:
    """Read lines from `path` within a strict byte budget."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if size <= max_bytes:
                return f.read().decode("utf-8", errors="replace").splitlines()
            if head_tail:
                head_b = min(64 * 1024, max_bytes // 4)
                tail_b = max(1024, max_bytes - head_b)
                head = f.read(head_b).decode("utf-8", errors="replace").splitlines()
                f.seek(max(0, size - tail_b))
                f.readline()  # discard partial first line
                tail = f.read().decode("utf-8", errors="replace").splitlines()
                return head + tail
            return f.read(max_bytes).decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []


def parse_claude_session_usage(lines) -> dict | None:
    """Parse real token/turn/cost totals from Claude JSONL lines. Deduplicates repeated
    content-block rows that share the same `message.id`."""
    by_msg: dict[str, tuple[int, int, int, int, float | None]] = {}
    anon_idx = 0
    model: str | None = None
    result_cost: float | None = None
    result_usage: dict | None = None

    for line in lines:
        if ('"usage"' not in line and '"costUSD"' not in line
                and '"cost_usd"' not in line and '"total_cost_usd"' not in line):
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        if d.get("type") == "result":
            c = _safe_float(d.get("total_cost_usd") if d.get("total_cost_usd") is not None else d.get("cost_usd"))
            if c is not None and c > 0:
                result_cost = c
            if isinstance(d.get("usage"), dict):
                result_usage = d["usage"]
            continue
        msg = d.get("message")
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        u = msg.get("usage")
        if not isinstance(u, dict):
            continue
        in_t = _safe_int(u.get("input_tokens"))
        out_t = _safe_int(u.get("output_tokens"))
        cr_t = _safe_int(u.get("cache_read_input_tokens"))
        cw_t = _safe_int(u.get("cache_creation_input_tokens"))
        if in_t + out_t + cr_t + cw_t <= 0:
            continue
        m = msg.get("model") or d.get("model")
        if isinstance(m, str) and m.strip():
            model = m.strip()
        row_cost = _safe_float(
            d.get("costUSD") if d.get("costUSD") is not None
            else (d.get("cost_usd") if d.get("cost_usd") is not None else d.get("total_cost_usd"))
        )
        mid = msg.get("id")
        if isinstance(mid, str) and mid:
            key = mid
        else:
            anon_idx += 1
            key = f"_anon:{anon_idx}"
        prev = by_msg.get(key)
        if prev is not None and row_cost is None:
            row_cost = prev[4]
        by_msg[key] = (in_t, out_t, cr_t, cw_t, row_cost)

    if by_msg:
        in_tok = sum(v[0] for v in by_msg.values())
        out_tok = sum(v[1] for v in by_msg.values())
        cr_tok = sum(v[2] for v in by_msg.values())
        cw_tok = sum(v[3] for v in by_msg.values())
        turns = len(by_msg)
        explicit_costs = [v[4] for v in by_msg.values() if v[4] is not None and v[4] > 0]
        explicit_cost = round(sum(explicit_costs), 4) if explicit_costs else result_cost
    elif result_usage is not None:
        in_tok = _safe_int(result_usage.get("input_tokens"))
        out_tok = _safe_int(result_usage.get("output_tokens"))
        cr_tok = _safe_int(result_usage.get("cache_read_input_tokens"))
        cw_tok = _safe_int(result_usage.get("cache_creation_input_tokens"))
        turns = 1 if (in_tok + out_tok + cr_tok + cw_tok) > 0 else 0
        explicit_cost = result_cost
    else:
        return None

    total = in_tok + out_tok + cr_tok + cw_tok
    if total <= 0:
        return None
    cost_usd = (round(explicit_cost, 4) if explicit_cost is not None and explicit_cost > 0
                else _estimate_token_cost_usd("claude", model, input_tokens=in_tok, output_tokens=out_tok,
                                              cache_read_input_tokens=cr_tok,
                                              cache_creation_input_tokens=cw_tok))
    out = {
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "cache_read_input_tokens": cr_tok,
        "cache_creation_input_tokens": cw_tok,
        "tokens": total,
        "turns": turns,
        "cost_usd": cost_usd,
        "source": "measured",
    }
    if model:
        out["model"] = model
    return out


def parse_codex_session_usage(lines) -> dict | None:
    """Parse real token/turn/cost totals from Codex rollout JSONL lines."""
    last_total: dict | None = None
    model: str | None = None
    explicit_cost: float | None = None
    turn_ctx_count = 0
    seen_totals: set[tuple[int, int]] = set()

    for line in lines:
        if ("token_count" not in line and "turn_context" not in line
                and "session_meta" not in line and "cost_usd" not in line):
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        pl = d.get("payload")
        if not isinstance(pl, dict):
            continue
        dtype = d.get("type")
        if dtype == "turn_context":
            turn_ctx_count += 1
            m = pl.get("model")
            if isinstance(m, str) and m.strip():
                model = m.strip()
            continue
        if dtype == "session_meta":
            m = pl.get("model")
            if isinstance(m, str) and m.strip() and not model:
                model = m.strip()
            continue
        if pl.get("type") == "token_count":
            info = pl.get("info")
            if not isinstance(info, dict):
                continue
            tot = info.get("total_token_usage")
            if isinstance(tot, dict):
                last_total = tot
                sig = (_safe_int(tot.get("input_tokens")), _safe_int(tot.get("output_tokens")))
                if sig != (0, 0):
                    seen_totals.add(sig)
            for container in (pl, info, tot if isinstance(tot, dict) else {}):
                c = _safe_float(container.get("cost_usd"))
                if c is not None and c > 0:
                    explicit_cost = c

    if not isinstance(last_total, dict):
        return None
    in_tok = _safe_int(last_total.get("input_tokens"))
    out_tok = _safe_int(last_total.get("output_tokens"))
    cr_tok = _safe_int(last_total.get("cached_input_tokens") or last_total.get("cache_read_input_tokens"))
    cw_tok = _safe_int(last_total.get("cache_write_input_tokens") or last_total.get("cache_creation_input_tokens"))
    total = _safe_int(last_total.get("total_tokens")) or (in_tok + out_tok)
    if total <= 0:
        return None
    turns = max(turn_ctx_count, len(seen_totals), 1)
    cost_usd = (round(explicit_cost, 4) if explicit_cost is not None and explicit_cost > 0
                else _estimate_token_cost_usd("codex", model, input_tokens=in_tok, output_tokens=out_tok,
                                              cache_read_input_tokens=cr_tok,
                                              cache_creation_input_tokens=cw_tok))
    out = {
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "cache_read_input_tokens": cr_tok,
        "cache_creation_input_tokens": cw_tok,
        "tokens": total,
        "turns": turns,
        "cost_usd": cost_usd,
        "source": "measured",
    }
    if model:
        out["model"] = model
    return out


def read_session_usage(
    agent: str | None,
    agent_session: str | None,
    cwd: str | None = None,
    *,
    claude_dir: str = CLAUDE_PROJECTS,
    codex_dir: str = CODEX_SESSIONS,
    max_bytes: int = MAX_USAGE_BYTES,
    log=None,
) -> dict | None:
    """Best-effort, read-only parser for real token & cost usage of an interactive session.
    Never raises; returns None when the session file is missing, malformed, or unsupported."""
    host = str(agent or "").strip().lower()
    sid = _valid_session_id(agent_session)
    if not host or not sid:
        return None
    try:
        if host == "claude":
            path = _find_claude_session_file(sid, cwd, claude_dir)
            if not path:
                return None
            return parse_claude_session_usage(_read_bounded_lines(path, max_bytes=max_bytes))
        if host == "codex":
            path = _find_codex_session_file(sid, codex_dir)
            if not path:
                return None
            return parse_codex_session_usage(_read_bounded_lines(path, max_bytes=max_bytes, head_tail=True))
    except Exception as e:  # noqa: BLE001 — telemetry must never fail a job
        if log is not None:
            log(f"{host} session {sid}: usage not read: {type(e).__name__}: {e}")
        return None
    return None


# Drives one line-delimited JSON exchange with a CLI and prints only the answer line: the CLI's
# other output (its own account details included) never leaves this process.
STDIO_DRIVER = r"""
import json, select, subprocess, sys, time
limit, want, lines, cmd = float(sys.argv[1]), json.loads(sys.argv[2]), json.loads(sys.argv[3]), sys.argv[4:]
p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
def hit(d):
    return isinstance(d, dict) and any(all(isinstance(x, dict) and x.get(k) == v for k, v in want.items())
                                       for x in (d, d.get("response")))
try:
    p.stdin.write("".join(l + "\n" for l in lines)); p.stdin.flush()
    end = time.time() + limit
    while time.time() < end:
        r, _, _ = select.select([p.stdout], [], [], 0.5)
        if not r:
            if p.poll() is not None:
                break
            continue
        line = p.stdout.readline()
        if not line:
            break
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if hit(d):
            sys.stdout.write(line)
            break
finally:
    p.kill()
"""

CODEX_RPC = [
    {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"clientInfo": {"name": "roci", "version": "1"}}},
    {"jsonrpc": "2.0", "method": "initialized"},
    {"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read"},
]
CLAUDE_CTL = [
    {"type": "control_request", "request_id": "roci-init", "request": {"subtype": "initialize"}},
    {"type": "control_request", "request_id": "roci-usage", "request": {"subtype": "get_usage", "skip_behaviors": True}},
]


def live_argv(host: str, python: str = "python3", timeout: int = QUOTA_TIMEOUT_S) -> list | None:
    """The read-only command that asks `host`'s CLI for its live limits (no model turn)."""
    t = str(max(5, timeout - 3))
    if host == "codex":
        return [python, "-c", STDIO_DRIVER, t, json.dumps({"id": 2}), json.dumps([json.dumps(x) for x in CODEX_RPC]),
                "codex", "app-server"]
    if host == "claude":
        return [python, "-c", STDIO_DRIVER, t, json.dumps({"request_id": "roci-usage"}),
                json.dumps([json.dumps(x) for x in CLAUDE_CTL]),
                "claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                "--setting-sources", "project"]
    if host == "agy":
        return ["agy", "-p", "/usage", "--output-format", "json"]
    return None


def parse_live(host: str, rc, out: str, now: str) -> dict | None:
    """The probe dict from a `live_argv` run; None when the CLI gave no usable answer."""
    if rc is None or not (out or "").strip():
        return None
    try:
        d = json.loads(out.strip().splitlines()[-1] if host != "agy" else out)
    except ValueError:
        return None
    if not isinstance(d, dict):
        return None
    if host == "codex":
        return parse_codex_live(d.get("result"), now)
    if host == "claude":
        resp = d.get("response") if isinstance(d.get("response"), dict) else {}
        return parse_claude_usage(resp.get("response"), now) if resp.get("subtype") == "success" else None
    if host == "agy":
        return parse_agy_usage(d, now)
    return None


class HostProbe:
    """Runs the read-only checks. `prefix` is `[hc, "exec", "--"]` to check inside the hc core."""

    def __init__(self, *, prefix=(), run=subprocess.run, codex_models: str = CODEX_MODELS,
                 codex_sessions: str = CODEX_SESSIONS, read_text=None, timeout: int = 15,
                 quota_every_s: int = QUOTA_PROBE_S, quota_timeout_s: int = QUOTA_TIMEOUT_S,
                 live_quota: bool = True, python: str | None = None, quota_hide: dict | None = None):
        self.prefix = list(prefix)
        self._run_fn = run
        self.codex_models = os.path.expanduser(codex_models)
        self.codex_sessions = os.path.expanduser(codex_sessions)
        self._read = read_text or _read_text
        self.timeout = timeout
        self.quota_every_s = quota_every_s
        self.quota_timeout_s = quota_timeout_s
        self.live_quota = live_quota
        self.quota_hide = quota_hide if isinstance(quota_hide, dict) else {}
        self.python = python or sys.executable or "python3"
        self._lock = threading.Lock()
        self._last_claude_auth: dict = {}
        self._live: dict = {}          # host -> (probed_at, probe dict or None)
        self._live_busy: set = set()

    def _run(self, argv: list, timeout: int | None = None):
        try:
            p = self._run_fn([*self.prefix, *argv], capture_output=True, text=True,
                             timeout=timeout or self.timeout, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            return None, "", ""
        return p.returncode, p.stdout or "", p.stderr or ""

    def login(self, host: str) -> bool | None:
        if host not in STATUS_ARGV:
            return None
        rc, out, err = self._run(STATUS_ARGV[host])
        if host == "claude":
            parsed = parse_claude_auth(rc, out)
            with self._lock:
                self._last_claude_auth = parsed
        return parse_login(host, rc, out, err)

    def cached_quota(self, host: str, now: str | None = None) -> dict | None:
        """Non-blocking read of the newest cached live quota for `host` if still valid; else None."""
        now = now or ids.utc_now()
        with self._lock:
            last = self._live.get(host)
        if not last:
            return None
        q = last[1]
        if q and all((w.get("resets_at") or "9") > now for w in q.get("windows") or []):
            return q
        return None

    def refresh_live_async(self, host: str, now: str | None = None, *, force: bool = False,
                           on_done=None) -> bool:
        """Probe `host`'s quota in a background daemon thread (at most one in flight per host)."""
        with self._lock:
            if host in self._live_busy:
                return False
            self._live_busy.add(host)

        def go():
            try:
                q = self.quota(host, now, force=force)
                if callable(on_done):
                    on_done(host, q)
            finally:
                with self._lock:
                    self._live_busy.discard(host)

        threading.Thread(target=go, name=f"roci-quota-{host}", daemon=True).start()
        return True

    def live(self, host: str, now: str | None = None, *, force: bool = False) -> dict | None:
        """The CLI's own live limits for `host` (see the module doc), at most once per
        `quota_every_s` unless `force`; None when the CLI gave no usable answer."""
        now = now or ids.utc_now()
        if not self.live_quota:
            return None
        with self._lock:
            last = self._live.get(host)
        if last and not force and ids.seconds_between(now, last[0]) < self.quota_every_s:
            q = last[1]
            # a cached window that has reset since is not kept
            if q and all((w.get("resets_at") or "9") > now for w in q.get("windows") or []):
                return q
        argv = live_argv(host, self.python, self.quota_timeout_s)
        if argv is None:
            return None
        rc, out, _ = self._run(argv, timeout=self.quota_timeout_s)
        q = hide_windows(parse_live(host, rc, out, now), self.quota_hide.get(host))
        with self._lock:
            self._live[host] = (now, q)
        return q

    def quota(self, host: str, now: str | None = None, *, force: bool = False) -> dict:
        """Best-effort quota probe for `host`: the CLI's live limits, else (Codex) the newest
        rollout snapshot, else `remaining_pct = None` with the source saying why."""
        now = now or ids.utc_now()
        q = self.live(host, now, force=force)
        if q is not None:
            return q
        if host == "codex":
            q = read_codex_quota(self.codex_sessions, now)
            if q is not None:
                return q
        elif host == "claude":
            with self._lock:
                info = dict(self._last_claude_auth)
            if not info:
                rc, out, _ = self._run(STATUS_ARGV["claude"])
                info = parse_claude_auth(rc, out)
                with self._lock:
                    self._last_claude_auth = info
            return {"agent": "claude", "source": "unavailable", "remaining_pct": None,
                    "plan": info.get("plan"), "probed_at": now, "windows": []}
        elif host == "agy":
            return {"agent": "agy", "source": "unavailable", "remaining_pct": None, "probed_at": now,
                    "windows": []}
        return {"agent": host, "source": "unknown", "remaining_pct": None}

    def missing_model(self, check: str, model: str) -> bool | None:
        """`check` = the agent's `model_check` (`codex_cache`; the old host name `codex` too)."""
        if check not in ("codex", *MODEL_CHECKS) or not model:
            return None
        try:
            cache = json.loads(self._read(self.codex_models))
        except (OSError, ValueError):
            return None
        rc, out, _ = self._run(["codex", "--version"])
        if rc != 0:
            return None
        return model_missing(model, cache, out)


def _read_text(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def probe_for(config) -> HostProbe | None:
    """The probe for this runner: inside the hc core when `hc` is one of its backends, on the
    runner's own shell for `tmux` / `headless`; None when it runs no real agent (`fake`)."""
    runner = getattr(config, "runner", None) or {}
    names = runner.get("backends") or ["hc", "headless"]
    if not set(names) & {"hc", "tmux", "headless"}:
        return None
    prefix = ()
    if "hc" in names:
        hc = runner.get("hc") if isinstance(runner.get("hc"), dict) else {}
        prefix = (hc.get("bin") or "hc", "exec", "--")
    every = runner.get("quota_probe_s")
    return HostProbe(prefix=prefix, codex_models=runner.get("codex_models") or CODEX_MODELS,
                     codex_sessions=runner.get("codex_sessions") or CODEX_SESSIONS,
                     quota_every_s=int(every) if isinstance(every, (int, float)) and every > 0 else QUOTA_PROBE_S,
                     live_quota=runner.get("live_quota") is not False,
                     quota_hide=runner.get("quota_hide"))
