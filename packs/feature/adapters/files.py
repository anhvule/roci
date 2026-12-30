"""The worker `feature-files`: a script, no agent, that carries text between a feature's ticket files and its
workflow, because a hook never reads a document. It also marks a pull request ready.

As a job it runs this file. `texts` reports the text of each ticket's file; `keys` writes into each file the
key its Jira issue got, in one line that a later run replaces. `hand` reports the text of one ticket's file and
its path, for a builder of the home. All three read and write through `roci doc` only. `ready` calls `gh`.

For a change request: `since` asks git which files changed on the default branch since a commit; `texts` reads the
drafts; `adopt` puts the drafts in place of the documents, and closes the pull request of a ticket that is built
again. `take-over` copies the documents of an older feature. `adopt` may run twice: the second run changes nothing.
Python 3.9 can run it: it starts with the `python3` of the session's PATH.
"""

import functools
import json
import os
import re
import subprocess
import sys
import urllib.request

NOT_NEEDED = "Not needed any more"
KEY_LINE = re.compile(r"\n?^\*\*Jira:\*\* .*\n", re.M)


class TicketFiles:
    def __init__(self, worker=None):
        self.worker, self.store = worker, None

    def before_start(self, job, worker, ctx):
        docs = "feature-" + job["goal"].replace("-", "").lower()
        self.store = os.path.join(os.path.abspath(ctx.state_dir), "packs", "feature", "store", docs)

    def kickoff(self, job, worker):
        return ""

    def resume_text(self, job):
        return ""

    def cleanup_text(self, job):
        return ""

    def extra_args(self, job, worker, agent):
        return [os.path.abspath(__file__)] + ([self.store] if self.store else [])

    def observe(self, job, session, ctx):
        return []


def with_key(text, key):
    """The file with the line that names its Jira issue, under its first line."""
    first, _, rest = KEY_LINE.sub("", text, count=1).partition("\n")
    return "{}\n\n**Jira:** {}\n{}".format(first, key, rest)


def ready(inputs, gh):
    """Mark the pull request ready. One that is ready, merged or closed already is left as it is."""
    url = inputs["pull_request"]
    pull = json.loads(gh("pr", "view", url, "--json", "state,isDraft,headRefName"))
    if pull["headRefName"] != inputs["work_branch"]:
        raise ValueError("{} is not the pull request of {}".format(url, inputs["work_branch"]))
    if pull["state"] == "OPEN" and pull["isDraft"]:
        gh("pr", "ready", url)
    return {}


