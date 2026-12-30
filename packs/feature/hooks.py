"""What the feature workflow decides, from what its jobs report. Pure: a hook never reads a document.

A job reports with `roci result --data '<json>'` (`REPORTS` says the shape of each); `data(job)` is that
object. What outlives a job is in the goal's facts:

    commit       the commit of the default branch the scout read last
    unread       {where: [what the scout did not read]}
    differences  [{id: "D1", what, where, job, kind?, settled?, documents?, code?}] between documents and code
    assumptions  {step: [what was assumed there]}
    questions, round, round_cap    the round that is asked
    look, looked                   the question for one more look by the scout, and the steps that had theirs
    problem                        {step, text, jobs}: why a report was sent back, and how often
    compared                       true once the plan of this leg was compared with the code
    card                           the text of the approval
    tickets, phases                the ticket list (ticket rule: `ticket_problem`) and what comes later. A
                                   ticket that is in Jira has its key in `jira`; one whose pull request was
                                   ready has it in `pr`, and in `state` open, merged or closed
    parent       {key, level} or {key, why}: the Jira ticket to create under, as the scout found it
    parent_ask, under              why another one is asked for; the line on the card that says where they go
    turn         {since, has}: since when the feature waits to build in its repo, and whether it has its turn
    build        {ticket, at, n, branch, pr, failed, sent_back, findings, problem, file?, goal_key?}: the ticket at
                 hand, the step a retry goes to, and what came of it so far. `n` counts its pull requests
    pr           {url, state}: the newest pull request, as the core folds what happens to it
    progress     one line for the board: which ticket the feature is on
    stuck        the text of the question after two failures
"""

import re

from roci.model import (GOAL_FINAL, Advance, CreateGoal, RequestEffect, SetFact, SetGoalState, SetLink, goal_docs_namespace,
                        validate_question)

ROLE = {"scout": "scout", "look": "scout", "compare": "scout", "parent-read": "scout",
        "grill": "griller", "plan": "planner", "write": "writer", "build": "dev", "review": "reviewer"}
KINDS = ("already built", "built differently", "no longer possible")
MINUTES = 30            # a ticket is one pull request a person reviews in about this time
SENT_BACK_MAX = 2       # a report that is still wrong after that goes to the manager
LIST_MAX = 12           # lines of one list on a card
SOURCES = (("figma", "Figma"), ("slack", "Slack thread"), ("notion", "Notion page"), ("links", "Link"))
APPROVALS = ("approve-tickets", "approve-jira", "approve-publish")     # the second approval: without Jira, with it, only with it
CREATE, UPDATE = "jira.create", "jira.update"
PULL = re.compile(r"https://\S+?/pull/\d+")
BUILDER_FIELDS = ("id", "jira", "title", "repo", "repo_path", "branch", "file", "feature")
FAILED_MAX = 2          # so many failures of one ticket, and the owner is asked
KEY = re.compile(r"[A-Z][A-Z0-9_]+-[1-9]\d*")
LEVELS = {"epic": 1, "story": 0, "task": 0, "bug": 0, "subtask": -1, "sub-task": -1}      # Jira's hierarchyLevel, by name

TASKS = {
    "scout": "Read every source below and the parts of the repo the feature touches. Then write report.md: what each source "
             "says, those parts of the repo with their files, where a source and the code say different things or the code "
             "already does what a source asks for, and what you could not or did not read. If report.md exists, bring it up to date.",
    "look": "Read report.md first (`roci doc get report.md`). Then answer the one question below from the repo and the "
            "sources, and nothing else. Add the answer to report.md under its own heading, and keep the rest of it.",
    "compare": "Read plan.md and report.md first (`roci doc get plan.md`). Then compare the plan with the repo: list each thing "
               "the plan wants that the code already does, does in another way, or no longer allows. Leave out the "
               "differences that are known already. Read no sources. Add what you found to report.md.",
    "parent-read": "Open the Jira ticket that the question names and report what kind of issue it is, or under `failed` why you "
                   "could not. Read nothing else, and leave report.md as it is.",
}
_SCOUTED = '"not_read": ["<what you did not read, and why>"], "differences": [{"what": "<one line>", "where": "<file:line>"}]'
_SORTED = ('"sorted": [{"id": "D1", "kind": "already built" | "no longer possible", "settled": "<how the plan deals with it>"}, '
           '{"id": "D2", "kind": "built differently", "documents": "<what they say>", "code": "<what it does>"}]')
_COMMON = '"assumptions": ["<what you took as given>"], "scout": "<a question for the scout, only if you need one more look>"'
_JIRA = '"jira": {"type": "<the issue type of the Jira ticket>", "level": <its hierarchyLevel: 1 for an epic, 0 for a story or task, -1 for a subtask>}'
REPORTS = {
    "scout": '{"commit": "<the commit>", "read": ["<source>"], "failed": [{"source": "<link>", "kind": "jira" | "figma" | "slack" | '
             '"notion" | "link", "why": "<why>"}], ' + _JIRA + ", " + _SCOUTED + "}",
    "look": '{"commit": "<the commit>", "not_read": ["<what you did not read, and why>"]}',
    "parent-read": "{" + _JIRA + ', "failed": [{"source": "<the ticket>", "kind": "jira", "why": "<why>"}]}',
    "compare": '{"commit": "<the commit>", ' + _SCOUTED + "}",
    "grill": '{"questions": [{"id": "<short-id>", "text": "<the question>", "options": [{"id": "A", "label": "<answer>", '
             '"recommended": true}, {"id": "B", "label": "<answer>"}], "allow_text": true}], ' + _SORTED + ", " + _COMMON + "}",
    "plan": "{" + _SORTED + ", " + _COMMON + "}",
    "write": '{"tickets": [{"id": "01", "title": "<title>", "minutes": <minutes to review it>, "blocked_by": ["<id>"], '
             '"covers": ["<D-number it does work for>"]}], "phases": [{"title": "<title>", "what": "<one line>"}], ' + _COMMON + "}",
    "build": '{"pull_request": "<the address of the draft pull request>"}',
    "review": '{"passed": true | false, "findings": ["<what has to change, with its file and line>"]}',
}


