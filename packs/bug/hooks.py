"""What the workflow `bug-investigation` decides, from what its jobs report. Pure: a hook never reads a document.

The analyst writes documents and reports only that it is done. The script `bug-files` reads them and reports data
(`roci result --data`, adapters/files.py): the commit of the build, what is wrong with a diagnosis, or what is in it.

What outlives a job is in the goal's facts:

    code          {commit, ref, note?}: the code of the build. It is looked up once, so a branch that moves changes nothing
    build_answer  what the owner said the build is, after no tag matched
    missing       why the build was not found, the text of that question
    diagnosis     what the accepted diagnosis says, by part (`HEADS` in adapters/files.py)
    report        {title, text}: the bug report as it will be created
    agree, card   the texts of the two questions
    problem       why the last document was refused, for the analyst's next try
    tries         {step: how often it failed or was refused}, until it is accepted or the owner is asked
    wait          {to, text, limit?}: the question of `stuck` or `spend`, and the step it goes on with
    limit         the spend limit after the owner raised it
    bug           {key, url}: the bug report that was created
    evidence      {files, unchecked, held}: what may go along with the bug report, as the script found it (adapters/files.py)
    made          {kind, result}: what a failed request to the tracker had made already; the next request of that kind carries it
    comment       the address of the comment that was posted
    progress      the last message of a goal that is done
"""

import re
import shlex

from roci.ids import parse_duration, seconds_between
from roci.model import Advance, Ask, RequestEffect, SetFact, SetLink, WithdrawQuestion, goal_docs_namespace

CREATE, COMMENT = "jira.create", "jira.comment"     # the only place that names the tracker: the pack loads without it
ISSUE = re.compile(r"[A-Z][A-Z0-9_]+-[1-9]\d*")     # the key of an issue there
BANDS = ("P1", "P2", "P3", "P4")
TRACKER = ("project", "type", "team", "labels", "priorities")
TRIES = 2                       # a step that fails, or whose document is refused, is tried once more
AGENT = ("diagnose", "reword")  # the steps that cost
SOURCES = (("crash", "Crash"), ("issue", "Tracker issue"), ("description", "Description"))
DOES = {"locate": "Finding the code of the build", "diagnose": "The diagnosis", "check": "The check of the diagnosis",
        "reword": "The change of the bug report", "check-report": "The check of the bug report", "publish": "Creating the bug report"}
ENDS = {"not-code": "The cause is not in the code.", "elsewhere": "The cause is outside this repo.",
        "as-designed": "This is intended, so there is no bug report."}

TASKS = {
    "diagnose": "Read every source below and store what it says as evidence. Then find in the code what makes the app behave that way, and "
                "write diagnosis.md. If there are documents already, read them first and bring them up to date.",
    "reword": "The owner read the drafted bug report and wants it changed. Read report.md (`roci doc get report.md`), and diagnosis.md and the "
              "evidence when you need them. Change report.md as the owner says, and nothing else in it. Its first line stays `# <title>`, and "
              "it still says that the cause is not verified. Leave the other documents as they are.",
}
SHAPE = """diagnosis.md has this shape. A script checks it and refuses what does not fit:

# <the bug in one line>

**Build:** {build}
**Verdict:** <exactly one: fix, not-code, cannot-reproduce, elsewhere or as-designed>
**Crash:** <yes or no>
**Confidence:** <high, medium or low>
**Covered by:** <the key of an open bug report in the tracker that is about this same bug, or: none>

## What happens
<what a user sees, and what should happen instead>

## Who is affected
- <numbers from the crash source: users, events, releases> [evidence/crash.md]

## Steps
<numbered steps that lead to it, or: None>

## Observation
<the one thing to see or measure that shows the bug is there>

## Cause
- <one claim> [<file>:<line>]
- <one claim> [evidence/<name>.md]

- Leave out "Who is affected" when no source has numbers.
- Under "Who is affected", "Cause" and "Why it is intended" each claim is one list item and ends with its citation: a line of a file of this repo as [path/of/file:12] or [path/of/file:12-20], or a document you stored as [evidence/<name>.md]. A script looks whether they are there.
- The verdict is "fix" when the cause is in this repo; "not-code" when it is data, configuration or an account; "elsewhere" when it is in another repo, a service or a library; "cannot-reproduce" when the evidence and the code do not lead to a cause; "as-designed" when the behaviour is intended.
- "Covered by" is never the issue the owner gave. Leave the line out when no tool lets you look in the tracker.
- "not-code" and "elsewhere" also need "## What you can do": a list of steps for the owner. "cannot-reproduce" also needs "## What was tried": a list, and may leave out "Cause". "as-designed" also needs "## Why it is intended": claims that cite the spec, the design or the code that shows it."""


