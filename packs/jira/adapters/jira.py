"""Jira Cloud over its REST API v3: two triggers, three effects. Config keys: `pack.toml`.

`JiraTrigger` asks for the issues that active goals link to (by key or browse URL) and sends
`jira.issue.changed` when what a goal can see of one changed, or when a goal newly links it.
`JiraMentions` (off until `mentions = true`) sends `jira.mention` for each comment that mentions you.
`jira.create` and `jira.comment` send again only after an error known to come before Jira did
anything: a repeat after a timeout could create the same issue twice. `jira.update` says what an issue
should be, so a repeat does no harm. Nothing here moves a status or deletes an issue.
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


def call(ctx, path, body=None, method=None):
    """One call to the REST API: a POST with a body, else a GET, unless `method` says otherwise. Returns the decoded reply; JiraError for an error status."""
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
    resp = ctx.http(method or ("GET" if body is None else "POST"), f"{base}/rest/api/3/{path}", json=body,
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


FORMATS = ("markdown",)
_INLINE = re.compile(r"\*\*([^*\n]+)\*\*|`([^`\n]+)`|\[([^\]\n]+)\]\((https?://[^)\s]+)\)")
_HEADING = re.compile(r"(#{1,6})\s+(\S.*)")
_ITEM = re.compile(r"(\s*)(?:[-*+]|(\d+)[.)])\s+(\S.*)")
_FENCE = re.compile(r"\s*```\s*([\w+-]*)\s*")
_RULE = re.compile(r"\s*(?:-{3,}|\*{3,}|_{3,})\s*")


def _inline(line) -> list:
    out, at = [], 0
    def add(text, *marks):
        if text:                            # Jira refuses an empty text node
            out.append({"type": "text", "text": text, **({"marks": list(marks)} if marks else {})})
    for m in _INLINE.finditer(line):
        add(line[at:m.start()])
        bold, code, label, url = m.groups()
        add(bold or code or label, {"type": "strong"} if bold else {"type": "code"} if code
            else {"type": "link", "attrs": {"href": url}})
        at = m.end()
    add(line[at:])
    return out


def _list(lines, i) -> tuple:
    """`(the list that starts at line i, the line after it)`. A deeper item is a list inside the one above it."""
    indent, number, _ = _ITEM.fullmatch(lines[i]).groups()
    node = {"type": "orderedList" if number else "bulletList", "content": []}
    if number and int(number) != 1:
        node["attrs"] = {"order": int(number)}
    while i < len(lines) and lines[i].strip():
        m = _ITEM.fullmatch(lines[i])
        if m and len(m[1]) > len(indent):
            inner, i = _list(lines, i)
            node["content"][-1]["content"].append(inner)
        elif m and len(m[1]) == len(indent) and bool(m[2]) == bool(number):
            node["content"].append({"type": "listItem", "content": [{"type": "paragraph", "content": _inline(m[3])}]})
            i += 1
        elif not m and lines[i][:1].isspace():      # the item goes on
            node["content"][-1]["content"].append({"type": "paragraph", "content": _inline(lines[i].strip())})
            i += 1
        else:
            break
    return node, i


def adf_markdown(text) -> dict:
    """Markdown as an Atlassian Document: headings, lists, code blocks, rules, bold, `code` and links. Anything
    else stays the text it is. A line break in a paragraph is kept."""
    lines, out, para, i = str(text).replace("\r\n", "\n").split("\n"), [], [], 0

    def close():
        if para:
            nodes = []
            for n, line in enumerate(para):
                nodes += ([{"type": "hardBreak"}] if n else []) + _inline(line)
            out.append({"type": "paragraph", "content": nodes})
            para.clear()

    while i < len(lines):
        line = lines[i]
        fence, head = _FENCE.fullmatch(line), _HEADING.fullmatch(line)
        if fence:
            close()
            end = next((n for n in range(i + 1, len(lines)) if lines[n].strip() == "```"), len(lines))
            code = "\n".join(lines[i + 1:end])
            out.append({"type": "codeBlock", **({"attrs": {"language": fence[1]}} if fence[1] else {}),
                        "content": [{"type": "text", "text": code}] if code else []})
            i = end
        elif head:
            close()
            out.append({"type": "heading", "attrs": {"level": len(head[1])}, "content": _inline(head[2].rstrip())})
        elif _RULE.fullmatch(line):
            close()
            out.append({"type": "rule"})
        elif _ITEM.fullmatch(line):
            close()
            node, i = _list(lines, i)
            out.append(node)
            continue
        elif line.strip():
            para.append(line.rstrip())
        else:
            close()
        i += 1
    close()
    return {"type": "doc", "version": 1, "content": out}


def _format(row, what):
    f = row.get("format")
    if f is not None and f not in FORMATS:
        raise ValueError(f"{what}: format must be {' or '.join(FORMATS)}, or not there")
    return f


def _doc(text, fmt) -> dict:
    return adf_markdown(text) if fmt == "markdown" else adf(text)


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
                    "description": str(r.get("description") or ""), "format": _format(r, what), "labels": labels, "parent": parent,
                    "type": str(r.get("type") or cfg.get("issue_type") or "Task")})
    return out


def repeat(ctx, path, body=None, method=None):
    """A call that may be made again whatever became of it: one that reads, or one that sets a value."""
    try:
        return call(ctx, path, body, method) or {}
    except JiraError as e:
        raise EffectError(str(e), retryable=e.status == 429 or (e.status or 0) >= 500) from None
    except Exception as e:
        raise EffectError(f"{type(e).__name__}: {e}", retryable=True) from None


def children(ctx, parent) -> dict:
    """`{title: key}` of the issues under `parent`. Its subtasks come from the issue itself, because the
    search index is behind by some seconds; the children of an epic only from the search, newest first."""
    subtasks = (repeat(ctx, f"issue/{parent}?fields=subtasks").get("fields") or {}).get("subtasks") or []
    found = repeat(ctx, "search/jql", {"jql": f'parent = "{parent}" ORDER BY created DESC', "fields": ["summary"],
                                       "maxResults": 100}).get("issues") or []
    return {str((i.get("fields") or {}).get("summary") or "").strip(): i["key"] for i in [*found, *subtasks]}


class JiraCreate:
    """`{tickets: [{ref, project | team, title, description?, type?, labels?, parent?, format?}]}`, or one
    ticket's fields at the top -> `{created: [{ref, ticket, url}]}`. With `find_existing: true` (for a
    second try) an issue of the same title under the same parent is taken instead of creating one. A
    failure half way has what was created in its result."""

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
        there = {p: children(ctx, p) for p in dict.fromkeys(t["parent"] for t in tickets) if p} \
            if payload.get("find_existing") is True else {}
        created = []
        for t in tickets:
            key = there.get(t["parent"], {}).get(t["title"])
            if key:
                created.append({"ref": t["ref"], "ticket": key, "url": f"{site}/browse/{key}"})
                continue
            fields = {"project": {"key": t["project"]}, "issuetype": {"name": t["type"]}, "summary": t["title"]}
            if t["description"].strip():
                fields["description"] = _doc(t["description"], t["format"])
            if t["labels"]:
                fields["labels"] = t["labels"]
            if t["parent"]:
                fields["parent"] = {"key": t["parent"]}
            done = "; already created: " + ", ".join(f"{c['ref']} = {c['ticket']}" for c in created) if created else ""
            try:
                key = send(ctx, "issue", {"fields": fields}, done).get("key")
                if not key:
                    raise EffectError(f"Jira returned no key for {t['ref']} (check Jira){done}")
            except EffectError as e:
                e.result = {"created": created} if created else None
                raise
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


class JiraUpdate:
    """`{ticket, title?, description?, assignee?, comment?, format?}` -> `{updated: <url>}`. Changes only what
    is given. A description replaces the old one. `assignee` is an account id, or `me`: the account of the API
    token. The comment is plain text and comes last; when it is not sure that it went through, it is not sent again."""

    kind = "jira.update"

    @staticmethod
    def _read(payload):
        ticket = str(payload.get("ticket") or "")
        if not KEY.fullmatch(ticket):
            raise ValueError("the change needs ticket (an issue key such as ABC-12)")
        fmt, who = _format(payload, "the change"), payload.get("assignee")
        title, text, comment = (None if payload.get(k) is None else _text(payload, k, "the change")
                                for k in ("title", "description", "comment"))
        if title and ("\n" in title or len(title) > 255):
            raise ValueError("title must be one line of at most 255 characters")
        if who is not None and not re.fullmatch(r"[\w:.-]+", str(who)):
            raise ValueError("assignee must be an account id, or me")
        if (title, text, who, comment) == (None,) * 4:
            raise ValueError("the change needs title, description, assignee or comment")
        return ticket, title, text, who, comment, fmt

    def describe(self, payload, ctx):
        ticket, title, text, who, comment, _ = self._read(payload)
        return {"target": f"Jira {ticket}", "draft": "\n\n".join(filter(None, (
            title and f"Title: {title}", who and f"Assignee: {who}", text, comment and f"Comment: {comment}")))}

    def send(self, payload, ctx):
        try:
            site, (ticket, title, text, who, comment, fmt) = site_of(ctx.pack_config), self._read(payload)
        except (JiraError, ValueError) as e:
            raise EffectError(str(e)) from None
        fields = {**({"summary": title} if title else {}), **({"description": _doc(text, fmt)} if text else {})}
        if who == "me":
            who = repeat(ctx, "myself").get("accountId")
            if not who:
                raise EffectError("Jira did not say which account the token belongs to")
        if who:
            fields["assignee"] = {"accountId": who}
        if fields:
            repeat(ctx, f"issue/{ticket}", {"fields": fields}, "PUT")
        if comment:
            send(ctx, f"issue/{ticket}/comment", {"body": adf(comment)})
        return {"updated": f"{site}/browse/{ticket}"}
