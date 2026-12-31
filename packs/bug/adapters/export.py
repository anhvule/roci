"""The export of the crash source, queried through the vendor's command line `bq`. It is what a release review reads when
`[pack.bug] source = "bigquery"`, and where the trigger `releases` notices a new release.

As a job the script beside this file runs it (`files.py`, the worker `bug-files`), with one of these tasks:

- `numbers`: the users of a release and the share of them that met no crash; and for each fatal crash of it its users, its
  events, whether it is new, at startup or rising, and the releases and OS versions it is on. That is the fixed shape a release
  review ranks from (`review_numbers` in hooks.py), which an analyst reports when there is no export.
- `count`: how many users met any crash of a group, each user once: the users of a merged bug.

The tables are the two the vendor exports, named per repo in the config (`export`): `crashes` has one row per crash event,
`sessions` one per session. The export has no mark for some of the words, so they mean this here:

- the users of a release: the installations with a session of it in the last `DAYS` days
- crash-free: one minus the installations with a fatal crash of it, by those users; left out when that is more than the users
- new: none of its fatal events of the last `DAYS` days is on a release with a lower number
- at startup: of its events on this release whose session is known, half or more came in the first `EARLY_S` seconds of it
- rising: more users met it on each of the last three whole days (UTC) than on the day before

The release, the days and the ids of the crashes go as parameters of a query, never into its text. Only counts are read out:
no query selects an identifier of a user. A crash has no title in the export, so it is named by the frame that is blamed.

Every query carries the limit of the bytes it may bill (`max_bytes_billed` under `[pack.bug]`, as the command line's own
`--maximum_bytes_billed`), so the vendor refuses a query over it before it runs. Such a query is an `OverLimit`: it is the
owner's to read, and nothing here asks again, with that limit or a higher one. With 0 no query carries a limit.

Python 3.9 can run it, and it imports nothing of roci: as a job it starts with the `python3` of the session's PATH.
"""

import json
import re
import subprocess
from datetime import datetime

BQ = "bq"
DAYS = 90                   # how far back a review reads: "the time the source covers"
EARLY_S = 5
MAX_ROWS = 100000
TIMEOUT_S = 300
REVIEW_DAYS = 7             # a new release gets a review on each of its first days, so many
ALL_DAYS, NEW_DAYS = 3650, 3    # the trigger's first look at an export takes every release it has; after that the last days are enough
EVENT = "bug.release.day"
KEY = "max_bytes_billed"        # the key under [pack.bug], and the input of a job: the most bytes one query may bill. 0: no limit
MAX_BYTES = 10_000_000_000      # its default in pack.toml, and what a job gets that names none (one an older core made)
OVER = re.compile(r"exceeded limit for bytes billed|bytesBilledLimitExceeded", re.I)       # the vendor's words for a query over the limit
NEEDS = re.compile(r"(\d+) or higher required")                                            # and for what it would have needed

WINDOW = "event_timestamp >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL @days DAY)"
RELEASE_SQL = """SELECT
  (SELECT COUNT(DISTINCT instance_id) FROM `{sessions}`
   WHERE application.display_version = @release AND {window}) AS users,
  (SELECT COUNT(DISTINCT installation_uuid) FROM `{crashes}`
   WHERE error_type = 'FATAL' AND application.display_version = @release AND {window}) AS crashed"""
CRASHES_SQL = """WITH starts AS (
  SELECT session_id, MIN(event_timestamp) AS started
  FROM `{sessions}`
  WHERE application.display_version = @release AND {window}
  GROUP BY session_id),
events AS (
  SELECT c.issue_id, c.event_id, c.installation_uuid, c.event_timestamp, s.started,
    STRUCT(c.blame_frame.file AS file, c.blame_frame.line AS line, c.blame_frame.symbol AS symbol) AS frame,
    c.application.display_version AS release, c.operating_system.display_version AS os,
    IFNULL(c.application.display_version = @release, FALSE) AS here,
    DATE_DIFF(CURRENT_DATE(), DATE(c.event_timestamp), DAY) AS ago
  FROM `{crashes}` AS c
  LEFT JOIN starts AS s ON s.session_id = c.firebase_session_id
  WHERE c.error_type = 'FATAL' AND c.{window})
SELECT issue_id AS id,
  ANY_VALUE(frame HAVING MAX IF(here, event_timestamp, NULL)) AS frame,
  COUNT(DISTINCT IF(here, installation_uuid, NULL)) AS users,
  COUNT(DISTINCT IF(here, event_id, NULL)) AS events,
  ARRAY_AGG(DISTINCT release IGNORE NULLS) AS releases,
  ARRAY_AGG(DISTINCT IF(here, os, NULL) IGNORE NULLS) AS os,
  COUNTIF(here AND started IS NOT NULL) AS timed,
  COUNTIF(here AND TIMESTAMP_DIFF(event_timestamp, started, SECOND) < {early}) AS early,
  COUNT(DISTINCT IF(here AND ago = 3, installation_uuid, NULL)) AS day1,
  COUNT(DISTINCT IF(here AND ago = 2, installation_uuid, NULL)) AS day2,
  COUNT(DISTINCT IF(here AND ago = 1, installation_uuid, NULL)) AS day3
FROM events
WHERE issue_id IS NOT NULL
GROUP BY issue_id
HAVING COUNTIF(here) > 0"""
COUNT_SQL = """SELECT COUNT(DISTINCT installation_uuid) AS users
FROM `{crashes}`
WHERE error_type = 'FATAL' AND application.display_version = @release AND {window} AND issue_id IN UNNEST(@ids)"""
RELEASES_SQL = """SELECT DISTINCT application.display_version AS release
FROM `{crashes}`
WHERE error_type = 'FATAL' AND application.display_version IS NOT NULL AND {window}"""


