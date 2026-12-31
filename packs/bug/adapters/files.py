"""The worker `bug-files`: a script, no agent. As a job it runs this file, with one of these tasks:

- `locate`: the commit of a release, a build number, a branch or a commit. It runs `git fetch` in the owner's repo and
  changes nothing else there. What it does not find it says; it never takes a tag that is only close.
- `check`: accepts or refuses `diagnosis.md` (`check`), and makes `report.md` from an accepted one.
- `report`: the same for a `report.md` that the analyst changed on the owner's words.
- `review`: stores the text of a release review, which a hook made, as a document.
- `list`: reads the `list.md` of a bug list in its fixed shape (`parse_list`), or says what does not fit.
- `summary`: stores the `summary.md` of a bug list, whose text the hooks made.
- `numbers`, `count`: what a release review reads from the export of the crash source, by the script beside this one (`export.py`).
- `result`: reads what the goal of a home's investigator gave, checks it against its fixed shape (`result_shape`), keeps it
  as `result.json`, and makes `report.md` again with it. With the input `good`, `check` also chooses the good release.

`check` and `report` also say which documents and files of the evidence may go along with the bug report (`evidence`).

It reads and writes documents through `roci doc` only; the evidence it reads where it lies, because those files are sent. Python 3.9 can run it: it starts with the `python3` of the
session's PATH.
"""

import functools
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import urllib.parse
import urllib.request

VERDICTS = ("fix", "not-code", "cannot-reproduce", "elsewhere", "as-designed")
CONFIDENCE = ("high", "medium", "low")
HEADS = {"what happens": "what", "who is affected": "affected", "steps": "steps", "observation": "observation", "cause": "cause",
         "what was tried": "tried", "what you can do": "do", "why it is intended": "intended"}
CLAIMS = ("affected", "cause", "intended")                  # each line of these is cited
NEEDS = {"not-code": ("do",), "elsewhere": ("do",), "cannot-reproduce": ("tried",), "as-designed": ("intended",)}
CITE = re.compile(r"\[([^\]\n]+)\](?!\()")                  # not a link
PLACE = re.compile(r"((?:[^\s:]+|[^:]+\.\w+)):(\d+)(?:-(\d+))?")
ITEM = re.compile(r"(?:[-*+]|\d+[.)])\s+\S")
NONE = re.compile(r"(?:none|unknown|n/a|not known)\W*", re.I)
URL = re.compile(r"https?://\S+")
USER = re.compile(r"[\w.+-]+@(?!\d)[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}\b|\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", re.I)
NOT_VERIFIED = "not verified: found by reading the evidence and the code, and nothing was run"
READ_BEFORE = "What comes from the diagnosis below is what the reading found before the investigator's run, also where it says that nothing was run."
FETCH_TIMEOUT_S = 120
SNIFF = 8000                # a file with a zero byte this early is no text, as git decides it


class BugFiles:
    def __init__(self, worker=None):
        self.worker, self.store = worker, None

    def before_start(self, job, worker, ctx):
        """The folder of the goal's documents, for the evidence: `roci doc` gives their text, not where they lie."""
        self.store = os.path.join(os.path.abspath(ctx.state_dir), "packs", "bug", "store", "bug-g" + job["goal"].rpartition("-")[2])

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


# --- from a release or a build to a commit ----------------------------------------------------

