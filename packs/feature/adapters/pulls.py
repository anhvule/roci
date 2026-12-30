"""The trigger that asks the code host, through its command line `gh`, how the pull requests of the features stand.

It reports the events the core already folds into the goal: `github.pr.merged` and `github.pr.closed`, and, for the pack's own
builder, `github.pr.changed` with what is found there now that needs work:

    found   {review: [{id, text}], checks: [{id, text}], conflict: [{id, text}]}, each only when there is something

It compares with what the goal knows, not with what it said before: a goal that starts a new wait for the same pull request
forgets it, and is told again. An outside builder watches its own pull requests, so only merged and closed are asked for there.
A home whose own pack reports them turns this off: `[pack.feature] watch_pull_requests = false`.
"""

import json

EVENTS = {"MERGED": "github.pr.merged", "CLOSED": "github.pr.closed"}
FIELDS = "state,url,number,title"
MORE = ",headRefOid,mergeable,reviews,statusCheckRollup"
ASKS = {"CHANGES_REQUESTED": "asks for changes", "COMMENTED": "left comments"}      # an approval needs no work
WRITERS = ("OWNER", "MEMBER", "COLLABORATOR")       # anyone may review a public pull request; these belong to the repo or its organisation
FAILED = ("FAILURE", "TIMED_OUT", "STARTUP_FAILURE", "ERROR")
TEXT_MAX = 2000


def found(pull: dict, before: dict) -> dict:
    """What needs work at this pull request. The id of a review is its own; that of a failed check or a conflict names the
    commit too, so the same trouble on a new commit is new."""
    head, out, reviews = str(pull.get("headRefOid") or ""), {}, []
    for r in pull.get("reviews") or []:         # oldest first
        who = (r.get("author") or {}).get("login") or "someone"
        if r.get("state") == "APPROVED":        # settles what its author asked for before
            reviews = [x for x in reviews if x[0] != who]
        elif r.get("state") in ASKS and r.get("authorAssociation") in WRITERS:
            text = str(r.get("body") or "").strip()[:TEXT_MAX] or "only at lines of the code"
            reviews.append((who, {"id": str(r.get("id")), "text": f"{who} {ASKS[r['state']]}: {text}"}))
    newest = {}
    for c in sorted(pull.get("statusCheckRollup") or [], key=lambda c: str(c.get("startedAt") or "")):
        newest[" / ".join(x for x in (c.get("workflowName"), c.get("name") or c.get("context")) if x)] = c.get("conclusion") or c.get("state")
    failed = sorted(name for name, how in newest.items() if how in FAILED)
    if reviews:
        out["review"] = [x for _, x in reviews]
    if failed:
        out["checks"] = [{"id": f"{head}:{','.join(failed)}", "text": " ".join(f"The check {x} failed." for x in failed)[:TEXT_MAX]}]
    if pull.get("mergeable") == "CONFLICTING":
        out["conflict"] = [{"id": head, "text": "It conflicts with the branch it goes into."}]
    elif pull.get("mergeable") == "UNKNOWN" and [x["id"] for x in before.get("conflict") or []] == [head]:
        out["conflict"] = before["conflict"]        # the host is working it out again
    return out


class PullRequests:
    def poll(self, cursor, ctx):
        if not ctx.pack_config.get("watch_pull_requests"):
            return [], cursor
        events, failed = [], []
        count = int(cursor) if (cursor or "").isdecimal() else 0       # numbers the events whose key no state gives
        for g in ctx.state.active_goals() + ctx.state.list_goals(state="parked"):
            facts = g.get("facts") or {}
            url, pull, watched = (g.get("links") or {}).get("pr"), facts.get("pr") or {}, facts.get("watched") is True
            if g.get("workflow") != "feature" or not url or pull.get("state") == "merged":
                continue
            more = MORE if watched and not ctx.pack_config.get("builder") else ""
            r = ctx.run(["gh", "pr", "view", url, "--json", FIELDS + more], timeout=30)
            if not r.ok:
                failed.append(f"{url}: {(r.stderr or r.stdout).strip()[-200:]}")
                continue
            now = json.loads(r.stdout)
            kind, body = EVENTS.get(now["state"]), {"url": url, "number": now.get("number"), "title": now.get("title")}
            if kind and not watched:
                events.append({"type": kind, "key": f"feature:pr:{url}:{now['state']}:{g['id']}", "body": body})
                continue
            if kind:
                new = pull.get("state") != now["state"].lower()
            else:
                body = {"url": url, "found": found(now, pull.get("found") or {}) if more else {}}
                kind, new = "github.pr.changed", body["found"] != (pull.get("found") or {})
            if new:
                count += 1
                events.append({"type": kind, "key": f"feature:pr:{url}:{g['id']}:{ctx.now}:{count}", "body": body})
        if failed and not events:
            raise RuntimeError("; ".join(failed))
        return events, str(count) if count else cursor
