"""Jira Cloud over its REST API v3: two triggers, three effects. Config keys: `pack.toml`.

`JiraTrigger` asks for the issues that active goals link to (by key or browse URL) and sends
`jira.issue.changed` when what a goal can see of one changed, or when a goal newly links it.
`JiraMentions` (off until `mentions = true`) sends `jira.mention` for each comment that mentions you.
`jira.create` and `jira.comment` send again only after an error known to come before Jira did
anything: a repeat after a timeout could create the same issue twice. `jira.update` says what an issue
should be, so a repeat does no harm. A file is uploaded again only after a look at what the issue has. Nothing
here moves a status or deletes an issue.
"""

import base64
import hashlib
import json
import math
import mimetypes
import os
import re
import secrets
import socket
import urllib.error
from collections import Counter
from datetime import datetime

from roci.runtime.effects import EffectError

KEY = re.compile(r"[A-Z][A-Z0-9_]+-[1-9]\d*")
PROJECT = re.compile(r"[A-Z][A-Z0-9_]+")
FIELDS = ["summary", "status", "resolution", "assignee", "project", "issuelinks", "updated"]
STATE_TYPES = {"new": "unstarted", "indeterminate": "started", "done": "completed"}
PER_CALL = 100              # the bulkfetch limit
UPLOAD_S = 120              # a recording takes longer than a call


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


def _form(name, data) -> tuple:
    """`(body, content type)` of a form with one file, as Jira takes an upload."""
    mark = secrets.token_hex(16)
    head = (f'--{mark}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
            f"Content-Type: {mimetypes.guess_type(name)[0] or 'application/octet-stream'}\r\n\r\n")
    return head.encode() + data + f"\r\n--{mark}--\r\n".encode(), f"multipart/form-data; boundary={mark}"


def call(ctx, path, body=None, method=None, file=None):
    """One call to the REST API: a POST with a body or a `file` (its name and bytes), else a GET, unless `method`
    says otherwise. Returns the decoded reply; JiraError for an error status."""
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
    url, headers = f"{base}/rest/api/3/{path}", {"Authorization": f"Basic {auth}", "Accept": "application/json"}
    if file:
        data, kind = _form(*file)
        resp = ctx.http("POST", url, data=data, timeout=UPLOAD_S,
                        headers={**headers, "Content-Type": kind, "X-Atlassian-Token": "no-check"})
    else:
        resp = ctx.http(method or ("GET" if body is None else "POST"), url, json=body, headers=headers)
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


def _files(row, what) -> list:
    """The paths in `attachments`, each one a file that is there. A link is refused: it could lead to a file that
    nobody named."""
    paths = row.get("attachments") or []
    if not isinstance(paths, list) or not all(isinstance(p, str) and p for p in paths):
        raise ValueError(f"{what}: attachments must be a list of file paths")
    for p in paths:
        if not os.path.isabs(p):
            raise ValueError(f"{what}: attachments need full paths, not {p}")
        if os.path.islink(p) or not os.path.isfile(p):
            raise ValueError(f"{what}: no file at {p}")
        if not os.access(p, os.R_OK):
            raise ValueError(f"{what}: may not read {p}")
        if re.search(r'["\\\x00-\x1f]', os.path.basename(p)):
            raise ValueError(f"{what}: a quote, a backslash or a line break in the file name of {p!r}")
    return list(dict.fromkeys(paths))


def _size(n) -> str:
    return f"{n} B" if n < 1024 else f"{n / 1024:.1f} KB" if n < 1024 ** 2 else f"{n / 1024 ** 2:.1f} MB"


def _attached(paths) -> str:
    """The card's line about the files."""
    return "Attached: " + ", ".join(f"{os.path.basename(p)} ({_size(os.path.getsize(p))})" for p in paths) if paths else ""


