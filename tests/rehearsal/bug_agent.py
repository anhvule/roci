#!/usr/bin/env python3
"""The `claude` of the bug rehearsal: it plays the bug pack's analyst with the pack's own workers, through the real
`roci doc` and `roci result`. Its first diagnosis has no verdict, so the checker sends it back. Of a bug list it makes
one entry per line of the file, and the second one a repeat of the first. As the reviewer it reports one finding.

The arguments, the prompt and the folder of each job are written to `$HOME/jobs/<job>.json`. Standard library only.
"""

import json
import os
import subprocess
import sys
import urllib.request


def roci(*args, text=""):
    p = subprocess.run(["roci", *args], input=text, capture_output=True, text=True)
    if p.returncode != 0:
        sys.exit(f"roci {' '.join(args)}: {p.stderr.strip()}")
    return p.stdout


def diagnose(inp):
    with open("cart.txt", encoding="utf-8") as f:       # it starts in the copy of the build
        line = f.readline().strip()
    roci("doc", "put", "evidence/description.md", text=f"The owner says:\n\n{inp['sources']}\n")
    verdict = "**Verdict:** fix\n" if inp["problem"] else ""
    roci("doc", "put", "diagnosis.md", text=(
        f"# The total is wrong\n\n**Build:** {inp['build']}\n{verdict}**Crash:** no\n**Confidence:** high\n\n## What happens\nThe total is wrong.\n\n"
        f"## Steps\n1. Refund.\n\n## Observation\nThe total stays.\n\n## Cause\n- The file says \"{line}\". [cart.txt:1]\n"
        "- It stays after a refund. [evidence/description.md]\n"))


def reword(inp):
    roci("doc", "put", "report.md", text=roci("doc", "get", "report.md").replace("# The total is wrong", "# " + inp["said"][2:], 1))


def split(inp):
    path = next(row.partition(": ")[2] for row in inp["sources"].splitlines() if row.startswith("- File: "))
    with open(path, encoding="utf-8") as f:             # the one file it is allowed to read
        lines = [x[2:].strip() for x in f if x.startswith("- ")]
    entries = [f"## {n}. {x}\n\n**From:** line {n}\n**Mark:** {'repeat of 1' if n == 2 else 'none'}\n\n### What happens\n{x}\n\n### Steps\n1. Refund.\n"
               for n, x in enumerate(lines, 1)]
    roci("doc", "put", "list.md", text="# The list of the rehearsal\n\n" + "\n".join(entries))


def review(inp):
    """The reviewer: it reads the report it is to judge, and reports one finding that names it."""
    title = roci("doc", "get", "report.md").splitlines()[0][2:]
    roci("doc", "get", "diagnosis.md")
    found = {"findings": [f'The report "{title}" says that the total is wrong after every refund. The evidence has one refund. [evidence/description.md]']}
    roci("result", "--ok", "--summary", "One finding.", "--data", json.dumps(found))


def main(argv):
    if argv[:2] == ["auth", "status"]:
        print(json.dumps({"loggedIn": True}))
        return 0
    job, url = os.environ.get("ROCI_JOB"), os.environ.get("ROCI_URL")
    if not job:
        return 1                    # the runner asks for the live limits: this one has none
    with urllib.request.urlopen(f"{url}/v1/jobs/{job}", timeout=10) as r:
        inp = json.load(r)["job"]["inputs"]
    folder = os.path.join(os.environ["HOME"], "jobs")
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, job + ".json"), "w", encoding="utf-8") as f:
        json.dump({"args": argv[:-1], "prompt": argv[-1], "cwd": os.getcwd()}, f)
    if inp["task"] == "review":
        review(inp)
        return 0
    {"diagnose": diagnose, "reword": reword, "split": split}[inp["task"]](inp)
    roci("result", "--ok", "--summary", "A rehearsal.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
