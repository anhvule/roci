"""The idle session ask: a pack's `[[idle_ask]]` rows (CONTRACTS § 8).

    [[idle_ask]]
    worker = "w"           # sessions of this worker
    days = 10              # idle this long -> one question
    end_kind = "end_w"     # goal kind started by his End (its workflow closes the sessions)

A session of the worker whose job is `done` (the work finished) but whose terminal is still open
and at rest, with no activity for `days`, gets one question "End <session>?" with End /
Keep (no job, `holds_goal: false`, so nothing waits on it). End starts a goal of `end_kind` with
`inputs.jobs = [<job>]`; Keep asks again only after another `days`. A session is never closed on
a timer: only his End closes it.

Activity (`last_activity`, pure) = the job's result, input typed into it, and every
`session.status` whose agent turn moved or whose status is not at rest. A status re-reported with
the same turn is not activity. On his End the activity is checked again: when the session was used
after the question was asked, the End is stale, nothing closes, and the question comes again once
the session has been idle `days` more.

`due()` is pure; `IdleAsk.run(now)` reads the store (an `after_step` callback, at most once every
`EVERY_S`). kv `idle:<job>` = `{"n": asks so far, "q": the open question, "kept": ts, "ended": ts}`.
"""

from __future__ import annotations

import json
import logging

from .. import ids
from ..engine.core import apply
from ..model import Ask, CreateGoal

EVERY_S = 600
AT_REST = ("idle", "done")
END, KEEP = "end", "keep"


def parse_rows(pack) -> list:
    raw = (getattr(pack, "raw", None) or {}).get("idle_ask", [])
    if not isinstance(raw, list):
        raise ValueError(f"{pack.name}: idle_ask must be a list of tables")
    out = []
    for i, r in enumerate(raw):
        where = f"{pack.name}: idle_ask[{i}]"
        if not isinstance(r, dict):
            raise ValueError(f"{where} must be a table")
        for k in ("worker", "end_kind"):
            if not isinstance(r.get(k), str) or not r[k]:
                raise ValueError(f"{where}.{k} is required")
        days = r.get("days", 10)
        if not isinstance(days, (int, float)) or isinstance(days, bool) or days <= 0:
            raise ValueError(f"{where}.days must be a number > 0")
        out.append({"pack": pack.name, "worker": r["worker"], "days": float(days), "end_kind": r["end_kind"]})
    return out


def load_rows(registry) -> list:
    rows = []
    for p in (getattr(registry, "packs", None) or {}).values():
        for r in parse_rows(p):
            if registry.workflow_for_kind(r["end_kind"]) is None:
                raise ValueError(f"{p.name}: idle_ask: no workflow handles {r['end_kind']!r}")
            rows.append(r)
    return rows


def due(now: str, last_activity: str, kept: str | None, days: float) -> bool:
    """True when the session has been idle `days` since its last activity and his last Keep. Pure."""
    since = max(last_activity or "", kept or "")
    return bool(since) and ids.seconds_between(now, since) >= days * 86400


def last_activity(events) -> str:
    """The time of the last activity among a job's events (oldest first). Pure."""
    last, turn = "", None
    for e in events:
        b = e.body or {}
        if e.type in ("job.result", "session.input.sent", "session.started", "job.started"):
            last = max(last, e.ts or "")
        elif e.type == "session.status":
            t = b.get("turn")
            if (turn is not None and t != turn) or b.get("status") not in AT_REST:
                last = max(last, e.ts or "")
            if t is not None:
                turn = t
    return last


def ask(key: str, job: dict, title: str, idle_days: int) -> Ask:
    return Ask(key=key, goal=job["goal"], note="idle session", question={
        "text": f"End {title}?",
        "tried": f"Its work finished and the terminal has been idle for {idle_days} days. "
                 "Keep asks again in that many days; nothing closes it without your End.",
        "options": [{"id": END, "label": "End"}, {"id": KEEP, "label": "Keep"}],
        "tags": ["approval", "idle"], "allow_text": False, "blocking": False, "holds_goal": False})


class IdleAsk:
    def __init__(self, store, registry, *, log: logging.Logger | None = None, clock=ids.utc_now):
        self.store, self.registry, self.clock = store, registry, clock
        self.log = log or logging.getLogger("roci.idle")
        self.rows = load_rows(registry)
        self._last: str | None = None

    def _rec(self, jid) -> dict:
        try:
            return json.loads(self.store.kv_get(f"idle:{jid}") or "{}")
        except ValueError:
            return {}

    def _save(self, jid, rec) -> None:
        self.store.kv_set(f"idle:{jid}", json.dumps(rec))

    def run(self, now: str | None = None, force: bool = False) -> int:
        now = now or self.clock()
        if not self.rows:
            return 0
        if not force and self._last is not None and ids.seconds_between(now, self._last) < EVERY_S:
            return 0
        self._last = now
        n = 0
        for row in self.rows:
            for job in self.store.list_jobs(state="done", worker=row["worker"]):
                try:
                    n += self._job(row, job, now)
                except Exception:
                    self.log.exception("idle ask: job %s failed", job.get("id"))
        return n

    def _job(self, row, job, now) -> int:
        if job.get("mode", "run") != "run":
            return 0
        jid = job["id"]
        rec = self._rec(jid)
        if rec.get("ended"):
            return 0
        if rec.get("q"):
            q = self.store.get_question(rec["q"])
            if q is None or q.get("state") == "withdrawn":
                rec["q"] = None
            elif q.get("state") == "answered":
                rec["q"] = None
                used = last_activity(self.store.events(job=jid)) > (q.get("created") or "")
                if q.get("option") == END and used:
                    self.log.info("idle ask: %s was used after the question; End not carried out", jid)
                elif q.get("option") == END:
                    key = f"idle:{jid}:end:{rec.get('n', 1)}"
                    apply(self.store, [CreateGoal(key=key, kind=row["end_kind"], title=f"End {rec.get('title') or jid}",
                                                  inputs={"jobs": [jid]})], now, self.registry)
                    rec["ended"] = now
                else:
                    rec["kept"] = now
            else:
                return 0
            self._save(jid, rec)
            return 0
        sessions = self.store.list_sessions(job=jid, open_only=True)
        if not sessions:
            return 0
        s = sessions[-1]
        if s.get("status") not in AT_REST:
            return 0
        last_ts = last_activity(self.store.events(job=jid)) or (job.get("updated") or "")
        if not due(now, last_ts, rec.get("kept"), row["days"]):
            return 0
        title = s.get("title") or s.get("terminal_name") or jid
        nxt = int(rec.get("n") or 0) + 1
        key = f"idle:{jid}:ask:{nxt}"
        apply(self.store, [ask(key, job, title, int(row["days"]))], now, self.registry)
        made = self.store.event_by_key(key)
        rec.update({"n": nxt, "q": made.question if made else None, "title": title})
        self._save(jid, rec)
        return 1