def tickets_of(payload, cfg) -> list:
    """The payload's tickets, checked and with the config's defaults. ValueError says what is wrong."""
    rows = payload.get("tickets") if "tickets" in payload else [payload]
    if not isinstance(rows, list) or not rows:
        raise ValueError("tickets must be a list with at least one ticket")
    if "tickets" in payload and payload.get("attachments"):
        raise ValueError("attachments belong in a ticket of tickets")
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
        priority = r.get("priority") or None
        if priority is not None and (not isinstance(priority, str) or not priority.strip() or "\n" in priority):
            raise ValueError(f"{what}: priority must be the name of a priority in Jira")
        out.append({"ref": str(r.get("ref") or r.get("id") or i), "project": project, "title": title,
                    "description": str(r.get("description") or ""), "format": _format(r, what), "labels": labels, "parent": parent,
                    "type": str(r.get("type") or cfg.get("issue_type") or "Task"), "files": _files(r, what),
                    "priority": priority and priority.strip()})
    return out


def repeat(ctx, path, body=None, method=None, file=None):
    """A call that may be made again whatever became of it: one that reads, or one that sets a value."""
    try:
        return call(ctx, path, body, method, file) or {}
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


def attach(ctx, uploads, made, told):
    """Uploads the files of `uploads`, `[(issue key, paths, look)]`, after everything else was written. With `look`
    (the issue is not new) a file it has already, by name and size, is left out. A file that fails holds no other
    back; then the error's result is `made` and `not_attached`. `told` says in words what was made."""
    left, why, passing = [], [], False
    for key, paths, look in uploads:
        there, todo = Counter(), list(paths)
        try:
            if look and todo:
                fields = repeat(ctx, f"issue/{key}?fields=attachment").get("fields") or {}
                there.update((a.get("filename"), a.get("size")) for a in fields.get("attachment") or [])
        except EffectError as e:
            left += [{"ticket": key, "file": p} for p in todo]
            why.append(f"{', '.join(todo)} to {key} ({e})")
            passing, todo = passing or e.retryable, []
        for p in todo:
            try:
                with open(p, "rb") as f:
                    data = f.read()
                name = os.path.basename(p)
                if there[name, len(data)]:
                    there[name, len(data)] -= 1
                    continue
                repeat(ctx, f"issue/{key}/attachments", file=(name, data))
            except (EffectError, OSError) as e:
                left.append({"ticket": key, "file": p})
                why.append(f"{p} to {key} ({e})")
                passing = passing or getattr(e, "retryable", False)
    if left:
        raise EffectError(f"{told}; not attached: {'; '.join(why)}", retryable=passing, result={**made, "not_attached": left})


def _own(ctx):
    """What this effect's last try made, if anything. `send` reads it as if a workflow had put it into the
    payload, and a try that stops early hands it on."""
    own = ((ctx.effect or {}).get("result") or {}).get("result")
    return own if isinstance(own, dict) else None


def _created(payload, tickets) -> dict:
    """`{place in tickets: issue key}` of the tickets that an earlier try created. Read only when files go along."""
    rows = payload.get("created") if any(t["files"] for t in tickets) else None
    if not rows:
        return {}
    if not isinstance(rows, list) or not all(isinstance(r, dict) and KEY.fullmatch(str(r.get("ticket"))) for r in rows):
        raise ValueError("created must be the created of an earlier result")
    keys, out = {}, {}
    for r in rows:
        keys.setdefault(str(r.get("ref")), []).append(r["ticket"])
    for i, t in enumerate(tickets):
        if keys.get(t["ref"]):
            out[i] = keys[t["ref"]].pop(0)
    return out


