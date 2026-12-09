"""Goals from trigger events: a pack's `[[on_event]]` rows (CONTRACTS § 8).

A trigger only reports what it saw (`<source>.<thing>` events, "None alone" in § 4). A row turns
one event type into a goal, or ends the open goals of a subject:

    [[on_event]]
    name = "seen"                       # unique in the pack; part of every key
    type = "thing.new"                  # the event type
    goal_kind = "outside"               # a kind some loaded workflow handles
    title = "{body.where}: {body.who}"  # templates read `body.*` and `event.*`; a missing value is ""
    subject = "{body.thread}"           # what the goal is about (one goal per subject at a time)
    words = "{body.words}"              # optional: the goal's words (a /command goal's text)
    inputs = { link = "{body.link}" }
    per_hour = 12                       # goals ALL rows start in one hour, at most; more wait (deferred)
    per_day = 20                        # optional cap per pack and goal kind, from midnight UTC
    rate_scope = "row"                  # optional: both caps count only starts by this row
    guard = "still_needed"              # optional pack hook (event, store, describe_effect) -> bool
    per_day_config = "approval.cap"     # optional pack config path to override per_day
    mute_hours = 24                     # after his Skip on such a goal, the subject starts nothing
    mute_on = ["skip"]                  # tap options that count as his Skip
    bypass_mute = { kind = ["mention"] }   # an event whose body matches starts a goal even when muted
    rest_minutes = 60                   # after a goal on the subject ended, wait this long
    with_rules = true                   # put the owner's standing rules in `inputs.rules`
    with_history = true                 # put earlier goals on the subject in `inputs.history`
    blocked_by = "own"                  # "any" (default): any active goal on the subject blocks;
                                        # "own": only an active goal this mechanism started
    while_open = "defer"                # "skip" (default) or "defer": wait until that goal ends
    defer_hours = 6                     # a deferred event older than this is let go

    [[on_event]]
    name = "answered"
    type = "thing.answered"
    do = "end"                          # end every open goal of the subject, then mute it
    subject = "{body.thread}"
    mute_hours = 24

Rules of the mechanism:

- A goal is started with `CreateGoal` keyed `on_event:<pack>:<row>:<event seq>`, so a repeated
  event (or a restart) starts nothing twice. The goal links its subject (`links.subject`).
- No goal while a goal already works on the subject: an active goal whose links hold the subject,
  or an active child of a goal that links it (`blocked_by = "own"`: only an active goal the
  mechanism started). The event is skipped, or deferred until that goal ends (`while_open =
  "defer"`). None either within `rest_minutes` of the last one ending.
- `with_history`: `inputs.history` lists the goals on the subject from the last `history_days`
  (newest first, at most 10): kind, title, state, the triage-style job summary and next kind, and
  the owner's answers. The job that reads the event judges repeats from it; nothing is muted by time.
- Optional daily caps count goals that actually started, across all sources for the same kind.
- One hourly cap for every row: a row starts a goal only while fewer than its `per_hour` goals were
  started by any row in the last rolling hour. An event over the cap, or one seen while its pack
  (or `all`) is paused, is deferred and tried again on later rounds, oldest first, until
  `defer_hours` have passed; events let go then are told to the owner once (`telegram.send`).
  A row can count only its own starts for both caps with `rate_scope = "row"`. Its optional guard
  runs just before creating a goal, including when a deferred event finally has room to start.
- His tap with an option in `mute_on` on a question or effect of such a goal mutes the subject for
  `mute_hours`. `do = "end"` ends only the goals the mechanism itself started on the subject
  (never their children, such as a goal he approved from one, nor other goals that link it):
  declines their waiting effects, withdraws their open questions, sets them `done`, and mutes the
  subject for `mute_hours`.

`decide()` is pure; `OnEvent.run(now)` is the part with the store (an `after_step` callback of the
core loop). kv: `on_event:cursor`, `on_event:rate` (all rows), `on_event:defer` (all rows),
`on_event:mute:<pack>:<subject>`, `on_event:goal:<G>`.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field

from .. import ids
from ..engine.core import apply
from ..engine.templates import TemplateError, lookup
from ..model import GOAL_ACTIVE, CreateGoal, Event, RequestEffect
from .ctx import pack_config

KV = "on_event:"
DEFAULTS = {"do": "start", "per_hour": 12, "mute_hours": 0, "mute_on": ["skip"], "bypass_mute": {},
            "rest_minutes": 0, "with_rules": False, "defer_hours": 6, "with_history": False,
            "history_days": 14, "blocked_by": "any", "while_open": "skip"}
HISTORY_MAX = 10
DEFER_MAX = 200
_PART = re.compile(r"\{([A-Za-z_][A-Za-z0-9_.\-]*)\}")


@dataclass
class Row:
    pack: str
    name: str
    type: str
    do: str = "start"
    goal_kind: str = ""
    title: str = ""
    subject: str = ""
    words: str = ""
    inputs: dict = field(default_factory=dict)
    links: dict = field(default_factory=dict)
    per_hour: int = 12
    per_day: int = 0
    per_day_config: str = ""
    mute_hours: float = 0
    mute_on: list = field(default_factory=lambda: ["skip"])
    bypass_mute: dict = field(default_factory=dict)
    rest_minutes: float = 0
    with_rules: bool = False
    defer_hours: float = 6
    with_history: bool = False
    history_days: float = 14
    blocked_by: str = "any"
    while_open: str = "skip"
    rate_scope: str = "shared"
    guard: str = ""


def parse_rows(pack) -> list:
    """The pack's `[[on_event]]` rows. Raises ValueError naming the bad field."""
    raw = (getattr(pack, "raw", None) or {}).get("on_event", [])
    if not isinstance(raw, list):
        raise ValueError(f"{pack.name}: on_event must be a list of tables")
    rows, names = [], set()
    for i, r in enumerate(raw):
        where = f"{pack.name}: on_event[{i}]"
        if not isinstance(r, dict):
            raise ValueError(f"{where} must be a table")
        for k in ("name", "type", "subject"):
            if not isinstance(r.get(k), str) or not r[k].strip():
                raise ValueError(f"{where}.{k} is required")
        if r["name"] in names:
            raise ValueError(f"{where}.name {r['name']!r} is used twice")
        names.add(r["name"])
        s = {**DEFAULTS, **r}
        if s["do"] not in ("start", "end"):
            raise ValueError(f"{where}.do must be start or end")
        if s["do"] == "start" and not (isinstance(s.get("goal_kind"), str) and s["goal_kind"]):
            raise ValueError(f"{where}.goal_kind is required for do = start")
        for k in ("inputs", "links", "bypass_mute"):
            if not isinstance(s.get(k, {}), dict):
                raise ValueError(f"{where}.{k} must be a table")
        if s["blocked_by"] not in ("any", "own"):
            raise ValueError(f"{where}.blocked_by must be any or own")
        if s["while_open"] not in ("skip", "defer"):
            raise ValueError(f"{where}.while_open must be skip or defer")
        rate_scope = r.get("rate_scope", "shared")
        if rate_scope not in ("shared", "row"):
            raise ValueError(f"{where}.rate_scope must be shared or row")
        guard = r.get("guard", "")
        if not isinstance(guard, str) or (guard and not callable(getattr(pack.hooks, guard, None))):
            raise ValueError(f"{where}.guard must name a pack hook")
        cap = r.get("per_day", 0)
        if type(cap) is not int or cap < 0:
            raise ValueError(f"{where}.per_day must be an integer >= 0")
        cap_config = r.get("per_day_config", "")
        if not isinstance(cap_config, str):
            raise ValueError(f"{where}.per_day_config must be a string")
        for k in ("per_hour", "mute_hours", "rest_minutes", "defer_hours", "history_days"):
            v = s[k]
            if not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0:
                raise ValueError(f"{where}.{k} must be a number >= 0")
        if not isinstance(s["mute_on"], list) or not all(isinstance(x, str) for x in s["mute_on"]):
            raise ValueError(f"{where}.mute_on must be a list of option ids")
        rows.append(Row(pack=pack.name, name=r["name"], type=r["type"], do=s["do"],
                        goal_kind=s.get("goal_kind") or "", title=str(s.get("title") or ""),
                        subject=r["subject"], words=str(s.get("words") or ""),
                        inputs=dict(s.get("inputs") or {}),
                        links=dict(s.get("links") or {}), per_hour=int(s["per_hour"]),
                        per_day=cap, per_day_config=cap_config,
                        mute_hours=float(s["mute_hours"]), mute_on=list(s["mute_on"]),
                        bypass_mute=dict(s["bypass_mute"]), rest_minutes=float(s["rest_minutes"]),
                        with_rules=bool(s["with_rules"]), defer_hours=float(s["defer_hours"]),
                        with_history=bool(s["with_history"]), history_days=float(s["history_days"]),
                        blocked_by=s["blocked_by"], while_open=s["while_open"], rate_scope=rate_scope, guard=guard))
    return rows