def _run(argv, cwd, timeout=60):
    """`(exit code, output)` of a command in a folder; code None when it could not be run or took too long."""
    try:
        p = subprocess.run(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
                           env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    except (OSError, subprocess.SubprocessError):
        return None, ""
    return p.returncode, p.stdout.decode("utf-8", "replace")


def _commit(repo, name):
    """The commit of a full ref name or of a commit id; empty when there is none."""
    if name.startswith("refs/") and _run(["git", "show-ref", "--verify", "--quiet", name], repo)[0] != 0:
        return ""       # `rev-parse` would also take `main~1`
    code, out = _run(["git", "rev-parse", "--verify", "--quiet", "--end-of-options", name + "^{commit}"], repo)
    return out.strip() if code == 0 else ""


def locate(inputs):
    repo, name = os.path.expanduser(inputs["repo_path"]), inputs["repo"]
    if not os.path.isdir(repo) or _run(["git", "rev-parse", "--git-dir"], repo)[0] != 0:
        raise RuntimeError("{} is not a git repo".format(repo))
    note = ""
    if "origin" in _run(["git", "remote"], repo)[1].split() and \
            _run(["git", "fetch", "--quiet", "--tags", "origin"], repo, FETCH_TIMEOUT_S)[0] != 0:
        note = "{} could not be fetched: this is what was there at the last fetch.".format(name)
    found = _find(repo, name, inputs)
    if "missing" in found:
        return {"missing": " ".join(filter(None, [found["missing"], note]))}
    return {**found, **_branch(repo, name, inputs.get("branch")), **({"note": note} if note else {})}


def _branch(repo, name, branch):
    """For a release review: the commit of the default branch as the remote has it, beside that of the release."""
    if not branch:
        return {}
    commit = _commit(repo, "refs/remotes/origin/" + branch) or _commit(repo, "refs/heads/" + branch)
    if not commit:
        raise RuntimeError("{} has no branch {}: set `branch` of that repo to its default branch".format(name, branch))
    return {"branch_commit": commit}


def _find(repo, name, inputs):
    said = inputs.get("answer", "").strip()
    want = said or inputs["release"].strip()
    number = want.isdigit()
    if re.fullmatch(r"[0-9a-fA-F]{7,40}", want) and (len(want) == 40 or not number):
        commit = _commit(repo, want)
        if commit:
            return {"commit": commit, "ref": "commit " + commit[:12]}
    for ref in ("refs/remotes/origin/" + want, "refs/heads/" + want):
        commit = _commit(repo, ref) if want != "HEAD" else ""
        if commit:
            return {"commit": commit, "ref": "branch " + want}
    if number and inputs.get("build_ref"):
        code, out = _run([a.replace("{build}", want) for a in shlex.split(inputs["build_ref"])], repo, FETCH_TIMEOUT_S)
        out = out.strip()
        commit = _commit(repo, out) if code == 0 and re.fullmatch(r"[0-9a-fA-F]{7,40}", out) else ""
        if commit:
            return {"commit": commit, "ref": "build " + want}
        return {"missing": "The command `build_ref` of {} gave no commit for the build {}.".format(name, want)}
    tags = [inputs["tag"].replace("{release}", want)] + ([want] if said else [])
    for tag in tags:
        commit = _commit(repo, "refs/tags/" + tag)
        if commit:
            return {"commit": commit, "ref": "tag " + tag}
    return {"missing": "There is no tag {} in {}, and no branch or commit {}.".format(" or ".join(dict.fromkeys(tags)), name, want)}


# --- the checker of a diagnosis -----------------------------------------------------------------

def _sections(text):
    """`(title, lines before the first section, {heading: text})` of a document."""
    title, top, parts, now = "", [], {}, None
    for line in text.replace("\r\n", "\n").split("\n"):
        if line.startswith("## "):
            now = line[3:].strip().lower()
            parts.setdefault(now, [])
        elif now is not None:
            parts[now].append(line)
        elif line.startswith("# ") and not title and not any(x.strip() for x in top):
            title = line[2:].strip()
        else:
            top.append(line)
    return title, top, {k: "\n".join(v).strip() for k, v in parts.items()}


def _field(top, name):
    """The values of the lines `**<name>:** <value>`."""
    head = "**{}:**".format(name)
    return [line.strip()[len(head):].strip() for line in top if line.strip().startswith(head)]


def _claims(text):
    """`(claims, lines that belong to none)`: a claim is a list item with the indented lines under it."""
    claims, loose = [], []
    for line in text.split("\n"):
        if ITEM.match(line):
            claims.append(line.strip())
        elif line.strip() and line[0].isspace() and claims:
            claims[-1] += " " + line.strip()
        elif line.strip():
            loose.append(line.strip())
    return claims, loose


def _cited(claim, lines_of, names):
    """What is wrong with the citations of a claim."""
    out, some = [], False
    for c in (c.strip() for m in CITE.findall(claim) for c in m.split(",")):
        place = PLACE.fullmatch(c)
        if c.startswith("evidence/"):
            some = True
            if c not in names and not (place and place[1] in names):
                out.append("There is no document {}.".format(c))
        elif place:
            some = True
            path, first, last = place[1], int(place[2]), int(place[3] or place[2])
            n = lines_of(path)
            if n is None:
                out.append("There is no file {} in this build.".format(path))
            elif not 1 <= first <= last <= n:
                out.append("[{}]: {} has {} lines.".format(c, path, n))
    return out if some else ['"{}" has no citation: end it with [evidence/<name>.md] or [<file>:<line>].'.format(claim[:120])]


def user_ids(text):
    """The rule that no document that may leave names a user: what looks like one, outside of addresses."""
    found = USER.search(URL.sub("", text))
    return ["It holds what looks like an identifier of a user ({}...). Write \"a user\" instead.".format(found[0][:6])] if found else []


def check(text, build, lines_of, names):
    """`(diagnosis, problems)` of a diagnosis in its fixed shape. `build`: the build that was read; `lines_of(path)`: how many
    lines a file of it has, or None; `names`: the documents that are there."""
    title, top, parts = _sections(text)
    d = {"title": title, **{key: parts.get(head, "") for head, key in HEADS.items()}}
    d["steps"] = "" if NONE.fullmatch(d["steps"]) else d["steps"]
    bad = [] if title else ["The first line must be `# <the bug in one line>`."]
    if _field(top, "Build") != [build]:
        bad.append("There must be the line `**Build:** {}`, once.".format(build))
    said, crash, sure = ([v.strip("` ").lower() for v in _field(top, k) if v] for k in ("Verdict", "Crash", "Confidence"))
    d["verdict"] = said[0] if len(said) == 1 and said[0] in VERDICTS else ""
    if not said:
        bad.append("There is no verdict: write `**Verdict:** <one of {}>`.".format(", ".join(VERDICTS)))
    elif not d["verdict"]:
        bad.append("There must be exactly one verdict, one of {}, and not: {}.".format(", ".join(VERDICTS), "; ".join(said)))
    d.update(crash=crash == ["yes"], confidence=sure[0] if sure else "")
    if crash not in (["yes"], ["no"]):
        bad.append("There must be the line `**Crash:** yes` or `**Crash:** no`.")
    if len(sure) != 1 or sure[0] not in CONFIDENCE:
        bad.append("There must be the line `**Confidence:** <one of {}>`.".format(", ".join(CONFIDENCE)))
    covered = [v.strip("` ") for v in _field(top, "Covered by")]
    d["covered"] = "" if not covered or not covered[0] or NONE.fullmatch(covered[0]) else covered[0]
    if len(covered) > 1:
        bad.append("There may be only one line `**Covered by:**`.")
    good = [v.strip("` ") for v in _field(top, "Good release")]         # only asked for when a home has an investigator
    d["good"] = "" if not good or not good[0] or NONE.fullmatch(good[0]) else good[0]
    if len(good) > 1:
        bad.append("There may be only one line `**Good release:**`.")
    heads = {key: "## " + head.capitalize() for head, key in HEADS.items()}
    needed = ["what", "observation", *(["cause"] if d["verdict"] != "cannot-reproduce" else []), *NEEDS.get(d["verdict"], ())]
    bad += ["The part `{}` is missing or empty.".format(heads[k]) for k in needed if not d[k]]
    for k in CLAIMS:
        claims, loose = _claims(d[k])
        bad += ['"{}" under `{}` must be a claim on a line of its own that starts with "- ".'.format(x[:120], heads[k]) for x in loose]
        for c in claims:
            bad += _cited(c, lines_of, names)
    return d, bad + user_ids(text)


# --- the bug report -------------------------------------------------------------------------------

def fill(template, values):
    """The template with its `{names}` filled in. A line whose names are all empty is left out, and so is a heading
    with nothing under it. A name it does not know stays as it is."""
    out = []
    for line in template.split("\n"):
        names = [n for n in re.findall(r"\{(\w+)\}", line) if n in values]
        if not names or any(values[n] for n in names):
            out.append(re.sub(r"\{(\w+)\}", lambda m: values.get(m[1], m[0]), line))
    parts = re.split(r"(?m)^(?=## )", "\n".join(out))
    return "".join(p for p in parts if not p.startswith("## ") or p.partition("\n")[2].strip()).strip()


def read_before(text):
    """A report whose reproduction is proven, with the words that its diagnosis was read before that run: over its first part,
    or under its title when it has no parts. The diagnosis is taken as it is, so it may say that nothing was run."""
    at = text.find("\n## ")
    at = at if at >= 0 else text.find("\n")
    return "{}\n\n{}\n\n{}".format(text[:at].rstrip(), READ_BEFORE, text[at:].lstrip("\n")) if at >= 0 else text


def finish(text, roci, verified=False):
    """Check a bug report, add that nothing verified it when it does not say so, and store it. `verified`: an investigator
    proved the reproduction, so nothing is added."""
    title, _, body = text.strip().partition("\n")
    title, body = title[2:].strip() if title.startswith("# ") else "", body.strip()
    bad = [] if title else ["The first line of report.md must be `# <title>`."]
    if len(title) > 255:
        bad.append("The title is longer than 255 characters.")
    if not body:
        bad.append("The bug report is empty.")
    bad += user_ids(text)
    if bad:
        return {"problems": bad}
    if not verified and "not verified" not in body.lower():
        body += "\n\nThis is {}.".format(NOT_VERIFIED)
    roci("doc", "put", "report.md", text="# {}\n\n{}\n".format(title, body))
    return {"report": {"title": title, "text": body}}


# --- the evidence that goes along with the bug report -------------------------------------------------

def _names(roci):
    return [line.split("  ")[0] for line in roci("doc", "list").splitlines()]


def _refused(path):
    """Why a file cannot be attached, as the tracker's effect would refuse it; empty when it can."""
    if not os.path.isabs(path):
        return "it has no full path"
    if os.path.islink(path):
        return "it is a link"
    if os.path.isdir(path):
        return "it is a folder"
    if not os.path.isfile(path):
        return "there is no file"
    if re.search(r'["\\\x00-\x1f]', os.path.basename(path)):
        return "a quote, a backslash or a line break is in its name"
    return ""


def evidence(names, store, attachments=""):
    """What may be attached to the bug report: `{files: [path], unchecked: [path], held: [{file, why}]}`.

    `names`: the documents of the goal, of which those under `evidence/` count; `store`: the folder they lie in;
    `attachments`: the files of the form, one path per line. A text that holds what looks like an identifier of a user
    stays behind (`held`), as the report would be refused. A picture or a recording cannot be read for that: it goes
    along and is named (`unchecked`)."""
    rows = [(n, os.path.join(store, *n.split("/")) if store else "") for n in sorted(names) if n.startswith("evidence/")]
    rows += [(line.strip(), os.path.expanduser(line.strip())) for line in attachments.splitlines() if line.strip()]
    out = {"files": [], "unchecked": [], "held": []}
    for name, path in dict.fromkeys(rows):
        why, text = _refused(path) if path else "its file is not on this machine", None
        if not why:
            try:
                with open(path, "rb") as f:
                    head = f.read(SNIFF)
                    text = None if b"\0" in head else (head + f.read()).decode("utf-8", "replace")
            except OSError:
                why = "it may not be read"
        if not why and text is not None and user_ids(text):
            why = "it holds what looks like an identifier of a user"
        if why:
            out["held"].append({"file": name, "why": why})
        else:
            out["files"].append(path)
            out["unchecked"] += [path] if text is None else []
    return out


def check_job(inputs, roci, store="", result=None):
    """Accepts or refuses diagnosis.md and makes report.md from it; with `result`, what an investigator found is in it."""
    names = _names(roci)
    if "diagnosis.md" not in names:
        return {"problems": ["There is no document diagnosis.md."]}
    repo = os.path.expanduser(inputs["repo_path"])

    def lines_of(path):
        code, out = _run(["git", "cat-file", "blob", "{}:{}".format(inputs["commit"], path)], repo)
        return len(out.splitlines()) if code == 0 else None
    found, bad = check(roci("doc", "get", "diagnosis.md"), inputs["build"], lines_of, names)
    if bad:
        return {"problems": bad}
    values = {k: v for k, v in found.items() if isinstance(v, str)}
    words = result_words(result, inputs, values["tried"]) if result else {"reproduction": NOT_VERIFIED, "control": "", "suspect": "", "notes": ""}
    text = fill(inputs["report_template"], {**values, "build": inputs["build"], "source": inputs["source"], **words})
    text = text if text.startswith("# ") else "# {}\n\n{}".format(found["title"], text)
    proven = bool(result and result["reproduction"] == "proven")
    along = "\n".join([inputs.get("attachments") or "", *(result["evidence"] if result else [])])
    out = {**finish(read_before(text) if proven else text, roci, proven),
           "diagnosis": found, "evidence": evidence(names, store, along)}
    if store:
        out["paths"] = {"diagnosis": os.path.join(store, "diagnosis.md")}
    if inputs.get("good") and not result:
        out["good"] = good_release(repo, inputs.get("repo") or "the repo", inputs["commit"], inputs["good"], found)
    return out


# --- the investigator of a home: the good release, and what its goal gave -----------------------------------
#
# The pack reproduces nothing. A goal of a kind the home names does, and gives its result in a fixed shape, as the data of
# its last job or as its document `result.json`. Nothing else of that goal is read.

RESULT_WORDS = {"verdict": VERDICTS[:4], "reproduction": ("proven", "not-verified"), "control": ("passed", "failed", "not-run", "not-applicable")}


def good_release(repo, name, commit, good, d):
    """`{release, tag, how}` of the release a control run is made on, believed to be free of the bug. `how` is `named` (the
    owner named it), `source` (for a crash: the newest release without it, as the analyst read the crash source) or
    `before` (the newest tag of the repo's pattern in the history of the build, other than its own). `tag` is what to check
    out: a tag, or a commit for a branch or a commit the owner named. Both are empty when there is none; one the owner named
    that is not there has `missing` and no tag, because a nearby one is never taken."""
    pattern, named, how = good["tag"], (good.get("named") or "").strip(), "named"
    if not named and d.get("crash") and d.get("good"):
        named, how = d["good"], "source"
    if named:
        found = _find(repo, name, {"release": named, "tag": pattern, "build_ref": good.get("build_ref") or "", "answer": ""})
        if found.get("commit"):
            kind, _, ref = found["ref"].partition(" ")
            return {"release": named, "tag": ref if kind == "tag" else found["commit"], "how": how}
        if how == "named":
            return {"release": named, "tag": "", "how": how, "missing": found["missing"]}
    head, _, tail = pattern.partition("{release}")
    glob = re.sub(r"([*?\[\\])", r"\\\1", head) + "*" + re.sub(r"([*?\[\\])", r"\\\1", tail)
    own = [a for t in _run(["git", "tag", "--points-at", commit], repo)[1].split() for a in ("--exclude", t)]
    code, out = _run(["git", "describe", "--tags", "--abbrev=0", "--match", glob, *own, commit], repo)
    tag = out.strip() if code == 0 else ""
    return {"release": tag[len(head):len(tag) - len(tail)] if tag else "", "tag": tag, "how": "before"}


def result_shape(data):
    """`(result, problems)` of what an investigator gave: `{verdict, reproduction, control, suspect, tried, evidence, notes}`.
    The three words are required; what else may be left out is empty. A key it does not know is not read. A control run that is
    `not-applicable` (the good release does not have the feature) has `control_reason` beside it, on one line. So has a word for
    the control run that is not known: it is kept as it was given, and is shown as not verified."""
    if not isinstance(data, dict):
        return None, ["The result must be an object with a verdict, a reproduction and a control."]
    out, bad = {}, []
    for key, words in RESULT_WORDS.items():
        out[key] = data.get(key)
        if key not in data:
            bad.append("{}: is required: one of {}.".format(key, ", ".join(words)))
        elif not isinstance(data[key], str) or data[key] not in words and (key != "control" or not data[key].strip()):
            bad.append("{}: must be one of {}, and not: {}.".format(key, ", ".join(words), json.dumps(data[key])[:80]))
    for key in ("suspect", "notes"):
        v = "" if data.get(key) is None else data[key]
        out[key] = v.strip() if isinstance(v, str) else ""
        if not isinstance(v, str):
            bad.append("{}: must be text.".format(key))
    for key in ("tried", "evidence"):
        v = [] if data.get(key) is None else data[key]
        fits = isinstance(v, list) and all(isinstance(x, str) and x.strip() for x in v)
        out[key] = [x.strip() for x in v] if fits else []
        if not fits:
            bad.append("{}: must be a list of {}.".format(key, "texts" if key == "tried" else "paths of files"))
    if out["verdict"] == "cannot-reproduce" and out["reproduction"] == "proven":
        bad.append("verdict: cannot-reproduce does not go with a proven reproduction.")
    out = {k: out[k] for k in ("verdict", "reproduction", "control", "suspect", "tried", "evidence", "notes")}
    if isinstance(out["control"], str) and out["control"] not in ("passed", "failed", "not-run"):
        why = "" if data.get("control_reason") is None else data["control_reason"]
        out["control_reason"] = " ".join(why.split()) if isinstance(why, str) else ""
        if not isinstance(why, str):
            bad.append("control_reason: must be text.")
    return out, bad


def _where(good):
    """The good release as the report names it."""
    release, tag = good.get("release") or "", good.get("tag") or ""
    if not release:
        return "the good release"
    if not tag or tag == release:
        return release
    return "{} ({})".format(release, "commit " + tag[:12] if re.fullmatch(r"[0-9a-f]{40}", tag) else "tag " + tag)


def _control(result, good):
    """The control run as the report words it. Only `passed` says that the bug is not there."""
    known = {"passed": "passed on {0}: the bug is not there", "failed": "failed on {0}: the bug is also present on {1}", "not-run": "not run"}
    word, why = result["control"], (result.get("control_reason") or "").rstrip(".")
    if word in known:
        return known[word].format(_where(good), good.get("release") or "it")
    if word == "not-applicable":
        return "not applicable: {} does not have the feature, so it could not be compared{}.".format(
            _where(good), ": " + why if why else ". The investigator gave no reason")
    return 'not verified: the investigator gave "{}", which is no known result of a control run{}.'.format(
        " ".join(word.split())[:80], ": " + why if why else "")


def result_words(result, inputs, tried=""):
    """What the template gets of a result: `reproduction`, `control`, `suspect`, `tried` and `notes`. A template from before
    that has no place for the control run or the suspect change gets them with the reproduction. Of a proven one, what the
    analyst tried by reading is kept apart from what the investigator tried."""
    good, build, proven = inputs.get("good") or {}, inputs["build"], result["reproduction"] == "proven"
    heads = ("By reading, before the run:\n", "\nBy the investigator:\n") if proven and tried else ("", "")
    ran = "\n".join("- " + t for t in result["tried"])
    out = {"reproduction": "proven: a check that captures the bug failed on {}, run by the investigator".format(build) if proven
           else "not verified: the investigator could not make it fail on {}".format(build),
           "control": _control(result, good),
           "suspect": result["suspect"], "notes": result["notes"],
           "tried": "\n".join(h + t for h, t in zip(heads, (tried, ran)) if t)}
    for key, label in (("control", "Control run"), ("suspect", "Suspect change")):
        if out[key] and "{" + key + "}" not in inputs["report_template"]:
            out["reproduction"] = "{}. {}: {}".format(out["reproduction"].rstrip("."), label, out[key])
    return out


def investigator_result(goal, fetch):
    """`(what the goal of the investigator gave, why there is nothing)`: its document `result.json` when it has one, else
    the data of the last of its jobs that reported some. `fetch(path)` asks the core."""
    d = json.loads(fetch("/v1/goals/" + goal).decode("utf-8"))
    for f in d.get("files") or []:
        if f.get("name") == "result.json" and f.get("source") == "store":
            path = "/v1/packs/{}/store/{}/files/result.json".format(*(urllib.parse.quote(str(x), safe="") for x in (d["goal"].get("pack"), f.get("namespace"))))
            try:
                return json.loads(fetch(path).decode("utf-8")), ""
            except ValueError:
                return None, "The document result.json of {} is no JSON.".format(goal)
    for job in sorted(d.get("jobs") or [], key=lambda j: int(str(j.get("id")).rpartition("-")[2] or 0), reverse=True):
        for o in (job.get("result") or {}).get("outputs") or []:
            if isinstance(o, dict) and o.get("name") == "data" and "data" in o:
                return o["data"], ""
    return None, "{} gave no result: neither a document result.json nor data of its last job.".format(goal)


def result_job(inputs, roci, store="", fetch=None):
    """Reads the investigator's result. One that fits is kept as result.json, and report.md is made again with it."""
    found, why = investigator_result(inputs["investigator"], fetch)
    result, bad = (None, [why]) if why else result_shape(found)
    if not bad:         # also with a template that has no place for them: the card shows these words, and result.json keeps them
        bad = user_ids("\n".join([result["suspect"], result["notes"], result["control"], result.get("control_reason", ""), *result["tried"]]))
    if bad:
        return {"problems": bad}
    done = check_job(inputs, roci, store, result)
    if done.get("problems"):
        return {"problems": done["problems"]}
    roci("doc", "put", "result.json", text=json.dumps(result, indent=1) + "\n")
    return {"result": result, "report": done["report"], "evidence": done["evidence"],
            "paths": {"result": os.path.join(store, "result.json")} if store else {}}


# --- a bug list -----------------------------------------------------------------------------------

LIST_FIELDS = {"from": "source", "build": "build", "severity": "severity", "issue": "issue"}
MARK = re.compile(r"(?:(none)|(fixed)|(not a bug report)|repeat of #?(\d+)|covered by (\S.*?))\W*", re.I)
MARKS = "none, repeat of <number>, covered by <issue>, fixed, not a bug report"


def _value(v):
    return "" if NONE.fullmatch(v) else v


def _entry(n, title, lines):
    """One bug of a list, and what is wrong with how it is written."""
    top, parts, now = [], {}, None
    for line in lines:
        if line.startswith("### "):
            now = line[4:].strip().lower()
            parts.setdefault(now, [])
        elif now is None:
            top.append(line)
        else:
            parts[now].append(line)
    parts = {k: "\n".join(v).strip() for k, v in parts.items()}
    e = {"id": str(n), "title": re.sub(r"^\d+[.):]\s+", "", title)}
    e.update({key: _value((_field(top, name.capitalize()) or [""])[0]) for name, key in LIST_FIELDS.items()})
    said = _value((_field(top, "Mark") or [""])[0].strip("` "))
    m = MARK.fullmatch(said) if said else None
    e.update(mark="repeat" if m and m[4] else "covered" if m and m[5] else "fixed" if m and m[2] else "nothing" if m and m[3] else "",
             of=(m[4] or (m[5] or "").strip()) if m else "", what=parts.get("what happens", ""), steps=_value(parts.get("steps", "")))
    files = [re.sub(r"^[-*+]\s+", "", x.strip()) for x in parts.get("attachments", "").split("\n")]
    e["attachments"] = [x for x in files if x and not NONE.fullmatch(x)]
    name = "Bug {} ({})".format(n, e["title"][:80]) if e["title"] else "Bug {}".format(n)
    bad = [] if e["title"] else ["Bug {} has no title: its heading must be `## <the bug in one line>`.".format(n)]
    if not e["source"]:
        bad.append("{} has no line `**From:** <the link of its message, or where it is in the file>`.".format(name))
    if not e["what"]:
        bad.append("{}: the part `### What happens` is missing or empty.".format(name))
    if said and not m:
        bad.append("{}: `**Mark:** {}` is none of: {}.".format(name, said[:80], MARKS))
    return e, name, bad


def parse_list(text):
    """`({list: {title, read_to}, entries}, problems)` of a list.md in its fixed shape. The entries count from 1 in the order
    they are written, whatever number their heading has. What an entry does not give is empty, never guessed."""
    title, top, rows = "", [], []
    for line in text.replace("\r\n", "\n").split("\n"):
        if line.startswith("## "):
            rows.append((line[3:].strip(), []))
        elif rows:
            rows[-1][1].append(line)
        elif line.startswith("# ") and not title and not any(x.strip() for x in top):
            title = line[2:].strip()
        else:
            top.append(line)
    bad, entries, names = [] if title else ["The first line must be `# <what the list is, in one line>`."], [], {}
    for n, (head, lines) in enumerate(rows, 1):
        e, names[str(n)], wrong = _entry(n, head, lines)
        entries.append(e)
        bad += wrong
    marks = {e["id"]: e["mark"] for e in entries}
    for e in (e for e in entries if e["mark"] == "repeat"):
        if e["of"] == e["id"]:
            bad.append("{} cannot be a repeat of itself.".format(names[e["id"]]))
        elif e["of"] not in marks:
            bad.append("{} is a repeat of {}, and there is no bug {}.".format(names[e["id"]], e["of"], e["of"]))
        elif marks[e["of"]] == "repeat":
            bad.append("{}: bug {} is a repeat itself: name the first one.".format(names[e["id"]], e["of"]))
    return {"list": {"title": title, "read_to": (_field(top, "Read to") or [""])[0]}, "entries": entries}, bad


def list_job(roci):
    names = [line.split("  ")[0] for line in roci("doc", "list").splitlines()]
    if "list.md" not in names:
        return {"problems": ["There is no document list.md."]}
    found, bad = parse_list(roci("doc", "get", "list.md"))
    return {"problems": bad} if bad else found


def _export():
    """The script beside this one, which queries the export of the crash source. Loaded by its path: this file runs as a script."""
    spec = importlib.util.spec_from_file_location("bug_export", os.path.join(os.path.dirname(os.path.abspath(__file__)), "export.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(inputs, roci, store="", fetch=None):
    """The data to report. `roci(*args, text="")` runs a command and returns what it printed; `store` is the folder
    of the goal's documents; `fetch(path)` asks the core, for the goal of an investigator."""
    if inputs["task"] in ("numbers", "count"):
        return _export().run(inputs)
    if inputs["task"] == "locate":
        return locate(inputs)
    if inputs["task"] == "check":
        return check_job(inputs, roci, store)
    if inputs["task"] == "list":
        return list_job(roci)
    if inputs["task"] == "result":
        return result_job(inputs, roci, store, fetch)
    if inputs["task"] == "review":
        roci("doc", "put", inputs["name"], text=inputs["text"].rstrip() + "\n")
        return {"stored": inputs["name"]}
    if inputs["task"] == "summary":
        roci("doc", "put", "summary.md", text=inputs["text"])
        return {"stored": "summary.md"}
    done = finish(roci("doc", "get", "report.md"), roci, bool(inputs.get("verified")))
    return done if done.get("problems") else {**done, "evidence": evidence(_names(roci), store, inputs.get("attachments") or "")}


def _call(name, *args, text=""):
    p = subprocess.run([name, *args], input=text.encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode != 0:
        raise RuntimeError("{} {}: {}".format(name, " ".join(args[:3]), p.stderr.decode("utf-8", "replace").strip()))
    return p.stdout.decode("utf-8")


DONE = {"locate": "The code of the build is found.", "check": "The diagnosis has its shape.", "report": "The bug report is ready."}
DONE.update(list="The list is read.", summary="The summary is stored.")
DONE.update(review="The review is stored.")
DONE.update(numbers="The numbers of the release are read from the export.", count="The users of the merged bugs are counted.")
DONE.update(result="The result of the investigator is read.")


def _fetch(path):
    with urllib.request.urlopen(os.environ["ROCI_URL"] + path, timeout=30) as r:
        return r.read()


def main():
    roci = functools.partial(_call, "roci")
    with urllib.request.urlopen("{}/v1/jobs/{}".format(os.environ["ROCI_URL"], os.environ["ROCI_JOB"]), timeout=30) as r:
        inputs = json.load(r)["job"]["inputs"]
    try:
        data = run(inputs, roci, sys.argv[1] if len(sys.argv) > 1 else "", _fetch)
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as e:
        more = getattr(e, "data", None)     # of a query of the export that was over its limit: the hook reads it, and does not try once more
        roci("result", "--failed", "--summary", str(e)[:500], *(("--data", "-") if more else ()), text=json.dumps(more) if more else "")
        return
    said = " ".join(["Refused:", *data["problems"]]) if data.get("problems") else data.get("missing") or DONE[inputs["task"]]
    roci("result", "--ok", "--summary", said[:500], "--data", "-", text=json.dumps(data))


if __name__ == "__main__":
    sys.exit(main())