# --- config ---------------------------------------------------------------------------------

def check_config(config) -> list:
    """`[settings] check`: what is wrong with the config, each line starting with its key."""
    out = [f"{k}: must be a whole number of at least 1" for k in ("ticket_cap", "round_cap")
           if type(config.get(k)) is not int or config[k] < 1]
    out += [f"{k}: must be a list of names" for k in ("skills", "source_tools")
            if not isinstance(config.get(k), list) or not all(isinstance(x, str) and x for x in config[k])]
    if not isinstance(config.get("browser_tool"), str):
        out.append("browser_tool: must be the name of a tool")
    out += [f"{k}: must be true or false" for k in ("user_settings", "builder_reads_jira", "watch_pull_requests")
            if not isinstance(config.get(k), bool)]
    if not isinstance(config.get("ready_marker"), str):
        out.append("ready_marker: must be text")
    if not isinstance(config.get("subtask_type"), str) or not config["subtask_type"].strip():
        out.append("subtask_type: must be the name of an issue type")
    out += _check_builder(config.get("builder"))
    repos, seen = config.get("repos"), set()
    if not isinstance(repos, list):
        return out + ["repos: must be a list of tables"]
    for i, r in enumerate(repos):
        if not isinstance(r, dict):
            out.append(f"repos[{i}]: must be a table with a name and a path")
            continue
        for k in ("name", "path"):
            if not isinstance(r.get(k), str) or not r[k]:
                out.append(f"repos[{i}].{k}: is required")
        for k in ("branch", "check"):
            if k in r and (not isinstance(r[k], str) or not r[k]):
                out.append(f"repos[{i}].{k}: must be text")
        if r.get("name") in seen:
            out.append(f"repos[{i}].name: {r['name']!r} is there twice")
        seen.add(r.get("name"))
    return out


def _check_builder(b) -> list:
    if not isinstance(b, dict):
        return ["builder: must be a table with a kind and its inputs"]
    out = [f"builder.{k}: is no key of it (there is: kind, inputs)" for k in b if k not in ("kind", "inputs")]
    if b and (not isinstance(b.get("kind"), str) or not b["kind"]):
        out.append("builder.kind: must be a goal kind")
    inputs = b.get("inputs", {})
    if not isinstance(inputs, dict):
        return out + ["builder.inputs: must be a table"]
    for name, v in inputs.items():
        bad = [x for x in re.findall(r"\{(\w+)\}", v) if x not in BUILDER_FIELDS] if isinstance(v, str) else []
        out += [f"builder.inputs.{name}: there is no {{{x}}} (there is: {', '.join(BUILDER_FIELDS)})" for x in bad]
    return out


def _pack(view):
    return view.registry.pack("feature")


def _repo(view) -> dict:
    repos, name = _pack(view).config["repos"], view.inputs.get("repo")
    if not name and len(repos) == 1:
        return repos[0]
    for r in repos:
        if r["name"] == name:
            return r
    raise ValueError(f"no repo {name!r} in [[pack.feature.repos]] (there is: {', '.join(r['name'] for r in repos) or 'none'})")


# --- what the owner said ----------------------------------------------------------------------

def _asked(view, *steps) -> list:
    """The goal's questions of these steps, oldest first, as `(step, question)`."""
    rows = [((q.get("key") or "").split(":"), q) for q in view.questions]
    return [(k[1], q) for k, q in rows if len(k) > 2 and k[0] == view.id and k[1] in steps]


def _words(q) -> str:
    """The owner's words in answer to a question; empty when they picked an option."""
    if q.get("answers"):
        return str((q["answers"].get("change") or {}).get("text") or "").strip()
    return str(q.get("answer") or "").strip() if q.get("state") == "answered" and not q.get("option") else ""


def _change(view) -> str:
    """What the owner wants changed in the document this step writes; empty once it was approved."""
    steps = (*APPROVALS, "tickets-words") if view.step == "write" else ("approve-plan", "plan-words")
    rows = _asked(view, *steps)
    return _words(rows[-1][1]) if rows else ""


def _decided(view) -> str:
    """Every question of the rounds with its answer, and every change the owner asked for, oldest first."""
    out = []
    for step, q in _asked(view, "round", "approve-plan", "plan-words", *APPROVALS, "tickets-words"):
        if step == "round":
            out += [f"{p['text']} -> {(q['answers'].get(p['id']) or {}).get('text')}"
                    for p in q.get("questions") or [] if q.get("answers")]
        elif _words(q):
            out.append(f"The owner asked for a change: {_words(q)}")
    return "\n".join(out)


def _rounds(view) -> int:
    """Rounds asked for this plan: a change the owner asks for at its approval starts a new count."""
    n = 0
    for step, _ in _asked(view, "round", "approve-plan"):
        n = n + 1 if step == "round" else 0
    return n


# --- facts as text ----------------------------------------------------------------------------

def _lines(items, more="report.md") -> str:
    items = [" ".join(str(x).split())[:300] for x in items]
    left = len(items) - LIST_MAX
    return "\n".join([f"- {x}" for x in items[:LIST_MAX]] + ([f"- and {left} more, in {more}"] if left > 0 else []))


def _flat(groups) -> list:
    return list(dict.fromkeys(x for xs in (groups or {}).values() for x in xs))


def _settled(view, d) -> str:
    """How a difference was settled. Built differently: by the owner's answer, never by a job."""
    if d.get("kind") != "built differently":
        return d.get("settled") or ""
    for _, q in _asked(view, "round"):
        a = (q.get("answers") or {}).get(d["id"])
        if a:
            return {"code": "The code is right.", "documents": "The documents are right."}.get(
                a.get("option"), f"The owner said: {a.get('text')}")
    return "Not asked, the rounds were used up: the code is taken as right."