# --- config ---------------------------------------------------------------------------------

def check_config(config) -> list:
    """`[settings] check`: what is wrong with the config, each line starting with its key."""
    out = []
    if not isinstance(config.get("source_tools"), list) or not all(isinstance(x, str) and x for x in config["source_tools"]):
        out.append("source_tools: must be a list of names")
    if type(config.get("spend_limit")) not in (int, float) or config["spend_limit"] < 0:
        out.append("spend_limit: must be an amount in US dollars, or 0 for no limit")
    if not isinstance(config.get("remind_after"), list) or not all(map(_is_time, config["remind_after"])):
        out.append('remind_after: must be a list of times like ["1d", "3d"]')
    tracker = config.get("tracker")
    if not isinstance(tracker, dict):
        out.append("tracker: must be a table with a project and a type")
    else:
        out += [f"tracker.{k}: is no key of it (there is: {', '.join(TRACKER)})" for k in tracker if k not in TRACKER]
        out += [f"tracker.{k}: must be text" for k in ("project", "type", "team") if k in tracker and not _is_text(tracker[k])]
        out += _check_tracker(tracker)
    repos, seen = config.get("repos"), set()
    if not isinstance(repos, list):
        return out + ["repos: must be a list of tables"]
    for i, r in enumerate(repos):
        if not isinstance(r, dict):
            out.append(f"repos[{i}]: must be a table with a name and a path")
            continue
        out += [f"repos[{i}].{k}: is required" for k in ("name", "path") if not _is_text(r.get(k))]
        if "tag" in r and (not _is_text(r["tag"]) or "{release}" not in r["tag"]):
            out.append(f'repos[{i}].tag: must be a pattern with {{release}}, such as "v{{release}}"')
        if "build_ref" in r and not _is_command(r["build_ref"]):
            out.append(f"repos[{i}].build_ref: must be a command with {{build}} where the build number goes")
        if r.get("name") in seen:
            out.append(f"repos[{i}].name: {r['name']!r} is there twice")
        seen.add(r.get("name"))
    return out


def _check_tracker(tracker) -> list:
    """What is wrong with the labels and the priorities of `tracker`."""
    labels, table = tracker.get("labels", []), tracker.get("priorities", {})
    out = [] if isinstance(labels, list) and all(_is_text(x) and not re.search(r"\s", x) for x in labels) else \
        ["tracker.labels: must be a list of words without spaces"]
    if not isinstance(table, dict):
        return out + ["tracker.priorities: must be a table from a band (P1 to P4) to the tracker's name for that priority"]
    out += [f"tracker.priorities.{k}: is no band (there is: {', '.join(BANDS)})" for k in table if k not in BANDS]
    return out + [f"tracker.priorities.{k}: must be the tracker's name for that priority" for k in table if k in BANDS and not _is_text(table[k])]