# --- the command line ---------------------------------------------------------------------------------

class OverLimit(RuntimeError):
    """The vendor refused a query because it would bill more than the limit. `data` is what the job reports beside its words."""

    def __init__(self, limit, needs):
        super().__init__("`{} query` was refused: the query would bill more than `{}` under [pack.bug] allows, {:,} bytes{}. It did not run, and it "
                         "is not asked again with a higher limit. If the export is that large, raise the key; if not, look at the tables the "
                         "repo names.".format(BQ, KEY, limit, ", and needs {:,} or more".format(needs) if needs else ""))
        self.data = {"over_limit": {"key": KEY, "limit": limit, "needs": needs}}


def command(sql, params, project, limit=MAX_BYTES):
    """The command line of one query, which may bill `limit` bytes and no more; with 0 it has no limit. A parameter that is a
    text is a STRING, a whole number an INT64, a list an ARRAY<STRING>."""
    args = []
    for name, v in params.items():
        if isinstance(v, (list, tuple)):
            kind, text = "ARRAY<STRING>", json.dumps([str(x) for x in v])
        else:
            kind, text = "INT64" if isinstance(v, int) else "STRING", str(v)
        args.append("--parameter={}:{}:{}".format(name, kind, text))
    return [BQ, "--quiet", "--headless", "--format=json", "--project_id=" + project, "query", "--nouse_legacy_sql",
            "--max_rows={}".format(MAX_ROWS), *(["--maximum_bytes_billed={}".format(limit)] if limit else []), *args, sql]


def query(sql, params, project, run, limit=MAX_BYTES):
    """The rows of a query. `run(argv)` runs a command line and returns `(exit code, what it printed, its errors)`, with the code
    None when it could not be run or took too long. Anything but rows is an error, with the vendor's words; a query that the
    vendor refuses for `limit` is an `OverLimit`, with what it would have needed when the vendor says so. It is asked once."""
    code, out, err = run(command(sql, params, project, limit))
    if code is None:
        raise RuntimeError("`{}` could not be run, or took too long: it must be installed and signed in on this machine.".format(BQ))
    if code != 0 and limit and OVER.search(err + "\n" + out):
        needs = NEEDS.search(err + "\n" + out)
        raise OverLimit(limit, int(needs.group(1)) if needs else None)
    if code != 0:
        raise RuntimeError("`{} query` failed: {}".format(BQ, (err.strip() or out.strip() or "exit code {}".format(code))[-400:]))
    try:
        rows = json.loads(out) if out.strip() else []
    except ValueError:
        rows = None
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise RuntimeError("`{} query` printed no rows, but: {}".format(BQ, out.strip()[:200]))
    if len(rows) >= MAX_ROWS:
        raise RuntimeError("`{} query` gave {} rows or more, so some may be missing.".format(BQ, MAX_ROWS))
    return rows


def _local(argv):
    try:
        p = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None, "", ""
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")


# --- the numbers of a release ---------------------------------------------------------------------------

def _int(v):
    """A count as the command line prints it: a number as text. What is no number is 0."""
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _version(text):
    """A release as numbers, for comparing: "4.2.0" is 4.2. Empty when it holds no number."""
    nums = [int(x) for x in re.findall(r"\d+", str(text))]
    while nums and not nums[-1]:
        nums.pop()
    return tuple(nums)


def _texts(v):
    return sorted({str(x).strip() for x in v or [] if x is not None and str(x).strip()}, key=lambda x: (_version(x), x))


def _title(row):
    """The export has no title of a crash: the frame that is blamed names it, or its id."""
    frame = row.get("frame") if isinstance(row.get("frame"), dict) else {}
    symbol, name, line = (str(frame.get(k) or "").strip() for k in ("symbol", "file", "line"))
    place = name + (":" + line if name and line else "")
    return ("{} ({})".format(symbol, place) if symbol and place else symbol or place) or "Crash {}".format(row["id"])


