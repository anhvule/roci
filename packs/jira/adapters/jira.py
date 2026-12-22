"""Jira Cloud over its REST API v3: two triggers, two effects. Config keys: `pack.toml`.

`JiraTrigger` asks for the issues that active goals link to (by key or browse URL) and sends
`jira.issue.changed` when what a goal can see of one changed, or when a goal newly links it.
`JiraMentions` (off until `mentions = true`) sends `jira.mention` for each comment that mentions you.
`jira.create` and `jira.comment` send again only after an error known to come before Jira did
anything: a repeat after a timeout could create the same issue twice.
"""

import base64
import hashlib
import json
import math
import re
import socket
import urllib.error
from datetime import datetime

from roci.runtime.effects import EffectError

KEY = re.compile(r"[A-Z][A-Z0-9_]+-[1-9]\d*")
PROJECT = re.compile(r"[A-Z][A-Z0-9_]+")
FIELDS = ["summary", "status", "resolution", "assignee", "project", "issuelinks", "updated"]
STATE_TYPES = {"new": "unstarted", "indeterminate": "started", "done": "completed"}
PER_CALL = 100              # the bulkfetch limit


class JiraError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def site_of(cfg) -> str:
    site = str(cfg.get("site") or "").rstrip("/")
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::\d+)?", site):
        raise JiraError("set `site` in [pack.jira] to https://<site>.atlassian.net")
    return site


def _why(resp) -> str:
    """Jira's own words for an error, else a hint for the status."""
    try:
        d = resp.json()
    except ValueError:
        d = None
    parts = []
    if isinstance(d, dict):
        parts = [str(m) for m in d.get("errorMessages") or []]
        parts += [f"{k}: {v}" for k, v in (d.get("errors") or {}).items()]
    hint = {401: "check `email` and the API token", 403: "the account may not do this",
            404: "no such issue, or the account cannot see it", 429: "rate limited"}.get(resp.status, "")
    return "; ".join(parts)[:500] or hint or "no details"


def call(ctx, path, body=None):
    """One call to the REST API: a POST with a body, else a GET. Returns the decoded reply; JiraError for an error status."""
    cfg = ctx.pack_config
    base = str(cfg.get("api") or "").rstrip("/") or site_of(cfg)
    if not base.startswith("https://"):
        raise JiraError("`api` in [pack.jira] must be an https URL")
    email, name = cfg.get("email"), cfg.get("keychain") or "roci-jira"
    if not email:
        raise JiraError("set `email` in [pack.jira] to the account the API token belongs to")
    token = ctx.secret(name)
    if not token:
        raise JiraError(f"no API token: add Keychain item {name!r}")
    auth = base64.b64encode(f"{email}:{token}".encode()).decode()
    resp = ctx.http("GET" if body is None else "POST", f"{base}/rest/api/3/{path}", json=body,
                    headers={"Authorization": f"Basic {auth}", "Accept": "application/json"})
    if not resp.ok:
        raise JiraError(f"Jira answered {resp.status}: {_why(resp)}", resp.status)
    return resp.json()


# --- reading issues -----------------------------------------------------------------

def _state(fields, canceled) -> dict:
    status = fields.get("status") or {}
    kind = STATE_TYPES.get((status.get("statusCategory") or {}).get("key"))
    names = {str(status.get("name") or "").lower(),
             str((fields.get("resolution") or {}).get("name") or "").lower()}
    if kind == "completed" and names & canceled:
        kind = "canceled"
    return {"state": status.get("name"), "state_type": kind}


def issue_body(issue, key, site, cfg) -> dict:
    """The `jira.issue.changed` body for one issue. Every field is always there: facts merge key by
    key, so a blocker or an assignee that is gone must be sent as empty. Pure."""
    f = issue.get("fields") or {}
    canceled = {str(x).lower() for x in cfg.get("canceled") or []}
    wording = {str(x).lower() for x in cfg.get("blocked_by") or []}
    blockers = []
    for link in f.get("issuelinks") or []:
        for side in ("inward", "outward"):
            other = link.get(side + "Issue")
            if other and str((link.get("type") or {}).get(side) or "").lower() in wording:
                blockers.append({"ticket": other.get("key"), **_state(other.get("fields") or {}, canceled)})
    blockers.sort(key=lambda b: str(b["ticket"]))
    return {"ticket": key, "url": f"{site}/browse/{key}", "title": f.get("summary"),
            **_state(f, canceled), "team": (f.get("project") or {}).get("key"),
            "assignee": (f.get("assignee") or {}).get("displayName"),
            "blocked_by": [b["ticket"] for b in blockers], "blockers": blockers}