def load_rows(registry) -> list:
    """Every row of every loaded pack, checked against the loaded goal kinds. Raises ValueError."""
    rows = []
    for p in (getattr(registry, "packs", None) or {}).values():
        for r in parse_rows(p):
            if r.do == "start" and registry.workflow_for_kind(r.goal_kind) is None:
                raise ValueError(f"{p.name}: on_event {r.name!r}: no workflow handles {r.goal_kind!r}")
            rows.append(r)
    return rows


# --- pure --------------------------------------------------------------------------------

def render(value, ctx: dict):
    """Templates like `engine.templates.render`, but a missing value renders as "" (outside
    events leave optional fields out). A string that is exactly one `{path}` keeps its type."""
    if isinstance(value, dict):
        return {k: render(v, ctx) for k, v in value.items()}
    if isinstance(value, list):
        return [render(v, ctx) for v in value]
    if not isinstance(value, str) or "{" not in value:
        return value

    def get(path):
        try:
            return lookup(path, ctx)
        except TemplateError:
            return None

    m = _PART.fullmatch(value)
    if m:
        v = get(m.group(1))
        return "" if v is None else v
    out = _PART.sub(lambda m: "" if get(m.group(1)) is None else str(get(m.group(1))), value)
    return " ".join(out.split()) if "\n" not in out else out


