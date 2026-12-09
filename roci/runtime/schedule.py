"""`[[schedule]]` rows of pack.toml (CONTRACTS § 4, § 8): a small cron matcher and the firing loop.

    [[schedule]]
    name = "daily-brief"
    cron = "30 8 * * *"          # minute hour day-of-month month day-of-week (0 or 7 = Sunday)
    goal_kind = "brief"
    inputs = { window = "24h" }
    enabled = true               # optional; false keeps the row loaded but never fires it

Fields take `*`, numbers, `a-b`, lists `a,b` and steps `*/n` / `a-b/n`. As in cron, when both
day-of-month and day-of-week are restricted, either one matching is enough. Cron times are local
to `[schedule] tz` of roci.toml (an IANA name; optional, CONTRACTS § 17), else the
machine's zone, read per minute so DST changes are followed. A wall-clock minute that repeats
when the clocks go back fires once; one skipped when they go forward fires at the first minute
after the gap.

Each firing appends `schedule.fired` keyed `schedule:<pack>:<name>:<UTC minute>`, then the
`goal.created` for `goal_kind` keyed `…:goal`. The minutes already checked are kept in kv
(`schedule:checked`), and the keys make a repeat a no-op, so a restart never fires the same
minute twice. After downtime, only the latest missed firing per row within `catchup_min` fires.
Goal inputs = the pack's `[config]` (see `ctx.pack_config`), then the row's `inputs`, then
`fired_at` (the UTC minute).

While the row's pack (or `all`) is paused, a due firing is skipped: no `schedule.fired`, no goal,
only a log line. The minute still counts as checked, so on resume the skipped firing is not
caught up; the row next fires at its next matching minute. A pause means "do not start this".
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo

from .. import ids
from ..engine.core import goal_created_event
from ..model import Event
from .ctx import pack_config

_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
_NAMES = ("minute", "hour", "day-of-month", "month", "day-of-week")


class CronError(ValueError):
    pass


@dataclass(frozen=True)
class Cron:
    minutes: frozenset
    hours: frozenset
    days: frozenset
    months: frozenset
    weekdays: frozenset          # 0 = Sunday … 6 = Saturday
    days_any: bool
    weekdays_any: bool
    text: str = ""


def _field(text: str, lo: int, hi: int, name: str) -> tuple[frozenset, bool]:
    out = set()
    for part in text.split(","):
        if not part:
            raise CronError(f"{name}: empty part in {text!r}")
        rng, _, step = part.partition("/")
        try:
            st = int(step) if step else 1
        except ValueError:
            raise CronError(f"{name}: bad step {step!r}") from None
        if st < 1:
            raise CronError(f"{name}: step must be >= 1")
        if rng == "*":
            a, b = lo, hi
        elif "-" in rng:
            x, _, y = rng.partition("-")
            try:
                a, b = int(x), int(y)
            except ValueError:
                raise CronError(f"{name}: bad range {rng!r}") from None
        else:
            try:
                a = int(rng)
            except ValueError:
                raise CronError(f"{name}: bad value {rng!r}") from None
            b = hi if step else a
        if not (lo <= a <= hi and lo <= b <= hi) or a > b:
            raise CronError(f"{name}: {part!r} is outside {lo}-{hi}")
        out.update(range(a, b + 1, st))
    return frozenset(out), text == "*"


def parse_cron(text: str) -> Cron:
    parts = (text or "").split()
    if len(parts) != 5:
        raise CronError(f"cron {text!r} must have 5 fields")
    vals = [_field(p, lo, hi, n) for p, (lo, hi), n in zip(parts, _RANGES, _NAMES)]
    weekdays = frozenset(0 if d == 7 else d for d in vals[4][0])
    return Cron(vals[0][0], vals[1][0], vals[2][0], vals[3][0], weekdays,
                days_any=vals[2][1], weekdays_any=vals[4][1], text=text)


def matches(cron: Cron, local: datetime) -> bool:
    """Does a local wall-clock minute match? Pure."""
    if local.minute not in cron.minutes or local.hour not in cron.hours or local.month not in cron.months:
        return False
    dom = local.day in cron.days
    dow = (local.isoweekday() % 7) in cron.weekdays
    if cron.days_any and cron.weekdays_any:
        return True
    if cron.days_any:
        return dow
    if cron.weekdays_any:
        return dom
    return dom or dow


def _minute(ts: str) -> datetime:
    return ids.parse_ts(ts).replace(second=0, microsecond=0)


def minute_key(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def to_local(t: datetime, tz: tzinfo | None) -> datetime:
    """`t` in `tz`; `tz = None` is the machine's zone at that instant (follows DST changes)."""
    return t.astimezone(tz) if tz is not None else t.astimezone()