def linked_keys(goals, site, projects=()) -> dict:
    """`{issue key: [goal ids]}` from the goals' links: a bare key, or its browse URL on this site. Pure."""
    prefix, out = site + "/browse/", {}
    for g in goals:
        for v in (g.get("links") or {}).values():
            for x in v if isinstance(v, list) else [v]:
                key = x.removeprefix(prefix) if isinstance(x, str) else ""
                if KEY.fullmatch(key) and (not projects or key.rsplit("-", 1)[0] in projects):
                    ids = out.setdefault(key, [])
                    if g["id"] not in ids:
                        ids.append(g["id"])
    return out


def fetch(ctx, keys) -> dict:
    """`{asked key: issue}`. A key Jira does not know, or the account cannot see, is left out."""
    def ask(some):
        reply = call(ctx, "issue/bulkfetch", {"issueIdsOrKeys": some, "fields": FIELDS}) or {}
        return {i["key"]: i for i in reply.get("issues") or []}

    out = {}
    for n in range(0, len(keys), PER_CALL):
        part = keys[n:n + PER_CALL]
        got = ask(part)
        out.update({k: got[k] for k in part if k in got})
        if set(got) - set(part):
            # an issue moved to another project comes back under its new key: ask for each missing
            # one alone, so the goal that links the old key still gets its facts
            for k in (k for k in part if k not in got):
                out.update({k: i for i in ask([k]).values()})
    return out


class JiraTrigger:
    """Cursor: `{key: {fp, n, state, goals}}` as JSON, for the issues linked right now."""

    name = "jira"

    def poll(self, cursor, ctx):
        cfg = ctx.pack_config
        site = site_of(cfg)
        old = json.loads(cursor) if cursor else {}
        linked = linked_keys(ctx.state.active_goals(), site, cfg.get("projects") or ())
        issues = fetch(ctx, sorted(linked)) if linked else {}
        events, new = [], {}
        for key, goals in linked.items():
            seen = old.get(key)
            if key not in issues:
                if seen:                    # hidden for now: compare with this when it comes back
                    new[key] = seen
                continue
            body = issue_body(issues[key], key, site, cfg)
            fp = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:12]
            n = (seen["n"] if seen else 0) + (not seen or seen["fp"] != fp)
            new[key] = {"fp": fp, "n": n, "state": body["state"], "goals": goals}
            if seen and seen["fp"] == fp and set(goals) <= set(seen["goals"]):
                continue
            if seen and seen["state"] != body["state"]:
                body["was"] = seen["state"]
            # the fold gives one event to every goal that links the issue; the goal ids are in the
            # key so that a goal which links an unchanged issue later still gets its facts
            updated = (issues[key].get("fields") or {}).get("updated") or ""
            events.append({"type": "jira.issue.changed", "body": body,
                           "key": f"jira:{key}:{updated}:{fp}:{n}:{'+'.join(goals)}"})
        return events, json.dumps(new, sort_keys=True)


# --- mentions -----------------------------------------------------------------------

def read_adf(node) -> tuple:
    """`(plain text, {mentioned account ids})` of an Atlassian Document. Pure."""
    if not isinstance(node, dict):
        return "", set()
    kind, attrs = node.get("type"), node.get("attrs") or {}
    if kind == "text":
        return str(node.get("text") or ""), set()
    if kind == "mention":
        return str(attrs.get("text") or "@someone"), {attrs.get("id")}
    if kind == "hardBreak":
        return "\n", set()
    parts = [read_adf(n) for n in node.get("content") or []]
    ids = set().union(*(i for _, i in parts))
    return "".join(t for t, _ in parts) + ("\n" if kind in ("paragraph", "heading", "codeBlock") else ""), ids