def _matches(body: dict, cond: dict) -> bool:
    for k, want in (cond or {}).items():
        v = body.get(k)
        if isinstance(want, list) and v in want:
            return True
        if not isinstance(want, list) and v == want:
            return True
    return False


@dataclass
class Facts:
    """What `decide` may look at. `goals`: goals of any state linking the subject (or children of
    those), each a store row. `started`: ids of those goals the mechanism started. `recent`: times
    any row started a goal. `muted_until`: ts or None."""

    now: str
    goals: list = field(default_factory=list)
    started: set = field(default_factory=set)
    recent: list = field(default_factory=list)
    muted_until: str | None = None
    paused: bool = False
    history: list = field(default_factory=list)
    daily_starts: int = 0


@dataclass
class Decision:
    action: str                  # start | end | skip | defer
    reason: str = ""
    subject: str = ""
    title: str = ""
    inputs: dict = field(default_factory=dict)
    links: dict = field(default_factory=dict)
    words: str = ""
    ends: list = field(default_factory=list)


def subject_of(row: Row, ev) -> str:
    return str(render(row.subject, _ctx(ev)) or "").strip()


def _ctx(ev) -> dict:
    return {"body": dict(ev.body or {}), "event": {"type": ev.type, "key": ev.key, "seq": ev.seq, "ts": ev.ts}}


def decide(row: Row, ev, facts: Facts, rules: list | None = None) -> Decision:
    """One event against one row. Pure."""
    subject = subject_of(row, ev)
    if not subject:
        return Decision("skip", "the event has no subject")
    active = [g for g in facts.goals if g.get("state") in GOAL_ACTIVE]
    if row.do == "end":
        return Decision("end", "the owner answered", subject=subject,
                        ends=[g["id"] for g in active if g["id"] in facts.started])
    if row.blocked_by == "own":
        active = [g for g in active if g["id"] in facts.started]
    if active:
        if row.while_open == "defer":
            return Decision("defer", f"{active[0]['id']} is open on it", subject=subject)
        return Decision("skip", f"{active[0]['id']} already works on it", subject=subject)
    body = dict(ev.body or {})
    if facts.muted_until and facts.now < facts.muted_until and not _matches(body, row.bypass_mute):
        return Decision("skip", f"muted until {facts.muted_until}", subject=subject)
    if row.rest_minutes:
        ended = [g.get("updated") or "" for g in facts.goals if g.get("state") not in GOAL_ACTIVE]
        last = max(ended) if ended else ""
        if last and ids.seconds_between(facts.now, last) < row.rest_minutes * 60 \
                and not _matches(body, row.bypass_mute):
            return Decision("skip", f"a goal on it ended at {last}", subject=subject)
    if facts.paused:
        return Decision("defer", "paused", subject=subject)
    if row.per_day and facts.daily_starts >= row.per_day:
        return Decision("defer", f"{row.per_day} goals today", subject=subject)
    hour = [t for t in facts.recent if ids.seconds_between(facts.now, t) < 3600]
    if len(hour) >= row.per_hour:
        return Decision("defer", f"{row.per_hour} goals this hour", subject=subject)
    ctx = _ctx(ev)
    title = " ".join(str(render(row.title, ctx) or "").split())[:200] or f"{ev.type} {subject}"
    inputs = render(row.inputs, ctx)
    inputs = {k: v for k, v in inputs.items() if v not in ("", None)}
    if row.with_rules:
        inputs["rules"] = list(rules or [])
    if row.with_history:
        inputs["history"] = list(facts.history)
    links = {k: str(v) for k, v in render(row.links, ctx).items() if v not in ("", None)}
    links["subject"] = subject
    words = str(render(row.words, ctx) or "").strip()[:4000] if row.words else ""
    return Decision("start", "new subject", subject=subject, title=title, inputs=inputs, links=links, words=words)


