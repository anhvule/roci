"""The trigger that asks the code host, through its command line `gh`, how the pull requests of the features stand.

It reports the events the core already folds into the goal (`github.pr.merged`, `github.pr.closed`), once each.
A home whose own pack reports them turns this off: `[pack.feature] watch_pull_requests = false`.
"""

import json

EVENTS = {"MERGED": "github.pr.merged", "CLOSED": "github.pr.closed"}


class PullRequests:
    def poll(self, cursor, ctx):
        if not ctx.pack_config.get("watch_pull_requests"):
            return [], cursor
        events, failed = [], []
        for g in ctx.state.active_goals() + ctx.state.list_goals(state="parked"):
            url, pull = (g.get("links") or {}).get("pr"), (g.get("facts") or {}).get("pr") or {}
            if g.get("workflow") != "feature" or not url or pull.get("state") == "merged":
                continue
            r = ctx.run(["gh", "pr", "view", url, "--json", "state,url,number,title"], timeout=30)
            if not r.ok:
                failed.append(f"{url}: {(r.stderr or r.stdout).strip()[-200:]}")
                continue
            now = json.loads(r.stdout)
            if now["state"] in EVENTS:
                events.append({"type": EVENTS[now["state"]], "key": f"feature:pr:{url}:{now['state']}:{g['id']}",
                               "body": {"url": url, "number": now.get("number"), "title": now.get("title")}})
        if failed and not events:
            raise RuntimeError("; ".join(failed))
        return events, cursor