class JiraCreate:
    """`{tickets: [{ref, project | team, title, description?, type?, labels?, parent?, format?, attachments?, priority?}]}`,
    or one ticket's fields at the top -> `{created: [{ref, ticket, url}]}`. `priority` is the name of one of Jira's
    priorities; without it the field is left alone. With `find_existing: true` (for a
    second try) an issue of the same title under the same parent is taken instead of creating one. A
    failure half way has what was created in its result. `attachments` are file paths, uploaded when all issues
    are there; with the `created` of a failed try in the payload, only the files that are missing go up."""

    kind = "jira.create"

    def describe(self, payload, ctx):
        ts = tickets_of(payload, ctx.pack_config)
        there = _created(payload, ts)
        head = [(f"{there[i]}, created already: {t['title']}" if i in there else f"{t['project']} {t['type']}: {t['title']}")
                + (f"\nPriority: {t['priority']}" if t["priority"] and i not in there else "") for i, t in enumerate(ts)]
        files = ["\n" + _attached(t["files"]) if t["files"] else "" for t in ts]
        return {"target": f"Jira: {len(ts)} ticket{'' if len(ts) == 1 else 's'}", "preview": "\n".join(h + a for h, a in zip(head, files)),
                "draft": "\n\n".join(h + (f"\n{t['description']}" if t["description"] else "") + a
                                     for h, t, a in zip(head, ts, files))}

    def send(self, payload, ctx):
        cfg, payload = ctx.pack_config, {**payload, **(_own(ctx) or {})}
        try:
            site, tickets = site_of(cfg), tickets_of(payload, cfg)
            made = _created(payload, tickets)
        except (JiraError, ValueError) as e:
            raise EffectError(str(e), result=_own(ctx)) from None
        looks = set(made)                   # these issues may have some of their files

        def result():
            return {"created": [{"ref": tickets[i]["ref"], "ticket": k, "url": f"{site}/browse/{k}"} for i, k in sorted(made.items())]}

        def told():
            return "already created: " + ", ".join(f"{c['ref']} = {c['ticket']}" for c in result()["created"]) if made else ""

        try:
            parents = dict.fromkeys(t["parent"] for i, t in enumerate(tickets) if t["parent"] and i not in made)
            there = {p: children(ctx, p) for p in parents} if payload.get("find_existing") is True else {}
            for i, t in enumerate(tickets):
                if i in made:
                    continue
                key = there.get(t["parent"], {}).get(t["title"])
                if key:
                    made[i] = key
                    looks.add(i)
                    continue
                fields = {"project": {"key": t["project"]}, "issuetype": {"name": t["type"]}, "summary": t["title"]}
                if t["description"].strip():
                    fields["description"] = _doc(t["description"], t["format"])
                if t["labels"]:
                    fields["labels"] = t["labels"]
                if t["parent"]:
                    fields["parent"] = {"key": t["parent"]}
                if t["priority"]:
                    fields["priority"] = {"name": t["priority"]}
                done = f"; {told()}" if made else ""
                key = send(ctx, "issue", {"fields": fields}, done).get("key")
                if not key:
                    raise EffectError(f"Jira returned no key for {t['ref']} (check Jira){done}")
                made[i] = key
        except EffectError as e:
            e.result = result() if made else None
            raise
        attach(ctx, [(made[i], t["files"], i in looks) for i, t in enumerate(tickets)], result(), told())
        return result()


class JiraComment:
    """`{ticket, text, attachments?}` -> `{comment: <url>}`. The files of `attachments` are uploaded to the issue
    after the comment; with the `comment` of a failed try in the payload, only those that are missing."""

    kind = "jira.comment"

    @staticmethod
    def _read(payload, ctx):
        """`(ticket, text, files, url of the comment when an earlier try made it)`."""
        ticket, site = str(payload.get("ticket") or ""), str(ctx.pack_config.get("site") or "").rstrip("/")
        if not KEY.fullmatch(ticket):
            raise ValueError("the comment needs ticket (an issue key such as ABC-12)")
        text, files = _text(payload, "text", "the comment"), _files(payload, "the comment")
        made = payload.get("comment") if files else None
        if made and str(made).partition("?")[0] != f"{site}/browse/{ticket}":
            raise ValueError("comment must be the comment of an earlier result")
        return ticket, text, files, made

    def describe(self, payload, ctx):
        ticket, text, files, made = self._read(payload, ctx)
        return {"target": f"Jira {ticket}", "draft": "\n\n".join(filter(None, (
            made and "This comment is there already; only files that are missing are added.", text, _attached(files))))}

    def send(self, payload, ctx):
        payload = {**payload, **(_own(ctx) or {})}
        try:
            site, (ticket, text, files, url) = site_of(ctx.pack_config), self._read(payload, ctx)
        except (JiraError, ValueError) as e:
            raise EffectError(str(e), result=_own(ctx)) from None
        look = bool(url)                    # a new comment's files are all missing
        if not url:
            cid = send(ctx, f"issue/{ticket}/comment", {"body": adf(text)}).get("id")
            url = f"{site}/browse/{ticket}" + (f"?focusedCommentId={cid}" if cid else "")
        attach(ctx, [(ticket, files, look)], {"comment": url}, f"the comment is there: {url}")
        return {"comment": url}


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