def _card(view, head, facts) -> str:
    """The text of an approval: `head`, what the code and the documents differ in, what was not read, what was assumed."""
    facts = {**view.facts, **facts}
    diffs = [f"{d['what']}: {d.get('kind')}. {_settled(view, d)}" for d in facts.get("differences") or []]
    unread, assumed = _flat(facts.get("unread")), _flat(facts.get("assumptions"))
    return "\n".join([head,
                      "Documents and code:\n" + _lines(diffs) if diffs else "Documents and code: no differences found.",
                      "Not read:\n" + _lines(unread) if unread else "Not read: nothing was left out.",
                      *(["Assumed:\n" + _lines(assumed, "plan.md")] if assumed else [])])


# --- the jobs -----------------------------------------------------------------------------------

def route(view):
    """The worker of the step's role (`[pack.feature.workers]`, else the pack's own)."""
    role = ROLE.get(view.step)
    return _pack(view).roles[role] if role else (view.last_job() or {}).get("worker")


def job_inputs(view) -> dict:
    c, repo, inp, f, step = _pack(view).config, _repo(view), view.inputs, view.facts, view.step
    problem = f.get("problem") or {}
    if c["builder_reads_jira"] and not view.registry.effect_def(CREATE):
        raise ValueError("builder_reads_jira = true needs the Jira pack in [packs] paths")
    if c["builder"] and c["builder"]["kind"] not in view.registry.kinds:
        raise ValueError(f"[pack.feature.builder] kind = {c['builder']['kind']!r}: no loaded pack has that goal kind")
    if ROLE[step] in ("dev", "reviewer"):
        return _build_inputs(view, repo)
    out = {"role": ROLE[step], "task": {"scout": "read"}.get(step, step), "title": view.goal.get("title") or "",
           "docs": goal_docs_namespace(view.goal), "notes": inp.get("notes") or "none", "report_as": REPORTS[step],
           "repo": repo["name"], "repo_path": repo["path"], "branch": repo.get("branch") or "main",
           "differences": "\n".join(
               f"{d['id']} ({d.get('kind') or 'not sorted yet'}): {d['what']} [{d['where']}]"
               + (f" {_settled(view, d)}" if d.get("kind") else "") for d in f.get("differences") or []) or "none",
           "unread": _lines(_flat(f.get("unread"))) or "nothing was left out"}
    if ROLE[step] == "scout":
        lists = {k: v if isinstance(v, list) else [v] for k, v in ((k, inp.get(k) or []) for k, _ in SOURCES)}
        rows = [f"Jira ticket: {inp['jira']}"] if inp.get("jira") else []
        rows += [f"{label}: {u}" for k, label in SOURCES for u in lists[k]]
        if step == "parent-read":
            asked = _jira_words(view)
            return {**out, "task_text": TASKS[step], "question": asked, "sources": f"- Jira ticket: {asked}", "given": "", "links": [],
                    "figma": False, "browser_tool": "", "source_tools": c["source_tools"], "user_settings": c["user_settings"]}
        given = [_words(q) for _, q in _asked(view, "figma") if _words(q)]
        return {**out, "task_text": TASKS[step], "question": (f.get("look") or {}).get("question") or "none",
                "sources": "\n".join(f"- {r}" for r in rows) or "none: there are only the notes and the repo",
                "given": "\n".join(given), "links": lists["links"], "figma": bool(lists["figma"]),
                "browser_tool": c["browser_tool"], "source_tools": c["source_tools"], "user_settings": c["user_settings"]}
    skills = ", ".join(c["skills"])
    out.update({"decided": _decided(view) or "nothing yet", "change": _change(view),
                "problem": problem.get("text") if problem.get("step") == step else "",
                "assumptions": _lines(_flat(f.get("assumptions"))) or "none",
                "may_ask_scout": "no" if step in (f.get("looked") or []) else "yes", "skills": c["skills"],
                "skills_text": f"If they are installed, use these skills for the work: {skills}." if skills else ""})
    if step == "grill":
        out["rounds_left"] = str(max(0, c["round_cap"] - _rounds(view)))
    if step == "write":
        out.update(cap=str(c["ticket_cap"]), ticket_template=_pack(view).files["ticket_template"])
    return {k: "" if v is None else v for k, v in out.items()}


# --- what follows a job --------------------------------------------------------------------------

def _data(job) -> dict:
    for o in (job.get("result") or {}).get("outputs") or []:
        if isinstance(o, dict) and isinstance(o.get("data"), dict):
            return o["data"]
    return {}


def _texts(v) -> list:
    return [x.strip() for x in v if isinstance(x, str) and x.strip()] if isinstance(v, list) else []


def _dicts(v) -> list:
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def _go(view, to, why, event=None, **facts) -> list:
    """Record the facts that changed, then go to a step. `event`: in a wait step, whose hook may note the same
    fact more than once in one visit."""
    at = f":{event.seq}" if event else ""
    out = [SetFact(goal=view.id, name=k, value=v, key=view.key(f"fact:{k}{at}")) for k, v in facts.items() if view.facts.get(k) != v]
    return out + ([Advance(goal=view.id, to=to, reason=why, key=view.key("goto"))] if to else [])


def _over(job) -> bool:
    """The job reported (a failed or lost one goes where the workflow file says)."""
    return job["state"] == "done" or (job["state"] == "cleaned" and bool(job.get("result")))


def _send_back(view, job, problem, **facts) -> list:
    """Give the job its report back with what is wrong; one that stays wrong is for the manager."""
    old = view.facts.get("problem") or {}
    step = job["step"]        # not the goal's: a job the manager retried reports while the goal is there
    jobs = [j for j in (old.get("jobs") or [] if old.get("step") == step else []) if j != job["id"]]
    if len(jobs) >= SENT_BACK_MAX:
        return _go(view, "manager", f"the report of {job['id']} is not right after {SENT_BACK_MAX} tries: {problem}", problem=None)
    return _go(view, step, f"sent back: {problem}", problem={"step": step, "text": problem, "jobs": jobs + [job["id"]]}, **facts)