# --- with the store ----------------------------------------------------------------------

def _defer_kind(reason: str) -> str:
    if " is open on it" in (reason or ""):
        return "open"
    if reason == "paused":
        return "paused"
    return "cap"


class OnEvent:
    """Runs every round of the core loop (`run(now)`)."""

    def __init__(self, store, registry, *, config=None, rules=None, describe_effect=None,
                 log: logging.Logger | None = None, clock=ids.utc_now):
        self.store, self.registry, self.clock = store, registry, clock
        self.log = log or logging.getLogger("roci.on_event")
        self.rules = rules or (lambda: [])
        self.describe_effect = describe_effect
        self.rows = load_rows(registry)
        self.by_type: dict = {}
        for r in self.rows:
            if r.per_day_config:
                pack = registry.pack(r.pack)
                cap = render("{" + r.per_day_config + "}", pack_config(config, pack))
                if type(cap) is int and cap > 0:
                    r.per_day = cap
            self.by_type.setdefault(r.type, []).append(r)

    # kv helpers
    def _kv_json(self, key, default):
        try:
            v = self.store.kv_get(key)
            return json.loads(v) if v else default
        except ValueError:
            return default

    def _set_json(self, key, value) -> None:
        self.store.kv_set(key, json.dumps(value) if value else None)

    def facts(self, row: Row, subject: str, now: str) -> Facts:
        goals = self.store.peer_goals([subject])
        seen = {g["id"] for g in goals}
        for g in list(goals):
            for c in self.store.list_goals(parent=g["id"]):
                if c["id"] not in seen:
                    seen.add(c["id"])
                    goals.append(c)
        started = {g["id"] for g in goals if self.store.kv_get(f"{KV}goal:{g['id']}")}
        day = now[:10]
        recent = self._kv_json(f"{KV}rate", []) if row.rate_scope == "shared" else []
        daily_starts = 0
        if row.per_day or row.rate_scope == "row":
            midnight = f"{day}T00:00:00Z"
            hour_ago = ids.add_seconds(now, -3600)
            since = min(midnight, hour_ago) if row.rate_scope == "row" else midnight
            same_kind = self.store.list_goals(pack=row.pack, kind=row.goal_kind, since=since)
            for g in same_kind:
                created = g.get("created") or ""
                if created < since:
                    continue
                if row.rate_scope == "row":
                    origin = self._kv_json(f"{KV}goal:{g['id']}", {})
                    if (origin.get("pack"), origin.get("row")) != (row.pack, row.name):
                        continue
                    recent.append(created)
                daily_starts += created[:10] == day
        return Facts(now=now, goals=goals, daily_starts=daily_starts, started=started, recent=recent,
                     muted_until=self.store.kv_get(f"{KV}mute:{row.pack}:{subject}"),
                     paused=self.store.paused(row.pack),
                     history=self.history(goals, row.history_days, now) if row.with_history else [])

    def history(self, goals: list, days: float, now: str) -> list:
        """Earlier goals on the subject, newest first: what was decided and what the owner said."""
        out = []
        for g in sorted(goals, key=lambda g: g.get("created") or "", reverse=True):
            if ids.seconds_between(now, g.get("created") or now) > days * 86400:
                continue
            item = {"goal": g["id"], "kind": g.get("kind"), "title": g.get("title"),
                    "state": g.get("state"), "created": g.get("created")}
            if g.get("parent"):
                item["parent"] = g["parent"]
            for j in self.store.list_jobs(goal=g["id"]):
                r = j.get("result")
                if isinstance(r, str):
                    try:
                        r = json.loads(r)
                    except ValueError:
                        r = None
                if isinstance(r, dict) and r.get("summary"):
                    item["summary"] = str(r["summary"])[:300]
                    nxt = (r.get("next") or [{}])[0] or {}
                    if nxt.get("kind"):
                        item["decided"] = nxt["kind"]
                        title = (nxt.get("inputs") or {}).get("title")
                        if title:
                            item["proposed"] = str(title)[:120]
            answers = []
            for q in self.store.list_questions(goal=g["id"]):
                a = q.get("answer")
                if isinstance(a, dict):
                    a = a.get("option") or a.get("text")
                a = q.get("option") or a
                if a:
                    answers.append(str(a)[:120])
            if answers:
                item["owner_answered"] = answers
            out.append(item)
            if len(out) >= HISTORY_MAX:
                break
        return out

    def run(self, now: str | None = None) -> int:
        """Handle new events and retry deferred ones. Returns how many goals were started."""
        now = now or self.clock()
        if not self.rows:
            return 0
        cur = self.store.kv_get(f"{KV}cursor")
        if cur is None:                 # first start: history starts nothing
            self.store.kv_set(f"{KV}cursor", str(self.store.last_seq()))
            return 0
        started = self._retry_deferred(now)
        types = sorted(set(self.by_type) | {"you.tapped"})
        for ev in self.store.events(after=int(cur), type=types, limit=500):
            try:
                if ev.rejected:
                    pass
                elif ev.type == "you.tapped":
                    self._tapped(ev, now)
                else:
                    for row in self.by_type.get(ev.type, []):
                        started += self.handle(row, ev, now)
            except Exception:
                self.log.exception("on_event: event %s failed", ev.seq)
            self.store.kv_set(f"{KV}cursor", str(ev.seq))
        return started

    def handle(self, row: Row, ev, now: str, deferred: bool = False) -> int:
        subject = subject_of(row, ev)
        d = decide(row, ev, self.facts(row, subject, now), self.rules() if row.with_rules else None)
        if d.action == "end":
            self._end(row, d, ev, now)
            return 0
        if d.action == "defer":
            if not deferred:
                q = self._kv_json(f"{KV}defer", [])
                why_kind = _defer_kind(d.reason)
                # Coalesce by (pack, row, subject) so multiple follow-up replies on one thread
                # keep only the latest event instead of queuing and expiring one by one.
                deduped = []
                for item in q:
                    if isinstance(item, list) and len(item) >= 4 and item[0] == row.pack and item[1] == row.name:
                        item_subj = item[5] if len(item) > 5 else None
                        if item_subj is None:
                            prev_ev = self.store.get_event(int(item[2]))
                            item_subj = subject_of(row, prev_ev) if prev_ev is not None else ""
                        if item_subj == subject:
                            continue
                    deduped.append(item)
                deduped.append([row.pack, row.name, ev.seq, now, why_kind, subject])
                q = deduped
                if len(q) > DEFER_MAX:
                    overflow = [x[2] for x in q[:-DEFER_MAX] if not (len(x) > 4 and x[4] == "open")]
                    if overflow:
                        self._tell_dropped(overflow, "the queue is full", now)
                    q = q[-DEFER_MAX:]
                self._set_json(f"{KV}defer", q)
            return -1 if deferred else 0
        if d.action != "start":
            return 0
        if row.guard:
            guard = getattr(self.registry.pack(row.pack).hooks, row.guard)
            if not guard(ev, self.store, self.describe_effect):
                return 0
        key = f"{KV}{row.pack}:{row.name}:{ev.seq}"
        done = apply(self.store, [CreateGoal(key=key, kind=row.goal_kind, title=d.title,
                                             inputs=d.inputs, links=d.links, words=d.words)], now, self.registry)
        if not done:
            return 0
        made = self.store.event_by_key(key)
        if made is not None and made.goal:
            self._set_json(f"{KV}goal:{made.goal}", {"pack": row.pack, "row": row.name, "subject": d.subject})
        rate = self._kv_json(f"{KV}rate", [])
        rate = [t for t in rate if ids.seconds_between(now, t) < 3600] + [now]
        self._set_json(f"{KV}rate", rate)
        return 1

    def _retry_deferred(self, now: str) -> int:
        q = self._kv_json(f"{KV}defer", [])
        if not q:
            return 0
        rows = {(r.pack, r.name): r for r in self.rows}
        n, keep, dropped = 0, [], []
        for i, item in enumerate(q):
            try:
                pack, name, seq, first = item[:4]
                why_kind = item[4] if len(item) > 4 else ""
                subj = item[5] if len(item) > 5 else ""
            except (TypeError, ValueError):
                continue
            row = rows.get((pack, name))
            ev = self.store.get_event(int(seq)) if row is not None else None
            if ev is None:
                continue
            if ids.seconds_between(now, first) > row.defer_hours * 3600:
                cur_subj = subj or subject_of(row, ev)
                d = decide(row, ev, self.facts(row, cur_subj, now), self.rules() if row.with_rules else None)
                if d.action in ("skip", "end") or (d.action == "defer" and _defer_kind(d.reason) == "open") or why_kind == "open":
                    self.log.info("on_event: deferred event %s expired (%s); skipped without alert", seq, d.reason or why_kind)
                    continue
                dropped.append(seq)
                continue
            r = self.handle(row, ev, now, deferred=True)
            if r < 0:
                keep.append(item)       # still capped or paused: keep it in order
                continue
            n += r
        self._set_json(f"{KV}defer", keep)
        if dropped:
            self._tell_dropped(dropped, f"they waited more than {max(r.defer_hours for r in self.rows):g} h", now)
        return n

    def _tell_dropped(self, seqs, why: str, now: str) -> None:
        """One message for a batch of events let go (the owner should know triage skipped them)."""
        evs = [e for e in (self.store.get_event(int(s)) for s in seqs) if e is not None]
        self.log.warning("on_event: %d deferred events let go: %s", len(seqs), why)
        types = sorted({e.type for e in evs})
        links = [str((e.body or {}).get("permalink") or (e.body or {}).get("url") or (e.body or {}).get("link") or "")
                 for e in evs]
        links = [x for x in links if x][:5]
        text = (f"Roci let go of {len(seqs)} outside event(s) ({', '.join(types) or 'unknown'}) without a look: "
                f"{why}, behind the hourly limit or a pause.")
        if links:
            text += "\n" + "\n".join(links)
        apply(self.store, [RequestEffect(key=f"{KV}dropped:{min(int(s) for s in seqs)}", goal=None,
                                         kind="telegram.send", payload={"kind": "problem", "text": text})],
              now, self.registry)

    def _mute(self, row: Row, subject: str, now: str) -> None:
        if row.mute_hours and subject:
            until = ids.add_seconds(now, row.mute_hours * 3600)
            old = self.store.kv_get(f"{KV}mute:{row.pack}:{subject}")
            if not old or old < until:
                self.store.kv_set(f"{KV}mute:{row.pack}:{subject}", until)

    def _end(self, row: Row, d: Decision, ev, now: str) -> None:
        why = f"ended by {ev.type}"
        for gid in d.ends:
            for e in self.store.list_effects(state="waiting_tap", goal=gid):
                self.store.record(Event("effect.declined", {"effect": e["id"], "via": "core", "reason": why},
                                        source="core", actor="core", goal=gid,
                                        key=f"{e['id']}:on_event:end", ts=now))
            for q in self.store.list_questions(state="open", goal=gid):
                self.store.record(Event("question.withdrawn", {"reason": why}, source="core", actor="core",
                                        question=q["id"], goal=gid, key=f"{q['id']}:on_event:end", ts=now))
            g = self.store.get_goal(gid)
            if g and g.get("state") in GOAL_ACTIVE:
                self.store.record(Event("goal.state", {"state": "done", "reason": why}, source="core",
                                        actor="core", goal=gid, key=f"{gid}:on_event:end", ts=now))
        self._mute(row, d.subject, now)

    def _tapped(self, ev, now: str) -> None:
        if not ev.goal:
            return
        rec = self._kv_json(f"{KV}goal:{ev.goal}", None)
        if not rec:
            return
        row = next((r for r in self.rows if r.pack == rec.get("pack") and r.name == rec.get("row")), None)
        if row is not None and str((ev.body or {}).get("option") or "") in row.mute_on:
            self._mute(row, rec.get("subject") or "", now)
