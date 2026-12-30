"""The worker `feature-files`: a script, no agent, that carries text between a feature's ticket files and its
workflow, because a hook never reads a document. It also marks a pull request ready.

As a job it runs this file. `texts` reports the text of each ticket's file; `keys` writes into each file the
key its Jira issue got, in one line that a later run replaces. `hand` reports the text of one ticket's file and
its path, for a builder of the home. All three read and write through `roci doc` only. `ready` calls `gh`.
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


def run(inputs, roci, gh=None, store=""):
    """The data to report. `roci(*args, text="")` and `gh(*args)` run a command and return what it printed;
    `store` is the folder of the feature's documents."""
    if inputs["task"] == "ready":
        return ready(inputs, gh)
    names = [line.split("  ")[0] for line in roci("doc", "list").splitlines()]
    texts, files = {}, {}
    for t in inputs["tickets"]:
        found = {}
        for n in names:
            if re.match(r"tickets/{}(-.*)?\.md$".format(re.escape(t["id"])), n):
                text = roci("doc", "get", n)
                if not text.strip().startswith(NOT_NEEDED):
                    found[n] = text
        if len(found) != 1:
            raise ValueError("there {} for ticket {}{}".format(
                "are two files" if found else "is no file", t["id"], ": " + ", ".join(sorted(found)) if found else ""))
        (name, text), = found.items()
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
        "hand": "The ticket's file is read.", "ready": "The pull request is ready."}


def main():
    with urllib.request.urlopen("{}/v1/jobs/{}".format(os.environ["ROCI_URL"], os.environ["ROCI_JOB"]), timeout=30) as r:
        inputs = json.load(r)["job"]["inputs"]
    try:
        data = run(inputs, _roci, _gh, sys.argv[1] if len(sys.argv) > 1 else "")
    except (ValueError, RuntimeError, OSError) as e:        # OSError: there is no `gh`
        _roci("result", "--failed", "--summary", str(e)[:500])
        return
    _roci("result", "--ok", "--summary", DONE[inputs["task"]], "--data", "-", text=json.dumps(data))


if __name__ == "__main__":
    sys.exit(main())