def _git(repo, *args):
    p = subprocess.run(["git", "-C", repo, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120,
                       env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    if p.returncode != 0:
        raise RuntimeError("git {}: {}".format(" ".join(args[:2]), p.stderr.decode("utf-8", "replace").strip()))
    return p.stdout.decode("utf-8", "replace").strip()


def since(inputs):
    """The commit of the default branch now, and the files that changed since the older one."""
    repo, branch = os.path.expanduser(inputs["repo_path"]), inputs["branch"]
    ref = "refs/heads/" + branch
    if "origin" in _git(repo, "remote").split():
        _git(repo, "fetch", "--quiet", "--no-tags", "--end-of-options", "origin", branch)
        ref = "refs/remotes/origin/" + branch
    commit = _git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
    if commit == inputs["commit"]:
        return {"commit": commit, "changed": []}
    changed = _git(repo, "diff", "--name-only", "--no-renames", "--end-of-options", inputs["commit"], commit, "--")
    return {"commit": commit, "changed": changed.splitlines()}


def _names(roci, *args):
    return [line.split("  ")[0] for line in roci("doc", "list", *args).splitlines()]


def _file_of(ticket, names, roci, folder="tickets/"):
    """`{name: text}` of the files of a ticket in a folder, without those that are not needed any more."""
    found = {}
    for n in names:
        if re.match(r"{}{}(-.*)?\.md$".format(re.escape(folder), re.escape(ticket)), n):
            text = roci("doc", "get", n)
            if not text.strip().startswith(NOT_NEEDED):
                found[n] = text
    return found


class NoFile(ValueError):
    """A ticket has no file, or two."""


def _one(found, ticket):
    if len(found) != 1:
        raise NoFile("there {} for ticket {}{}".format(
            "are two files" if found else "is no file", ticket, ": " + ", ".join(sorted(found)) if found else ""))
    return next(iter(found.items()))


def adopt(inputs, roci, gh, still_open):
    """Everything is read before anything is written, and a pull request is closed last."""
    names, drafts = _names(roci), inputs["drafts"] + "/"
    keys = {t["id"]: t.get("jira") for t in inputs["tickets"]}
    put = {n: roci("doc", "get", drafts + n) for n in ("plan.md", "spec.md") if drafts + n in names}
    for tid in inputs["write"]:
        name, text = _one(_file_of(tid, names, roci, drafts + "tickets/"), tid)
        text = KEY_LINE.sub("", text, count=1)
        put[name[len(drafts):]] = with_key(text, keys[tid]) if keys.get(tid) else text
    for tid in inputs["write"] + inputs["drop"]:
        for n, text in _file_of(tid, names, roci).items():
            if n not in put:
                put[n] = "{}.\n\n{}".format(NOT_NEEDED, text)
    for n, text in put.items():
        roci("doc", "put", n, text=text)
    for url in still_open:
        gh("pr", "close", url)
    return {}


def take_over(inputs, roci):
    """Copy the documents of the goal this one goes on from. Its drafts are of no use any more."""
    old = ("--goal", inputs["from"])
    for n in _names(roci, *old):
        if not n.startswith("change-"):
            roci("doc", "put", n, text=roci("doc", "get", n, *old))
    return {}


def run(inputs, roci, gh=None, store=""):
    """`do`; for a change request a ticket without its draft is something to report, and no failure."""
    try:
        return do(inputs, roci, gh, store)
    except NoFile as e:
        if not inputs.get("drafts"):
            raise
        return {"missing": str(e)}


def do(inputs, roci, gh, store):
    """The data to report. `roci(*args, text="")` and `gh(*args)` run a command and return what it printed;
    `store` is the folder of the feature's documents."""
    if inputs["task"] == "ready":
        return ready(inputs, gh)
    if inputs["task"] == "since":
        return since(inputs)
    if inputs["task"] == "take-over":
        return take_over(inputs, roci)
    pulls = {url: json.loads(gh("pr", "view", url, "--json", "state"))["state"] for url in inputs.get("close") or []}
    for url, state in pulls.items():
        if state == "MERGED":                   # merged work stays: the request has to start again
            return {"merged": url}
    if inputs["task"] == "adopt":
        return adopt(inputs, roci, gh, [url for url, state in pulls.items() if state == "OPEN"])
    names = _names(roci)
    texts, files = {}, {}
    for t in inputs["tickets"]:
        found = _file_of(t["id"], names, roci, inputs["drafts"] + "/tickets/") if inputs.get("drafts") else {}
        name, text = _one(found or _file_of(t["id"], names, roci), t["id"])
        if inputs["task"] == "keys":
            if t.get("jira"):
                roci("doc", "put", name, text=with_key(text, t["jira"]))
        else:
            texts[t["id"]] = KEY_LINE.sub("", text, count=1)
            files[t["id"]] = os.path.join(store, name)
    return {"texts": {"texts": texts}, "hand": {"texts": texts, "files": files}}.get(inputs["task"], {})


def _call(name, *args, text=""):
    p = subprocess.run([name, *args], input=text.encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode != 0:
        raise RuntimeError("{} {}: {}".format(name, " ".join(args[:3]), p.stderr.decode("utf-8", "replace").strip()))
    return p.stdout.decode("utf-8")


_roci, _gh = functools.partial(_call, "roci"), functools.partial(_call, "gh")
DONE = {"texts": "The ticket files are read.", "keys": "The Jira keys are in the ticket files.",
        "hand": "The ticket's file is read.", "ready": "The pull request is ready.",
        "since": "The repo was asked.", "adopt": "The change is in the documents.", "take-over": "The documents are copied."}


def main():
    with urllib.request.urlopen("{}/v1/jobs/{}".format(os.environ["ROCI_URL"], os.environ["ROCI_JOB"]), timeout=30) as r:
        inputs = json.load(r)["job"]["inputs"]
    try:
        data = run(inputs, _roci, _gh, sys.argv[1] if len(sys.argv) > 1 else "")
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as e:        # OSError: there is no `gh`
        _roci("result", "--failed", "--summary", str(e)[:500])
        return
    _roci("result", "--ok", "--summary", DONE[inputs["task"]], "--data", "-", text=json.dumps(data))


if __name__ == "__main__":
    sys.exit(main())
