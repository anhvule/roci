"""The worker `stand-in`: a script, no agent. As a job it runs this file, which reports what the goal's input `says`
holds: as the data of the job, or, with the input `as = "document"`, as the goal's document `result.json`. With
`says = "fail"` the job fails. Python 3.9 can run it.
"""

import json
import os
import subprocess
import sys
import urllib.request


class StandIn:
    def __init__(self, worker=None):
        self.worker = worker

    def before_start(self, job, worker, ctx):
        return None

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


def _get(path):
    with urllib.request.urlopen(os.environ["ROCI_URL"] + path, timeout=30) as r:
        return json.load(r)


def _roci(*args, text=""):
    p = subprocess.run(["roci", *args], input=text.encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode != 0:
        raise RuntimeError("roci {}: {}".format(" ".join(args[:3]), p.stderr.decode("utf-8", "replace").strip()))


def main():
    inputs = _get("/v1/goals/" + _get("/v1/jobs/" + os.environ["ROCI_JOB"])["job"]["goal"])["goal"]["inputs"]
    says = inputs.get("says")
    if says == "fail":
        _roci("result", "--failed", "--summary", "The stand-in was told to fail.")
    elif inputs.get("as") == "document":
        _roci("doc", "put", "result.json", text=json.dumps(says))
        _roci("result", "--ok", "--summary", "The stand-in stored result.json.")
    else:
        _roci("result", "--ok", "--summary", "The stand-in reported.", "--data", "-", text=json.dumps(says or {}))


if __name__ == "__main__":
    sys.exit(main())
