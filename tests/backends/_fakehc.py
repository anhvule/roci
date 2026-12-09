"""A fake `hc` executable for tests: records its argv and plays back canned answers.

`FakeHc(tmpdir)` writes the script; `rule(match, out=, rc=, err=, once=)` adds an answer for
calls whose argv starts with `match`; `calls()` returns every argv it was called with.
"""

import json
import os
import stat
import subprocess
import sys

SCRIPT = r'''#!{python}
import json, os, sys
d = os.path.dirname(os.path.abspath(__file__))
args = sys.argv[1:]
with open(os.path.join(d, "calls.jsonl"), "a") as f:
    f.write(json.dumps(args) + "\n")
rules = json.load(open(os.path.join(d, "rules.json")))
used_path = os.path.join(d, "used.json")
used = json.load(open(used_path)) if os.path.exists(used_path) else []
for i, r in enumerate(rules):
    m = r["match"]
    if args[:len(m)] != m or (r.get("once") and i in used):
        continue
    if r.get("once"):
        used.append(i)
        json.dump(used, open(used_path, "w"))
    if r.get("lines"):
        for line in r["lines"]:
            print(line, flush=True)
    sys.stdout.write(r.get("out", ""))
    sys.stderr.write(r.get("err", ""))
    sys.exit(r.get("rc", 0))
sys.stdout.write("{{}}")
'''


class FakeHc:
    def __init__(self, tmpdir):
        self.dir = os.path.join(tmpdir, "fakehc")
        os.makedirs(self.dir, exist_ok=True)
        self.path = os.path.join(self.dir, "hc")
        with open(self.path, "w") as f:
            f.write(SCRIPT.format(python=sys.executable))
        os.chmod(self.path, os.stat(self.path).st_mode | stat.S_IXUSR)
        self.rules = []
        self._save()

    def _save(self):
        with open(os.path.join(self.dir, "rules.json"), "w") as f:
            json.dump(self.rules, f)

    def rule(self, match, out="", rc=0, err="", once=False, lines=None):
        if not isinstance(out, str):
            out = json.dumps(out)
        self.rules.append({"match": list(match), "out": out, "rc": rc, "err": err, "once": once,
                           "lines": lines or []})
        self._save()

    def calls(self):
        p = os.path.join(self.dir, "calls.jsonl")
        if not os.path.exists(p):
            return []
        with open(p) as f:
            return [json.loads(line) for line in f if line.strip()]


def mixed_run(fake_path, others):
    """A `run` that executes the fake hc for real and answers other programs (ssh) from `others`:
    a list that collects their argv, plus a dict of canned (rc, out, err) by program name."""
    calls, answers = others

    def run(argv, **kw):
        if argv[0] == fake_path:
            return subprocess.run(argv, **kw)
        calls.append(list(argv))
        a = answers.get(argv[0], (0, "", ""))
        rc, out, err = a() if callable(a) else a
        return subprocess.CompletedProcess(argv, rc, out, err)
    return run