class JiraMentions:
    """Cursor: `{email, me, floor, since, seen}`. It starts from now, so an old mention starts nothing.

    Jira does not document how to search for a mention, so this lists the issues updated since the
    last poll and looks for the account id in their newest comments. The comment id is the event
    key, so the overlap (the search index lags) repeats nothing."""

    name = "jira-mentions"
    OVERLAP_MIN = 10
    MAX_PAGES = 20

    def poll(self, cursor, ctx):
        cfg = ctx.pack_config
        if cfg.get("mentions") is not True:
            return [], ""                   # forget the cursor (None would keep it): on again, start from then
        site, now = site_of(cfg), ctx.now
        c = json.loads(cursor) if cursor else {"floor": now, "since": now, "seen": {}}
        if c.get("email") != cfg.get("email") or not c.get("me"):
            c.update(email=cfg.get("email"), me=(call(ctx, "myself") or {}).get("accountId"))
        me = cfg.get("mention_of") or c["me"]
        if not me:
            raise JiraError("Jira did not say which account the token belongs to")
        events, seen, floor = [], {}, datetime.fromisoformat(c["floor"])
        for issue in self._updated(ctx, cfg, c["since"], now):
            key, f = issue["key"], issue.get("fields") or {}
            seen[key] = f.get("updated")
            if c["seen"].get(key) == seen[key]:
                continue
            page = call(ctx, f"issue/{key}/comment?orderBy=-created&maxResults=100") or {}
            for m in page.get("comments") or []:
                text, ids = read_adf(m.get("body"))
                author = m.get("author") or {}
                if me not in ids or author.get("accountId") == me or datetime.fromisoformat(m["created"]) < floor:
                    continue
                events.append({"type": "jira.mention", "key": f"jira:mention:{m['id']}", "body": {
                    "ticket": key, "url": f"{site}/browse/{key}?focusedCommentId={m['id']}", "comment": m["id"],
                    "title": f.get("summary"), "author": author.get("displayName") or "Someone",
                    "text_excerpt": text.strip()[:2000]}})
        return events, json.dumps({**c, "since": now, "seen": seen}, sort_keys=True)

    def _updated(self, ctx, cfg, since, now) -> list:
        gone = (datetime.fromisoformat(now) - datetime.fromisoformat(since)).total_seconds()
        jql = f"updated >= -{math.ceil(max(gone, 0) / 60) + self.OVERLAP_MIN}m"
        projects = cfg.get("projects") or []
        if projects:
            if not all(PROJECT.fullmatch(str(p)) for p in projects):
                raise JiraError("`projects` in [pack.jira] must be Jira project keys")
            jql += " AND project in (" + ", ".join(f'"{p}"' for p in projects) + ")"
        body, out = {"jql": jql + " ORDER BY updated ASC", "fields": ["summary", "updated"], "maxResults": 100}, []
        for _ in range(self.MAX_PAGES):
            reply = call(ctx, "search/jql", body) or {}
            out += reply.get("issues") or []
            if not reply.get("nextPageToken"):
                return out
            body = {**body, "nextPageToken": reply["nextPageToken"]}
        raise JiraError(f"more than {len(out)} issues changed since the last poll: set `projects` in [pack.jira]")


# --- effects ------------------------------------------------------------------------

def adf(text) -> dict:
    """Plain text as an Atlassian Document: a blank line starts a paragraph. Markdown is not converted."""
    paras = []
    for block in re.split(r"\n[ \t]*\n", str(text).replace("\r\n", "\n").strip()):
        nodes = []
        for i, line in enumerate(block.split("\n")):
            if i:
                nodes.append({"type": "hardBreak"})
            if line:                        # Jira refuses an empty text node
                nodes.append({"type": "text", "text": line})
        paras.append({"type": "paragraph", "content": nodes})
    return {"type": "doc", "version": 1, "content": paras}


def _before_jira(e) -> bool:
    """True when the request cannot have reached Jira, so sending it again is safe."""
    reason = getattr(e, "reason", None) if isinstance(e, urllib.error.URLError) else e
    return isinstance(reason, (socket.gaierror, ConnectionRefusedError))


def send(ctx, path, body, done=""):
    """A write. `done` says what this effect already created: then nothing is sent again."""
    try:
        reply = call(ctx, path, body)
    except JiraError as e:
        unsure = " (it may have gone through: check Jira)" if (e.status or 0) >= 500 else ""
        raise EffectError(f"{e}{unsure}{done}", retryable=e.status == 429 and not done) from None
    except Exception as e:
        before = _before_jira(e)
        unsure = "" if before else " (it may have gone through: check Jira)"
        raise EffectError(f"{type(e).__name__}: {e}{unsure}{done}", retryable=before and not done) from None
    return reply or {}