def _found(view, job, data, where) -> dict:
    """The facts a scout's report gives: the commit, what was not read, the differences it lists."""
    unread = [f"{x.get('source')}: {x.get('why')}" for x in _dicts(data.get("failed"))] + _texts(data.get("not_read"))
    kept = [d for d in view.facts.get("differences") or [] if d["job"] != job["id"]]
    known = {d["what"] for d in kept}
    new = [d for d in _dicts(data.get("differences")) if isinstance(d.get("what"), str) and d["what"].strip() not in known | {""}]
    return {"commit": data.get("commit") or view.facts.get("commit"),
            "unread": {**(view.facts.get("unread") or {}), where: unread},
            "differences": kept + [{"id": f"D{len(kept) + i}", "what": d["what"].strip(), "where": str(d.get("where") or "no place given"),
                                    "job": job["id"]} for i, d in enumerate(new, 1)]}


def after_scout(view, job, now):
    if not _over(job):
        return []
    data = _data(job)
    figma = [f"{x.get('source')}: {x.get('why')}" for x in _dicts(data.get("failed")) if x.get("kind") == "figma"]
    facts = _found(view, job, data, "scout")
    if view.inputs.get("jira"):
        facts["parent"] = _jira_ticket(view, job)
    if figma:
        return _go(view, "figma", "Figma could not be read", figma=_lines(figma), **facts)
    return _go(view, None, "", **facts)


def after_look(view, job, now):
    """Back to the job that asked, whatever came of it: without the fact it goes on with an assumption."""
    look = view.facts.get("look") or {}
    if not look.get("step"):
        return []
    facts = _found(view, job, {k: v for k, v in _data(job).items() if k != "differences"}, f"look:{look['step']}")
    if not _over(job):
        facts["unread"][f"look:{look['step']}"] = [f"The scout could not look this up: {look['question']}"]
    return _go(view, look["step"], "the scout looked", **facts)


def after_compare(view, job, now):
    facts = {**_found(view, job, _data(job), "compare"), "compared": True}
    if not _over(job):
        facts["unread"]["compare"] = ["The plan was not compared with the code: the job that does it failed"]
    if any(not d.get("kind") for d in facts["differences"]):
        return _go(view, "plan", "the plan and the code differ", **facts)
    questions = _to_ask(view, facts["differences"])
    if questions and _rounds(view) < _pack(view).config["round_cap"]:
        return _round(view, questions, facts)
    return _go(view, None, "", **facts, card=_card(view, view.facts.get("plan_head") or "", facts))


def _decide(view, job) -> tuple:
    """What every decider's report may hold: `(commands, facts, problem)`. Commands: it asked for one more look."""
    data, step = _data(job), job["step"]
    assumed, ask = _texts(data.get("assumptions")), data.get("scout")
    looked = view.facts.get("looked") or []
    if isinstance(ask, str) and ask.strip():
        ask = " ".join(ask.split())
        if step not in looked:
            return _go(view, "look", "one more look by the scout", look={"step": step, "question": ask}, looked=looked + [step]), {}, ""
        assumed.append(f"Not looked up: {ask}")
    diffs, problem = [dict(d) for d in view.facts.get("differences") or []], ""
    for s in _dicts(data.get("sorted")):
        d = next((d for d in diffs if d["id"] == s.get("id")), None)
        need = ("documents", "code") if s.get("kind") == "built differently" else ("settled",)
        if d is None:
            problem = f"There is no difference {s.get('id')!r}."
        elif s.get("kind") not in KINDS:
            problem = f"{d['id']}: the kind must be one of {', '.join(KINDS)}."
        elif not all(isinstance(s.get(k), str) and s[k].strip() for k in need):
            problem = f"{d['id']} is {s['kind']}, and then it needs {' and '.join(need)}."
        else:
            d.update(kind=s["kind"], **{k: s[k].strip() for k in need})
    return [], {"differences": diffs, "assumptions": {**(view.facts.get("assumptions") or {}), step: assumed}}, problem


def _to_ask(view, diffs) -> list:
    """The differences only the owner can settle and was not asked about, as questions."""
    asked = {p["id"] for _, q in _asked(view, "round") for p in q.get("questions") or []}
    return [{"id": d["id"],
             "text": f"The documents say: {d['documents'].rstrip('.')}. The code does: {d['code'].rstrip('.')} ({d['where']}). Which is right?",
             "options": [{"id": "code", "label": "The code is right", "recommended": True},
                         {"id": "documents", "label": "The documents are right"}], "allow_text": True}
            for d in diffs if d.get("kind") == "built differently" and d["id"] not in asked]


def _round(view, questions, facts) -> list:
    return _go(view, "round", "there are questions", questions=questions, round=_rounds(view) + 1,
               round_cap=_pack(view).config["round_cap"], problem=None, **facts)


def after_grill(view, job, now):
    if not _over(job):
        return []
    look, facts, problem = _decide(view, job)
    if look:
        return look
    own = _data(job).get("questions") or []
    if not problem and own:
        errs = validate_question({"text": "Round", "questions": own})
        errs += [f"question {q['id']!r}: ids like D1 belong to the differences" for q in _dicts(own)
                 if re.fullmatch(r"D\d+", str(q.get("id")))]
        problem = "The questions are not right: " + "; ".join(errs) if errs else ""
    if problem:
        return _send_back(view, job, problem)
    questions = _to_ask(view, facts["differences"]) + own
    if questions and _rounds(view) < _pack(view).config["round_cap"]:
        return _round(view, questions, facts)
    facts["assumptions"]["grill"] += [f"Not asked, the rounds were used up: {q['text']}" for q in own]
    return _go(view, None, "", problem=None, compared=False, **facts)


def round_questions(view) -> list:
    return view.facts.get("questions") or []


