"""The worker `autopilot-result`: a script, no agent. As a job it runs this file, which reads the result.json that Autopilot
wrote and gives it as the data of the job, for the bug pack. It passes the values on as they are: whether they fit is for the
bug pack to say. Python 3.9 can run it: it starts with the `python3` of the session's PATH.
"""

import json
import os
import stat
import subprocess
import sys
import urllib.request

KEYS = ("verdict", "reproduction", "control", "control_reason", "suspect", "tried", "evidence", "notes")
MAX = 256 * 1024            # the core takes no more than 1 MB of JSON, and a result is a few lines


class ResultJob:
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


def _no_number(word):
    raise ValueError(word + " is no JSON")


def read(path):
    """The keys of the result, as far as the file has them. ValueError says why there is none."""
    if not isinstance(path, str) or not os.path.isabs(path) or os.path.basename(path) != "result.json":
        raise ValueError("Autopilot named no full path of a result.json")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("its result.json is no plain file")
            data = f.read(MAX + 1)
    except OSError as e:
        raise ValueError("its result.json cannot be read: {}".format(e.strerror))
    if len(data) > MAX:
        raise ValueError("its result.json is larger than {} KB".format(MAX // 1024))
    try:
        found = json.loads(data.decode("utf-8"), parse_constant=_no_number)
    except (ValueError, RecursionError):
        raise ValueError("its result.json is no JSON")
    if not isinstance(found, dict):
        raise ValueError("its result.json is no JSON object")
    return {k: found[k] for k in KEYS if k in found}


def _roci(*args, text=""):
    p = subprocess.run(["roci", *args], input=text.encode("utf-8"), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode != 0:
        raise RuntimeError("roci {}: {}".format(args[0], p.stderr.decode("utf-8", "replace").strip()))


def main():
    with urllib.request.urlopen("{}/v1/jobs/{}".format(os.environ["ROCI_URL"], os.environ["ROCI_JOB"]), timeout=30) as r:
        inputs = json.load(r)["job"]["inputs"]
    try:
        found = read(inputs.get("result"))
    except ValueError as e:
        _roci("result", "--failed", "--summary", str(e)[:500])
        return
    _roci("result", "--ok", "--summary", "The result of Autopilot is read.", "--data", "-", text=json.dumps(found))


if __name__ == "__main__":
    sys.exit(main())
