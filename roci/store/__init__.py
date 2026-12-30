"""The event store: SQLite in WAL mode, the event log plus folded projections (CONTRACTS § 2-5).

    store = Store.open("~/.roci/roci.db")          # or Store.open(":memory:") in tests
    seq = store.append(Event("job.progress", {"text": "…"}, job="J-3", source="runner:m5"))
    ev = store.record(Event(...))                  # same, returns the stored event (ids filled)

Writes: `append` / `record` (the only way state changes), `tx()` to group several appends in
one transaction, `kv_set`, `cursor_*`, `insert_command` / `mark_command` (the outbox).
Reads: `get_goal`, `list_goals`, `get_job`, `list_jobs`, `get_question`, `list_questions`,
`get_effect`, `list_effects`, `list_timers`, `get_session`, `list_sessions`, `inbox`,
`events`, `get_event`, `goal_view`, `touched_goals`, `paused`, `commands`. Every read returns
plain dicts (JSON columns decoded, 0/1 columns as bool). A question row has `answer` (text)
and `option` (the chosen option id or None).

One `Store` object is safe to share between threads of one process (one connection behind a
lock). Only the core process writes (CONTRACTS § 2).
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from contextlib import contextmanager

from .. import ids
from ..model import GOAL_ACTIVE, JOB_ACTIVE, JOB_HOLDS_LEASE, Event, GoalView
from . import fold as _fold
from .schema import BOOL_COLUMNS, DDL, JSON_COLUMNS, MIGRATIONS, PROJECTIONS

_log = logging.getLogger("roci.store")
_ORDER_ID = "CAST(substr(id, 3) AS INTEGER)"
TALK = "talk"           # the mode of a talk job (`roci.talk`): left out of the goal view
OUTSIDE_MODES = ("talk", "delegate")   # jobs that live beside the workflow graph (talk + delegated sub-jobs)


def _dumps(v) -> str:
    return json.dumps(v, sort_keys=True, separators=(",", ":"))


def migrate(conn) -> list:
    """Add each column of `schema.MIGRATIONS` a table lacks (an older database). Returns the
    `table.column` names added. The values come from the events: `rebuild` (or the next fold of
    a new event) fills them."""
    added = []
    for table, column, kind in MIGRATIONS:
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in have:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
            added.append(f"{table}.{column}")
    return added


class Store:
    def __init__(self, conn: sqlite3.Connection, path: str, owner_actor: str = "owner"):
        self.conn = conn
        self.path = path
        self.owner_actor = owner_actor or "owner"    # `[owner] actor` (§ 17), for the fold's checks
        self._lock = threading.RLock()
        self._depth = 0

    @classmethod
    def open(cls, path: str, owner_actor: str = "owner") -> "Store":
        """Open (and create) the database. Use ":memory:" for a throwaway store."""
        if path != ":memory:":
            path = os.path.abspath(os.path.expanduser(path))
            os.makedirs(os.path.dirname(path), exist_ok=True)
        conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.executescript(DDL)
        migrate(conn)
        return cls(conn, path, owner_actor)

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def __del__(self):
        try:
            self.conn.close()
        except Exception as e:
            _log.warning("a dropped store did not close: %s: %s", type(e).__name__, e)

    # --- transactions -----------------------------------------------------

    @contextmanager
    def read(self):
        """Hold the store lock across multiple read queries for a consistent snapshot without
        starting a write transaction."""
        with self._lock:
            yield self.conn

    @contextmanager
    def tx(self):
        """One write transaction; nested calls join the outer one."""
        with self._lock:
            outer = self._depth == 0
            if outer:
                self.conn.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield self.conn
            except BaseException:
                self._depth -= 1
                if outer:
                    self.conn.execute("ROLLBACK")
                raise
            self._depth -= 1
            if outer:
                self.conn.execute("COMMIT")

    # --- append -----------------------------------------------------------

    def record(self, event) -> Event:
        """Store one event and fold it, in one transaction. Returns the stored event.

        A `key` that already exists stores nothing and returns the existing event. A missing
        `ts` is set to now. New ids (G/J/Q from `goal`/`job`/`question`, S/E/T in the body)
        are assigned here. A rejected event is stored with `body._rejected`.
        """
        ev = Event.from_dict(event) if isinstance(event, dict) else event.copy()
        if ev.type == "tick" and not ev.key:
            ev.ts = ev.ts or ids.utc_now()
            ev.key = "tick:" + ev.ts[:16]
        with self.tx() as c:
            if ev.key:
                r = c.execute("SELECT seq FROM events WHERE key = ?", (ev.key,)).fetchone()
                if r:
                    return self.get_event(r[0])
            ev.ts = ev.ts or ids.utc_now()
            _fold.prepare(c, ev)
            cur = c.execute(
                "INSERT INTO events(ts, type, source, goal, job, question, actor, key, body)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (ev.ts, ev.type, ev.source or "core", ev.goal, ev.job, ev.question, ev.actor, ev.key,
                 _dumps(ev.body)))
            ev.seq = cur.lastrowid
            before = _dumps(ev.body)
            _fold.fold(c, ev, self.owner_actor)
            after = _dumps(ev.body)
            if after != before:
                c.execute("UPDATE events SET body = ? WHERE seq = ?", (after, ev.seq))
        return ev

    def append(self, event) -> int:
        """Store one event (see `record`); returns its `seq`."""
        return self.record(event).seq

    def renew_lease(self, job_id: str, runner: str, until: str) -> bool:
        """Extend `jobs.lease_until` in place for a job already owned by `runner`, without
        appending a duplicate `job.leased` row to the immutable `events` table."""
        if not job_id or not runner or not until:
            return False
        placeholders = ",".join("?" * len(JOB_HOLDS_LEASE))
        with self.tx() as c:
            cur = c.execute(
                f"UPDATE jobs SET lease_until = ? WHERE id = ? AND lease_owner = ?"
                f" AND state IN ({placeholders})",
                (until, job_id, runner, *JOB_HOLDS_LEASE),
            )
            return cur.rowcount > 0

    # --- rebuild and backup -------------------------------------------------

    def rebuild(self) -> int:
        """Drop the projections and fold every event again. Returns the number of events."""
        with self.tx() as c:
            for t in PROJECTIONS:
                c.execute(f"DELETE FROM {t}")
            c.execute("DELETE FROM kv WHERE key LIKE 'fold:%' OR key LIKE 'core:settled:%'")
            n = 0
            rows = c.execute("SELECT * FROM events ORDER BY seq").fetchall()
            cols = [d[0] for d in c.execute("SELECT * FROM events LIMIT 0").description]
            for r in rows:
                ev = self._event(dict(zip(cols, r)))
                ev.body.pop("_rejected", None)
                ev.body.pop("_goals", None)
                for ident in (ev.goal, ev.job, ev.question, ev.body.get("session"),
                              ev.body.get("effect"), ev.body.get("timer")):
                    if isinstance(ident, str):
                        ids.bump(c, ident)
                _fold.fold(c, ev, self.owner_actor)
                body = _dumps(ev.body)
                if body != r[cols.index("body")]:
                    c.execute("UPDATE events SET body = ? WHERE seq = ?", (body, ev.seq))
                n += 1
        return n

    def backup(self, path: str) -> str:
        """Write a consistent copy of the database to `path` (SQLite online backup)."""
        path = os.path.abspath(os.path.expanduser(path))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        dest = sqlite3.connect(path)
        try:
            with self._lock:
                self.conn.backup(dest)
        finally:
            dest.close()
        return path

    def vacuum_into(self, path: str) -> str:
        """`VACUUM INTO path`: a compact, consistent copy. Written to `<path>.tmp` first and
        renamed, so an existing file at `path` is replaced whole or not at all."""
        path = os.path.abspath(os.path.expanduser(path))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        if os.path.exists(tmp):
            os.remove(tmp)
        with self._lock:
            self.conn.execute("VACUUM INTO ?", (tmp,))
        os.replace(tmp, path)
        return path

    # --- row decoding -------------------------------------------------------

    @staticmethod
    def _decode(table: str, row: dict) -> dict:
        for c in JSON_COLUMNS.get(table, ()):
            if c in row:
                row[c] = json.loads(row[c]) if row[c] else None
        for c in BOOL_COLUMNS.get(table, ()):
            if c in row and row[c] is not None:
                row[c] = bool(row[c])
        if table == "questions" and "answer" in row:
            a = row["answer"] or {}
            row["answer"] = a.get("text")
            row["option"] = a.get("option")
            row["answers"] = a.get("answers")
        return row

    def _rows(self, table: str, sql: str, args=()) -> list:
        with self._lock:
            cur = self.conn.execute(sql, args)
            cols = [d[0] for d in cur.description]
            return [self._decode(table, dict(zip(cols, r))) for r in cur.fetchall()]

    def _one(self, table: str, ident):
        r = self._rows(table, f"SELECT * FROM {table} WHERE id = ?", (ident,))
        return r[0] if r else None

    def _list(self, table: str, order: str, since=None, **where) -> list:
        conds, args = [], []
        if since:
            conds.append("updated >= ?")
            args.append(since)
        for k, v in where.items():
            if v is None:
                continue
            if isinstance(v, (list, tuple, set)):
                conds.append(f"{k} IN ({','.join('?' * len(v))})")
                args.extend(v)
            else:
                conds.append(f"{k} = ?")
                args.append(v)
        sql = f"SELECT * FROM {table}" + (" WHERE " + " AND ".join(conds) if conds else "")
        return self._rows(table, sql + f" ORDER BY {order}", args)

    @staticmethod
    def _event(d: dict) -> Event:
        d = dict(d)
        d["body"] = json.loads(d["body"]) if d.get("body") else {}
        return Event.from_dict(d)

    # --- reads: goals, jobs, questions, effects, timers, sessions -----------

    def get_goal(self, ident):
        return self._one("goals", ident)

    def list_goals(self, state=None, parent=None, pack=None, kind=None, since=None) -> list:
        """Goals in id order. `state` may be one state or a list; `since` keeps rows updated at or
        after that time."""
        return self._list("goals", _ORDER_ID, since=since, state=state, parent=parent, pack=pack, kind=kind)

    def active_goals(self) -> list:
        """Goals that are `open` or `waiting_you`."""
        return self.list_goals(state=list(GOAL_ACTIVE))

    def get_job(self, ident):
        return self._one("jobs", ident)

    def list_jobs(self, state=None, goal=None, worker=None, machine=None, step=None) -> list:
        return self._list("jobs", _ORDER_ID, state=state, goal=goal, worker=worker,
                          machine=machine, step=step)

    def get_question(self, ident):
        return self._one("questions", ident)

    def list_questions(self, state=None, goal=None, job=None, asked_of=None, since=None) -> list:
        return self._list("questions", _ORDER_ID, since=since, state=state, goal=goal, job=job,
                          asked_of=asked_of)

    def answered_after(self, seq: int) -> tuple:
        """`(ids, last)`: the questions that an event after `seq` answered (or tried to), and the newest such event."""
        evs = self.events(after=seq, type=["question.answered", "you.tapped"])
        found = {e.question or (e.body or {}).get("ref") for e in evs}
        return {q for q in found if ids.is_id(q, "Q")}, evs[-1].seq if evs else seq

    def unqueued_answers(self, after: int) -> list:
        """Answered questions of a job, asked after event `after`, whose answer was never
        queued for typing (no event with the key `<Q>:typed`), in the order they were asked. The core no longer
        calls it (`answered_after` reads only what is new); it stays for packs."""
        return self._rows("questions", (
            "SELECT q.* FROM events a JOIN questions q ON q.id = a.question WHERE a.type = 'question.asked'"
            " AND a.seq > ? AND q.state = 'answered' AND q.job IS NOT NULL"
            " AND NOT EXISTS (SELECT 1 FROM events t WHERE t.key = q.id || ':typed') ORDER BY a.seq"), (after,))

    def unclaimed_keys_after(self, after: int) -> tuple:
        """`(events, last)`: the `session.keys.queued` events after event `after` that nobody has claimed or given up
        yet (`roci.keypress`), in order, and the newest one looked at."""
        evs = self.events(after=after, type="session.keys.queued")
        return ([e for e in evs if not e.rejected and self.event_by_key(f"keys:{e.seq}:claim") is None],
                evs[-1].seq if evs else after)

    def unclaimed_keys(self) -> list:
        """The `session.keys.queued` events that nobody has claimed or given up yet (`roci.keypress`), in order. The
        core no longer calls it (`unclaimed_keys_after` reads only what is new); it stays for packs."""
        with self.read() as c:
            seqs = [r[0] for r in c.execute(
                "SELECT q.seq FROM events q WHERE q.type = 'session.keys.queued' AND NOT EXISTS"
                " (SELECT 1 FROM events t WHERE t.key = 'keys:' || q.seq || ':claim') ORDER BY q.seq").fetchall()]
        return [e for e in map(self.get_event, seqs) if not e.rejected]

    def get_effect(self, ident):
        return self._one("effects", ident)

    def effect_by_key(self, key):
        r = self._rows("effects", "SELECT * FROM effects WHERE key = ?", (key,))
        return r[0] if r else None

    def list_effects(self, state=None, goal=None, kind=None, since=None) -> list:
        return self._list("effects", _ORDER_ID, since=since, state=state, goal=goal, kind=kind)

    def list_timers(self, goal=None, fired=None) -> list:
        f = None if fired is None else int(bool(fired))
        return self._list("timers", _ORDER_ID, goal=goal, fired=f)

    def get_session(self, ident):
        return self._one("sessions", ident)

    def list_sessions(self, job=None, open_only=False, machine=None) -> list:
        rows = self._list("sessions", _ORDER_ID, job=job, machine=machine)
        return [s for s in rows if not s["closed"]] if open_only else rows

    def session_for_job(self, job):
        """The newest open session of a job, or None."""
        rows = self.list_sessions(job=job, open_only=True)
        return rows[-1] if rows else None

    def inbox(self, job=None, unsent_only=True) -> list:
        """Queued input `{seq, job, text, sender, sent}` in order."""
        sql = "SELECT * FROM inbox"
        conds, args = [], []
        if job:
            conds.append("job = ?")
            args.append(job)
        if unsent_only:
            conds.append("sent = 0")
        if conds:
            sql += " WHERE " + " AND ".join(conds)
        return self._rows("inbox", sql + " ORDER BY seq", args)

    # --- reads: events --------------------------------------------------------

    def events(self, after: int = 0, goal=None, type=None, job=None, limit=None, *,
               before=None, desc: bool = False) -> list:
        """Events with `seq > after` (and `seq < before` when given) in seq order, newest first
        with `desc`. `type` may be one type or a list."""
        conds, args = ["seq > ?"], [after]
        if before is not None:
            conds.append("seq < ?")
            args.append(int(before))
        for col, v in (("goal", goal), ("type", type), ("job", job)):
            if v is None:
                continue
            if isinstance(v, (list, tuple, set)):
                conds.append(f"{col} IN ({','.join('?' * len(v))})")
                args.extend(v)
            else:
                conds.append(f"{col} = ?")
                args.append(v)
        sql = "SELECT * FROM events WHERE " + " AND ".join(conds) + " ORDER BY seq" + (" DESC" if desc else "")
        if limit:
            sql += f" LIMIT {int(limit)}"
        with self._lock:
            cur = self.conn.execute(sql, args)
            cols = [d[0] for d in cur.description]
            return [self._event(dict(zip(cols, r))) for r in cur.fetchall()]

    def get_event(self, seq: int):
        with self._lock:
            cur = self.conn.execute("SELECT * FROM events WHERE seq = ?", (seq,))
            r = cur.fetchone()
            return self._event(dict(zip([d[0] for d in cur.description], r))) if r else None

    def event_by_key(self, key: str):
        with self.read() as c:
            cur = c.execute("SELECT * FROM events WHERE key = ?", (key,))
            r = cur.fetchone()
            return self._event(dict(zip([d[0] for d in cur.description], r))) if r else None

    def last_seq(self) -> int:
        with self._lock:
            r = self.conn.execute("SELECT max(seq) FROM events").fetchone()
        return r[0] or 0

    def goal_events(self, goal: str) -> list:
        """Every event that concerns a goal: its own plus link events that touched it."""
        with self._lock:
            cur = self.conn.execute(
                "SELECT * FROM events WHERE goal = ? OR body LIKE ? ORDER BY seq",
                (goal, f'%"_goals":%"{goal}"%'))
            cols = [d[0] for d in cur.description]
            rows = [self._event(dict(zip(cols, r))) for r in cur.fetchall()]
        return [e for e in rows if e.goal == goal or goal in (e.body.get("_goals") or [])]

    def touched_goals(self, ev: Event) -> list:
        """Goals the engine should evaluate after `ev`: its goal, link matches, a parent whose
        child was created or changed state, and every active goal on `tick`."""
        if ev.type == "tick":
            return [g["id"] for g in self.active_goals()]
        out = []
        if ev.goal:
            out.append(ev.goal)
        for g in ev.body.get("_goals") or []:
            if g not in out:
                out.append(g)
        return out

    # --- the goal view ------------------------------------------------------

    def _keys(self, type_: str, col: str, goal: str) -> dict:
        with self._lock:
            rows = self.conn.execute(
                f"SELECT {col}, key FROM events WHERE type = ? AND goal = ?", (type_, goal)).fetchall()
        return {r[0]: r[1] for r in rows}

    def _cleaned_from(self, job: str) -> str | None:
        """The state a cleaned job had before cleanup, from its last accepted outcome event."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT type, body FROM events WHERE job = ? AND type IN ('job.result', 'job.lost',"
                " 'job.cancelled') ORDER BY seq DESC", (job,)).fetchall()
        for type_, body in rows:
            b = json.loads(body) if body else {}
            if b.get("_rejected"):
                continue
            if type_ == "job.result":
                return "failed" if b.get("verdict") == "failed" else "done"
            return "lost" if type_ == "job.lost" else "cancelled"
        return None

    def goal_view(self, goal: str, events=()) -> GoalView:
        """Build the `GoalView` the engine evaluates. `events` = events since the last evaluate."""
        with self.read():
            g = self.get_goal(goal)
            if g is None:
                raise KeyError(goal)
            # Talk and delegated sub-jobs live outside the workflow graph:
            # the engine never sees them, their sessions, their inbox or their events.
            all_jobs = self.list_jobs(goal=goal)
            active_talk = self._has_active_talk(all_jobs)
            outside = {j["id"] for j in all_jobs if j.get("mode") in OUTSIDE_MODES}
            jobs = [j for j in all_jobs if j["id"] not in outside]
            events = [e for e in events if getattr(e, "job", None) not in outside] if outside else list(events)
            jk = self._keys("job.created", "job", goal)
            for j in jobs:
                j["key"] = jk.get(j["id"])
                if j["state"] == "cleaned":
                    j["cleaned_from"] = self._cleaned_from(j["id"])
            qs = self.list_questions(goal=goal)
            qk = self._keys("question.asked", "question", goal)
            for q in qs:
                q["key"] = qk.get(q["id"])
            children = self.list_goals(parent=goal)
            for ch in children:
                e = self.events(type="goal.created", goal=ch["id"], limit=1)
                ch["key"] = e[0].key if e else None
            steps = self.conn.execute(
                "SELECT seq, ts, body FROM events WHERE goal = ? AND type IN ('goal.created', 'goal.step')"
                " ORDER BY seq", (goal,)).fetchall()
            visit, entered_seq, entered_ts, reason = 1, 0, g["created"], ""
            cur = None
            counts: dict = {}
            for seq, ts, body in steps:
                b = json.loads(body)
                if b.get("_rejected"):
                    continue
                to = b.get("step") if "kind" in b else b.get("to")
                if to is None:
                    continue
                counts[to] = counts.get(to, 0) + 1
                cur, entered_seq, entered_ts, reason = to, seq, ts, b.get("reason", "")
            if cur is not None and cur == g["step"]:
                visit = counts[cur]
            sessions = [s for j in jobs for s in self.list_sessions(job=j["id"], open_only=True)]
            inbox = [i for j in jobs for i in self.inbox(job=j["id"], unsent_only=False)]
            from .. import sleep
            slept = sleep.asleep_ids(self.events(goal=goal, type=[sleep.SLEPT, sleep.WOKE]))
            asleep = []
            if slept:
                for j in jobs:
                    rows = self.list_sessions(job=j["id"])
                    if rows and rows[-1]["id"] in slept:
                        asleep.append(j["id"])
            return GoalView(goal=g, jobs=jobs, questions=qs, effects=self.list_effects(goal=goal),
                            timers=self.list_timers(goal=goal), children=children, events=list(events),
                            visit=visit, entered_seq=entered_seq, entered_ts=entered_ts,
                            entered_reason=reason, sessions=sessions, inbox=inbox, asleep=asleep,
                            active_talk=active_talk)

    # --- peers: goals linked through values one goal waits on ------------------

    WATCH = "core:watch:"

    @staticmethod
    def link_values(links) -> set:
        """Every string value of a goal's `links` (list values flattened)."""
        out = set()
        for v in (links or {}).values():
            for x in (v if isinstance(v, list) else [v]):
                if isinstance(x, (str, int)) and not isinstance(x, bool) and str(x):
                    out.add(str(x))
        return out

    def _has_active_talk(self, all_jobs: list) -> bool:
        """True while any live or done follow-up talk job of a goal is queued, starting, working,
        or has unsent inbox items (idle `keep` terminals with no unsent input do not count)."""
        for j in all_jobs:
            if j.get("mode") != TALK:
                continue
            st = j.get("state")
            if st not in (*JOB_ACTIVE, "done"):
                continue
            reason = ((j.get("inputs") or {}).get("reason") if isinstance(j.get("inputs"), dict) else None)
            unsent = bool(self.inbox(job=j["id"], unsent_only=True))
            if st in JOB_ACTIVE and (reason != "keep" or unsent):
                return True
            if unsent:
                return True
            if any(s.get("status") in ("starting", "working")
                   for s in self.list_sessions(job=j["id"], open_only=True)):
                return True
        return False

    def _peer_row(self, g: dict) -> dict:
        row = dict(g)
        all_jobs = self.list_jobs(goal=g["id"])
        row["jobs"] = [{k: j.get(k) for k in ("id", "step", "kind", "worker", "mode", "state", "inputs",
                                              "result", "auto_merge", "session")}
                       for j in all_jobs if j.get("mode") not in OUTSIDE_MODES]
        row["sessions"] = [{k: s.get(k) for k in ("id", "job", "status", "turn", "closed")}
                           for j in row["jobs"] for s in self.list_sessions(job=j["id"], open_only=True)]
        row["active_talk"] = self._has_active_talk(all_jobs)
        return row

    def peer_goals(self, values, exclude=None) -> list:
        """Goals (any state) whose links hold one of `values`, oldest first, each with `jobs`."""
        vals = sorted({str(v) for v in values or () if v not in (None, "")})
        if not vals:
            return []
        conds = " OR ".join("links LIKE ? ESCAPE '\\'" for _ in vals)
        esc = [f'%"{v.replace(chr(92), chr(92) * 2).replace("%", chr(92) + "%").replace("_", chr(92) + "_")}"%'
               for v in vals]
        want = set(vals)
        with self.read():
            rows = self._rows("goals", f"SELECT * FROM goals WHERE {conds} ORDER BY rowid", esc)
            return [self._peer_row(g) for g in rows
                    if g["id"] != exclude and self.link_values(g.get("links")) & want]

    def related_goals(self, link_vals=(), *, input_urls=(), exclude=(), limit: int = 8) -> list:
        """Goals sharing any `links` value or any `inputs` URL, newest first (capped at `limit`)."""
        lvals = sorted({str(v) for v in link_vals or () if v not in (None, "")})
        uvals = sorted({str(v) for v in input_urls or () if isinstance(v, str) and v.startswith(("http://", "https://"))})
        if not lvals and not uvals:
            return []
        skip = {str(x) for x in (exclude or ()) if x}
        conds, args = [], []
        def _esc(val: str) -> str:
            return val.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        for v in lvals:
            conds.append("links LIKE ? ESCAPE '\\'")
            args.append(f'%"{_esc(v)}"%')
        for v in uvals:
            conds.append("inputs LIKE ? ESCAPE '\\'")
            args.append(f'%"{_esc(v)}"%')
        want_l, want_u = set(lvals), set(uvals)
        with self.read():
            rows = self._rows(
                "goals",
                f"SELECT * FROM goals WHERE {' OR '.join(conds)} ORDER BY updated DESC, rowid DESC LIMIT {int(max(limit * 4, 24))}",
                args,
            )
        out = []
        for g in rows:
            if g["id"] in skip:
                continue
            hit_l = bool(want_l and (self.link_values(g.get("links")) & want_l))
            hit_u = False
            if want_u and not hit_l:
                inp = g.get("inputs") or {}
                hit_u = any(isinstance(v, str) and v in want_u for v in inp.values())
            if hit_l or hit_u:
                out.append({k: g.get(k) for k in ("id", "title", "kind", "workflow", "state", "step", "updated")})
                if len(out) >= limit:
                    break
        return out

    def set_watch(self, goal: str, values) -> None:
        """What `goal` waits on (kv `core:watch:<goal>`); empty clears it."""
        vals = sorted({str(v) for v in values or () if v not in (None, "")})
        self.kv_set(self.WATCH + goal, json.dumps(vals) if vals else None)

    def watches(self) -> dict:
        """`{goal: set(values)}` for every goal that waits on something."""
        out = {}
        for k in self.kv_keys(self.WATCH):
            try:
                out[k[len(self.WATCH):]] = set(json.loads(self.kv_get(k) or "[]"))
            except ValueError:
                continue
        return out

    def watchers_of(self, goal: str, links=None, watches=None) -> list:
        """Goal ids that wait on a value of `goal`'s links."""
        if links is None:
            g = self.get_goal(goal)
            links = (g or {}).get("links")
        vals = self.link_values(links)
        if not vals:
            return []
        w = self.watches() if watches is None else watches
        return sorted(gid for gid, vs in w.items() if gid != goal and vs & vals)

    # --- operational tables ---------------------------------------------------

    def kv_get(self, key: str, default=None):
        with self._lock:
            r = self.conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return r[0] if r else default

    def kv_set(self, key: str, value) -> None:
        """Set (or with None delete) an operational kv value. `fold:` keys belong to the fold."""
        if key.startswith("fold:"):
            raise ValueError("fold: keys are written by the fold only")
        with self.tx() as c:
            if value is None:
                c.execute("DELETE FROM kv WHERE key = ?", (key,))
            else:
                c.execute("INSERT INTO kv(key, value) VALUES(?, ?) "
                          "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, str(value)))

    def kv_keys(self, prefix: str) -> list:
        with self._lock:
            rows = self.conn.execute("SELECT key FROM kv WHERE substr(key, 1, ?) = ? ORDER BY key",
                                     (len(prefix), prefix)).fetchall()
        return [r[0] for r in rows]

    def paused(self, *scopes) -> bool:
        """True when `all` or any given scope (a pack name, a goal id) is paused."""
        for s in ("all", *scopes):
            if s and self.kv_get(f"fold:paused:{s}") is not None:
                return True
        return False

    def cursor_get(self, name: str):
        """The trigger cursor row `{name, value, last_poll, fails, last_error}` or None."""
        r = self._rows("cursors", "SELECT * FROM cursors WHERE name = ?", (name,))
        return r[0] if r else None

    def cursor_set(self, name: str, value=None, *, last_poll=None, fails=None, last_error=None) -> None:
        """Upsert a cursor row; arguments left as None keep their stored value."""
        with self.tx() as c:
            old = self.cursor_get(name) or {}
            c.execute("INSERT OR REPLACE INTO cursors(name, value, last_poll, fails, last_error) "
                      "VALUES(?,?,?,?,?)",
                      (name, value if value is not None else old.get("value"),
                       last_poll if last_poll is not None else old.get("last_poll"),
                       fails if fails is not None else (old.get("fails") or 0),
                       last_error if last_error is not None else old.get("last_error")))

    def list_cursors(self) -> list:
        return self._rows("cursors", "SELECT * FROM cursors ORDER BY name")

    def has_command(self, key: str) -> bool:
        with self._lock:
            return self.conn.execute("SELECT 1 FROM commands WHERE key = ?", (key,)).fetchone() is not None

    def insert_command(self, key: str, type_: str, goal, body: dict, state: str, now: str) -> bool:
        """Insert into the outbox; False when the key exists. Call inside `tx()` with its events."""
        with self.tx() as c:
            if c.execute("SELECT 1 FROM commands WHERE key = ?", (key,)).fetchone():
                return False
            c.execute("INSERT INTO commands(key, type, goal, body, state, created, done) VALUES(?,?,?,?,?,?,?)",
                      (key, type_, goal, _dumps(body), state, now, now if state == "applied" else None))
        return True

    def mark_command(self, key: str, state: str, now: str) -> None:
        with self.tx() as c:
            c.execute("UPDATE commands SET state = ?, done = ? WHERE key = ?", (state, now, key))

    def commands(self, state=None, type=None, goal=None, after_rowid: int = 0) -> list:
        """Outbox rows `{rowid, key, type, goal, body, state, created, done}` in insert order.
        `AgentTurn` rows stay `pending` until the agent runner marks them; others are `applied`."""
        conds, args = ["rowid > ?"], [after_rowid]
        for col, v in (("state", state), ("type", type), ("goal", goal)):
            if v is not None:
                conds.append(f"{col} = ?")
                args.append(v)
        return self._rows("commands", "SELECT rowid, * FROM commands WHERE " + " AND ".join(conds)
                          + " ORDER BY rowid", args)

    # --- quotas, usage ledger, routing audit ---------------------------------

    def get_quota(self, account: str, agent: str) -> dict | None:
        r = self._rows("quota_state", "SELECT * FROM quota_state WHERE account = ? AND agent = ?", (account, agent))
        return r[0] if r else None

    def list_quotas(self, agent: str | None = None, account: str | None = None) -> list:
        conds, args = [], []
        if account:
            conds.append("account = ?")
            args.append(account)
        if agent:
            conds.append("agent = ?")
            args.append(agent)
        sql = "SELECT * FROM quota_state" + (" WHERE " + " AND ".join(conds) if conds else "")
        return self._rows("quota_state", sql + " ORDER BY agent, account", args)

    def upsert_quota(self, account: str, agent: str, **fields) -> dict:
        cols = ("machine", "remaining_pct", "used_pct", "window_minutes", "resets_at", "cooldown_until",
                "cooldown_reason", "plan", "source", "status", "warn_alerted_at",
                "cooldown_alerted_until", "updated", "extra")
        with self.tx() as c:
            cur = self.get_quota(account, agent) or {"account": account, "agent": agent}
            merged = dict(cur)
            for k, v in fields.items():
                if k in cols:
                    merged[k] = v
            extra = merged.get("extra")
            extra_s = _dumps(extra) if isinstance(extra, (dict, list)) else extra
            c.execute(
                "INSERT INTO quota_state(account, agent, machine, remaining_pct, used_pct, window_minutes,"
                " resets_at, cooldown_until, cooldown_reason, plan, source, status, warn_alerted_at,"
                " cooldown_alerted_until, updated, extra) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(account, agent) DO UPDATE SET machine=excluded.machine,"
                " remaining_pct=excluded.remaining_pct, used_pct=excluded.used_pct,"
                " window_minutes=excluded.window_minutes, resets_at=excluded.resets_at,"
                " cooldown_until=excluded.cooldown_until, cooldown_reason=excluded.cooldown_reason,"
                " plan=excluded.plan, source=excluded.source, status=excluded.status,"
                " warn_alerted_at=excluded.warn_alerted_at, cooldown_alerted_until=excluded.cooldown_alerted_until,"
                " updated=excluded.updated, extra=excluded.extra",
                (account, agent, merged.get("machine"), merged.get("remaining_pct"), merged.get("used_pct"),
                 merged.get("window_minutes"), merged.get("resets_at"), merged.get("cooldown_until"),
                 merged.get("cooldown_reason"), merged.get("plan"), merged.get("source"), merged.get("status"),
                 merged.get("warn_alerted_at"), merged.get("cooldown_alerted_until"), merged.get("updated"),
                 extra_s))
        return self.get_quota(account, agent)

    def record_usage(self, row: dict) -> int:
        """Insert or update a usage ledger entry (deduped on `(job, source)` when job is set)."""
        extra = row.get("extra")
        extra_s = _dumps(extra) if isinstance(extra, (dict, list)) else extra
        vals = (
            row.get("ts") or ids.utc_now(),
            row.get("account") or "default",
            row.get("agent") or "unknown",
            row.get("machine"),
            row.get("worker"),
            row.get("role") or "build",
            row.get("job"),
            row.get("goal"),
            row.get("model"),
            int(row.get("turns") or 0),
            int(row.get("input_tokens") or 0),
            int(row.get("output_tokens") or 0),
            int(row.get("tokens") or 0),
            float(row.get("duration_s") or 0.0),
            float(row.get("cost_usd") or 0.0),
            row.get("outcome"),
            row.get("source") or "roci",
            extra_s,
        )
        with self.tx() as c:
            if row.get("job"):
                src = row.get("source") or "roci"
                if src not in ("estimated", "seed"):
                    c.execute("DELETE FROM usage_ledger WHERE job = ? AND source = 'estimated'",
                              (row["job"],))
                cur = c.execute(
                    "INSERT INTO usage_ledger(ts, account, agent, machine, worker, role, job, goal, model,"
                    " turns, input_tokens, output_tokens, tokens, duration_s, cost_usd, outcome, source, extra)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
                    " ON CONFLICT(job, source) DO UPDATE SET ts=excluded.ts, account=excluded.account,"
                    " agent=excluded.agent, machine=excluded.machine, worker=excluded.worker, role=excluded.role,"
                    " model=excluded.model, turns=excluded.turns, input_tokens=excluded.input_tokens,"
                    " output_tokens=excluded.output_tokens, tokens=excluded.tokens, duration_s=excluded.duration_s,"
                    " cost_usd=excluded.cost_usd, outcome=excluded.outcome, extra=excluded.extra",
                    vals)
            else:
                cur = c.execute(
                    "INSERT INTO usage_ledger(ts, account, agent, machine, worker, role, job, goal, model,"
                    " turns, input_tokens, output_tokens, tokens, duration_s, cost_usd, outcome, source, extra)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    vals)
            return cur.lastrowid

    def list_usage(self, *, account: str | None = None, agent: str | None = None,
                   worker: str | None = None, role: str | None = None,
                   goal: str | None = None,
                   since: str | None = None, limit: int | None = None, exclude_agents=(),
                   exclude_sources=()) -> list:
        conds, args = [], []
        for col, v in (("account", account), ("agent", agent), ("worker", worker), ("role", role), ("goal", goal)):
            if v is not None:
                conds.append(f"{col} = ?")
                args.append(v)
        if since:
            conds.append("ts >= ?")
            args.append(since)
        if exclude_agents:
            conds.append("agent NOT IN (" + ",".join("?" for _ in exclude_agents) + ")")
            args.extend(exclude_agents)
        if exclude_sources:
            conds.append("coalesce(source, '') NOT IN (" + ",".join("?" for _ in exclude_sources) + ")")
            args.extend(exclude_sources)
        sql = "SELECT * FROM usage_ledger" + (" WHERE " + " AND ".join(conds) if conds else "") + " ORDER BY ts DESC, id DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self._rows("usage_ledger", sql, args)

    def spent(self, goals) -> dict:
        """What the jobs of these goals cost by the ledger: `{goal: USD}`, without those that have no entry."""
        goals = list(goals)
        with self._lock:
            return dict(self.conn.execute(
                f"SELECT goal, SUM(cost_usd) FROM usage_ledger WHERE goal IN ({','.join('?' for _ in goals)}) GROUP BY goal", goals).fetchall())

    def add_quota_reading(self, account: str, agent: str, bucket: str, ts: str, used_pct: float,
                          resets_at: str | None, window_minutes: int | None, *, min_gap_s: int = 240) -> bool:
        """Keep one provider window reading (the history pace and per-job burn are measured from).
        Skipped when the bucket's last reading is under `min_gap_s` old and says the same."""
        with self.tx() as c:
            last = c.execute("SELECT ts, used_pct, resets_at FROM quota_readings WHERE account = ? AND agent = ?"
                             " AND bucket = ? ORDER BY ts DESC LIMIT 1", (account, agent, bucket)).fetchone()
            if last and ids.seconds_between(ts, last[0]) <= 0:
                return False
            if (last and ids.seconds_between(ts, last[0]) < min_gap_s
                    and float(last[1]) == float(used_pct) and last[2] == resets_at):
                return False
            c.execute("INSERT OR IGNORE INTO quota_readings(account, agent, bucket, ts, used_pct, resets_at,"
                      " window_minutes) VALUES(?,?,?,?,?,?,?)",
                      (account, agent, bucket, ts, float(used_pct), resets_at, window_minutes))
        return True

    def list_quota_readings(self, account: str, agent: str, since: str) -> list:
        """Readings of `(account, agent)` since `since`, oldest first."""
        return self._rows("quota_readings", "SELECT * FROM quota_readings WHERE account = ? AND agent = ?"
                          " AND ts >= ? ORDER BY bucket, ts", (account, agent, since))

    def prune_quota_readings(self, before: str) -> int:
        with self.tx() as c:
            return c.execute("DELETE FROM quota_readings WHERE ts < ?", (before,)).rowcount

    def window_usage(self, account: str, agent: str, since: str) -> dict:
        with self._lock:
            r = self.conn.execute(
                "SELECT count(*), coalesce(sum(turns), 0), coalesce(sum(tokens), 0),"
                " coalesce(sum(duration_s), 0.0), coalesce(sum(cost_usd), 0.0)"
                " FROM usage_ledger WHERE account = ? AND agent = ? AND ts >= ?"
                " AND coalesce(source, '') NOT IN ('seed', 'estimated')",
                (account, agent, since)).fetchone()
        return {"jobs": int(r[0] or 0), "turns": int(r[1] or 0), "tokens": int(r[2] or 0),
                "duration_s": round(float(r[3] or 0.0), 1), "cost_usd": round(float(r[4] or 0.0), 4)}

    def record_routing_audit(self, row: dict) -> int:
        cands = row.get("candidates")
        cands_s = _dumps(cands if cands is not None else [])
        with self.tx() as c:
            cur = c.execute(
                "INSERT INTO routing_audit(ts, job, goal, parent_job, worker, role, requested_agent,"
                " requested_machine, selected_agent, selected_machine, selected_account, reason,"
                " est_cost_usd, est_pct, candidates, outcome, actual_duration_s, actual_tokens,"
                " actual_turns, actual_cost_usd, completed_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (row.get("ts") or ids.utc_now(), row.get("job"), row.get("goal"), row.get("parent_job"),
                 row.get("worker") or "", row.get("role") or "build", row.get("requested_agent"),
                 row.get("requested_machine"), row.get("selected_agent"), row.get("selected_machine"),
                 row.get("selected_account"), row.get("reason"), row.get("est_cost_usd"), row.get("est_pct"),
                 cands_s, row.get("outcome"), row.get("actual_duration_s"), row.get("actual_tokens"),
                 row.get("actual_turns"), row.get("actual_cost_usd"), row.get("completed_at")))
            return cur.lastrowid

    def complete_routing_audit(self, job: str, *, outcome: str, actual_duration_s: float | None = None,
                               actual_tokens: int | None = None, actual_turns: int | None = None,
                               actual_cost_usd: float | None = None, completed_at: str | None = None) -> int:
        """Update the latest routing audit row for `job` with post-run actuals."""
        with self.tx() as c:
            r = c.execute("SELECT id FROM routing_audit WHERE job = ? ORDER BY id DESC LIMIT 1", (job,)).fetchone()
            if not r:
                return 0
            c.execute(
                "UPDATE routing_audit SET outcome = ?, actual_duration_s = ?, actual_tokens = ?,"
                " actual_turns = ?, actual_cost_usd = ?, completed_at = ? WHERE id = ?",
                (outcome, actual_duration_s, actual_tokens, actual_turns, actual_cost_usd,
                 completed_at or ids.utc_now(), r[0]))
            return r[0]

    def list_routing_audit(self, *, limit: int = 50, worker: str | None = None, role: str | None = None,
                           agent: str | None = None, goal: str | None = None, job: str | None = None,
                           exclude_agents=()) -> list:
        conds, args = [], []
        for col, v in (("worker", worker), ("role", role), ("selected_agent", agent), ("goal", goal), ("job", job)):
            if v is not None:
                conds.append(f"{col} = ?")
                args.append(v)
        if exclude_agents:
            marks = ",".join("?" for _ in exclude_agents)
            for col in ("selected_agent", "requested_agent"):
                conds.append(f"({col} IS NULL OR {col} NOT IN ({marks}))")
                args.extend(exclude_agents)
        sql = "SELECT * FROM routing_audit" + (" WHERE " + " AND ".join(conds) if conds else "")
        sql += f" ORDER BY id DESC LIMIT {min(max(int(limit), 1), 1000)}"
        return self._rows("routing_audit", sql, args)

    def dump_projections(self) -> dict:
        """Every projection row, for comparing a live fold with `rebuild()`."""
        out = {}
        with self._lock:
            for t in PROJECTIONS:
                order = "seq" if t == "inbox" else "id"
                out[t] = [tuple(r) for r in self.conn.execute(f"SELECT * FROM {t} ORDER BY {order}")]
            out["kv"] = [tuple(r) for r in self.conn.execute(
                "SELECT * FROM kv WHERE key LIKE 'fold:%' ORDER BY key")]
        return out


def open_store(path: str, owner_actor: str = "owner") -> Store:
    return Store.open(path, owner_actor)