def after_plan(view, job, now):
    if not _over(job):
        return []
    look, facts, problem = _decide(view, job)
    if look:
        return look
    left = [d["id"] for d in facts["differences"] if not d.get("kind")]
    if left and not problem:
        problem = f"These differences are not sorted: {', '.join(left)}."
    if problem:
        return _send_back(view, job, problem, differences=facts["differences"])
    summary = " ".join(str((job.get("result") or {}).get("summary") or "").split())
    facts["plan_head"] = f"The plan for {view.goal.get('title')} is written (plan.md): {summary}"
    if not view.facts.get("compared"):
        return _go(view, None, "", problem=None, **facts)
    questions = _to_ask(view, facts["differences"])
    if questions and _rounds(view) < _pack(view).config["round_cap"]:
        return _round(view, questions, facts)
    return _go(view, "approve-plan", "the plan is ready", problem=None, card=_card(view, facts["plan_head"], facts), **facts)


def ticket_problem(view, tickets, cap: int) -> str:
    """The ticket rule: at most `cap` tickets, each one pull request that is reviewed in about 30 minutes, built
    in the order of the list, and none for work the code already has. Empty when the list keeps it."""
    if not tickets:
        return "The report has no tickets."
    if len(tickets) > cap:
        return f"{len(tickets)} tickets, and at most {cap} are allowed. Put what does not fit into later phases."
    none_needed = {d["id"]: d["kind"] for d in view.facts.get("differences") or []
                   if d.get("kind") in ("already built", "no longer possible")
                   or (d.get("kind") == "built differently" and "code is" in _settled(view, d))}
    seen = []
    for t in tickets:
        tid, blocked, m = t.get("id"), t.get("blocked_by") or [], t.get("minutes")
        if not isinstance(tid, str) or not tid.strip() or not isinstance(t.get("title"), str) or not t["title"].strip():
            return "Every ticket needs an id and a title."
        if tid in seen:
            return f"Ticket {tid} is there twice."
        if type(m) not in (int, float) or m <= 0:
            return f"Ticket {tid} needs minutes: how long a person takes to review its pull request."
        if m > MINUTES:
            return f"Ticket {tid} takes {m} minutes to review, and about {MINUTES} is the most. Cut it differently."
        bad = [b for b in blocked if b not in seen] if isinstance(blocked, list) else [blocked]
        if bad:
            return f"Ticket {tid} is blocked by {', '.join(map(str, bad))}, which does not come before it in the list."
        for c in t.get("covers") or []:
            if c in none_needed:
                return f"Ticket {tid} does work for {c}, and that needs none: {none_needed[c]}."
        seen.append(tid)
    return ""


def after_write(view, job, now):
    if not _over(job):
        return []
    look, facts, problem = _decide(view, job)
    if look:
        return look
    data = _data(job)
    keep = ("id", "title", "minutes", "blocked_by", "covers")
    tickets = [{k: t[k] for k in keep if k in t} for t in _dicts(data.get("tickets"))]
    there = {(t["id"], t["title"]): t["jira"] for t in view.facts.get("tickets") or [] if t.get("jira")}
    phases = [{k: str(p.get(k) or "") for k in ("title", "what")} for p in _dicts(data.get("phases"))]
    problem = problem or ticket_problem(view, tickets, _pack(view).config["ticket_cap"])
    if problem:
        return _send_back(view, job, problem)
    rows = [f"{t['id']} {t['title']}" + (f" (after {', '.join(t['blocked_by'])})" if t.get("blocked_by") else "") for t in tickets]
    head = f"{len(tickets)} ticket{'' if len(tickets) == 1 else 's'} for {view.goal.get('title')}:\n" + "\n".join(rows)
    if phases:
        head += "\nLater phases:\n" + _lines([f"{p['title']}: {p['what']}" for p in phases], "spec.md")
    tickets = [{**t, **({"jira": there[t["id"], t["title"]]} if (t["id"], t["title"]) in there else {})} for t in tickets]
    to, more = _approval(view, view.facts.get("parent") or {})
    return _go(view, to, "the tickets are written", problem=None, tickets=tickets, phases=phases,
               card=_card(view, head, facts), **facts, **more)


# --- the tickets in Jira --------------------------------------------------------------------------

def _jira_words(view) -> str:
    """The Jira ticket to create under, as the owner gave it: on the form, or in the newest answer to the
    question for another one. Empty when they said to go on without."""
    rows = _asked(view, "parent", "parent-needed")
    if not rows:
        return str(view.inputs.get("jira") or "").strip()
    return _words(rows[-1][1])


def _jira_key(words) -> str:
    m = KEY.search(words) or KEY.search(words.upper())
    return m[0] if m else ""


def _jira_ticket(view, job) -> dict:
    """The fact `parent`, from what the scout reported of the ticket."""
    data, key = _data(job), _jira_key(_jira_words(view))
    d = data.get("jira") if isinstance(data.get("jira"), dict) else {}
    level = d.get("level") if type(d.get("level")) is int else LEVELS.get(str(d.get("type")).lower())
    if level is not None:
        return {"key": key, "level": level}
    why = [str(x.get("why")) for x in _dicts(data.get("failed")) if x.get("kind") == "jira"]
    return {"key": key, "why": why[0] if why else "the scout did not say what kind of issue it is"}


def _approval(view, parent) -> tuple:
    """`(the step of the second approval, its facts)`; or the question for a ticket the new ones can go under."""
    words, only = _jira_words(view), _pack(view).config["builder_reads_jira"]
    if not view.registry.effect_def(CREATE) or not (words or only):
        return "approve-tickets", {}
    key, level = _jira_key(words), parent.get("level")
    if not words:
        why = "The builder reads its tickets from Jira, and this feature has no Jira ticket."
    elif not key:
        why = f"{words[:80]!r} names no Jira ticket."
    elif parent.get("key") != key or level is None:
        why = f"{key} could not be read: {parent.get('why') or 'the scout did not look at it'}."
    elif level < 0:
        why = f"{key} is itself a subtask, so nothing can be created under it."
    elif level > 1:
        why = f"{key} is above an epic, so no ticket can be created right under it."
    else:
        kind = "child issues" if level else "subtasks"
        return "approve-publish" if only else "approve-jira", {"under": f"In Jira they go under {key}, as {kind}."}
    return "parent-needed" if only else "parent", {"parent_ask": why}


