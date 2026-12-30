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
    build        {ticket, at, n, branch, pr, failed, sent_back, findings, problem, file?, goal_key?, happened?, seen?,
                 allowed?}: the ticket at hand, the step a retry goes to, and what came of it so far. `n` counts its pull
                 requests. `happened`: what the builder came back for; `seen`: the ids of all it came back for. `allowed`:
                 the builder runs the ticket may have, once the owner gave it more than the config does
    pr           {url, state, found?}: the newest pull request, as the core folds what happens to it. `found`: see adapters/pulls.py
    progress     one line for the board: which ticket the feature is on
    stuck        the text of the question after two failures
    plan_given, given    the owner's own documents: {docs: [plan | spec], gaps: [...], other: [...]}; `plan_given`: the
                 plan needs no approval, because the owner brought it or a feature before this one had it approved

A change request (the owner's words after the first approval, or a dev that cannot build its ticket):

    said         the owner's words that nobody has taken up yet
    busy         the key of the question whether the job that runs finishes before them
    write_words  the words the writer has now, before the second approval
    changes      a line for each change that was made, for the jobs after it; `before`: the same from an older goal
    requests     how many requests there were
    request      the one that is worked on: {n, texts, own, back, known, skip?, redo?, asked?, scan?}. `own`: those of the
                 texts that are the owner's words: only they name sources. `back`: the step a dropped one goes to.
                 `known`: the differences that were settled before. `redo`: the ticket that is built again
    change       what the replan job wants: {tickets, fixed, added, changed, dropped, gone, close, phases}. `tickets` has no
                 ticket that is merged or whose pull request is open: those are `fixed`
    change_card  the text of its approval
    named        the links and files of older requests that were read
    gone         Jira keys of dropped tickets that were not told yet. A ticket whose issue is older than its file: `behind`
    jira_work    {create?: effect key, asked?: {effect key: what}}: the requests to Jira this step waits for
    take_over    true until the documents of the older goal are here

Only in a feature that started with a core that has all of these (`watched`): one from before goes on as it did.

    watched      true: its pull requests bring the builder back, it has limits and reminders, and an end check
    over         {back, to, text}: the question at the spend limit, the step it stopped at, and the limit a yes gives
    limit        the spend limit after the owner raised it
    end          {unread, gaps, text}: the end check: what the scout did not read, the stories that are not met, the message
"""

import re

from roci.ids import parse_duration, seconds_between
from roci.model import (GOAL_FINAL, JOB_ACTIVE, Advance, Ask, CancelJob, CreateGoal, MessageGoal, RequestEffect, SetFact, SetGoalState,
                        SetLink, WithdrawQuestion, goal_docs_namespace, validate_question)

ROLE = {"scout": "scout", "look": "scout", "compare": "scout", "parent-read": "scout", "rescan": "scout",
        "replan": "replanner", "grill": "griller", "plan": "planner", "write": "writer", "build": "dev", "review": "reviewer",
        "end-read": "scout", "end-check": "checker"}
ASKED = "The owner asked for a change: "
OF_A_CHANGE = ("rescan", "look:replan", "replan")      # where a change request notes what was not read and what was assumed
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
BUILDING = ("build", "review", "ready", "hand")        # they go on only while the feature has its turn
ENDING = ("end-read", "end-check")
STATES = ("not met", "partly met", "met")
STORIES_MAX = 40        # lines of the finish message
LINK = re.compile(r"https?://[^\s<>\"')\]]+")
COMMIT = re.compile(r"[0-9a-fA-F]{1,64}")
PATH = re.compile(r"(?<!\S)(?:~/|/[^\s/]+/)\S+")
OWN = ("plan", "spec")  # documents of the owner's own, on the form
NOT_NEEDED = "This ticket is not needed any more: the plan of the feature changed."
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
    "rescan": "The documents of this feature were written when the repo was at an older commit. Read plan.md, spec.md and report.md "
              "first (`roci doc get plan.md`). Then read only what is new: what changed in the repo since then, and the sources "
              "below when there are any. List each thing the plan or the spec says that the code by now already does, does in "
              "another way, or no longer allows. Leave out the differences that are known already, and what the merged tickets of "
              "this feature built as their tickets say. Read nothing else. Bring report.md up to date, its commit too.",
    "end-read": "Every ticket of this feature is merged. Read spec.md first (`roci doc get spec.md`), above all its user stories. Then look "
                "up in the repo what there is now for each of them, and in the sources below, when there are any, what the design shows "
                "for it. Write end-check.md: a heading for each user story, in the words of the spec, and under it what the code does, "
                "with the file and line, and what you looked for and did not find. Another agent decides from it whether the story is "
                "met. Leave report.md and the other documents as they are.",
}
OWN_TASK = ("\n\nThe owner has these documents already: {docs}. Store each one word for word as {names}, in full, before anything else. "
            "The owner's own file or page is only read, never changed. Then, besides the report:\n- under `documents`, say of each "
            "whether it is complete. A plan is complete when it says the goal, what was decided and what is out of scope. A spec is "
            "complete when it says the problem, the solution, what the user can do then, what was decided and what is out of scope. "
            "`missing` names what is not there.\n- compare them with the repo: each thing they say that the code already does, does in "
            "another way or does not allow belongs under `differences`.\n- under `contradictions`, list where another source says "
            "something else than they do, with both.")
_OWN_REPORT = ', "documents": {"plan" | "spec": {"complete": true | false, "missing": ["<what is missing>"]}}, "contradictions": ["<one line>"]}'
_SCOUTED = '"not_read": ["<what you did not read, and why>"], "differences": [{"what": "<one short sentence>", "where": "<file:line>"}]'
_SORTED = ('"sorted": [{"id": "D1", "kind": "already built" | "no longer possible", "settled": "<how the plan deals with it>"}, '
           '{"id": "D2", "kind": "built differently", "documents": "<what they say>", "code": "<what it does>"}]')
_COMMON = '"assumptions": ["<one short sentence: what you took as given, and nobody before you did>"], "scout": "<a question for the scout, only if you need one more look>"'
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
    "rescan": '{"commit": "<the commit>", "failed": [{"source": "<link>", "kind": "link", "why": "<why>"}], ' + _SCOUTED + "}",
    "replan": '{"tickets": [{"id": "02", "title": "<title>", "minutes": <minutes to review it>, "blocked_by": ["<id>"], '
              '"covers": ["<D-number it does work for>"]}], "changed": [{"id": "02", "what": "<what is different now, one line>"}], '
              '"phases": [{"title": "<title>", "what": "<one line>"}], "questions": [{"id": "<short-id>", "text": "<the question>", '
              '"options": [{"id": "A", "label": "<answer>", "recommended": true}, {"id": "B", "label": "<answer>"}], "allow_text": true}], '
              + _SORTED + ", " + _COMMON + "}",
    "build": '{"pull_request": "<the address of the draft pull request>"}, or {"cannot_build": "<why the ticket cannot be built as it is written>"}',
    "review": '{"passed": true | false, "findings": ["<what has to change, with its file and line>"]}',
    "end-read": '{"commit": "<the commit>", "failed": [{"source": "<link>", "kind": "figma", "why": "<why>"}], "not_read": ["<what you did not read, and why>"]}',
    "end-check": '{"stories": [{"story": "<the user story, in a few words>", "state": "met" | "partly met" | "not met", '
                 '"where": "<the file and line that do it, or what is missing and where you would expect it>"}]}',
}
CAME_BACK = REPORTS["build"] + (', or the first with "change_request": "<what was asked for that would alter what the ticket does, and by whom>" '
                                "beside it; that one alone, with --failed, when you changed nothing")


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
    if type(config.get("builder_runs")) is not int or config["builder_runs"] < 1:
        out.append("builder_runs: must be a whole number of at least 1")
    if type(config.get("spend_limit")) not in (int, float) or config["spend_limit"] < 0:
        out.append("spend_limit: must be an amount in US dollars, or 0 for no limit")
    if not isinstance(config.get("remind_after"), list) or not all(map(_is_time, config["remind_after"])):
        out.append('remind_after: must be a list of times like ["1d", "3d"]')
    if not _is_time(config.get("turn_after")):
        out.append('turn_after: must be a time like "7d"')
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


def _is_time(v) -> bool:
    try:
        return isinstance(v, str) and parse_duration(v) > 0
    except ValueError:
        return False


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
    if view.step == "write" and view.facts.get("write_words"):
        return view.facts["write_words"]
    steps = {"write": (*APPROVALS, "tickets-words"), "since": ("approve-change", "change-words"),
             "replan": ("approve-change", "change-words")}.get(view.step, ("approve-plan", "plan-words"))
    rows = _asked(view, *steps)
    return _words(rows[-1][1]) if rows else ""


def _decided(view) -> str:
    """Every question of the rounds with its answer, and every change the owner asked for, oldest first."""
    out = [view.facts["before"]] if view.facts.get("before") else []
    for step, q in _asked(view, "round", "change-round", "approve-plan", "plan-words", *APPROVALS, "tickets-words"):
        if step in ("round", "change-round"):
            out += [f"{p['text']} -> {(q['answers'].get(p['id']) or {}).get('text')}"
                    for p in q.get("questions") or [] if q.get("answers")]
        elif _words(q):
            out.append(f"{ASKED}{_words(q)}")
    return "\n".join(out + (view.facts.get("changes") or []))


def _rounds(view) -> int:
    """Rounds asked for this plan: a change the owner asks for at its approval starts a new count."""
    n = 0
    for step, _ in _asked(view, "round", "approve-plan"):
        n = n + 1 if step == "round" else 0
    return n


# --- facts as text ----------------------------------------------------------------------------

def _lines(items, more="report.md", most=LIST_MAX) -> str:
    items = [_short(x) for x in items]
    left = len(items) - most
    return "\n".join([f"- {x}" for x in items[:most]] + ([f"- and {left} more, in {more}"] if left > 0 else []))


def _short(text, most=300) -> str:
    """The text on one line, cut when it is too long: between two words, or in a word that fills the line."""
    text = " ".join(str(text).split())
    return text if len(text) <= most else (text[:most].rpartition(" ")[0].rstrip(",;:") or text[:most]) + " ..."


def _flat(groups) -> list:
    """What all steps named, each thing once: quotation marks, capitals and a full stop make no difference."""
    out = {}
    for x in (x for xs in (groups or {}).values() for x in xs):
        out.setdefault(" ".join(re.sub("[\"'`\u2018\u2019\u201c\u201d]", "", x).casefold().split()).rstrip("."), x)
    return list(out.values())


def _assumed(view) -> str:
    """What a decider is told was assumed so far. What it assumed itself in an earlier run it has to say again: its
    new report takes the place of the old one."""
    groups = view.facts.get("assumptions") or {}
    mine, rest = groups.get(view.step) or [], _flat({k: v for k, v in groups.items() if k != view.step})
    return "\n".join([_lines(rest) or "none",
                      *(["By you, in your last report. Report each one that still holds again:\n" + _lines(mine)] if mine else [])])


def _settled(view, d) -> str:
    """How a difference was settled. Built differently: by the owner's answer, never by a job."""
    if d.get("kind") != "built differently":
        return d.get("settled") or ""
    if d.get("answer"):         # given in the goal this one goes on from
        return d["answer"]
    for _, q in _asked(view, "round", "change-round"):
        a = (q.get("answers") or {}).get(d["id"])
        if a:
            return {"code": "The code is right.", "documents": "The documents are right."}.get(
                a.get("option"), f"The owner said: {a.get('text')}")
    return "Not asked, the rounds were used up: the code is taken as right."


def _card(view, head, facts, known=None) -> str:
    """The text of an approval: `head`, what the code and the documents differ in, what was not read, what was assumed.
    What the owner read on the plan's card and approved is not said again.
    `known` (of a change request): the differences an older card listed; then only what this request found is named."""
    facts = {**view.facts, **facts}
    mine = {k: {x: v for x, v in (facts.get(k) or {}).items() if known is None or x in OF_A_CHANGE} for k in ("unread", "assumptions")}
    diffs = [f"{d['what'].rstrip('.')}: {d.get('kind')}." + ("" if d.get("kind") == "already built" else f" {_settled(view, d)}")
             for d in facts.get("differences") or [] if d["id"] not in (known or ())]
    unread, assumed = _flat(mine["unread"]), _flat(mine["assumptions"])
    plan = [q for _, q in _asked(view, "approve-plan")][-1:] if known is None else []
    seen = set(str(plan[0].get("text") or "").splitlines()) if plan and plan[0].get("option") == "approve" else set()
    old = len(diffs) + len(unread) + len(assumed)
    diffs, unread, assumed = ([x for x in xs if "- " + " ".join(x.split()) not in seen] for xs in (diffs, unread, assumed))
    # Whole lines only: of one that was cut the owner saw no more than its beginning, so it is shown again.
    same = old > len(diffs) + len(unread) + len(assumed)        # the owner approved those with the plan
    return "\n".join([head,
                      *(["Documents and code:\n" + _lines(diffs)] if diffs else [] if same else ["Documents and code: no differences found."]),
                      *(["Not read:\n" + _lines(unread)] if unread else [] if same else ["Not read: nothing was left out."]),
                      *(["Assumed:\n" + _lines(assumed, "plan.md")] if assumed else []),
                      *(["What you approved with the plan is not listed again."] if same else [])])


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
        if step == "rescan":
            return {**out, **_rescan_inputs(view, c)}
        if step == "end-read":      # of the sources only the design: what was said elsewhere is settled in the spec
            given = "\n".join(_words(q) for _, q in _asked(view, "figma") if _words(q))
            return {**out, "task_text": TASKS[step], "question": "none", "given": given, "links": [],
                    "sources": "\n".join(f"- Figma: {u}" for u in lists["figma"]) or "none: there are only the spec and the repo",
                    "figma": bool(lists["figma"]), "browser_tool": c["browser_tool"], "source_tools": c["source_tools"] if lists["figma"] else [],
                    "user_settings": c["user_settings"] and bool(lists["figma"])}
        own = {k: str(inp[k]).strip() for k in OWN if str(inp.get(k) or "").strip()}
        rows += [f"The owner's own {k}: {v}" for k, v in own.items()]
        given = [v for v in own.values() if not LINK.match(v)] + [_words(q) for _, q in _asked(view, "figma") if _words(q)]
        links = lists["links"] + [v for v in own.values() if LINK.match(v)]
        if own and step == "scout":
            out["report_as"] = REPORTS[step][:-1] + _OWN_REPORT
        more = OWN_TASK.format(docs=", ".join(f"the {k} at {v}" for k, v in own.items()), names=" and ".join(f"{k}.md" for k in own)) \
            if own and step == "scout" else ""
        # The compare step reads no sources. The notes, or the question of one more look, may name one that has no field.
        opens = step == "look" or (step == "scout" and bool(rows or inp.get("notes")))
        return {**out, "task_text": TASKS[step] + more, "question": (f.get("look") or {}).get("question") or "none",
                "sources": "\n".join(f"- {r}" for r in rows) or "none: there are only the notes and the repo",
                "given": "\n".join(given), "links": links, "figma": opens and bool(lists["figma"]), "browser_tool": c["browser_tool"],
                "source_tools": c["source_tools"] if opens else [], "user_settings": c["user_settings"] and opens}
    skills = ", ".join(c["skills"])
    out.update({"decided": _decided(view) or "nothing yet", "change": _change(view),
                "problem": problem.get("text") if problem.get("step") == step else "",
                "assumptions": _assumed(view),
                "may_ask_scout": "no" if step in (f.get("looked") or []) else "yes", "skills": c["skills"],
                "skills_text": f"If they are installed, use these skills for the work: {skills}." if skills else ""})
    if step == "end-check":
        out["unread"] = _lines((f.get("end") or {}).get("unread") or []) or "nothing was left out"
    if step != "replan":
        out["own_documents"] = _own_documents(view)
    else:
        r = f["request"]
        out.update(request="\n".join(f"- {' '.join(x.split())}" for x in r["texts"]), drafts=f"change-{r['n']}", states=_states(view),
                   may_ask_owner="no" if r.get("asked") else "yes", cap=str(_cap(view)),
                   ticket_template=_pack(view).files["ticket_template"])
    if step == "grill":
        out["rounds_left"] = str(max(0, c["round_cap"] - _rounds(view)))
    if step == "write":
        out.update(cap=str(c["ticket_cap"]), ticket_template=_pack(view).files["ticket_template"])
    return {k: "" if v is None else v for k, v in out.items()}


def _rescan_inputs(view, c) -> dict:
    """The scout looks only at what changed since its report, and at the sources a request names for the first time."""
    f = view.facts
    scan = f["request"].get("scan") or {}
    links, given, changed = scan.get("links") or [], scan.get("given") or [], scan.get("changed")
    files = "it could not be found out which files changed" if changed is None else _lines(changed, "the diff") or "nothing in the repo changed"
    merged = [f"{t['id']} {t['title']}" for t in _tickets_now(view) if t.get("state") == "merged"]
    return {"task_text": f"{TASKS['rescan']}\n\nFiles that changed since {f.get('commit') or 'then'}:\n{files}\n\nThe merged tickets of this "
                         f"feature: {'; '.join(merged) or 'none yet'}.",
            "question": "none", "since": f.get("commit") or "", "links": links, "given": "\n".join(given), "figma": False, "browser_tool": "",
            "sources": "\n".join(f"- {x}" for x in links + given) or "none that are new: look only at the repo",
            "source_tools": c["source_tools"] if links else [], "user_settings": c["user_settings"] and bool(links)}


def _own_documents(view) -> str:
    """What a decider is told of the documents the owner brought."""
    g = view.facts.get("given") or {}
    if not g:
        return "none"
    names = " and ".join(f"{k}.md" for k in g["docs"])
    if view.step == "write":
        return "\n".join(f"{k}.md is the owner's own: keep it word for word, and change only what an answer above or a settled "
                         "difference changed." for k in g["docs"])
    return "\n".join([f"{names}: written by the owner, not by Roci. What they decide stands.",
                      *(["What is missing in them:\n" + _lines(g["gaps"])] if g["gaps"] else []),
                      *(["Where another source says something else:\n" + _lines(g["other"])] if g["other"] else [])])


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


def _send_back(view, job, problem, last=None, **facts) -> list:
    """Give the job its report back with what is wrong; one that stays wrong is for the manager, or leads to `last`."""
    old = view.facts.get("problem") or {}
    step = job["step"]        # not the goal's: a job the manager retried reports while the goal is there
    jobs = [j for j in (old.get("jobs") or [] if old.get("step") == step else []) if j != job["id"]]
    if len(jobs) >= SENT_BACK_MAX and last:
        return last
    if len(jobs) >= SENT_BACK_MAX:
        return _go(view, "manager", f"the report of {job['id']} is not right after {SENT_BACK_MAX} tries: {problem}", problem=None)
    return _go(view, step, f"sent back: {problem}", problem={"step": step, "text": problem, "jobs": jobs + [job["id"]]}, **facts)


def _found(view, job, data, where) -> dict:
    """The facts a scout's report gives: the commit, what was not read, the differences it lists."""
    unread = [f"{x.get('source')}: {x.get('why')}" for x in _dicts(data.get("failed"))] + _texts(data.get("not_read"))
    kept = [d for d in view.facts.get("differences") or [] if d["job"] != job["id"]]
    known = {d["what"] for d in kept}
    new = [d for d in _dicts(data.get("differences")) if isinstance(d.get("what"), str) and d["what"].strip() not in known | {""}]
    commit = data.get("commit")
    return {"commit": commit if isinstance(commit, str) and COMMIT.fullmatch(commit) else view.facts.get("commit"),
            "unread": {**(view.facts.get("unread") or {}), where: unread},
            "differences": kept + [{"id": f"D{len(kept) + i}", "what": d["what"].strip(), "where": str(d.get("where") or "no place given"),
                                    "job": job["id"]} for i, d in enumerate(new, 1)]}


def after_scout(view, job, now):
    if not _over(job):
        return []
    data = _data(job)
    figma = [f"{x.get('source')}: {x.get('why')}" for x in _dicts(data.get("failed")) if x.get("kind") == "figma"]
    given = _given(view, data)
    facts = {**_found(view, job, data, "scout"), "given": given}
    if view.inputs.get("jira"):
        facts["parent"] = _jira_ticket(view, job)
    if figma:
        return _go(view, "figma", "Figma could not be read", figma=_lines(figma), **facts)
    if given and not (given["gaps"] or given["other"] or facts["differences"]):
        return _from_given(view, given, facts)
    return _go(view, None, "", **facts)


def _given(view, data) -> dict | None:
    """The fact `given`: which documents the owner brought, what is missing in them, and what other sources say."""
    docs = [k for k in OWN if str(view.inputs.get(k) or "").strip()]
    if not docs:
        return None
    said, gaps = data.get("documents") if isinstance(data.get("documents"), dict) else {}, []
    for k in docs:
        d = said.get(k)
        if not isinstance(d, dict):
            gaps.append(f"The {k} at {view.inputs[k]} could not be read.")
        elif d.get("complete") is not True:
            gaps += [f"The {k}: {x}" for x in _texts(d.get("missing")) or ["it is not complete"]]
    return {"docs": docs, "gaps": gaps, "other": _texts(data.get("contradictions"))}


def _from_given(view, given, facts) -> list:
    """Complete documents of the owner's own: a plan needs no approval, and a plan made from a spec needs no second
    comparison, because the scout compared the spec."""
    if "plan" in given["docs"]:
        return _go(view, "write", "the owner's plan is complete", plan_given=True, **facts)
    return _go(view, "plan", "the owner's spec is complete", **{**facts, "compared": True})


def after_look(view, job, now):
    """Back to the job that asked, whatever came of it: without the fact it goes on with an assumption."""
    look = view.facts.get("look") or {}
    if not look.get("step"):
        return []
    facts = _found(view, job, {k: v for k, v in _data(job).items() if k != "differences"}, f"look:{look['step']}")
    if not _over(job):
        facts["unread"][f"look:{look['step']}"] = [f"The scout could not look this up: {look['question']}"]
    if view.facts.get("said") and look["step"] == "replan":
        return _again(view, **facts)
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
    asked = {p["id"] for _, q in _asked(view, "round", "change-round") for p in q.get("questions") or []}
    return [{"id": d["id"],
             "text": f"The documents say: {d['documents'].rstrip('.')}. The code does: {d['code'].rstrip('.')} ({d['where']}). Which is right?",
             "options": [{"id": "code", "label": "The code is right", "recommended": True},
                         {"id": "documents", "label": "The documents are right"}], "allow_text": True}
            for d in diffs if d.get("kind") == "built differently" and d["id"] not in asked and not d.get("answer")]


def _round(view, questions, facts) -> list:
    return _go(view, "round", "there are questions", questions=questions, round=_rounds(view) + 1,
               round_cap=_pack(view).config["round_cap"], problem=None, **facts)


def _question_problem(own) -> str:
    if not own:
        return ""
    errs = validate_question({"text": "Round", "questions": own})
    errs += [f"question {q['id']!r}: ids like D1 belong to the differences" for q in _dicts(own) if re.fullmatch(r"D\d+", str(q.get("id")))]
    return "The questions are not right: " + "; ".join(errs) if errs else ""


def after_grill(view, job, now):
    if not _over(job):
        return []
    look, facts, problem = _decide(view, job)
    if look:
        return look
    own = _data(job).get("questions") or []
    problem = problem or _question_problem(own)
    if problem:
        return _send_back(view, job, problem)
    questions = _to_ask(view, facts["differences"]) + own
    if questions and _rounds(view) < _pack(view).config["round_cap"]:
        return _round(view, questions, facts)
    facts["assumptions"]["grill"] += [f"Not asked, the rounds were used up: {q['text']}" for q in own]
    given = view.facts.get("given")
    if given and not given["gaps"] and not _asked(view, "approve-plan"):
        return _from_given(view, given, {**facts, "problem": None})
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


def ticket_problem(view, tickets, cap: int, there=()) -> str:
    """The ticket rule: at most `cap` tickets, each one pull request that is reviewed in about 30 minutes, built
    in the order of the list, and none for work the code already has. Empty when the list keeps it. `there`: tickets
    that stay as they are, which these may be blocked by."""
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
        bad = [b for b in blocked if b not in seen and b not in there] if isinstance(blocked, list) else [blocked]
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
    f, data = view.facts, _data(job)
    if f.get("said"):           # what is written is changed at once: the owner is not asked to approve it first
        return _to_writer(view, f["said"])
    tickets, phases = _reported_tickets(data), _phases(data)
    problem = problem or ticket_problem(view, tickets, _pack(view).config["ticket_cap"])
    if problem:
        return _send_back(view, job, problem)
    rows = [_row(t) for t in tickets]
    head = f"{len(tickets)} ticket{'' if len(tickets) == 1 else 's'} for {view.goal.get('title')}:\n" + "\n".join(rows)
    if phases:
        head += "\nLater phases:\n" + _lines([f"{p['title']}: {p['what']}" for p in phases], "spec.md")
    there = {t["id"]: t["jira"] for t in f.get("tickets") or [] if t.get("jira")}      # their issues get the new text
    tickets = [{**t, **({"jira": there[t["id"]], "behind": True} if t["id"] in there else {})} for t in tickets]
    gone = [*(f.get("gone") or []), *(k for i, k in there.items() if i not in [t["id"] for t in tickets])]
    if (there or gone) and view.registry.effect_def(UPDATE):
        head += "\n" + _jira_line(tickets, gone)
    to, more = _approval(view, f.get("parent") or {})
    return _go(view, to, "the tickets are written", problem=None, tickets=tickets, phases=phases, write_words=None, gone=gone or None,
               card=_card(view, head, facts), **facts, **more)


def _reported_tickets(data) -> list:
    keep = ("id", "title", "minutes", "blocked_by", "covers")
    return [{k: t[k] for k in keep if k in t} for t in _dicts(data.get("tickets"))]


def _phases(data) -> list:
    return [{k: str(p.get(k) or "") for k in ("title", "what")} for p in _dicts(data.get("phases"))]


def _row(t) -> str:
    return f"{t['id']} {t['title']}" + (f" (after {', '.join(t['blocked_by'])})" if t.get("blocked_by") else "")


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
    if view.facts.get("said"):
        return _to_writer(view, view.facts["said"], parent=parent)
    to, more = _approval(view, parent)
    return _go(view, to, "the scout looked at the Jira ticket", parent=parent, **more)


def files_inputs(view) -> dict:
    f = view.facts
    b, tickets = f.get("build") or {}, f.get("tickets") or []
    r, change = f.get("request") or {}, f.get("change") or {}
    if view.step == "take-over":
        return {"task": "take-over", "from": view.goal["parent"]}
    if view.step == "since":
        repo = _repo(view)
        return {"task": "since", "repo_path": repo["path"], "branch": repo.get("branch") or "main", "commit": f.get("commit") or ""}
    if view.step == "adopt" or change:
        new, behind = _jira_left(change["tickets"])
        write = sorted(change["added"] + change["changed"])
        rows = new + behind if view.step == "texts" else [t for t in change["tickets"] if t["id"] in write]
        rows = [t for t in change["tickets"] if t in rows]
        return {"task": view.step, "drafts": f"change-{r['n']}", "close": change["close"],
                "tickets": [{k: t[k] for k in ("id", "title", "jira") if k in t} for t in rows],
                **({"write": write, "drop": change["dropped"]} if view.step == "adopt" else {})}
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


def _leg(view) -> tuple:
    """`(tickets, keys of dropped ones)` that Jira is brought up to: those of the change request, else of the feature."""
    c = view.facts.get("change") or view.facts
    return c["tickets"], c.get("gone") or []


def _leg_facts(view, tickets, gone) -> dict:
    c = view.facts.get("change")
    return {"change": {**c, "tickets": tickets, "gone": gone}} if c else {"tickets": tickets, "gone": gone or None}


def _jira_left(tickets) -> tuple:
    """`(tickets without an issue, tickets whose issue is older than their file)`."""
    return [t for t in tickets if not t.get("jira")], [t for t in tickets if t.get("jira") and t.get("behind")]


def _jira_line(tickets, gone) -> str:
    """All that goes to Jira with the owner's yes, in plain words."""
    new, behind = _jira_left(tickets)
    out = [f"{len(new)} new issue{' is' if len(new) == 1 else 's are'} created."] if new else []
    if behind:
        out.append(f"{', '.join(t['jira'] for t in behind)} {'gets' if len(behind) == 1 else 'each get'} a new title and a new text, "
                   "in place of what is there.")
    if gone:
        out.append(f"A comment is posted on {', '.join(gone)}: “{NOT_NEEDED}”")
    return "When you tap “Approve and update Jira”: " + " ".join(out)


def jira_options(view) -> list:
    """The second approval, with Jira: its button says whether issues that are there are changed too."""
    f = view.facts
    updates = bool(view.registry.effect_def(UPDATE) and (f.get("gone") or _jira_left(f["tickets"])[1]))
    return [*(["approve"] if view.step == "approve-jira" else []), "update" if updates else "jira", "change", "drop"]


def _titles(view) -> dict:
    return {t["id"]: " ".join(f"{t['id']}: {t['title']}".split())[:255] for t in [*view.facts["tickets"], *_leg(view)[0]]}


def _updates(view, tickets, gone, texts) -> tuple:
    """`(the requests that bring issues up to date, {effect key: what it settles})`. The owner's approval was the tap."""
    titles, out, asked = _titles(view), [], {}
    for t in _jira_left(tickets)[1]:
        payload = {"ticket": t["jira"], "title": titles[t["id"]], "format": "markdown",
                   "description": _jira_text(texts[t["id"]], t, titles, _pack(view).config["ready_marker"])}
        out.append((payload, {"id": t["id"]}))
    out += [({"ticket": key, "comment": NOT_NEEDED}, {"gone": key}) for key in gone]
    commands = []
    for payload, what in out:
        key = view.key(f"update:{payload['ticket']}")
        asked[key] = what
        commands.append(RequestEffect(goal=view.id, kind=UPDATE, policy="auto", key=key, payload=payload))
    return commands, asked


def after_texts(view, job, now):
    """One request for every ticket that is not in Jira yet, which waits for a tap; what is changed there follows it.
    After a failed one, the effect first looks whether an issue it is not sure of is there."""
    if not _over(job):
        return []
    f, c, data = view.facts, _pack(view).config, _data(job)
    if data.get("merged"):
        return _was_merged(view, data["merged"])
    if data.get("missing"):
        return _no_draft(view, data["missing"])
    texts, titles, parent = data.get("texts") or {}, _titles(view), f["parent"]
    tickets, gone = _leg(view)
    rows = [{"ref": t["id"], "project": parent["key"].rpartition("-")[0], "parent": parent["key"], "title": titles[t["id"]],
             "description": _jira_text(texts[t["id"]], t, titles, c["ready_marker"]), "format": "markdown",
             **({} if parent["level"] else {"type": c["subtask_type"]})} for t in _jira_left(tickets)[0]]
    if rows:
        again = any(e["kind"] == CREATE and e["state"] == "failed" for e in view.effects)
        return [RequestEffect(goal=view.id, kind=CREATE, key=view.key("jira"),
                              payload={"tickets": rows, **({"find_existing": True} if again else {})}),
                *_go(view, None, "", jira_work={"create": view.key("jira")})]
    commands, asked = _updates(view, tickets, gone, texts)
    if not asked:
        return _go(view, "adopt" if f.get("change") else "keys", "all tickets are in Jira already")
    return commands + _go(view, None, "", jira_work={"asked": asked})


def after_jira(view, event, now):
    """What became of the requests: their state says it, whichever effect of the goal the event is about."""
    f, only, final = view.facts, _pack(view).config["builder_reads_jira"], ("sent", "declined", "failed")
    work, change = f.get("jira_work") or {}, bool(f.get("change"))
    tickets, gone = _leg(view)

    def go(to, why):
        return _go(view, to, why, event, jira_work=None, **_leg_facts(view, tickets, gone))

    if "asked" not in work:
        mine = [e for e in view.effects if e["kind"] == CREATE]
        if not mine or mine[-1]["state"] not in final:
            return []
        e, result = mine[-1], mine[-1].get("result") or {}
        made = {c.get("ref"): c.get("ticket") for c in _dicts((result.get("result") or {}).get("created"))}
        tickets = [{**t, "jira": made[t["id"]]} if made.get(t["id"]) else t for t in tickets]
        if e["state"] == "failed":
            return go("end.parked", f"the tickets were not all created in Jira: {str(result.get('error'))[:400]}")
        if e["state"] == "declined":
            return go("approve-change" if change else "approve-publish" if only else "turn", "you declined to create the tickets in Jira")
        if result.get("dry_run"):
            return go("end.parked" if only else "adopt" if change else "turn", f"nothing was created in Jira: {CREATE} is not in [effects] live")
        commands, asked = _updates(view, tickets, gone, _data(view.last_job("texts") or {}).get("texts") or {})
        if asked:
            return commands + _go(view, None, "", event, jira_work={"asked": asked}, **_leg_facts(view, tickets, gone))
        return go("adopt" if change else "keys", "the tickets are in Jira")
    rows = [(view.effect_by_key(k), what) for k, what in work["asked"].items()]
    if any(not e or e["state"] not in final for e, _ in rows):
        return []
    dry = [e for e, _ in rows if e["state"] == "sent" and (e.get("result") or {}).get("dry_run")]
    done = [what for e, what in rows if e["state"] == "sent" and e not in dry]
    tickets = [{k: v for k, v in t.items() if k != "behind"} if {"id": t["id"]} in done else t for t in tickets]
    gone = [k for k in gone if {"gone": k} not in done]
    bad = [e for e, _ in rows if e["state"] != "sent"]
    if bad:
        return go("end.parked", "Jira was not brought up to date: " + str((bad[0].get("result") or {}).get("error") or "it was declined")[:400])
    if dry and only:
        return go("end.parked", f"Jira was not brought up to date: {UPDATE} is not in [effects] live")
    return go("adopt" if change else "keys", "Jira is up to date" if not dry else f"nothing was changed in Jira: {UPDATE} is not in [effects] live")


# --- building: one ticket at a time, one feature at a time in a repo ----------------------------------

def turn_links(view) -> list:
    """`peers`: while it waits for its turn or has it, the features of the same repo (they carry its name as a link)."""
    return [_repo(view)["name"]] if view.step == "turn" or (_watched(view) and _has_turn(view)) else []


def _watched(view) -> bool:
    """The feature started with a core that does what came after its first pull request; an older one goes on without."""
    return view.facts.get("watched") is True


def _has_turn(view) -> bool:
    return bool((view.facts.get("turn") or {}).get("has"))


def take_turn(view, event, now):
    """One feature builds in a repo. One that has its turn keeps it to its end, also while it is parked; then
    the feature that has waited longest goes on."""
    f, repo = view.facts, _repo(view)["name"]
    mine = f.get("turn") or {}
    since = mine.get("since") or now
    link = [] if view.links.get("repo") == repo else [SetLink(goal=view.id, name="repo", value=repo, key=view.key("link:repo"))]
    if f.get("request"):
        return link + _go(view, "since", "a change request is not done yet", event)
    if f.get("said"):
        return link + _begin(view, [], "turn", event, turn={"since": since, "has": bool(mine.get("has"))})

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
    b, outside, tickets = view.facts.get("build") or {}, bool(_pack(view).config["builder"]), _tickets_now(view)
    left, merged = [t for t in tickets if t.get("state") != "merged"], [t["id"] for t in tickets if t.get("state") == "merged"]
    t = next((t for t in left if t["id"] == b.get("ticket") and set(t.get("blocked_by") or []) <= set(merged)), left[0] if left else None)
    child = view.child_by_key(b.get("goal_key")) if b.get("goal_key") and b["at"] == "hand" else None
    drop = [SetGoalState(goal=child["id"], state="dropped", reason="the ticket is built again" if t and t["id"] == b["ticket"]
                         else "its ticket is not built now", key=view.key("drop"))] if child and child["state"] == "parked" else []
    if not t:
        done = _all_merged(tickets)
        if _watched(view) and tickets:      # the repo is free for the next feature
            return drop + _go(view, "end-read", done, event, **{**facts, "tickets": tickets, "end": None, "turn": {
                "since": (view.facts.get("turn") or {}).get("since"), "has": False}, "progress": _sentence(done) + " It is compared with the spec."})
        return drop + _go(view, "end.done", done, event, tickets=tickets, progress=_sentence(done), **facts)
    if b.get("ticket") != t["id"] or (b["at"] != "merge" and (b["at"] == "hand") != outside):
        if b.get("ticket") != t["id"]:      # one that was begun and comes later starts anew then, on another branch
            tickets = [{**x, "n": b["n"] + 1} if x["id"] == b.get("ticket") and x.get("state") != "merged" else x for x in tickets]
            child = None
        b = {"ticket": t["id"], "at": "hand" if outside else "build", "n": t.get("n") or 1, "pr": "", "findings": [], "problem": ""}
    if b.get("on") != b["n"] or not b.get("branch"):        # its work stays on its branch, also when its title changed
        name = "-".join(filter(None, map(_slug, (view.id.replace("-", ""), t["id"], t["title"]))))
        b = {**b, "branch": f"feature/{name}" + (f"-{b['n']}" if b["n"] > 1 else ""), "on": b["n"]}
    b = {**b, "failed": 0, "sent_back": 0}
    facts = {"tickets": tickets, "progress": _place(view, b) + ".", **facts}
    if child and child["state"] == "done" and _child_pull(child):
        return _deliver(view, b, _child_pull(child), event, **facts)
    if child and child["state"] not in (*GOAL_FINAL, "parked"):
        return _go(view, "outside", "its builder works again", event, build=b, **facts)
    if child and child["state"] == "parked" and b.pop("paused", None):
        return [SetGoalState(goal=child["id"], state="open", reason="it goes on", key=view.key("go-on"))] + _go(
            view, "outside", "its builder goes on", event, build=b, **facts)
    return drop + (_run_builder(view, b, why, event, **facts) if b["at"] == "build" else _go(view, b["at"], why, event, build=b, **facts))


def _all_merged(tickets) -> str:
    return f"all {len(tickets)} tickets are merged" if len(tickets) > 1 else "its ticket is merged"


def _sentence(text) -> str:
    return text[0].upper() + text[1:] + "."


def _runs(view, b) -> tuple:
    """`(the builder runs this ticket had, how many it may have)`; None: an outside builder keeps its own limits."""
    limit = None if not _watched(view) or _pack(view).config["builder"] else _pack(view).config["builder_runs"]
    return sum(j.get("attempt") or 1 for j in view.jobs if j["step"] == "build" and j["inputs"].get("ticket") == b["ticket"]), \
        max(b.get("allowed") or 0, limit) if limit else None


def _more_runs(view, b) -> dict:
    """The build after the owner said how it goes on: as many runs again, when the ticket had all it may have."""
    ran, allowed = _runs(view, b)
    return {**b, "allowed": ran + _pack(view).config["builder_runs"]} if allowed and ran >= allowed else b


def _run_builder(view, b, why, event=None, to="build", **facts) -> list:
    """Every run of the pack's dev starts here, or the owner is asked because the ticket had all its runs."""
    ran, allowed = _runs(view, b)
    if allowed and ran >= allowed:
        return _stuck(view, b, b["problem"] or _sentence(why), event, **facts)
    return _go(view, to, why, event, build=b, **facts)


def _build_inputs(view, repo) -> dict:
    """What the dev and the reviewer get: their ticket and where the work is. Never the sources."""
    b, step = view.facts["build"], view.step
    t = _ticket(view, b)
    return {"role": ROLE[step], "task": step, "title": view.goal.get("title") or "", "docs": goal_docs_namespace(view.goal),
            "report_as": CAME_BACK if b.get("happened") and step == "build" else REPORTS[step],
            "repo": repo["name"], "repo_path": repo["path"], "branch": repo.get("branch") or "main",
            "ticket": t["id"], "ticket_title": t["title"], "pr_title": _pr_title(t), "pull_request": b["pr"],
            "work_branch": b["branch"], "check": repo.get("check") or "", "findings": _lines(b["findings"], "the pull request"),
            "problem": b["problem"], "happened": b.get("happened") or ""}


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
    if b["failed"] >= FAILED_MAX:
        return _stuck(view, b, why)
    again = f"tried again: {why}"[:300]
    return _run_builder(view, b, again) if b["at"] == "build" else _go(view, b["at"], again, build=b)


def _stuck(view, b, why, event=None, **facts) -> list:
    more, happened = _more_runs(view, b), b.get("happened")
    text = f"{_place(view, b)}, of {view.goal.get('title')}, is not {'finished' if happened else 'built'}.\n{why}"
    if more is not b:
        ran = _runs(view, b)[0]
        text += (f"\nIt had {ran} builder run{'' if ran == 1 else 's'}, and more start only with your yes: Retry allows "
                 f"{_pack(view).config['builder_runs']} more.")
        b = more
    if happened:
        text += f"\nWhat happened to its pull request:\n{happened}"
    if b["findings"]:
        text += f"\nThe review found:\n{_lines(b['findings'], 'the pull request')}"
    if b["pr"]:
        text += f"\nIts pull request: {b['pr']}"
    return _or_change(view, _go(view, "stuck", f"ticket {b['ticket']} is not built: {why}"[:300], event, build=b, stuck=text, **facts),
                      "stuck", event)


def after_build(view, job, now):
    why, asked = _data(job).get("cannot_build"), _data(job).get("change_request")
    if view.facts["build"].get("happened") and any(isinstance(x, str) and x.strip() for x in (why, asked)):
        return _raised(view, job, asked if isinstance(asked, str) and asked.strip() else why)
    if isinstance(why, str) and why.strip():
        b, why = view.facts["build"], " ".join(why.split())[:600]
        out = _stuck(view, {**b, "problem": why}, why)
        return _with(out, _begin(view, [f"The dev of ticket {b['ticket']} says it cannot be built as it is written: {why}"], "stuck", by="dev"))
    url = PULL.fullmatch(str(_data(job).get("pull_request") or "").strip().rstrip("/"))
    if not _reported(job) or not url:
        return _failed(view, "It reported no pull request." if _reported(job) else _why(view, job))
    return _go(view, "review", "the pull request is there", build={**view.facts["build"], "at": "review", "pr": url[0], "problem": ""})


def _raised(view, job, what) -> list:
    """The dev came back to its pull request and was asked for something that alters the ticket: that is a change request.
    What it did besides goes through the review first; when it did nothing, the pull request waits as before."""
    b, url = view.facts["build"], PULL.fullmatch(str(_data(job).get("pull_request") or "").strip().rstrip("/"))
    b = {**b, "at": "review", "pr": url[0], "problem": ""} if url and _reported(job) else {**_settled_pull(b), "at": "merge", "problem": ""}
    return _begin(view, [f"The dev of ticket {b['ticket']} was asked for this at its pull request, and it would alter the ticket: "
                         f"{' '.join(what.split())[:1500]}"], "turn", by="dev", build=b)


def _settled_pull(b) -> dict:
    return {k: v for k, v in b.items() if k != "happened"}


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
    return _run_builder(view, b, "the review sent it back")


def after_ready(view, job, now):
    return _deliver(view, view.facts["build"], view.facts["build"]["pr"]) if _reported(job) else _failed(view, _why(view, job))


def _deliver(view, b, url, event=None, **facts) -> list:
    """The pull request is the owner's now: a card with its link, and the wait for its merge."""
    pull = view.facts.get("pr") or {}
    over = ("merged", "closed") if view.step == "ready" else ("merged",)        # while its builder was back; an outside one may reopen it
    state = pull["state"] if pull.get("url") == url and pull.get("state") in over else "open"
    tickets = [{**t, "pr": url, "state": state} if t["id"] == b["ticket"] else t for t in facts.pop("tickets", view.facts["tickets"])]
    outside = bool(_pack(view).config["builder"])
    word = "is there. It is yours to mark ready and merge" if outside else "is ready for you to review and merge"
    return _or_change(view, [SetLink(goal=view.id, name="pr", value=url, key=view.key("link:pr")),
            *([RequestEffect(goal=view.id, kind="telegram.send", key=view.key("told"), payload={
                "kind": "result", "text": f"{_place(view, b)}, of {view.goal.get('title')}: the pull request {word}.\n{url}",
                "links": [{"label": "Pull request", "url": url}]})] if state == "open" else [])] + _go(
        view, "merge", "the pull request waits for you", event,
        **{**facts, "tickets": tickets, "pr": {"url": url, "state": state}, "build": {**_settled_pull(b), "at": "merge", "pr": url, "problem": ""},
           "progress": _place(view, b) + ". Its pull request waits for your merge."}), "turn", event)


def after_pr(view, event, now):
    """At the pull request that waits for the owner: merged, closed, or something that needs its builder again. The facts say it,
    whichever event this is."""
    pull, b = view.facts.get("pr") or {}, view.facts["build"]
    if pull.get("state") == "merged":
        return _merged(view, event)
    if pull.get("state") == "closed":
        return _closed(view, event)
    return _come_back(view, pull.get("found") or {}, b, event)


def _merged(view, event=None) -> list:
    """The next ticket. A feature that let its turn go waits for it again."""
    if _watched(view) and not _has_turn(view) and any(t.get("state") != "merged" for t in _tickets_now(view)):
        return _go(view, "turn", "the pull request is merged, and the next ticket waits for its turn", event, tickets=_tickets_now(view))
    return _next(view, event, "the pull request is merged")


def _come_back(view, found, b, event) -> list:
    """The pack's own builder goes back to its pull request, once for each thing that happened there."""
    if not _watched(view) or _pack(view).config["builder"]:
        return []
    new = {kind: [x for x in _dicts(found.get(kind)) if x.get("id") and x["id"] not in (b.get("seen") or [])] for kind in ("review", "checks", "conflict")}
    if not any(new.values()):
        return []
    happened = "\n".join([f"{kind}:\n" + "\n".join(f"- {' '.join(str(x.get('text')).split())}" for x in xs) for kind, xs in new.items() if xs])
    b = {**b, "at": "build", "happened": happened, "seen": [*(b.get("seen") or []), *(x["id"] for xs in new.values() for x in xs)],
         "findings": [], "problem": "", "failed": 0, "sent_back": 0}
    return _run_builder(view, b, f"something happened to its pull request: {', '.join(k for k, xs in new.items() if xs)}", event,
                        "build" if _has_turn(view) else "turn", progress=_place(view, b) + ". Its builder is back at its pull request.")


def _closed(view, event=None) -> list:
    b = view.facts["build"]
    why = f"The pull request {b['pr']} was closed without a merge."
    again = {"ticket": b["ticket"], "at": "hand" if _pack(view).config["builder"] else "build", "n": b["n"] + 1, "branch": b["branch"],
             "pr": "", "findings": [], "problem": why, "failed": 0, "sent_back": 0, **({"allowed": b["allowed"]} if b.get("allowed") else {})}
    return _stuck(view, again, why, event, tickets=[
        {**t, "state": "closed"} if t["id"] == b["ticket"] else t for t in view.facts["tickets"]])


def set_aside(view, event, now):
    """Only for a feature an older core left at this step: Skip and Change the plan start a change request now."""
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
    if view.facts.get("said"):
        return _begin(view, [], "turn")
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
    if view.facts.get("said"):
        return _begin(view, [], "turn", event)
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
    if event.type == "question.answered":
        return _pause(view, event)
    if not child or child["state"] not in (*GOAL_FINAL, "parked"):
        return []
    if child["state"] == "done":
        url = _child_pull(child)
        return _deliver(view, b, url, event) if url else _stuck(
            view, {**b, "at": "hand"}, f"Its builder {child['id']} is done, and there is no pull request.", event)
    said = event.body.get("reason") if event.type == "goal.state" and event.goal == child["id"] else ""
    return _stuck(view, {**b, "at": "hand"}, f"Its builder {child['id']} is {child['state']}: {said or 'its own page says why'}.", event)


# --- at any step (`always`) -------------------------------------------------------------------------------------

def look_after(view, now):
    """Before the step is looked at: a merge nobody waited for, the spend limit, and what waits for the owner too long."""
    if not _watched(view):      # a feature that has a job already started before all this
        return [] if view.jobs else [SetFact(goal=view.id, name="watched", value=True, key=f"{view.id}:watched")]
    return _over_meanwhile(view) or _over_limit(view) or [*_remind(view, now), *_ask_turn(view, now)]


def _over_meanwhile(view) -> list:
    """The pull request was merged or closed while its builder was back at it, or while the feature asked about it. What a job
    has reported by then, or the owner has answered, is looked at first: the step after it comes here again."""
    b, pull = view.facts.get("build") or {}, view.facts.get("pr") or {}
    job, q = view.job_by_key(view.key("job")), view.question_by_key(view.key("ask"))
    if (job and job["state"] not in JOB_ACTIVE) or (q and q["state"] == "answered"):
        return []
    if view.step not in ("build", "review", "ready", "stuck") or not any(t["id"] == b.get("ticket") for t in _tickets_now(view)):
        return []
    t = next(t for t in _tickets_now(view) if t["id"] == b["ticket"])
    if t.get("state") == "merged":
        out = _or_change(view, _merged(view), "turn")
    elif view.step != "stuck" and pull.get("state") == "closed" and b["pr"] == pull.get("url"):
        out = _closed(view)
    else:
        return []
    stop = [CancelJob(job=j["id"], reason="its pull request is over") for j in view.jobs if j["state"] in JOB_ACTIVE and j["step"] == view.step]
    asked = [c.question for c in out if isinstance(c, WithdrawQuestion)]
    return stop + [c for c in _withdraw(view, "its pull request is over") if c.question not in asked] + out


def _money(usd) -> str:
    return f"${usd:.2f}"


def _over_limit(view) -> list:
    """Before an agent starts: at the spend limit the owner is asked. A job that runs is never cut."""
    step = _pack(view).config["spend_limit"]
    limit = max(step, view.facts.get("limit") or 0) if step else 0
    if not limit or not (view.step in ROLE or view.step == "hand") or view.job_by_key(view.key("job")):
        return []
    own = [view.id, *(c["id"] for c in view.children if c["kind"] != view.kind)]      # not the goal that goes on with a finished feature
    spent = sum(view.spent.get(g, 0) for g in own)
    if spent < limit:
        return []
    if view.step in ENDING:
        return _finish(view, f"It was not compared with the spec: it used {_money(spent)}, and its spend limit is {_money(limit)}.")
    to = (spent // step + 1) * step
    text = (f"{view.goal.get('title')} has used {_money(spent)} by the usage ledger, and its limit is {_money(limit)}. Nothing more of it "
            f"starts. Raise the limit to {_money(to)}, or stop the feature?")
    return _go(view, "spend", f"it used {_money(spent)} of {_money(limit)}", over={"back": view.step, "to": to, "text": text})


def raise_limit(view, event, now):
    """The owner raised the limit: on with the job it stopped before, when the feature still has its turn."""
    over = view.facts["over"]
    to = "turn" if over["back"] in BUILDING and not _has_turn(view) else over["back"]
    return _go(view, to, f"you raised the limit to {_money(over['to'])}", event, limit=over["to"], over=None)


def _for_owner(view) -> list:
    return [q for q in view.questions if q["state"] == "open" and q.get("asked_of") == "you"]


def _since(seconds) -> str:
    n, unit = (int(seconds // 86400), "day") if seconds >= 86400 else (max(1, int(seconds // 3600)), "hour")
    return f"{n} {unit}{'' if n == 1 else 's'}"


def _remind(view, now) -> list:
    """What waits for the owner is said again after each of the times in the config, once. Nothing is answered or dropped."""
    after, title, out = sorted(map(parse_duration, _pack(view).config["remind_after"])), view.goal.get("title"), []
    waits = [(q["id"], q["created"], q["text"], []) for q in _for_owner(view)]
    if view.step == "merge":
        url = view.facts["build"]["pr"]
        waits.append((f"merge:{view.visit}", view.entered_ts, f"{_place(view, view.facts['build'])}. Its pull request: {url}",
                      [{"label": "Pull request", "url": url}]))
    for what, since, text, links in waits:
        waited = seconds_between(now, since)
        n = sum(waited >= s for s in after)
        key = f"{view.id}:remind:{what}:{n}"
        if n and not view.effect_by_key(key):
            text = text if len(text) <= 600 else text[:600].rstrip() + " …"
            out.append(RequestEffect(goal=view.id, kind="telegram.send", key=key, payload={
                "kind": "result", "status": "progress", "title": "Reminder", "goal": view.id, "links": links,
                "text": f"{title} still waits for you, since {_since(waited)}:\n{text}"}))
    return out


def _ask_turn(view, now) -> list:
    """The feature that builds in a repo waits for the owner, and another one waits for the repo: does it keep its turn?
    Asked once for each wait. No answer keeps it. One that let it go stays where it waits, and builds on when it has the turn again."""
    key, turn = f"{view.id}:keep-turn:{view.step}:{view.visit}", view.facts.get("turn") or {}
    old = [WithdrawQuestion(question=q["id"], reason="the feature goes on") for _, q in _asked(view, "keep-turn")
           if q["state"] == "open" and q["key"] != key]
    q = view.question_by_key(key)
    if q or not turn.get("has"):
        let = q and turn.get("has") and q["state"] == "answered" and q.get("option") == "let"
        return old + ([SetFact(goal=view.id, name="turn", value={"since": now, "has": False}, key=f"{key}:let")] if let else [])
    asks = view.step == "merge" or any(x["key"] == view.key("ask") for x in _for_owner(view))
    if not asks or seconds_between(now, view.entered_ts) < parse_duration(_pack(view).config["turn_after"]):
        return old
    repo, title = _repo(view)["name"], view.goal.get("title")
    behind = [p for p in view.peers if p["workflow"] == view.goal["workflow"] and p["step"] == "turn" and p["state"] == "open"
              and (p.get("links") or {}).get("repo") == repo]
    if not behind:
        return old
    p = min(behind, key=lambda p: (((p.get("facts") or {}).get("turn") or {}).get("since") or now, int(p["id"].partition("-")[2])))
    return old + [Ask(goal=view.id, key=key, question={
        "text": f"{title} has waited for you for {_since(seconds_between(now, view.entered_ts))}, and {p['id']} ({p.get('title')}) waits to build in "
                f"{repo}. Does {title} keep the turn, or does the next one go first? Without an answer it keeps it.",
        "options": [{"id": "keep", "label": "Keep the turn"}, {"id": "let", "label": "Let the next one go"}], "blocking": True, "allow_text": False})]


# --- the end check ----------------------------------------------------------------------------------------------

def after_end_read(view, job, now):
    """The scout wrote down what there is for each user story; another agent says whether that meets it."""
    if view.facts.get("said"):
        return _begin(view, [], "end-read")
    if not _over(job):
        return _finish(view, f"It could not be compared with the spec: {_why(view, job)}")
    return _go(view, "end-check", "the scout looked", end={"unread": _found(view, job, _data(job), "end")["unread"]["end"]}, problem=None)


def after_end_check(view, job, now):
    if view.facts.get("said"):
        return _begin(view, [], "end-read")
    if not _over(job):
        return _finish(view, f"It could not be compared with the spec: {_why(view, job)}")
    rows, problem = _dicts(_data(job).get("stories")), ""
    for r in rows:
        if str(r.get("state")).lower() not in STATES or not all(isinstance(r.get(k), str) and r[k].strip() for k in ("story", "where")):
            problem = f"Every user story needs its text, a state ({', '.join(STATES)}) and where you looked. This one is not right: {r}"[:600]
    if problem or not rows:
        return _send_back(view, job, problem or "The report lists no user story.", _finish(view, "The end check could not be made: its report was not right."))
    rows = sorted(rows, key=lambda r: STATES.index(r["state"].lower()))
    lines = [" ".join(f"{r['state'].capitalize()}: {r['story']} ({r['where']})".split()) for r in rows]
    gaps = lines[:sum(r["state"].lower() != "met" for r in rows)]
    unread = (view.facts.get("end") or {}).get("unread") or []
    text = "\n".join([f"{_sentence(_all_merged(view.facts['tickets']))} User stories that are met: {len(rows) - len(gaps)} of {len(rows)}.", _lines(lines, "end-check.md", STORIES_MAX),
                      *(["Not read:\n" + _lines(unread)] if unread else [])])
    end = {"unread": unread, "gaps": gaps, "text": text}
    if gaps:
        return _go(view, "gaps", "not every user story is met", end=end, progress=text, problem=None)
    return _go(view, "end.done", _all_merged(view.facts["tickets"]), end=end, progress=text, problem=None)


def _finish(view, note) -> list:
    """The feature is done without an end check: its tickets are merged, and nothing waits for that."""
    done = _all_merged(view.facts["tickets"])
    return _go(view, "end.done", done, progress=f"{_sentence(done)} {note}", problem=None)


# --- a change request -------------------------------------------------------------------------------------------

EARLY = ("scout", "figma", "grill", "round", "plan", "compare", "approve-plan", "plan-words")
WRITING = ("write", "parent", "parent-needed", "parent-read", "tickets-words")
CHANGING = ("since", "rescan", "replan", "change-round", "change-words")
LATER = ("texts", "jira", "keys", "adopt", "take-over", "request", "ready", "hand", "mark", *ENDING)
BUSY = ("build", "review", "outside")
JOBS_OF_A_CHANGE = ("since", "rescan", "replan", "look")


def _stage(view) -> str:
    """What the owner's words are, where the feature is now: too `early`, an `answer` to its question, for the
    writer (`writing`), for the request that is worked on (`changing`), for `later`, or a new request: at once
    (`now`), or after a question because a job runs (`busy`)."""
    f, step = view.facts, view.step
    if step in ("spend", "raise"):      # it waits before a job: what counts is which
        step = f["over"]["back"]
        if step in BUSY:
            return "now"
    if step == "look":
        step = (f.get("look") or {}).get("step")
    if step in (*APPROVALS, "approve-change"):
        return "answer"
    for stage, steps in (("early", EARLY), ("writing", WRITING), ("changing", CHANGING), ("later", LATER), ("busy", BUSY)):
        if step in steps:
            return stage
    if step in ("manager", "end.parked"):
        plan = _asked(view, "approve-plan")
        if f.get("request"):
            return "changing"
        if not f.get("turn"):
            return "writing" if f.get("plan_given") or (plan and plan[-1][1].get("option") == "approve") else "early"
    return "now"


REPLIES = {"writing": "The writer of the tickets gets it, and you approve what comes out.",
           "changing": "Added to the change request that is being worked on.",
           "later": "Noted. It becomes a change request as soon as this step is over.",
           "busy": "Taken as a change request. A ticket is being built: you are asked whether it finishes first.",
           "now": "Taken as a change request. No new ticket starts until you approved or dropped it."}


def _goes_on(view) -> dict | None:
    """The goal that goes on with this finished feature."""
    return next((c for c in view.children if c["kind"] == view.kind and c["state"] != "dropped"), None)


def take_words(view, text):
    """`[said] take`: whether the feature takes the owner's words now, and what they are told."""
    title = view.goal.get("title")
    if view.state == "dropped" or view.step == "end.dropped":
        return "refuse", f"{title} was dropped, and a dropped feature is not taken up again. Start a new one."
    if view.state == "done" or view.step == "end.done":
        on = _goes_on(view)
        if on:
            return "refuse", f"{on['id']} goes on with {title}: write to that one."
        if any(t.get("state") != "merged" for t in _tickets_now(view)):
            return "refuse", f"{title} is over, and its tickets are not all merged. Start a new feature."
        return "take", f"{title} is finished: a new goal goes on with its documents."
    stage = _stage(view)
    if stage == "early":
        return "refuse", (f"The plan of {title} is not approved yet. Say it in the round of questions, or with Change when the "
                          "plan waits for your approval.")
    return ("answer", "That is your answer: what waits for your approval is changed.") if stage == "answer" else ("take", REPLIES[stage])


def on_words(view, event, now):
    """`[said] do`: the owner's words go where the feature is now. It may have moved since they were taken."""
    f, text = view.facts, event.body["text"]
    if view.state == "done" and _goes_on(view):       # it was started after these words were taken
        return [MessageGoal(goal=_goes_on(view)["id"], text=text, sender=event.actor or "you")]
    how, reply = take_words(view, text)
    if how == "refuse":
        return [RequestEffect(goal=view.id, kind="telegram.send", payload={"kind": "problem", "goal": view.id,
                                                                                   "text": f"Nothing was changed. {reply}"})]
    if view.state == "done":
        return [_reopen(view, text)]
    stage, said = _stage(view), [*(f.get("said") or []), text]
    if stage == "answer":
        stage = "changing" if view.step == "approve-change" else "writing"
    if stage == "later" or view.step in ("write", "parent-read", "look", "raise", *JOBS_OF_A_CHANGE):
        return _go(view, None, "", event, said=said)
    if stage == "writing":
        return _to_writer(view, said, event)
    if stage == "changing":
        return _again(view, event, said=said)
    if stage == "busy":
        b = f["build"]
        place = _place(view, b).replace("Ticket", "ticket").replace(": ", " (", 1) + ")"
        busy = f.get("busy") or view.key(f"busy:{event.seq}")
        ask = [] if f.get("busy") else [Ask(goal=view.id, key=busy, question={
            "text": f"You asked for a change while {place} is being built. Let it finish first, or pause it? It goes on until you answer.",
            "options": [{"id": "finish", "label": "Let it finish"}, {"id": "pause", "label": "Pause it"}], "blocking": True})]
        return ask + _go(view, None, "", event, said=said, busy=busy)
    back = view.step if view.step in ("stuck", "end.parked", "gaps") else "stuck" if view.step == "request-words" else "turn"
    return _begin(view, [text], back, event)


def _withdraw(view, why="you asked for a change") -> list:
    return [WithdrawQuestion(question=q["id"], reason=why) for q in view.questions if q["state"] == "open"]


def _to_writer(view, said, event=None, **facts) -> list:
    return _withdraw(view) + _go(view, "write", "you asked for a change", event, said=None, busy=None, write_words="\n".join(said), problem=None,
                                 changes=[*(view.facts.get("changes") or []), *(ASKED + x for x in said)], **facts)


def _begin(view, texts, back, event=None, by="owner", **more) -> list:
    """Start a change request: no new ticket starts until it is approved or dropped."""
    f = view.facts
    n = (f.get("requests") or 0) + 1
    mine = {k: {x: v for x, v in (f.get(k) or {}).items() if x not in OF_A_CHANGE} or None for k in ("unread", "assumptions")}
    said, own = f.get("said") or [], texts if by == "owner" and not more.get("skip") else []
    request = {"n": n, "texts": [*said, *texts], "own": [*said, *own], "by": by, "back": back,
               "known": [d["id"] for d in f.get("differences") or [] if d.get("kind")]}
    request.update({k: more.pop(k) for k in ("skip",) if k in more})
    return _withdraw(view) + _go(view, "since", "a change is asked for", event, **{
        "requests": n, "request": request, "said": None, "busy": None, "problem": None, "change": None, "over": None,
        "looked": [x for x in f.get("looked") or [] if x != "replan"], **mine,
        "progress": "A change request is worked on. No new ticket starts until you approved or dropped it.", **more})


def _with_words(request, words) -> dict:
    """The request with more words of the owner."""
    return {**request, **{k: [*request[k], *words] for k in ("texts", "own")}}


def _again(view, event=None, said=None, **facts) -> list:
    """More words for the request that is worked on: it starts again with all of them."""
    r = _with_words(view.facts["request"], said or view.facts.get("said") or [])
    return _withdraw(view) + _go(view, "take-over" if view.facts.get("take_over") else "since", "you asked for more", event,
                                 request=r, said=None, busy=None, problem=None, **facts)


def _with(out, begin) -> list:
    """Go to the start of a request in place of where `out` goes, with the facts of both."""
    names = {c.name for c in begin if isinstance(c, SetFact)}
    return [c for c in out if not isinstance(c, Advance) and not (isinstance(c, SetFact) and c.name in names)] + begin


def _or_change(view, out, back, event=None) -> list:
    """Where the build goes on: with a change request when the owner asked for one meanwhile."""
    return _with(out, _begin(view, [], back, event)) if view.facts.get("said") else out


def _pause(view, event=None) -> list:
    """The owner's answer to the question whether the ticket at hand finishes first. An older one says nothing."""
    busy = view.facts.get("busy")
    if not busy or not any(q.get("key") == busy and q["state"] == "answered" and q.get("option") == "pause" for q in view.questions):
        return []
    b = view.facts["build"]
    child = view.child_by_key(b.get("goal_key")) if view.step == "outside" else None
    stop = [CancelJob(job=j["id"], reason="you paused it") for j in view.jobs if j["state"] in JOB_ACTIVE and j["step"] == view.step]
    if child:
        stop = [SetGoalState(goal=child["id"], state="parked", reason="the owner asked for a change")]
        b = {**b, "at": "hand", "paused": True}
    return stop + _begin(view, [], "turn", event, build=b)


def while_busy(view, job, now):
    return _pause(view)


def route_request(view, event, now):
    """Skip or Change the plan at a ticket that is stuck starts a request; Drop ends the one that is worked on."""
    step, q = _asked(view, "stuck", "request-words", "approve-change", "gaps")[-1]
    if step == "approve-change":
        return _drop_request(view, event)
    if step == "gaps":
        return _begin(view, view.facts["end"]["gaps"], "gaps", event, by="check")
    if q.get("option") == "skip":
        t = _ticket(view, view.facts["build"])
        return _begin(view, [f"Skip ticket {t['id']} ({t['title']}): leave it out, and rewrite the tickets that need it."], "stuck",
                      event, skip=t["id"])
    return _begin(view, [_words(q)], "stuck", event)


def _drop_request(view, event) -> list:
    """No document was changed. What the scout found stays open: the next request settles it in the documents."""
    f = view.facts
    r, b = f["request"], f.get("build")
    diffs = [d if d["id"] in r["known"] else {k: v for k, v in d.items() if k in ("id", "what", "where", "job")} for d in f.get("differences") or []]
    facts = {"request": None, "change": None, "change_card": None, "problem": None, "differences": diffs}
    if f.get("said"):
        return _with(_go(view, None, "", event, **facts), _begin(view, [], r["back"], event))
    progress = _place(view, b) + "." if b and any(t["id"] == b["ticket"] for t in f["tickets"]) else None
    if r["back"] in ("gaps", *ENDING):
        progress = (f.get("end") or {}).get("text") or _sentence(_all_merged(f["tickets"]))
    return _go(view, r["back"], "you dropped the change request", event, **facts, progress=progress)


# --- what a request may touch

def _tickets_now(view) -> list:
    """The tickets, with what happened to the newest pull request."""
    pull = view.facts.get("pr") or {}
    return [{**t, "state": pull["state"]} if t.get("pr") and t["pr"] == pull.get("url") and pull.get("state") in ("merged", "closed")
            and t.get("state") != "merged" else t for t in view.facts.get("tickets") or []]


def _fixed(view) -> dict:
    """`{id: why}`: the tickets a request leaves as they are."""
    r = view.facts.get("request") or {}
    again = (r.get("redo"), r.get("skip"))
    return {t["id"]: "is merged" if t["state"] == "merged" else "has an open pull request" for t in _tickets_now(view)
            if t.get("state") == "merged" or (t.get("state") == "open" and t["id"] not in again)}


def _taken(view) -> str:
    """The ticket a builder that reads Jira has: its issue is not changed under its hands."""
    b = view.facts.get("build") or {}
    return b["ticket"] if _pack(view).config["builder_reads_jira"] and b.get("goal_key") and b.get("paused") else ""


def _cap(view) -> int:
    return _pack(view).config["ticket_cap"] - sum(why != "is merged" for why in _fixed(view).values())


def _states(view) -> str:
    f, fixed, taken = view.facts, _fixed(view), _taken(view)
    r, b, out = f["request"], f.get("build") or {}, []
    for t in _tickets_now(view):
        if t["id"] in fixed:
            state = "merged" if fixed[t["id"]] == "is merged" else "its pull request is open, leave it alone"
        elif t["id"] == r.get("redo"):
            state = "you may rewrite it, its pull request is closed and it is built again"
        elif t["id"] == taken:
            state = "with its builder, and paused: leave it as it is, or drop it"
        elif t.get("state") == "closed":
            state = "its pull request was closed without a merge"
        elif t["id"] == b.get("ticket"):
            state = f"it could not be built: {b['problem'] or 'the review did not pass it'}" if r["back"] == "stuck" else "being built, and paused"
        else:
            state = "not started"
        out.append(f"{t['id']} {t['title']}: {state}")
    return "\n".join(out)


# --- its jobs

def after_since(view, job, now):
    """The scout looks again only when the repo changed since its report, or the request names something new."""
    f, data = view.facts, _data(job) if _over(job) else {}
    r, words = {**f["request"]}, _change(view)
    more = [*(f.get("said") or []), *([words] if words else [])]
    r = _with_words(r, [x for x in more if x not in r["own"]])
    rows = _asked(view, "approve-change")
    if rows and rows[-1][1].get("option") == "redo":
        r["redo"] = next((t["id"] for t in _tickets_now(view) if t.get("state") == "open"), None)
    known = [*(f.get("named") or []), *(x for v in view.inputs.values() for x in (v if isinstance(v, list) else [v]))]
    new = [[u for u in dict.fromkeys(m.rstrip(".,;:!?") for x in r["own"] for m in p.findall(x)) if u not in known] for p in (LINK, PATH)]
    r["scan"] = {"changed": _texts(data.get("changed")) if data else None, "links": new[0], "given": new[1]}
    same = data and not r["scan"]["changed"] and not any(new)
    return _go(view, "replan" if same else "rescan", "nothing is new since the report" if same else "the scout looks at what is new",
               request=r, said=None)


def after_rescan(view, job, now):
    facts, scan = _found(view, job, _data(job), "rescan"), view.facts["request"].get("scan") or {}
    if _over(job):
        facts["named"] = [*(view.facts.get("named") or []), *scan.get("links", []), *scan.get("given", [])]
    else:
        facts["unread"]["rescan"] = ["What changed in the repo was not compared with the documents: the job that does it failed"]
    if view.facts.get("said"):
        return _again(view, **facts)
    return _go(view, "replan", "the scout looked", **facts)


def after_replan(view, job, now):
    f, r, data = view.facts, view.facts["request"], _data(job)
    if not _over(job):
        return []
    if f.get("said"):
        return _again(view)
    look, facts, problem = _decide(view, job)
    if look:
        return look
    left, own = [d["id"] for d in facts["differences"] if not d.get("kind")], data.get("questions") or []
    if left and not problem:
        problem = f"These differences are not sorted: {', '.join(left)}."
    problem = problem or _question_problem(own)
    if problem:
        return _send_back(view, job, problem, differences=facts["differences"])
    questions = _to_ask(view, facts["differences"]) + own
    if questions and not r.get("asked"):
        return _go(view, "change-round", "the change leaves something open", questions=questions, request={**r, "asked": True},
                   problem=None, **facts)
    facts["assumptions"]["replan"] += [f"Not asked, a change has one round: {q['text']}" for q in own]
    old = {t["id"]: t for t in f["tickets"]}        # what a report leaves out of a ticket that is there did not change
    tickets = [{**{k: old[t["id"]][k] for k in ("title", "minutes", "blocked_by") if t.get("id") in old and k in old[t["id"]]}, **t}
               for t in _reported_tickets(data)]
    changed = {str(x.get("id")): " ".join(str(x.get("what") or "").split()) for x in _dicts(data.get("changed"))}
    problem = _change_problem(view, data, tickets, changed)
    if problem:
        return _send_back(view, job, problem, differences=facts["differences"])
    change = _change_of(view, data, tickets, changed)
    summary = " ".join(str((job.get("result") or {}).get("summary") or "").split())
    return _go(view, "approve-change", "the change is ready for you", problem=None, change=change, **facts,
               change_card=_card(view, _change_head(view, change, changed, summary), facts, known=r["known"]))


def _change_problem(view, data, tickets, changed) -> str:
    fixed, r, taken = _fixed(view), view.facts["request"], _taken(view)
    if not isinstance(data.get("tickets"), list):
        return "The report has no tickets."
    old = {t["id"]: t for t in view.facts["tickets"]}
    for t in tickets:
        if t.get("id") in fixed:
            return f"Ticket {t['id']} {fixed[t['id']]}: leave it out of your report."
        if t.get("id") == r.get("skip"):
            return f"Ticket {t['id']} is skipped: leave it out."
        if t.get("id") == taken and (taken in changed or _differs(old[taken], t)):
            return f"Ticket {taken} is with its builder, who read it already: leave it as it is, or drop it."
        if t.get("id") in old and t["id"] not in changed and _differs(old[t["id"]], t):
            return f"Ticket {t['id']} has another title or other blockers now: name it under `changed`, and store its draft."
    return ticket_problem(view, tickets, _cap(view), there=fixed) if tickets else ""


def _differs(old, new) -> bool:
    return old["title"] != new.get("title") or (old.get("blocked_by") or []) != (new.get("blocked_by") or [])


def _change_of(view, data, tickets, changed) -> dict:
    """The fact `change`. Nothing of it holds before the owner approved it."""
    f, fixed, now = view.facts, _fixed(view), {t["id"]: t for t in _tickets_now(view)}
    r, b, ids = f["request"], f.get("build") or {}, [t["id"] for t in tickets]
    added = [i for i in ids if i not in now]
    changed = [t["id"] for t in tickets if t["id"] in now and t["id"] in changed]
    dropped = [i for i in now if i not in ids and i not in fixed]
    rows = []
    for t in tickets:
        old = now.get(t["id"]) or {}
        keep = ("jira", "n", "behind") if t["id"] in changed or t["id"] == r.get("redo") else ("jira", "n", "behind", "pr", "state")
        rows.append({**t, **{k: old[k] for k in keep if k in old}, **({"behind": True} if t["id"] in changed and old.get("jira") else {})})
    close = [now[r["redo"]]["pr"]] if r.get("redo") in now and now[r["redo"]].get("state") == "open" else []
    if b.get("pr") and b["at"] != "merge" and b["ticket"] in now and b["ticket"] not in fixed:      # the draft of the ticket at hand
        t = next((t for t in rows if t["id"] == b["ticket"]), None)
        if not t or any(now.get(x, {}).get("state") != "merged" for x in t.get("blocked_by") or []):
            close.append(b["pr"])
    return {"tickets": rows, "fixed": list(fixed), "added": added, "changed": changed, "dropped": dropped, "close": close,
            "gone": [*(f.get("gone") or []), *(now[i]["jira"] for i in dropped if now[i].get("jira"))],
            "phases": _phases(data) if data.get("phases") is not None else f.get("phases") or []}


def _change_head(view, change, what, summary) -> str:
    rows, now, fixed = {t["id"]: t for t in change["tickets"]}, {t["id"]: t for t in _tickets_now(view)}, _fixed(view)
    r = view.facts["request"]
    stays = [f"{i} {t['title']}" + (f" ({'merged' if fixed[i] == 'is merged' else 'its pull request is open'})" if i in fixed else
                                    " (built again)" if i == r.get("redo") else "")
             for i, t in now.items() if i not in change["changed"] + change["dropped"]]
    lists = [("Added", [_row(rows[i]) for i in change["added"]]),
             ("Changed", [_row(rows[i]) + (f": {what[i]}" if what.get(i) else "") for i in change["changed"]]),
             ("Dropped", [f"{i} {now[i]['title']}" for i in change["dropped"]])]
    out = [f"Change request for {view.goal.get('title')}:\n{_lines(r['texts'], 'the request')}", summary]
    out += [f"{name}:\n{_lines(xs, 'the documents')}" for name, xs in lists if xs] or ["No ticket changes."]
    if stays:
        out.append("Stays as it is:\n" + _lines(stays, "the documents"))
    if change["phases"] != (view.facts.get("phases") or []):
        out.append("Later phases:\n" + (_lines([f"{p['title']}: {p['what']}" for p in change["phases"]], "spec.md") or "- none"))
    out += [f"Closed when you approve: {url}" for url in change["close"]]
    if _to_jira(view, change):
        out.append(_jira_line(change["tickets"], change["gone"]))
    return "\n".join(filter(None, out))


def _to_jira(view, change) -> bool:
    """The feature has issues in Jira, and this change makes them out of date."""
    known = view.registry.effect_def(CREATE) and view.registry.effect_def(UPDATE)
    return bool(known and (change["gone"] or any(t.get("jira") for t in [*view.facts["tickets"], *change["tickets"]]))
                and (change["gone"] or any(_jira_left(change["tickets"]))))


def change_options(view) -> list:
    change = view.facts["change"]
    jira, redo = _to_jira(view, change), "has an open pull request" in _fixed(view).values()
    plain = not (jira and _pack(view).config["builder_reads_jira"])
    return [x for x, there in (("approve", plain), ("jira", jira), ("redo", redo), ("change", True), ("drop", True)) if there]


# --- its end

def _was_merged(view, url) -> list:
    """The pull request a request wanted closed is merged: the request starts again, because merged work stays."""
    tickets = [{**t, "state": "merged"} if t.get("pr") == url else t for t in view.facts["tickets"]]
    r = {k: v for k, v in view.facts["request"].items() if k != "redo"}
    b = view.facts.get("build") or {}
    if b.get("pr") == url and not any(t.get("pr") == url for t in tickets):
        tickets = [{**t, "pr": url, "state": "merged"} if t["id"] == b["ticket"] else t for t in tickets]
    return _go(view, "since", f"{url} is merged by now", tickets=tickets, request=r, change=None)


def _no_draft(view, why) -> list:
    """The replan job named a ticket it stored no draft for. Nothing was changed yet, so it does that first."""
    return _go(view, "replan", "a draft is missing", change=None, problem={
        "step": "replan", "text": f"In your drafts {why}. Store the draft of every ticket that is new or changed.", "jobs": []})


def after_adopt(view, job, now):
    """The drafts are the documents now, and the list of the request is the list of the feature."""
    if not _over(job):
        return []
    if _data(job).get("missing"):
        return _no_draft(view, _data(job)["missing"])
    if _data(job).get("merged"):
        return _was_merged(view, _data(job)["merged"])
    f = view.facts
    r, c, b = f["request"], f["change"], f.get("build")
    if b and (b["ticket"] == r.get("redo") or (b["ticket"] in c["changed"] and b.get("at") == "merge")):
        b = {"ticket": b["ticket"], "at": "hand" if _pack(view).config["builder"] else "build", "n": b["n"] + 1, "pr": "", "findings": [], "problem": ""}
    elif b and b["ticket"] in c["changed"]:
        b = {**{k: v for k, v in b.items() if k != "paused"}, "at": "hand" if _pack(view).config["builder"] else "build", "findings": [],
             "problem": "The ticket was changed after its work began: read it again, and change what is there where it needs it."}
    if b and b["ticket"] in (r.get("redo"), *c["changed"]):
        b = _more_runs(view, {**b, **({"allowed": f["build"]["allowed"]} if f["build"].get("allowed") else {})})
    line = ASKED if r["by"] == "owner" else "A change was made: "
    facts = {"tickets": [t for t in _tickets_now(view) if t["id"] in c["fixed"]] + c["tickets"], "phases": c["phases"], "gone": c["gone"] or None,
             "build": b, "changes": [*(f.get("changes") or []), *(line + x for x in r["texts"])],
             "request": None, "change": None, "change_card": None}
    if f.get("said"):
        return _with(_go(view, None, "", **facts), _begin(view, [], "turn"))
    return _go(view, None, "", **facts)


def _reopen(view, text) -> CreateGoal:
    """A finished feature goes on as a new goal: with its documents, its merged tickets and what was decided."""
    f = view.facts
    diffs = [{**d, **({"answer": _settled(view, d)} if d.get("kind") == "built differently" else {})} for d in f.get("differences") or []]
    keep = {k: f[k] for k in ("commit", "unread", "assumptions", "parent", "phases", "named", "gone") if f.get(k)}
    return CreateGoal(kind=view.kind, title=view.goal.get("title") or "", parent=view.id, inputs=view.inputs, words=text, by="you", step="take-over",
                      facts={**keep, "tickets": _tickets_now(view), "differences": diffs, "before": _decided(view), "plan_given": True,
                             # `look_after` is not called in a pass that takes words, and the first one may: another message can be there
                             "watched": True, "take_over": True, "requests": 1, "request": {"n": 1, "texts": [text], "own": [text], "by": "owner", "back": "end.dropped",
                                                                          "known": [d["id"] for d in diffs if d.get("kind")]},
                             "progress": f"Goes on from {view.id}. A change request is worked on."})


def after_take_over(view, job, now):
    return _go(view, None, "", take_over=None) if _reported(job) else []
