"""Stands in for Autopilot. Beside it lies `canned.json`: `{"<command>": {"out": …, "err": …, "code": …}}`.
As the real one, an `answer` that exits 0 or 3 takes its question out of the status and leaves the rest of the
ticket, and one whose question is not in the status is too late. A `blocking_question` takes what the real one takes: the
number of a choice or words, and the Forward-port a number with or without words.
Each call is one line of `calls.jsonl`: the arguments and the owner's environment names that were set. For a `start` with
`--evidence` it also holds the text of each file in that folder. An `answer` with `--gate` settles the Diagnosis gate: the
`gate_mark` goes and the gate is `answered`."""
import json
import os
import sys
import time

here = os.path.dirname(os.path.abspath(__file__))
call = {"argv": sys.argv[1:], "env": sorted(n for n in os.environ if n.startswith("CLAUDE"))}
if "--evidence" in sys.argv:
    folder = sys.argv[sys.argv.index("--evidence") + 1]
    call["evidence"] = {}
    for name in sorted(os.listdir(folder)):
        with open(os.path.join(folder, name), encoding="utf-8") as f:
            call["evidence"][name] = f.read()
with open(os.path.join(here, "calls.jsonl"), "a", encoding="utf-8") as f:
    f.write(json.dumps(call) + "\n")
with open(os.path.join(here, "canned.json"), encoding="utf-8") as f:
    canned = json.load(f)
say = canned[sys.argv[1]]


def more(name):
    """The value of `--name x` or `--name=x`."""
    for i, a in enumerate(sys.argv):
        if a == name:
            return sys.argv[i + 1]
        if a.startswith(name + "="):
            return a[len(name) + 1:]
    return None


def marks(row):
    """Every mark that answers the wait of this ticket: at a token cap `questions` has one for each of its buttons."""
    return [q.get("mark") for q in (row.get("question") or row.get("blocking_question") or {}, *row.get("questions", []))]


def problem(asked):
    """Why the real one does not take this answer to a `blocking_question`, or None."""
    choice, words, port = more("--choice"), more("--words"), asked["id"] == "forward-port"
    if choice is None and (port or not words):
        return {"err": f"{sys.argv[2]}: {asked['id']} takes --choice <n>\n", "code": 1}
    if choice is not None and words and not port:
        return {"err": "--choice goes without --words\n", "code": 2}
    if choice is not None and not 1 <= int(choice) <= len(asked.get("choices", [])):
        return {"err": f"{sys.argv[2]}: {asked['id']} has no {choice}\n", "code": 1}
    return None


if sys.argv[1] == "answer" and say.get("code", 0) in (0, 3):
    data = json.loads(canned["status"]["out"])
    gate = "--gate" in sys.argv
    row = next((t for t in data["tickets"] if sys.argv[4] in ([t.get("gate_mark")] if gate else marks(t)) and
                (not gate or t["id"] == sys.argv[2])), None)
    wrong = problem(row["blocking_question"]) if row and not gate and "blocking_question" in row else None
    if wrong:
        say = wrong
    elif row is None:
        say = {"err": f"{sys.argv[2]}: too late, already answered or no longer open\n", "code": 3}
    else:
        if gate:
            del row["gate_mark"]
            row["gate"] = "answered"
        else:
            del row["question" if "question" in row else "blocking_question"]
            row.pop("questions", None)          # one answer makes the other too late
        canned["status"]["out"] = json.dumps(data)
        with open(os.path.join(here, "canned.json"), "w", encoding="utf-8") as f:
            json.dump(canned, f)
time.sleep(say.get("sleep", 0))
sys.stderr.write(say.get("err", ""))
sys.stdout.write(say.get("out", ""))
sys.exit(say.get("code", 0))