def after_parent(view, job, now):
    parent = _jira_ticket(view, job) if _over(job) else {"key": _jira_key(_jira_words(view)), "why": "the job that looks failed"}
    to, more = _approval(view, parent)
    return _go(view, to, "the scout looked at the Jira ticket", parent=parent, **more)


def files_inputs(view) -> dict:
    b, tickets = view.facts.get("build") or {}, view.facts.get("tickets") or []
    if view.step == "ready":
        return {"task": "ready", "pull_request": b["pr"], "work_branch": b["branch"]}
    if view.step == "hand":
        tickets = [_ticket(view, b)]
    return {"task": view.step, "tickets": [{k: t[k] for k in ("id", "title", "jira") if k in t} for t in tickets]}


def _jira_text(text, ticket, titles, marker) -> str:
    """The text of an issue: the ticket's file, without the ready marker, and with what blocks it named."""
    if marker.strip():
        lines = []
        for line in text.split("\n"):
            left = re.sub(re.escape(marker.strip()), "", line, flags=re.I)
            if left == line or left.strip():
                lines.append(line if left == line else left.rstrip())
        text = "\n".join(lines)
    named = " ".join(ln for ln in text.split("\n") if "blocked by" in ln.lower())
    unnamed = [b for b in ticket.get("blocked_by") or [] if not re.search(rf"(?<!\w){re.escape(b)}(?!\w)", named)]
    return text + (f"\nBlocked by: {', '.join(titles[b] for b in unnamed)}\n" if unnamed else "")


def after_texts(view, job, now):
    """One request for every ticket that is not in Jira yet. After a failed one, the effect first looks whether
    an issue it is not sure of is there."""
    if not _over(job):
        return []
    f, c, texts = view.facts, _pack(view).config, _data(job).get("texts") or {}
    titles = {t["id"]: " ".join(f"{t['id']}: {t['title']}".split())[:255] for t in f["tickets"]}
    parent = f["parent"]
    rows = [{"ref": t["id"], "project": parent["key"].rpartition("-")[0], "parent": parent["key"], "title": titles[t["id"]],
             "description": _jira_text(texts[t["id"]], t, titles, c["ready_marker"]), "format": "markdown",
             **({} if parent["level"] else {"type": c["subtask_type"]})} for t in f["tickets"] if not t.get("jira")]
    if not rows:
        return _go(view, "keys", "all tickets are in Jira already")
    again = any(e["kind"] == CREATE and e["state"] == "failed" for e in view.effects)
    return [RequestEffect(goal=view.id, kind=CREATE, key=view.key("jira"),
                          payload={"tickets": rows, **({"find_existing": True} if again else {})})]


def after_jira(view, event, now):
    """What became of the newest request: its state says it, whichever effect of the goal the event is about."""
    mine = [e for e in view.effects if e["kind"] == CREATE]
    if not mine or mine[-1]["state"] not in ("sent", "declined", "failed"):
        return []
    e, only = mine[-1], _pack(view).config["builder_reads_jira"]
    result = e.get("result") or {}
    made = {c.get("ref"): c.get("ticket") for c in _dicts((result.get("result") or {}).get("created"))}
    tickets = [{**t, "jira": made[t["id"]]} if made.get(t["id"]) else t for t in view.facts["tickets"]]
    if e["state"] == "failed":
        return _go(view, "end.parked", f"the tickets were not all created in Jira: {str(result.get('error'))[:400]}", tickets=tickets)
    if e["state"] == "declined":
        return _go(view, "approve-publish" if only else "turn", "you declined to create the tickets in Jira")
    if result.get("dry_run"):
        return _go(view, "end.parked" if only else "turn",
                   f"nothing was created in Jira: {CREATE} is not in [effects] live")
    return _go(view, "keys", "the tickets are in Jira", tickets=tickets)


# --- building: one ticket at a time, one feature at a time in a repo ----------------------------------

def turn_links(view) -> list:
    """`peers`: while it waits for its turn, the features of the same repo (they carry its name as a link)."""
    return [_repo(view)["name"]] if view.step == "turn" else []


def take_turn(view, event, now):
    """One feature builds in a repo. One that has its turn keeps it to its end, also while it is parked; then
    the feature that has waited longest goes on."""
    mine, repo = view.facts.get("turn") or {}, _repo(view)["name"]
    since = mine.get("since") or now
    link = [] if view.links.get("repo") == repo else [SetLink(goal=view.id, name="repo", value=repo, key=view.key("link:repo"))]

    def order(gid, turn):
        return turn["since"], int(gid.partition("-")[2])
    others = [(p, p["facts"]["turn"]) for p in view.peers if p["workflow"] == view.goal["workflow"] and p["state"] not in GOAL_FINAL
              and (p.get("facts") or {}).get("turn") and (p.get("links") or {}).get("repo") == repo]
    if not mine.get("has"):
        first = [p for p, t in others if t["has"]]
        ahead = first or [p for p, t in sorted(others, key=lambda x: order(x[0]["id"], x[1]))
                          if p["step"] == "turn" and p["state"] == "open" and order(p["id"], t) < order(view.id, {"since": since})]
        if ahead:
            text = f"Waits for its turn: {ahead[0]['id']} ({ahead[0].get('title')}) {'builds' if first else 'is next'} in {repo}."
            return link + _go(view, None, "", event, turn={"since": since, "has": False}, progress=text)
    return link + _next(view, event, "it has its turn", turn={"since": since, "has": True})


def _ticket(view, b) -> dict:
    return next(t for t in view.facts["tickets"] if t["id"] == b["ticket"])