def repeated_wall_minute(t: datetime, tz: tzinfo | None) -> bool:
    """True for the second pass of a wall-clock minute when the clocks go back (DST end), so a
    cron in the repeated hour fires once a day, not twice."""
    wall = to_local(t, tz).replace(tzinfo=None, fold=0)
    return any(to_local(t - timedelta(minutes=d), tz).replace(tzinfo=None, fold=0) == wall
               for d in (30, 60, 120))


def skipped_wall_minutes(t: datetime, tz: tzinfo | None) -> list:
    """The local wall minutes the clocks jumped over just before `t` (DST start), naive. A cron
    time inside the gap fires at the first minute after it, as common cron does."""
    now = to_local(t, tz).replace(tzinfo=None)
    prev = to_local(t - timedelta(minutes=1), tz).replace(tzinfo=None)
    gap = int((now - prev).total_seconds() // 60) - 1
    return [prev + timedelta(minutes=i) for i in range(1, gap + 1)] if 0 < gap <= 180 else []


def _due(cron: Cron, t: datetime, tz: tzinfo | None) -> bool:
    if matches(cron, to_local(t, tz)):
        return not repeated_wall_minute(t, tz)
    return any(matches(cron, w) for w in skipped_wall_minutes(t, tz))


def firings(rows, last_checked: str | None, now: str, tz: tzinfo | None, catchup_min: int = 60) -> list:
    """`[(row, utc_minute)]` to fire for minutes after `last_checked` up to `now`: the latest
    matching minute per row. With no `last_checked` only the current minute counts. Pure when
    `tz` is given; `tz = None` reads the machine's zone rules."""
    end = _minute(now)
    start = end if not last_checked else _minute(last_checked) + timedelta(minutes=1)
    start = max(start, end - timedelta(minutes=catchup_min))
    out = []
    for row in rows:
        cron = row["_cron"]
        t, hit = end, None
        while t >= start:
            if _due(cron, t, tz):
                hit = t
                break
            t -= timedelta(minutes=1)
        if hit is not None:
            out.append((row, hit))
    return out


def local_tz(config=None) -> tzinfo | None:
    """`[schedule] tz` of roci.toml as a ZoneInfo, else None: the machine's zone, looked up per
    minute (a fixed offset taken at startup would drift an hour at the next DST change)."""
    name = (config.section("schedule").get("tz") if config is not None else None)
    if name:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    return None


class Scheduler:
    CHECKED = "schedule:checked"

    def __init__(self, store, registry, config=None, *, clock=ids.utc_now, tz: tzinfo | None = None,
                 catchup_min: int = 60, log: logging.Logger | None = None):
        self.store, self.registry, self.config, self.clock = store, registry, config, clock
        self.tz = tz or local_tz(config)
        self.catchup_min = catchup_min
        self.log = log or logging.getLogger("roci.schedule")
        self.rows = []
        for pack in registry.packs.values():
            for s in pack.schedules:
                row = {**s, "pack": pack.name}
                try:
                    row["_cron"] = parse_cron(s["cron"])
                except CronError as e:
                    self.log.error("schedule %s/%s: %s", pack.name, s["name"], e)
                    continue
                self.rows.append(row)

    def active_rows(self) -> list:
        return [r for r in self.rows if r.get("enabled", True) is not False]

    def check(self, now: str | None = None) -> list:
        """Fire what is due; returns the goal ids created."""
        now = now or self.clock()
        last = self.store.kv_get(self.CHECKED)
        created = []
        for row, minute in firings(self.active_rows(), last, now, self.tz, self.catchup_min):
            gid = self.fire(row, minute, now)
            if gid:
                created.append(gid)
        self.store.kv_set(self.CHECKED, minute_key(_minute(now)))
        return created

    def fire(self, row, minute: datetime, now: str) -> str | None:
        mk = minute_key(minute)
        key = f"schedule:{row['pack']}:{row['name']}:{mk}"
        if self.store.paused(row["pack"]):
            self.log.info("schedule %s skipped at %s: paused", row["name"], mk)
            return None
        self.store.append(Event("schedule.fired", {"name": row["name"], "pack": row["pack"], "minute": mk},
                                source="trigger:schedule", actor="core", key=key, ts=now))
        pack = self.registry.pack(row["pack"])
        inputs = {**pack_config(self.config, pack), **dict(row.get("inputs") or {}), "fired_at": mk}
        local_day = to_local(minute, self.tz).strftime("%Y-%m-%d")
        ev = goal_created_event(self.registry, row["goal_kind"], f"{row['name']} {local_day}",
                                inputs=inputs, source="trigger:schedule", actor="core",
                                key=key + ":goal", ts=now)
        return self.store.record(ev).goal
