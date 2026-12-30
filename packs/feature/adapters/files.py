"""The worker `feature-files`: a script, no agent, that carries text between a feature's ticket files and its
workflow, because a hook never reads a document.

As a job it runs this file. `texts` reports the text of each ticket's file; `keys` writes into each file the
key its Jira issue got, in one line that a later run replaces. It reads and writes through `roci doc` only.
Python 3.9 can run it: it starts with the `python3` of the session's PATH.
"""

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
        self.worker = worker

    def kickoff(self, job, worker):
        return ""

    def resume_text(self, job):
        return ""

    def cleanup_text(self, job):
        return ""

    def extra_args(self, job, worker, agent):
        return [os.path.abspath(__file__)]

    def observe(self, job, session, ctx):
        return []


def with_key(text, key):
    """The file with the line that names its Jira issue, under its first line."""
    first, _, rest = KEY_LINE.sub("", text, count=1).partition("\n")
    return "{}\n\n**Jira:** {}\n{}".format(first, key, rest)


def run(inputs, roci):
    """The data to report. `roci(*args, text="")` runs a command and returns what it printed."""
    names = [line.split("  ")[0] for line in roci("doc", "list").splitlines()]
    texts = {}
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
    return {"texts": texts} if inputs["task"] == "texts" else {}


def _roci(*args, text=""):
    p = subprocess.run(["roci", *args], input=text.encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode != 0:
        raise RuntimeError("roci {}: {}".format(" ".join(args[:3]), p.stderr.decode("utf-8", "replace").strip()))
    return p.stdout.decode("utf-8")


def main():
    with urllib.request.urlopen("{}/v1/jobs/{}".format(os.environ["ROCI_URL"], os.environ["ROCI_JOB"]), timeout=30) as r:
        inputs = json.load(r)["job"]["inputs"]
    try:
        data = run(inputs, _roci)
    except (ValueError, RuntimeError) as e:
        _roci("result", "--failed", "--summary", str(e)[:500])
        return
    _roci("result", "--ok", "--summary", "The ticket files are read." if inputs["task"] == "texts"
          else "The Jira keys are in the ticket files.", "--data", "-", text=json.dumps(data))


if __name__ == "__main__":
    sys.exit(main())