def _text(row, field, what):
    v = row.get(field)
    if not isinstance(v, str) or not v.strip():
        raise ValueError(f"{what} needs {field}")
    return v.strip()


def tickets_of(payload, cfg) -> list:
    """The payload's tickets, checked and with the config's defaults. ValueError says what is wrong. Pure."""
    rows = payload.get("tickets") if "tickets" in payload else [payload]
    if not isinstance(rows, list) or not rows:
        raise ValueError("tickets must be a list with at least one ticket")
    out = []
    for i, r in enumerate(rows, 1):
        what = f"ticket {i}"
        if not isinstance(r, dict):
            raise ValueError(f"{what} must be a table")
        project = str(r.get("project") or r.get("team") or cfg.get("project") or "")
        if not PROJECT.fullmatch(project):
            raise ValueError(f"{what} needs project (a Jira project key)")
        title = _text(r, "title", what)
        if "\n" in title or len(title) > 255:
            raise ValueError(f"{what}: title must be one line of at most 255 characters")
        labels, parent = r.get("labels") or [], r.get("parent")
        if not isinstance(labels, list) or not all(isinstance(x, str) and x and " " not in x for x in labels):
            raise ValueError(f"{what}: labels must be words without spaces")
        if parent and not KEY.fullmatch(str(parent)):
            raise ValueError(f"{what}: parent must be an issue key")
        out.append({"ref": str(r.get("ref") or r.get("id") or i), "project": project, "title": title,
                    "description": str(r.get("description") or ""), "labels": labels, "parent": parent,
                    "type": str(r.get("type") or cfg.get("issue_type") or "Task")})
    return out


class JiraCreate:
    """`{tickets: [{ref, project | team, title, description?, type?, labels?, parent?}]}`, or one
    ticket's fields at the top -> `{created: [{ref, ticket, url}]}`."""

    kind = "jira.create"

    def describe(self, payload, ctx):
        ts = tickets_of(payload, ctx.pack_config)
        head = [f"{t['project']} {t['type']}: {t['title']}" for t in ts]
        return {"target": f"Jira: {len(ts)} ticket{'' if len(ts) == 1 else 's'}", "preview": "\n".join(head),
                "draft": "\n\n".join(h + (f"\n{t['description']}" if t["description"] else "")
                                     for h, t in zip(head, ts))}

    def send(self, payload, ctx):
        cfg = ctx.pack_config
        try:
            site, tickets = site_of(cfg), tickets_of(payload, cfg)
        except (JiraError, ValueError) as e:
            raise EffectError(str(e)) from None
        created = []
        for t in tickets:
            fields = {"project": {"key": t["project"]}, "issuetype": {"name": t["type"]}, "summary": t["title"]}
            if t["description"].strip():
                fields["description"] = adf(t["description"])
            if t["labels"]:
                fields["labels"] = t["labels"]
            if t["parent"]:
                fields["parent"] = {"key": t["parent"]}
            done = "; already created: " + ", ".join(f"{c['ref']} = {c['ticket']}" for c in created) if created else ""
            key = send(ctx, "issue", {"fields": fields}, done).get("key")
            if not key:
                raise EffectError(f"Jira returned no key for {t['ref']} (check Jira){done}")
            created.append({"ref": t["ref"], "ticket": key, "url": f"{site}/browse/{key}"})
        return {"created": created}


class JiraComment:
    """`{ticket, text}` -> `{comment: <url>}`."""

    kind = "jira.comment"

    @staticmethod
    def _read(payload):
        ticket = str(payload.get("ticket") or "")
        if not KEY.fullmatch(ticket):
            raise ValueError("the comment needs ticket (an issue key such as ABC-12)")
        return ticket, _text(payload, "text", "the comment")

    def describe(self, payload, ctx):
        ticket, text = self._read(payload)
        return {"target": f"Jira {ticket}", "draft": text}

    def send(self, payload, ctx):
        try:
            site, (ticket, text) = site_of(ctx.pack_config), self._read(payload)
        except (JiraError, ValueError) as e:
            raise EffectError(str(e)) from None
        cid = send(ctx, f"issue/{ticket}/comment", {"body": adf(text)}).get("id")
        return {"comment": f"{site}/browse/{ticket}" + (f"?focusedCommentId={cid}" if cid else "")}
