"""Read a live agent session's latest context window size (tokens) from its local transcript.

Used by the runner's context-limit rotation (`[sleep] max_context_tokens` with `wake = "fresh"`):
when a session whose worker safely reloads from disk crosses the token cap while at rest, the
runner closes it (or rotates straight to a fresh terminal when queued input waits) so one session
never runs into context compaction or drift.
"""

from __future__ import annotations

import glob
import json
import os
import re

TAIL_BYTES = 512 * 1024  # enough to cover recent assistant turns without reading huge logs


def _read_tail_lines(path: str, max_bytes: int = TAIL_BYTES) -> list[str]:
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
                f.readline()  # discard partial first line
            data = f.read()
        return data.decode("utf-8", errors="ignore").splitlines()
    except OSError:
        return []


def _claude_jsonl(agent_session: str, cwd: str, claude_dir: str) -> str | None:
    if not agent_session:
        return None
    base = os.path.expanduser(claude_dir)
    if cwd:
        encoded = re.sub(r"[^A-Za-z0-9]", "-", os.path.expanduser(cwd))
        direct = os.path.join(base, encoded, f"{agent_session}.jsonl")
        if os.path.isfile(direct):
            return direct
    matches = glob.glob(os.path.join(base, "*", f"{agent_session}.jsonl"))
    return matches[0] if matches else None


def _claude_context_tokens(path: str) -> int | None:
    for line in reversed(_read_tail_lines(path)):
        if '"usage"' not in line:
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        msg = d.get("message")
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        u = msg.get("usage")
        if not isinstance(u, dict):
            continue
        total = (
            int(u.get("input_tokens") or 0)
            + int(u.get("cache_read_input_tokens") or 0)
            + int(u.get("cache_creation_input_tokens") or 0)
        )
        if total > 0:
            return total
    return None


def _codex_jsonl(agent_session: str, codex_dir: str) -> str | None:
    if not agent_session:
        return None
    base = os.path.expanduser(codex_dir)
    matches = glob.glob(os.path.join(base, "*", "*", "*", f"*{agent_session}.jsonl"))
    if not matches:
        matches = glob.glob(os.path.join(base, f"*{agent_session}.jsonl"))
    return matches[0] if matches else None


def _codex_context_tokens(path: str) -> int | None:
    for line in reversed(_read_tail_lines(path)):
        if "token_count" not in line:
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        p = d.get("payload")
        if not isinstance(p, dict) or p.get("type") != "token_count":
            continue
        info = p.get("info")
        last = info.get("last_token_usage") if isinstance(info, dict) else None
        if isinstance(last, dict):
            total = int(last.get("input_tokens") or last.get("total_tokens") or 0)
            if total > 0:
                return total
    return None


def read_context_tokens(
    agent_host: str | None,
    agent_session: str | None,
    cwd: str = "",
    *,
    claude_dir: str = "~/.claude/projects",
    codex_dir: str = "~/.codex/sessions",
) -> int | None:
    """Latest context window usage (tokens) of the agent session, or None when unknown."""
    host = str(agent_host or "").strip().lower()
    sid = str(agent_session or "").strip()
    if not host or not sid:
        return None
    if host == "claude":
        p = _claude_jsonl(sid, cwd, claude_dir)
        return _claude_context_tokens(p) if p else None
    if host == "codex":
        p = _codex_jsonl(sid, codex_dir)
        return _codex_context_tokens(p) if p else None
    return None