def _place(view, b) -> str:
    ids = [t["id"] for t in view.facts["tickets"]]
    return f"Ticket {ids.index(b['ticket']) + 1} of {len(ids)}: {_ticket(view, b)['title']}"


def _slug(text) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower())[:40].strip("-")


def _pr_title(t) -> str:
    return f"{t['jira']}: {t['title']}" if t.get("jira") else t["title"]


def _next(view, event, why, **facts) -> list:
    """Go on with the first ticket that is not merged: a new one from its start, one that was tried before
    where it stopped, with two tries again."""
    pull, b, outside = view.facts.get("pr") or {}, view.facts.get("build") or {}, bool(_pack(view).config["builder"])
    tickets = [{**t, "state": "merged"} if t.get("pr") and (t["pr"], "merged") == (pull.get("url"), pull.get("state")) else t
               for t in view.facts["tickets"]]
    t = next((t for t in tickets if t.get("state") != "merged"), None)
    if not t:
        done = f"all {len(tickets)} tickets are merged" if len(tickets) > 1 else "its ticket is merged"
        return _go(view, "end.done", done, event, tickets=tickets, progress=done[0].upper() + done[1:] + ".", **facts)
    if b.get("ticket") != t["id"] or (b["at"] != "merge" and (b["at"] == "hand") != outside):
        b = {"ticket": t["id"], "at": "hand" if outside else "build", "n": 1, "pr": "", "findings": [], "problem": ""}
    name = "-".join(filter(None, map(_slug, (view.id.replace("-", ""), t["id"], t["title"]))))
    b = {**b, "failed": 0, "sent_back": 0, "branch": f"feature/{name}" + (f"-{b['n']}" if b["n"] > 1 else "")}
    facts = {"tickets": tickets, "progress": _place(view, b) + ".", **facts}
    child = view.child_by_key(b.get("goal_key")) if b["at"] == "hand" and b.get("goal_key") else None
    if child and child["state"] == "done" and _child_pull(child):
        return _deliver(view, b, _child_pull(child), event, **facts)
    if child and child["state"] not in (*GOAL_FINAL, "parked"):
        return _go(view, "outside", "its builder works again", event, build=b, **facts)
    drop = [SetGoalState(goal=child["id"], state="dropped", reason="the ticket is built again", key=view.key("drop"))
            ] if child and child["state"] == "parked" else []
    return drop + _go(view, b["at"], why, event, build=b, **facts)


def _build_inputs(view, repo) -> dict:
    """What the dev and the reviewer get: their ticket and where the work is. Never the sources."""
    b, step = view.facts["build"], view.step
    t = _ticket(view, b)
    return {"role": ROLE[step], "task": step, "title": view.goal.get("title") or "", "docs": goal_docs_namespace(view.goal),
            "report_as": REPORTS[step], "repo": repo["name"], "repo_path": repo["path"], "branch": repo.get("branch") or "main",
            "ticket": t["id"], "ticket_title": t["title"], "pr_title": _pr_title(t), "pull_request": b["pr"],
            "work_branch": b["branch"], "check": repo.get("check") or "", "findings": _lines(b["findings"], "the pull request"),
            "problem": b["problem"]}


def _why(view, job) -> str:
    """Why a job did not do its work: its own words, or how it was lost."""
    lost = [e.body.get("reason") for e in view.events if e.type == "job.lost" and e.job == job["id"]]
    return " ".join(str((job.get("result") or {}).get("summary") or (lost or [""])[-1] or f"the job is {job['state']}").split())[:600]


def _reported(job) -> bool:
    return _over(job) and (job.get("result") or {}).get("verdict") == "ok"


def _failed(view, why, **more) -> list:
    """The first failure of a ticket is tried again at the same step; the second asks the owner."""
    b = {**view.facts["build"], "problem": why, **more}
    b.update(at=view.step if view.step != "outside" else "hand", failed=b["failed"] + 1)
    if b["failed"] < FAILED_MAX:
        return _go(view, b["at"], f"tried again: {why}"[:300], build=b)
    return _stuck(view, b, why)


def _stuck(view, b, why, event=None, **facts) -> list:
    text = f"{_place(view, b)}, of {view.goal.get('title')}, is not built.\n{why}"
    if b["findings"]:
        text += f"\nThe review found:\n{_lines(b['findings'], 'the pull request')}"
    if b["pr"]:
        text += f"\nIts pull request: {b['pr']}"
    return _go(view, "stuck", f"ticket {b['ticket']} is not built: {why}"[:300], event, build=b, stuck=text, **facts)


def after_build(view, job, now):
    url = PULL.fullmatch(str(_data(job).get("pull_request") or "").strip().rstrip("/"))
    if not _reported(job) or not url:
        return _failed(view, "It reported no pull request." if _reported(job) else _why(view, job))
    return _go(view, "review", "the pull request is there", build={**view.facts["build"], "at": "review", "pr": url[0], "problem": ""})


def after_review(view, job, now):
    """A review passes the pull request, or sends it back once; after that the owner is asked."""
    b, data = view.facts["build"], _data(job)
    found = _texts(data.get("findings"))
    if not _reported(job):
        return _failed(view, _why(view, job))
    if data.get("passed") is True:
        return _go(view, "ready", "the review passed it", build={**b, "at": "ready", "findings": [], "problem": ""})
    if data.get("passed") is not False or not found:
        return _failed(view, "The review did not say whether the pull request passes, or not what has to change.")
    b = {**b, "at": "build", "findings": found, "problem": "", "sent_back": b["sent_back"] + 1}
    if b["sent_back"] > 1:
        return _stuck(view, b, "The review did not pass it a second time.")
    return _go(view, "build", "the review sent it back", build=b)


def after_ready(view, job, now):
    return _deliver(view, view.facts["build"], view.facts["build"]["pr"]) if _reported(job) else _failed(view, _why(view, job))