def numbers(inputs, ask):
    """The fixed shape of a release review. `ask(sql, params)` gives the rows of a query."""
    release, tables = inputs["release"], {k: inputs[k] for k in ("crashes", "sessions")}
    params = {"release": release, "days": DAYS}
    top = (ask(RELEASE_SQL.format(window=WINDOW, **tables), params) or [{}])[0]
    users, crashed = _int(top.get("users")), _int(top.get("crashed"))
    if not users:
        raise RuntimeError("{} has no session of the release {} in the last {} days, so there is no number of its users. "
                           "Is that what the export calls the release?".format(tables["sessions"], release, DAYS))
    this, bugs = _version(release), []
    for r in ask(CRASHES_SQL.format(window=WINDOW, early=EARLY_S, **tables), params):
        if r.get("id") in (None, ""):
            continue
        releases = _texts(r.get("releases"))
        known, timed, days = [_version(x) for x in releases], _int(r.get("timed")), [_int(r.get(k)) for k in ("day1", "day2", "day3")]
        bugs.append({"id": str(r["id"]), "title": _title(r), "link": "", "users": _int(r.get("users")), "events": _int(r.get("events")),
                     "new": bool(this and known) and all(v >= this for v in known),
                     "startup": timed > 0 and 2 * _int(r.get("early")) >= timed, "rising": days[0] < days[1] < days[2],
                     "releases": releases, "os": _texts(r.get("os"))})
    bugs.sort(key=lambda b: (-b["users"], b["id"]))
    return {"users": users, **({"crash_free": round(1 - crashed / users, 4)} if crashed <= users else {}), "bugs": bugs}


def count(inputs, ask):
    """The users of each group of crashes, each user once."""
    sql, out = COUNT_SQL.format(window=WINDOW, crashes=inputs["crashes"]), []
    for ids in inputs["groups"]:
        rows = ask(sql, {"release": inputs["release"], "days": DAYS, "ids": list(ids)})
        out.append({"ids": list(ids), "users": _int((rows or [{}])[0].get("users"))})
    return {"groups": out}


def run(inputs, ask=None):
    """The data a job reports. Without `ask` the command line itself is asked, in the project of the table, with the limit
    of the job's inputs on each query."""
    ask = ask or (lambda sql, params: query(sql, params, inputs["crashes"].split(".")[0], _local, inputs.get(KEY, MAX_BYTES)))
    return count(inputs, ask) if inputs["task"] == "count" else numbers(inputs, ask)


# --- a new release ---------------------------------------------------------------------------------------

def _days(now, since):
    """Whole days from one time to another, each as the core writes them."""
    a, b = (datetime.fromisoformat(x.replace("Z", "+00:00")) for x in (since, now))
    return (b - a).days


class Releases:
    """The trigger `releases`: with `schedule = true` it asks the export of each repo which releases have fatal crashes, and
    says `bug.release.day` once on each of the first `REVIEW_DAYS` days of a release it had not seen. `[[on_event]]` in
    pack.toml starts a release review for that.

    Its cursor is `{repo: {release: when it was first seen}}`, and nothing is ever taken out of it, so a release that was seen
    starts no second series. What an export holds at the first look is noted with no time: it starts nothing. A day is 24 hours
    from when the release was noticed, and a day the core was down is not made up for. A query that fails is a failed poll:
    the cursor stays, and the next poll looks again. Its query carries the limit of the config too; one that the vendor refuses
    for it is such a failed poll, and the next poll asks the same with the same limit.
    """

    def poll(self, cursor, ctx):
        config = ctx.pack_config
        if config.get("schedule") is not True or config.get("source") != "bigquery":
            return [], cursor
        try:
            seen = json.loads(cursor) if cursor else {}
        except ValueError:
            seen = {}
        seen, now, events = seen if isinstance(seen, dict) else {}, ctx.now, []

        def run(argv):
            r = ctx.run(argv, timeout=TIMEOUT_S)
            return r.code, r.stdout, r.stderr
        for repo in config.get("repos") or []:
            table = (repo.get("export") or {}).get("crashes") if isinstance(repo, dict) else None
            if not table:
                continue
            name, first = repo["name"], repo["name"] not in seen
            known = seen.setdefault(name, {})
            rows = query(RELEASES_SQL.format(window=WINDOW, crashes=table), {"days": ALL_DAYS if first else NEW_DAYS}, table.split(".")[0], run,
                         config.get(KEY, MAX_BYTES))
            for release in _texts(r.get("release") for r in rows):
                known.setdefault(release, "" if first else now)
            for release, since in known.items():
                day = _days(now, since) + 1 if since else 0
                if 1 <= day <= REVIEW_DAYS:
                    events.append({"type": EVENT, "key": "bug:release:{}:{}:{}".format(name, release, day),
                                   "body": {"repo": name, "release": release, "day": day, "since": since}})
        return events, json.dumps(seen, sort_keys=True)