def _is_text(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _is_time(v) -> bool:
    try:
        return isinstance(v, str) and parse_duration(v) > 0
    except ValueError:
        return False


def _is_command(v) -> bool:
    try:
        return _is_text(v) and "{build}" in v and bool(shlex.split(v))
    except ValueError:
        return False


def _pack(view):
    return view.registry.pack("bug")


def _repo(view) -> dict | None:
    return next((r for r in _pack(view).config["repos"] if r["name"] == view.inputs.get("repo")), None)


# --- what the jobs are given ------------------------------------------------------------------

def _text(view, name) -> str:
    return str(view.inputs.get(name) or "").strip()


def _build(view) -> str:
    """The build as every document names it."""
    code, release = view.facts["code"], " ".join(_text(view, "release").split())
    commit = f"commit {code['commit'][:12]}"
    return f"{release} ({commit})" if code["ref"] == commit else f"{release} ({code['ref']}, {commit})"


def _said(view, step) -> list:
    """The owner's words in answer to the questions of a step, oldest first."""
    rows = [q for q in view.questions if (q.get("key") or "").startswith(f"{view.id}:{step}:ask:")]
    return [str(q["answer"]).strip() for q in rows if q["state"] == "answered" and not q.get("option") and q.get("answer")]


def route(view):
    return _pack(view).roles["analyst"]


def analyst_inputs(view) -> dict:
    f, repo, step = view.facts, _repo(view), view.step
    rows = [f"- {label}: {_text(view, k)}" for k, label in
            (*SOURCES, ("good_release", "The last release without it, as the owner believes"), ("attachments", "Attachments")) if _text(view, k)]
    said = _said(view, "agree") if step == "diagnose" else _said(view, "card")[-1:]
    return {"role": "analyst", "task": step, "task_text": TASKS[step], "title": view.goal.get("title") or "", "docs": goal_docs_namespace(view.goal),
            "repo": repo["name"], "repo_path": repo["path"], "commit": f["code"]["commit"], "build": _build(view),
            "repo_note": f["code"].get("note") or "", "sources": "\n".join(rows), "said": "\n".join(f"- {x}" for x in said),
            "problem": f.get("problem") or "", "shape": SHAPE.format(build=_build(view)) if step == "diagnose" else "",
            "attachments": _text(view, "attachments"), "source_tools": _pack(view).config["source_tools"] if step == "diagnose" else []}


def files_inputs(view) -> dict:
    repo, step = _repo(view), view.step
    if step == "locate":
        return {"task": "locate", "repo": repo["name"], "repo_path": repo["path"], "tag": repo.get("tag") or "{release}",
                "build_ref": repo.get("build_ref") or "", "release": _text(view, "release"), "answer": (_said(view, "which-build") or [""])[-1]}
    if step == "check-report":
        return {"task": "report", "attachments": _text(view, "attachments")}
    source = [f"- {label}: {_text(view, k)}" for k, label in SOURCES[:2] if _text(view, k)] or ["- A description, with no crash link and no issue"]
    return {"task": "check", "repo_path": repo["path"], "commit": view.facts["code"]["commit"], "build": _build(view), "source": "\n".join(source),
            "report_template": _pack(view).files["report_template"], "attachments": _text(view, "attachments")}


# --- what follows a job -----------------------------------------------------------------------

def _go(view, to, why, event=None, **facts) -> list:
    """Record the facts that changed (None removes one), then go to a step. `event`: in a wait step, whose hook may
    note the same fact more than once in one visit."""
    at = f":{event.seq}" if event else ""
    return [*(SetFact(goal=view.id, name=k, value=v, key=view.key(f"fact:{k}{at}")) for k, v in facts.items() if view.facts.get(k) != v),
            Advance(goal=view.id, to=to, reason=why[:300], key=view.key("goto"))]


def _reported(job) -> bool:
    return job["state"] == "done" or (job["state"] == "cleaned" and job.get("cleaned_from") in (None, "done"))


def _data(job) -> dict:
    for o in (job.get("result") or {}).get("outputs") or []:
        if isinstance(o, dict) and isinstance(o.get("data"), dict):
            return o["data"]
    return {}


def _why(view, job) -> str:
    """What a job that did not report said, or why it was lost, which only its event says."""
    lost = [e.body.get("reason") for e in view.events if e.type == "job.lost" and e.job == job["id"]]
    return str((job.get("result") or {}).get("summary") or (lost or [None])[-1] or f"the job ended as {job['state']}")


def _failed(view, step, why, **facts) -> list:
    """`step` did not work: once more, and after that it is the owner's."""
    tries = dict(view.facts.get("tries") or {})
    tries[step] = tries.get(step, 0) + 1
    if tries[step] < TRIES:
        return _go(view, step, f"once more: {why}", tries=tries, **facts)
    return _stuck(view, step, f"{DOES[step]} did not work, twice", why, **facts)


def _stuck(view, step, what, why, event=None, **facts) -> list:
    text = f"{view.goal.get('title')}: {what}.\n{why}\nTry it again, or stop the investigation?"
    return _go(view, "stuck", f"{what}: {why}", event, tries=None, wait={"to": step, "text": text}, **facts)


def after_locate(view, job, now):
    data = _data(job)
    if not _reported(job):
        return _failed(view, "locate", _why(view, job))
    if data.get("missing"):
        return _go(view, "which-build", "the build was not found", missing=data["missing"], tries=None)
    if not data.get("commit"):
        return _failed(view, "locate", "it reported no commit")
    said = _said(view, "which-build")
    return _go(view, "diagnose", f"the code is the {data['ref']}", code={k: data[k] for k in ("commit", "ref", "note") if data.get(k)},
               missing=None, tries=None, **({"build_answer": said[-1]} if said else {}))


def after_agent(view, job, now):
    """The analyst is done: a script reads what it wrote. One that failed runs once more."""
    return [] if _reported(job) else _failed(view, job["step"], _why(view, job))


def _refused(view, step, data) -> list:
    text = "\n".join(f"- {x}" for x in data["problems"])
    return _failed(view, step, text, problem=text)


def after_check(view, job, now):
    """An accepted diagnosis goes where its verdict says."""
    data = _data(job)
    if not _reported(job) or not (data.get("problems") or data.get("diagnosis")):
        return _failed(view, "check", _why(view, job))
    if data.get("problems"):
        return _refused(view, "diagnose", data)
    d, facts = data["diagnosis"], {"diagnosis": data["diagnosis"], "report": data["report"], "evidence": _evidence(data), "problem": None, "tries": None}
    if d["verdict"] in ENDS:
        return _go(view, "end.done", f"the verdict is {d['verdict']}", progress=_end_text(d), **facts)
    if view.goal.get("parent") and _covered(view, d):       # another goal started it, as a release review does: nobody is asked
        return _go(view, "end.done", "an open bug report covers it", progress=_covered_end(view, d), **facts)
    facts["card"] = _card(view, d, data["report"], evidence=facts["evidence"])
    if not d["crash"] or not d["steps"]:
        return _go(view, "agree", "you agree what counts as reproduced", agree=_agree(d), **facts)
    stop = Ask(goal=view.id, key=f"{view.id}:stop:{view.step}:{view.visit}", question={
        "text": f"{_summary(d)}\n\nThe investigation goes on without an answer to this.",
        "options": [{"id": "stop", "label": "Stop"}], "allow_text": False, "holds_goal": False})
    return [stop, *_go(view, "card", "a crash with its steps", **facts)]


def after_check_report(view, job, now):
    data = _data(job)
    if not _reported(job) or not (data.get("problems") or data.get("report")):
        return _failed(view, "check-report", _why(view, job))
    if data.get("problems"):
        return _refused(view, "reword", data)
    evidence = _evidence(data) if "evidence" in data else view.facts.get("evidence")
    return _go(view, "card", "the bug report is changed", report=data["report"], problem=None, tries=None, evidence=evidence,
               card=_card(view, view.facts["diagnosis"], data["report"], evidence=evidence))


# --- what the owner reads -----------------------------------------------------------------------

def _summary(d) -> str:
    return "\n".join([d["title"], f"Verdict: {d['verdict']}. Confidence: {d['confidence']}. Not verified: nothing was run.",
                      *(["Cause:", d["cause"]] if d["cause"] else []), *(["What was tried:", d["tried"]] if d["tried"] else [])])


def _agree(d) -> str:
    steps = f"Steps:\n{d['steps']}" if d["steps"] else "No steps were found. Reply with them if you know them."
    return (f"{_summary(d)}\n\n{steps}\n\nWhat will count as reproduced: {d['observation']}\n\n"
            "Is that right? If not, reply with what is different, and the diagnosis is written again.")


def _card(view, d, report, note="", evidence=None) -> str:
    head = f"The bug report for {view.goal.get('title')} is drafted (report.md). Verdict: {d['verdict']}."
    return "\n\n".join([*([note] if note else []), *_covered_note(view, d), head, report["title"],
                        _words(view, report, _target(view, d)[1] == "issue"), *_along(view, d, evidence), "Reply with words to change it."])


def _end_text(d) -> str:
    return "\n\n".join([f"{d['title']}\n{ENDS[d['verdict']]}", *(f"{head}:\n{d[k]}" for k, head in (
        ("intended", "Why it is intended"), ("cause", "Cause"), ("do", "What you can do")) if d[k]),
        "Not verified: it was found by reading. The whole diagnosis is diagnosis.md."])


def card_options(view) -> list:
    """Create, unless the form named an issue: then the result is a comment there. A comment also on a report that covers the bug."""
    if not view.registry.effect_def(CREATE):
        return ["keep", "drop"]
    key, why = _target(view, view.facts.get("diagnosis") or {})
    return [*([] if why == "issue" else ["create"]), *(["comment"] if key else []), "drop"]


# --- the bug report in the tracker ---------------------------------------------------------------

def _evidence(data) -> dict:
    """What the script says may go along, and what stays behind. A job of an older script says nothing: then nothing goes."""
    found = data.get("evidence") if isinstance(data.get("evidence"), dict) else {}
    return {**{k: [p for p in found.get(k) or [] if isinstance(p, str)] for k in ("files", "unchecked")},
            "held": [{"file": str(h["file"]), "why": str(h["why"])} for h in found.get("held") or [] if isinstance(h, dict) and h.get("file") and h.get("why")]}


def _band(view) -> str:
    """The band a release review gave the bug, handed down as the input `band`. Any other investigation has none."""
    band = view.inputs.get("band")
    band = band.strip().upper() if isinstance(band, str) else ""
    return band if band in BANDS else ""


def _priority(view) -> str:
    """The tracker's name for the band, when the config maps it."""
    return str((_pack(view).config["tracker"].get("priorities") or {}).get(_band(view)) or "")


def _words(view, report, comment=False) -> str:
    """The text as it goes to the tracker. A band that is not sent as a priority is a line of it."""
    band = _band(view)
    return f"**Band:** {band}\n\n{report['text']}" if band and (comment or not _priority(view)) else report["text"]


def _key(words) -> str:
    """The key of an issue in what was written: all of it in any case, else the key in a link or in a sentence."""
    words = str(words or "").strip()
    found = ISSUE.fullmatch(words.upper()) or re.search(rf"/browse/({ISSUE.pattern})", words) or ISSUE.search(words)
    return found[found.lastindex or 0] if found else ""


def _covered(view, d) -> str:
    """The open bug report that covers the bug, as the diagnosis names it: its key, else the words. Never the issue of the form."""
    said, own = str(d.get("covered") or "").strip(), _key(_text(view, "issue"))
    return "" if not said or (own and _key(said) == own) else _key(said) or said


def _target(view, d) -> tuple:
    """`(key, why)` of the issue a comment would go to: the one the form named (`issue`), else an open bug report that
    covers the bug (`covered`). `("", "")` when there is none or the tracker takes no comment."""
    own, other = _key(_text(view, "issue")), _key(_covered(view, d))
    if not view.registry.effect_def(COMMENT) or not (own or other):
        return "", ""
    return (own, "issue") if own else (other, "covered")


def _covered_note(view, d) -> list:
    name = _covered(view, d)
    return [f"{name}, an open bug report, covers this bug." + (" A comment would go there." if _target(view, d)[1] == "covered" else "")] if name else []


def _covered_end(view, d) -> str:
    return "\n\n".join([f"{d['title']}\n{_covered(view, d)}, an open bug report, covers this bug, so nothing was created.",
                        *(["Cause:\n" + d["cause"]] if d["cause"] else []),
                        "Not verified: it was found by reading. The whole diagnosis is diagnosis.md, and the drafted bug report is report.md."])


def _along(view, d, evidence=None) -> list:
    """The card's lines about where the report goes and which files go along. None without a tracker: then nothing is sent."""
    if not view.registry.effect_def(CREATE):
        return []
    found = (view.facts.get("evidence") if evidence is None else evidence) or {}
    (key, why), rows = _target(view, d), []
    if why == "issue":
        rows.append(f"It becomes a comment on {key}: no issue is created, and nothing else of {key} is changed.")
    elif _priority(view):
        rows.append(f"Priority: {_priority(view)} (band {_band(view)}).")
    for head, files in (("Attached", found.get("files")), ("Not checked for identifiers of users, because it is no text", found.get("unchecked"))):
        if files:
            rows.append(f"{head}: {', '.join(p.rpartition('/')[2] for p in files)}.")
    if found.get("held"):
        rows.append("Not attached: " + "; ".join(f"{h['file']} ({h['why']})" for h in found["held"]) + ".")
    return ["\n".join(rows)] if rows else []


def _choice(view) -> str:
    """What the owner tapped on the newest card."""
    taps = [q["option"] for q in view.questions
            if (q.get("key") or "").startswith(f"{view.id}:card:ask:") and q["state"] == "answered" and q.get("option")]
    return (taps or [""])[-1]


def _request(view) -> tuple:
    """`(kind, payload)` of what the tap on the card asks of the tracker: a comment on an issue, else a new bug report,
    unassigned. `(None, None)` without a tracker. What a failed request of that kind had made goes along, so the
    tracker makes nothing twice and uploads only the files that are missing."""
    report, d, tracker = view.facts["report"], view.facts["diagnosis"], _pack(view).config["tracker"]
    files, made = list((view.facts.get("evidence") or {}).get("files") or []), view.facts.get("made") or {}
    along, key = ({"attachments": files} if files else {}), _target(view, d)[0]
    if key and _choice(view) == "comment":
        kind, payload = COMMENT, {"ticket": key, "text": f"{report['title']}\n\n{_words(view, report, True)}", **along}
    elif view.registry.effect_def(CREATE):
        row = {"ref": "bug", **{k: tracker[k] for k in ("project", "type", "team", "labels") if tracker.get(k)},
               **({"priority": _priority(view)} if _priority(view) else {}),
               "title": report["title"], "description": _words(view, report), "format": "markdown", **along}
        kind, payload = CREATE, {"tickets": [row]}
    else:
        return None, None
    return kind, {**payload, **(made["result"] if made.get("kind") == kind else {})}


def _made(view, kind, made) -> tuple:
    """`(facts, commands)` for what the tracker has now: the bug report and its link, or the comment."""
    if kind == COMMENT:
        url = made.get("comment")
        return ({"comment": url}, [SetLink(goal=view.id, name="comment", value=url, key=view.key("link"))]) if url else ({}, [])
    row = next(iter(made.get("created") or []), {})
    bug = {"key": row.get("ticket"), "url": row.get("url")}
    link = [SetLink(goal=view.id, name="bug_report", value=bug["url"], key=view.key("link"))] if bug["url"] else []
    return ({"bug": bug} if bug["key"] else {}), link


def _not_published(view, e, event) -> list:
    """The tracker refused the request: the owner is asked. What it had made by then is kept for the next request."""
    result = e.get("result") or {}
    made = result.get("result") if isinstance(result.get("result"), dict) else {}
    facts, link = _made(view, e["kind"], made)
    if e["kind"] == COMMENT:
        what = "the comment is posted, but not every file is attached" if facts else "the comment was not posted"
    else:
        what = f"{facts['bug']['key']} is created, but not every file is attached" if facts else "the bug report was not created"
    return link + _stuck(view, "publish", what, str(result.get("error") or "the tracker gave no reason")[:600], event, **facts,
                         **({"made": {"kind": e["kind"], "result": made}} if made else {}))


def publish(view, event, now):
    """One request, which waits for the owner's tap. Its state says what became of it, whichever event this is."""
    report, d = view.facts["report"], view.facts["diagnosis"]
    e, (kind, payload) = view.effect_by_key(view.key("jira")), _request(view)
    if not kind:
        return _go(view, "end.done", "the bug report stays a document", event,
                   progress=f"{report['title']}\nThe bug report is report.md. No tracker is connected, so nothing was created.")
    if not e:
        return [RequestEffect(goal=view.id, kind=kind, key=view.key("jira"), payload=payload)]
    result, said = e.get("result") or {}, kind == COMMENT
    if e["state"] == "declined":
        return _go(view, "card", "you declined the comment" if said else "you declined to create it", event,
                   card=_card(view, d, report, f"You declined it, so nothing was {'posted' if said else 'created'}."))
    if e["state"] == "failed":
        return _not_published(view, e, event)
    if e["state"] != "sent":
        return []
    if result.get("dry_run"):
        return _go(view, "end.done", "a dry run", event, progress=f"{report['title']}\nThe bug report is report.md. Nothing was "
                                                                  f"{'posted' if said else 'created'}: {kind} is not in [effects] live.")
    facts, link = _made(view, kind, result.get("result") or {})
    if said:
        ticket = (e.get("payload") or {}).get("ticket")
        return link + _go(view, "end.done", f"the comment is on {ticket}", event, made=None, **facts,
                          progress=f"The result is a comment on {ticket}: {report['title']}")
    bug = facts.get("bug") or {"key": None, "url": None}
    return link + _go(view, "end.done", f"{bug['key']} is created", event, made=None, bug=bug, progress=f"{bug['key']} is created: {report['title']}")


# --- at every step -----------------------------------------------------------------------------------

def look_after(view, now):
    """Before the step is looked at: a start that names no bug, the Stop button, the spend limit, the reminders."""
    return _no_start(view) or _stopped(view) or _over_limit(view) or _remind(view, now)


def _no_start(view) -> list:
    if view.step != "locate" or view.jobs:
        return []
    repo = view.inputs.get("repo")
    if not any(_text(view, k) for k, _ in SOURCES):
        why = "it needs a crash link, a tracker issue or a description"
    elif not _text(view, "release"):
        why = "it needs the release or the build the bug was met on"
    elif not _repo(view):
        why = f"there is no repo {repo!r} in [[pack.bug.repos]]"
    else:
        return []
    text = f"The investigation {view.goal.get('title')} did not start: {why}. Start it again with that."
    return [RequestEffect(goal=view.id, kind="telegram.send", key=f"{view.id}:no-start", payload={"kind": "problem", "goal": view.id, "text": text}),
            *_go(view, "end.dropped", why)]


def _stops(view) -> list:
    return [q for q in view.questions if (q.get("key") or "").startswith(f"{view.id}:stop:")]


def _stopped(view) -> list:
    """The Stop button under the message about a crash. It goes when the owner has said to create the bug report."""
    if any(q["state"] == "answered" and q.get("option") == "stop" for q in _stops(view)):
        return _go(view, "end.dropped", "you stopped it")
    return [WithdrawQuestion(question=q["id"], reason="you decided on the card", key=f"{view.id}:unstop:{q['id']}")
            for q in _stops(view) if q["state"] == "open" and view.step == "publish"]


def _over_limit(view) -> list:
    """Before an agent starts: at the spend limit the owner is asked. A job that runs is never cut."""
    step = _pack(view).config["spend_limit"]
    if not step or view.step not in AGENT or view.job_by_key(view.key("job")):
        return []
    limit, spent = max(step, view.facts.get("limit") or 0), sum(view.spent.values())
    if spent < limit:
        return []
    to = (spent // step + 1) * step
    text = (f"{view.goal.get('title')} has used ${spent:.2f} by the usage ledger, and its limit is ${limit:.2f}. No agent of it starts. "
            f"Raise the limit to ${to:.2f}, or stop the investigation?")
    return _go(view, "spend", f"it used ${spent:.2f} of ${limit:.2f}", wait={"to": view.step, "text": text, "limit": to})


def go_on(view, event, now):
    w = view.facts["wait"]
    return _go(view, w["to"], "you said to go on", event, wait=None, **({"limit": w["limit"]} if w.get("limit") else {}))


def _remind(view, now) -> list:
    """What waits for the owner is said again after each of the times in the config, once. Nothing is answered or dropped."""
    after, stops, out = [parse_duration(x) for x in _pack(view).config["remind_after"]], [q["id"] for q in _stops(view)], []
    for q in view.questions:
        if q["state"] != "open" or q.get("asked_of") != "you" or q["id"] in stops:
            continue
        waited = seconds_between(now, q["created"])
        n = sum(waited >= s for s in after)
        key = f"{view.id}:remind:{q['id']}:{n}"
        if n and not view.effect_by_key(key):
            text = q["text"] if len(q["text"]) <= 600 else re.sub(r"\s+\S*$", "", q["text"][:600]) + " ..."
            out.append(RequestEffect(goal=view.id, kind="telegram.send", key=key, payload={
                "kind": "result", "status": "progress", "title": "Reminder", "goal": view.id,
                "text": f"{view.goal.get('title')} still waits for you:\n{text}"}))
    return out