def _deliver(view, b, url, event=None, **facts) -> list:
    """The pull request is the owner's now: a card with its link, and the wait for its merge."""
    tickets = [{**t, "pr": url, "state": "open"} if t["id"] == b["ticket"] else t for t in facts.pop("tickets", view.facts["tickets"])]
    outside = bool(_pack(view).config["builder"])
    word = "is there. It is yours to mark ready and merge" if outside else "is ready for you to review and merge"
    return [SetLink(goal=view.id, name="pr", value=url, key=view.key("link:pr")),
            RequestEffect(goal=view.id, kind="telegram.send", key=view.key("told"), payload={
                "kind": "result", "text": f"{_place(view, b)}, of {view.goal.get('title')}: the pull request {word}.\n{url}",
                "links": [{"label": "Pull request", "url": url}]})] + _go(
        view, "merge", "the pull request waits for you", event,
        **{**facts, "tickets": tickets, "pr": {"url": url, "state": "open"}, "build": {**b, "at": "merge", "pr": url, "problem": ""},
           "progress": _place(view, b) + ". Its pull request waits for your merge."})


def after_pr(view, event, now):
    state, b = (view.facts.get("pr") or {}).get("state"), view.facts["build"]
    if state == "merged":
        return _next(view, event, "the pull request is merged")
    if state != "closed":
        return []
    why = f"The pull request {b['pr']} was closed without a merge."
    again = {"ticket": b["ticket"], "at": "hand" if _pack(view).config["builder"] else "build", "n": b["n"] + 1, "branch": b["branch"],
             "pr": "", "findings": [], "problem": why, "failed": 0, "sent_back": 0}
    return _stuck(view, again, why, event, tickets=[
        {**t, "state": "closed"} if t["id"] == b["ticket"] else t for t in view.facts["tickets"]])


def set_aside(view, event, now):
    """Skip and Change the plan have no flow yet: the feature is parked, and nothing of it is lost."""
    b, q = view.facts["build"], _asked(view, "stuck")[-1][1]
    what = "skip" if q.get("option") == "skip" else "change the plan at"
    return _go(view, "end.parked", f"you chose to {what} ticket {b['ticket']} ({_ticket(view, b)['title']}), and that is yours to do for "
               "now: resume the feature to try the ticket again, or drop it", event)


# --- a builder of the home: one goal of its kind per ticket ----------------------------------------------

def _child_pull(child) -> str:
    links = child.get("links") or {}
    for v in (links.get("pr"), *links.values()):
        m = PULL.fullmatch(str(v or "").strip().rstrip("/"))
        if m:
            return m[0]
    return ""


def after_hand(view, job, now):
    """The ticket's file was read. A builder that reads Jira first gets its ready marker there."""
    c, b, data = _pack(view).config, view.facts["build"], _data(job)
    t = _ticket(view, b)
    if not _reported(job):
        return _failed(view, _why(view, job))
    b = {**b, "problem": "", "file": (data.get("files") or {}).get(t["id"]) or ""}
    if not c["builder_reads_jira"]:
        return _start_builder(view, b)
    if not t.get("jira"):
        return _go(view, "end.parked", f"the builder reads its tickets from Jira, and ticket {t['id']} is not there")
    titles = {x["id"]: " ".join(f"{x['id']}: {x['title']}".split())[:255] for x in view.facts["tickets"]}
    payload = {"ticket": t["jira"], "assignee": "me"}
    if c["ready_marker"].strip():
        text = _jira_text(data["texts"][t["id"]], t, titles, c["ready_marker"])
        payload.update(description=f"{text}\n{c['ready_marker'].strip()}\n", format="markdown")
    return [RequestEffect(goal=view.id, kind=UPDATE, policy="auto", key=view.key("mark"), payload=payload)] + _go(
        view, "mark", "its Jira issue is marked first", build=b)


def after_mark(view, event, now):
    e = next((e for e in reversed(view.effects) if e["kind"] == UPDATE), None)
    if not e or e["state"] not in ("sent", "declined", "failed"):
        return []
    result = e.get("result") or {}
    if e["state"] != "sent" or result.get("dry_run"):
        why = f"{UPDATE} is not in [effects] live" if e["state"] == "sent" else str(result.get("error") or "it was declined")[:400]
        return _go(view, "end.parked", f"ticket {view.facts['build']['ticket']} was not marked for its builder in Jira: {why}", event)
    return _start_builder(view, view.facts["build"], event)


def _start_builder(view, b, event=None) -> list:
    c, repo, t = _pack(view).config["builder"], _repo(view), _ticket(view, b)
    known = {"id": t["id"], "jira": t.get("jira") or "", "title": t["title"], "repo": repo["name"], "repo_path": repo["path"],
             "branch": repo.get("branch") or "main", "file": b["file"], "feature": view.goal.get("title") or ""}
    inputs = {k: re.sub(r"\{(\w+)\}", lambda m: known[m[1]], v) if isinstance(v, str) else v for k, v in (c.get("inputs") or {}).items()}
    key = view.key("builder")
    return [CreateGoal(kind=c["kind"], title=_pr_title(t), parent=view.id, inputs=inputs, key=key)] + _go(
        view, "outside", f"a goal of the kind {c['kind']} builds it", event, build={**b, "goal_key": key})


def follow(view, event, now):
    """The builder's goal says how it goes: done with a pull request, or parked or dropped with its reason."""
    b = view.facts["build"]
    child = view.child_by_key(b["goal_key"])
    if not child or child["state"] not in (*GOAL_FINAL, "parked"):
        return []
    if child["state"] == "done":
        url = _child_pull(child)
        return _deliver(view, b, url, event) if url else _stuck(
            view, {**b, "at": "hand"}, f"Its builder {child['id']} is done, and there is no pull request.", event)
    said = event.body.get("reason") if event.type == "goal.state" and event.goal == child["id"] else ""
    return _stuck(view, {**b, "at": "hand"}, f"Its builder {child['id']} is {child['state']}: {said or 'its own page says why'}.", event)
