"""Pack loader (CONTRACTS § 7, § 8).

    pack = load_pack("path/to/pack")                 # one pack, checked on its own
    reg = load_packs(["packs/core", "packs/dev"])    # all packs, checked together -> Registry

A pack folder: `pack.toml`, `workers/*.toml`, `workflows/*.toml`, `hooks.py`, `adapters/*.py`,
`prompts/*.md`, `tests/*.json`. Every rejection raises `LoadError` with a message that starts
`<file>: <field>: …`. The `parse_*` functions are pure (dict in, object out); `load_*` read
the files. `hooks.py` is imported at load time (hooks must be pure, CONTRACTS § 7); adapter
classes are only checked for a file unless `import_adapters=True` or `Registry.load_class`.

Adapter class names: `adapters.<file>.<Class>` (or `adapters.<file>:<Class>`) is a file in the
pack; anything else is an importable module path such as `roci.telegram.effect.TelegramSend`.

Effect kinds `telegram.send`, `herdr.space` and `roci.restart` are built in (the core provides them), so a pack
may use them without declaring them; a pack that declares one overrides the built-in policy.

Agents (`agents/<name>.toml`, CONTRACTS § 8): the programs a worker runs on (the core pack ships
`claude` and `codex`). A worker lists `agents = [...]` (the first is its default) and `[args]` per
agent; its `kickoff` / `resume` / `cleanup` may use `{prefix}`, the agent's command prefix. A worker
file that still says `host = "claude" | "codex"` loads as `agents = [host]`. The registry hands out
a worker bound to one agent (`registry.worker(name, agent=…)`: `host` = that agent, `args` = its args,
`{prefix}` filled); `registry.workers` holds each worker bound to its default agent. An alias
`<worker>-<agent>` pins that agent (`resolve`). The core pack's agents are always available, as the
built-in effects are, so a pack loaded without the core pack can still name them. The question
view uses the registry to display the agent of the saved question's job.
"""

from __future__ import annotations

import re

import glob
import hashlib
import importlib
import importlib.util
import os
import sys
import tomllib
from dataclasses import replace

from . import ids
from .engine.templates import ROOTS, paths as template_paths
from .model import (END_TARGETS, JOB_OUTCOMES, STEP_TYPES, AgentDef, Pack, Step, WorkerDef, Workflow,
                    validate_question)


class LoadError(Exception):
    pass


BUILTIN_EFFECTS = {
    "telegram.send": {"kind": "telegram.send", "class": None, "policy": "auto", "pack": None},
    "herdr.space": {"kind": "herdr.space", "class": None, "policy": "auto", "pack": None},
    "roci.restart": {"kind": "roci.restart", "class": None, "policy": "auto", "pack": None},
}

_COMMON_KEYS = {"type", "enter", "on", "note", "fires", "moves"}
_STEP_KEYS = {
    "job": {"worker", "mode", "inputs", "retries", "kind", "machine", "auto_merge", "more_inputs", "do", "then"},
    "wait": {"for", "do", "after"},
    "ask": {"text", "tags", "options", "allow_text", "questions", "offer"},
    "effect": {"effect", "payload", "resume_on_decline"},
    "fanout": {"items", "start_all"},
    "manager": {"for", "do"},
}
_REQUIRED_ON = {
    "job": JOB_OUTCOMES,
    "effect": ("sent", "declined", "failed"),
    "fanout": ("all_done", "any_dropped"),
}
_WORKFLOW_KEYS = {"name", "handles", "start", "manager_may", "step", "description", "peers", "announce",
                  "manager", "title", "starts", "close_after", "allow_auto_merge", "allow_edit_words", "said", "always"}
_HOSTS = ("claude", "codex", "agy", "none")
_SESSION_KINDS = ("assign", "lookup", "none")
_AGENT_NAME_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789-")
# The core pack's agents: always loadable, so any registry can name claude and codex.
BUILTIN_AGENTS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                  "packs", "core", "agents")


def _err(path, field, msg):
    return LoadError(f"{path}: {field}: {msg}")


def _read_toml(path: str) -> dict:
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise LoadError(f"{path}: toml: {e}") from None
    except OSError as e:
        raise LoadError(f"{path}: file: {e.strerror}") from None


def _str(d, key, path, field, required=True, default=None):
    v = d.get(key, default)
    if v is None and not required:
        return None
    if not isinstance(v, str) or not v:
        raise _err(path, field, "must be a non-empty string")
    return v


def _str_list(v, path, field):
    if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
        raise _err(path, field, "must be a list of strings")
    return list(v)


# --- workflows --------------------------------------------------------------------

def _parse_after(v, path, field):
    if not isinstance(v, str) or "->" not in v:
        raise _err(path, field, "must look like '<n><m|h|d> -> <target>'")
    dur, target = (s.strip() for s in v.split("->", 1))
    try:
        seconds = ids.parse_duration(dur)
    except ValueError as e:
        raise _err(path, field, str(e)) from None
    if not target:
        raise _err(path, field, "needs a target after '->'")
    return (seconds, target, v)


def _parse_step(sid: str, d, path: str) -> Step:
    f = f"step.{sid}"
    if not isinstance(d, dict):
        raise _err(path, f, "must be a table")
    t = d.get("type")
    if t not in STEP_TYPES:
        raise _err(path, f"{f}.type", f"unknown step type {t!r} (want one of {', '.join(STEP_TYPES)})")
    unknown = set(d) - _COMMON_KEYS - _STEP_KEYS[t]
    if unknown:
        raise _err(path, f"{f}.{sorted(unknown)[0]}", f"unknown field for a {t} step")
    on = d.get("on", {})
    if not isinstance(on, dict) or not all(isinstance(x, str) and x for x in on.values()):
        raise _err(path, f"{f}.on", "must be a table of outcome = target")
    enter = []
    seen = set()
    for i, e in enumerate(d.get("enter", [])):
        if not isinstance(e, str) or not e:
            raise _err(path, f"{f}.enter[{i}]", "must be '<kind>:<arg>'")
        kind, _, arg = e.partition(":")
        if kind in seen:
            raise _err(path, f"{f}.enter[{i}]", f"effect kind {kind!r} entered twice")
        seen.add(kind)
        enter.append((kind, arg or None))
    s = Step(id=sid, type=t, on=dict(on), enter=enter, raw=dict(d))
    s.note = _str(d, "note", path, f"{f}.note", required=False)
    s.fires = _str_list(d.get("fires", []), path, f"{f}.fires")
    for i, e in enumerate(s.fires):
        if e.partition(":")[2] not in ("", "auto", "tap"):
            raise _err(path, f"{f}.fires[{i}]", "must be '<kind>', '<kind>:auto' or '<kind>:tap'")
    s.moves = d.get("moves", {})
    if not isinstance(s.moves, dict) or not all(isinstance(x, str) and x for x in s.moves.values()):
        raise _err(path, f"{f}.moves", "must be a table of target = when")
    s.moves = dict(s.moves)
    if t == "job":
        s.worker = _str(d, "worker", path, f"{f}.worker")
        s.mode = d.get("mode", "run")
        if s.mode not in ("run", "cleanup"):
            raise _err(path, f"{f}.mode", "must be run or cleanup")
        s.inputs = d.get("inputs", {})
        if not isinstance(s.inputs, dict):
            raise _err(path, f"{f}.inputs", "must be a table")
        s.retries = d.get("retries", 0)
        if not isinstance(s.retries, int) or isinstance(s.retries, bool) or s.retries < 0:
            raise _err(path, f"{f}.retries", "must be a whole number >= 0")
        s.kind = _str(d, "kind", path, f"{f}.kind", required=False)
        s.machine = _str(d, "machine", path, f"{f}.machine", required=False)
        s.auto_merge = d.get("auto_merge")
        if s.auto_merge is not None and not isinstance(s.auto_merge, (bool, str)):
            raise _err(path, f"{f}.auto_merge", "must be true, false or a template")
        s.more_inputs = _str(d, "more_inputs", path, f"{f}.more_inputs", required=False)
        s.do = _str(d, "do", path, f"{f}.do", required=False)
        s.then = _str(d, "then", path, f"{f}.then", required=False)
    elif t in ("wait", "manager"):
        s.for_ = _str_list(d.get("for", []), path, f"{f}.for")
        s.do = _str(d, "do", path, f"{f}.do", required=False)
        if "after" in d:
            s.after = _parse_after(d["after"], path, f"{f}.after")
        if t == "wait" and not s.for_ and not s.after:
            raise _err(path, f"{f}.for", "a wait step needs 'for' or 'after'")
        if t == "wait" or s.for_:
            for k in on:
                if k not in s.for_:
                    raise _err(path, f"{f}.on.{k}", f"{k!r} is not in 'for'")
    elif t == "ask":
        s.text = _str(d, "text", path, f"{f}.text")
        s.tags = _str_list(d.get("tags", []), path, f"{f}.tags")
        s.allow_text = bool(d.get("allow_text", False))
        s.offer = _str(d, "offer", path, f"{f}.offer", required=False)
        if "questions" in d:
            _parse_questions(s, d, path, f)
            return s
        opts = d.get("options")
        if not isinstance(opts, list) or not 1 <= len(opts) <= 6:
            raise _err(path, f"{f}.options", "must be a list of 1 to 6 {id, label}")
        oids = []
        for i, o in enumerate(opts):
            if not isinstance(o, dict) or not isinstance(o.get("id"), str) or not o["id"]:
                raise _err(path, f"{f}.options[{i}].id", "is required")
            if not isinstance(o.get("label"), str) or not o["label"]:
                raise _err(path, f"{f}.options[{i}].label", "is required")
            if o["id"] in oids:
                raise _err(path, f"{f}.options[{i}].id", f"duplicate id {o['id']!r}")
            oids.append(o["id"])
        s.options = [dict(o) for o in opts]
        for oid in oids:
            if oid not in on:
                raise _err(path, f"{f}.on.{oid}", "outcome has no transition")
        for k in on:
            if k not in oids and k != "text":
                raise _err(path, f"{f}.on.{k}", f"{k!r} is not an option id")
    elif t == "effect":
        s.resume_on_decline = d.get("resume_on_decline", False)
        if not isinstance(s.resume_on_decline, bool):
            raise _err(path, f"{f}.resume_on_decline", "must be true or false")
        if s.resume_on_decline and on.get("declined") != "end.parked":
            raise _err(path, f"{f}.resume_on_decline", "needs on.declined = 'end.parked'")
        s.effect = _str(d, "effect", path, f"{f}.effect")
        s.payload = d.get("payload", {})
        if not isinstance(s.payload, dict):
            raise _err(path, f"{f}.payload", "must be a table")
    elif t == "fanout":
        s.items = _str(d, "items", path, f"{f}.items")
        s.start_all = d.get("start_all", False)
        if not isinstance(s.start_all, bool):
            raise _err(path, f"{f}.start_all", "must be true or false")
    for outcome in _REQUIRED_ON.get(t, ()):
        if outcome not in on:
            raise _err(path, f"{f}.on.{outcome}", "outcome has no transition")
    if t in _REQUIRED_ON:
        for k in on:
            if k not in _REQUIRED_ON[t]:
                raise _err(path, f"{f}.on.{k}", f"{k!r} is not an outcome of a {t} step")
    return s


_QUESTION_KEYS = {"id", "text", "options", "allow_text"}


def _parse_questions(s: Step, d: dict, path: str, f: str) -> None:
    """An ask step with several questions: a list in the file, or the hook that makes it."""
    if "options" in d:
        raise _err(path, f"{f}.options", "an ask has options or questions, not both")
    if "allow_text" in d:
        raise _err(path, f"{f}.allow_text", "belongs to each of questions: say it of each question")
    s.questions = qs = d["questions"]
    if not isinstance(qs, str) or not qs:
        for i, q in enumerate(qs if isinstance(qs, list) else []):
            unknown = set(q) - _QUESTION_KEYS if isinstance(q, dict) else ()
            if unknown:
                raise _err(path, f"{f}.questions[{i}].{sorted(unknown)[0]}", "unknown field")
            opts = q.get("options") if isinstance(q, dict) else None
            for n, o in enumerate(opts if isinstance(opts, list) else []):
                for key in ("id", "label"):
                    if not isinstance(o, dict) or not isinstance(o.get(key), str) or not o[key]:
                        raise _err(path, f"{f}.questions[{i}].options[{n}].{key}", "is required")
        errs = validate_question({"text": s.text, "questions": qs if isinstance(qs, list) else []})
        if errs:
            raise _err(path, f"{f}.questions", "; ".join(errs))
    if "answered" not in s.on:
        raise _err(path, f"{f}.on.answered", "outcome has no transition")
    for k in s.on:
        if k != "answered":
            raise _err(path, f"{f}.on.{k}", "the only outcome of an ask with questions is 'answered'")


def parse_workflow(data: dict, path: str, pack: str | None = None, hooks=None,
                   check_hooks: bool = True) -> Workflow:
    """Check and build a workflow from its parsed TOML. `hooks` is the pack's hooks module."""
    unknown = set(data) - _WORKFLOW_KEYS
    if unknown:
        raise _err(path, sorted(unknown)[0], "unknown field")
    name = _str(data, "name", path, "name")
    handles = _str_list(data.get("handles", []), path, "handles")
    start = _str(data, "start", path, "start")
    steps_raw = data.get("step")
    if not isinstance(steps_raw, dict) or not steps_raw:
        raise _err(path, "step", "a workflow needs at least one [step.<id>]")
    steps = {}
    for sid, d in steps_raw.items():
        reserved = sid.startswith("end.") or (sid == "manager" and isinstance(d, dict)
                                               and d.get("type") != "manager")
        if reserved:
            raise _err(path, f"step.{sid}", "this id is reserved")
        steps[sid] = _parse_step(sid, d, path)
    if start not in steps:
        raise _err(path, "start", f"no step {start!r}")
    peers = _str(data, "peers", path, "peers", required=False)
    if peers and check_hooks and not callable(getattr(hooks, peers, None)):
        raise _err(path, "peers", f"hook {peers!r} is not in hooks.py")
    always = _str(data, "always", path, "always", required=False)
    if always and check_hooks and not callable(getattr(hooks, always, None)):
        raise _err(path, "always", f"hook {always!r} is not in hooks.py")
    said = data.get("said")
    if said is not None:
        if not isinstance(said, dict):
            raise _err(path, "said", "must be a table with take and do")
        for k in said:
            if k not in ("take", "do", "label"):
                raise _err(path, f"said.{k}", "unknown field")
        _str(said, "label", path, "said.label", required=False)
        for k in ("take", "do"):
            hook = _str(said, k, path, f"said.{k}")
            if check_hooks and not callable(getattr(hooks, hook, None)):
                raise _err(path, f"said.{k}", f"hook {hook!r} is not in hooks.py")
    may = _str_list(data.get("manager_may", []), path, "manager_may")
    for m in may:
        if m not in steps:
            raise _err(path, "manager_may", f"no step {m!r}")
    close_after = _str_list(data.get("close_after", []), path, "close_after")
    for m in close_after:
        if m not in steps:
            raise _err(path, "close_after", f"no step {m!r}")
    announce = data.get("announce")
    if announce is not None and announce is not False and not (isinstance(announce, str) and announce.strip()):
        raise _err(path, "announce", "must be false or a non-empty text")
    for p in template_paths(announce if isinstance(announce, str) else ""):
        if p.split(".")[0] not in ("goal", "facts"):
            raise _err(path, "announce", f"template {{{p}}} must start with goal or facts")
    manager = data.get("manager", True)
    if not isinstance(manager, bool):
        raise _err(path, "manager", "must be true or false")
    if not manager:
        if may:
            raise _err(path, "manager_may", "a workflow with manager = false has no manager")
        if "manager" in steps:
            raise _err(path, "step.manager", "a workflow with manager = false has no manager step")

    def target_ok(t):
        return t in steps or t in END_TARGETS or (t == "manager" and manager)

    for s in steps.values():
        for outcome, tgt in s.on.items():
            if not target_ok(tgt):
                raise _err(path, f"step.{s.id}.on.{outcome}", f"transition to missing step {tgt!r}")
        if s.after and not target_ok(s.after[1]):
            raise _err(path, f"step.{s.id}.after", f"transition to missing step {s.after[1]!r}")
        for tgt in s.moves:
            if not target_ok(tgt):
                raise _err(path, f"step.{s.id}.moves.{tgt}", f"move to missing step {tgt!r}")
        for field_name, value in (("inputs", s.inputs), ("payload", s.payload), ("text", s.text),
                                  ("machine", s.machine), ("auto_merge", s.auto_merge),
                                  ("questions", s.questions)):
            for p in template_paths(value):
                parts = p.split(".")
                if parts[0] not in ROOTS:
                    raise _err(path, f"step.{s.id}.{field_name}",
                               f"template {{{p}}} must start with {', '.join(ROOTS)}")
                if parts[0] in ("result", "answers") and (len(parts) < 2 or parts[1] not in steps):
                    raise _err(path, f"step.{s.id}.{field_name}", f"template {{{p}}} names no step")
        if check_hooks:
            needed = []
            if s.worker == "@route":
                needed.append(("worker", "route"))
            if s.do:
                needed.append(("do", s.do))
            if s.then:
                needed.append(("then", s.then))
            if s.items:
                needed.append(("items", s.items))
            if s.more_inputs:
                needed.append(("more_inputs", s.more_inputs))
            if isinstance(s.questions, str):
                needed.append(("questions", s.questions))
            if s.offer:
                needed.append(("offer", s.offer))
            for field_name, hook in needed:
                if hooks is None:
                    raise _err(path, f"step.{s.id}.{field_name}", f"hook {hook!r} needs a hooks.py")
                if not callable(getattr(hooks, hook, None)):
                    raise _err(path, f"step.{s.id}.{field_name}", f"hook {hook!r} is not in hooks.py")
    allow_auto_merge = data.get("allow_auto_merge", False)
    if not isinstance(allow_auto_merge, bool):
        raise _err(path, "allow_auto_merge", "must be true or false")
    allow_edit_words = data.get("allow_edit_words", False)
    if not isinstance(allow_edit_words, bool):
        raise _err(path, "allow_edit_words", "must be true or false")
    words = {k: _str(data, k, path, k, required=False) for k in ("title", "description", "starts")}
    return Workflow(name=name, handles=handles, start=start, steps=steps, manager_may=may,
                    peers=peers, said=said, always=always, announce=announce, manager=manager, close_after=close_after,
                    allow_auto_merge=allow_auto_merge, allow_edit_words=allow_edit_words,
                    pack=pack, path=path, raw=data, **words)


# --- agents --------------------------------------------------------------------------

_AGENT_KEYS = {"name", "title", "words", "program", "base_args", "prefix", "session",
               "start_session_args", "title_args", "resume_args", "headless_args", "prompt_flag",
               "login_check", "login_fix", "model_check", "model_flag"}


def parse_agent(data: dict, path: str, pack: str | None = None) -> AgentDef:
    unknown = set(data) - _AGENT_KEYS
    if unknown:
        raise _err(path, sorted(unknown)[0], "unknown field")
    name = _str(data, "name", path, "name")
    if not set(name) <= _AGENT_NAME_CHARS:
        raise _err(path, "name", "must be lower-case letters, digits and -")
    lists = {}
    for k in ("words", "base_args", "start_session_args", "title_args", "resume_args", "headless_args"):
        v = data.get(k, [])
        if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
            raise _err(path, k, "must be a list of strings")
        lists[k] = list(v)
    session = data.get("session", "none")
    if session not in _SESSION_KINDS:
        raise _err(path, "session", f"must be one of {', '.join(_SESSION_KINDS)}")
    if session in ("assign", "lookup") and not any("{id}" in a for a in lists["resume_args"]):
        raise _err(path, "resume_args", "an agent with session ids needs {id} in resume_args")
    if session == "assign" and not any("{id}" in a for a in lists["start_session_args"]):
        raise _err(path, "start_session_args", "session = assign needs {id} in start_session_args")
    texts = {}
    for k, default in (("title", name.capitalize()), ("prefix", "/"), ("prompt_flag", ""),
                       ("login_check", "none"), ("login_fix", ""), ("model_check", "none"),
                       ("model_flag", "--model")):
        v = data.get(k, default)
        if not isinstance(v, str):
            raise _err(path, k, "must be a string")
        texts[k] = v
    return AgentDef(name=name, program=_str(data, "program", path, "program"), session=session,
                    words=[w.strip().lower() for w in lists.pop("words")], pack=pack, path=path,
                    **lists, **texts)


def load_builtin_agents() -> dict:
    out = {}
    for f in sorted(glob.glob(os.path.join(BUILTIN_AGENTS_DIR, "*.toml"))):
        a = parse_agent(_read_toml(f), f, "core")
        out[a.name] = a
    return out


# --- workers -------------------------------------------------------------------------

def _str_list_or_err(v, path, field):
    if not isinstance(v, list) or not all(isinstance(a, str) for a in v):
        raise _err(path, field, "must be a list of strings")
    return list(v)


def parse_worker(data: dict, path: str, pack: str | None = None) -> WorkerDef:
    name = _str(data, "name", path, "name")
    backend = _str(data, "backend", path, "backend")
    cap = data.get("cap", 1)
    if not isinstance(cap, int) or isinstance(cap, bool) or cap < 1:
        raise _err(path, "cap", "must be a whole number >= 1")
    host = data.get("host")
    if host is not None and host not in _HOSTS:
        raise _err(path, "host", f"must be one of {', '.join(_HOSTS)}")
    agents = data.get("agents")
    if agents is not None:
        if host is not None:
            raise _err(path, "host", "a worker names its agents in `agents`, not `host` too")
        if not isinstance(agents, list) or not agents or not all(isinstance(a, str) and a for a in agents):
            raise _err(path, "agents", "must be a non-empty list of agent names")
        if len(set(agents)) != len(agents):
            raise _err(path, "agents", "names an agent twice")
        agents = list(agents)
    else:
        agents = [host] if host not in (None, "none") else []      # compat: `host = "claude"`
    raw_args = data.get("args", [])
    agent_args = {}
    if isinstance(raw_args, dict):
        if not agents:
            raise _err(path, "args", "args per agent need `agents`")
        for k, v in raw_args.items():
            if k not in agents:
                raise _err(path, f"args.{k}", f"{k!r} is not in agents")
            agent_args[k] = _str_list_or_err(v, path, f"args.{k}")
        args = agent_args.get(agents[0], [])
    else:
        args = _str_list_or_err(raw_args, path, "args")
        agent_args = {a: list(args) for a in agents}
    for a in agents:
        agent_args.setdefault(a, [])
    raw_role_args = data.get("role_args", {})
    role_args = {}
    if raw_role_args:
        if not isinstance(raw_role_args, dict):
            raise _err(path, "role_args", "must be a table of role -> args")
        for rname, rval in raw_role_args.items():
            if not isinstance(rname, str) or not rname.strip():
                raise _err(path, "role_args", "role names must be non-empty strings")
            if isinstance(rval, dict):
                if not agents:
                    raise _err(path, f"role_args.{rname}", "per-agent role_args need `agents`")
                per_agent = {}
                for k, v in rval.items():
                    if k not in agents:
                        raise _err(path, f"role_args.{rname}.{k}", f"{k!r} is not in agents")
                    per_agent[k] = _str_list_or_err(v, path, f"role_args.{rname}.{k}")
                role_args[rname] = per_agent
            else:
                lst = _str_list_or_err(rval, path, f"role_args.{rname}")
                role_args[rname] = {a: list(lst) for a in agents} if agents else lst
    delegates = data.get("delegates", [])
    if not isinstance(delegates, list) or not all(isinstance(d, str) and d.strip() for d in delegates):
        raise _err(path, "delegates", "must be a list of non-empty role names")
    delegates = [d.strip() for d in delegates]
    texts = {}
    for k in ("kickoff", "resume", "cleanup"):
        v = data.get(k, "")
        if not isinstance(v, str):
            raise _err(path, k, "must be a string")
        texts[k] = v
    live = data.get("live", False)
    if not isinstance(live, bool):
        raise _err(path, "live", "must be true or false")
    allow_auto_merge = data.get("allow_auto_merge", False)
    if not isinstance(allow_auto_merge, bool):
        raise _err(path, "allow_auto_merge", "must be true or false")
    cwd = data.get("cwd")
    if cwd is not None and not isinstance(cwd, str):
        raise _err(path, "cwd", "must be a string")
    adapter = _str(data, "adapter", path, "adapter", default="native")
    cap_group = data.get("cap_group")
    if cap_group is not None and (not isinstance(cap_group, str) or not cap_group.strip()):
        raise _err(path, "cap_group", "must be a non-empty string")
    aliases = data.get("aliases", [])
    if not isinstance(aliases, list) or not all(isinstance(a, str) and a.strip() for a in aliases):
        raise _err(path, "aliases", "must be a list of non-empty strings")
    words = {}
    for k, most in (("title", 60), ("role", 200), ("team", 60), ("icon", 8)):
        v = data.get(k, "")
        if not isinstance(v, str) or len(v.strip()) > most:
            raise _err(path, k, f"must be text of at most {most} characters")
        words[k] = v.strip()
    return WorkerDef(name=name, backend=backend, cwd=cwd, cap=cap, host=agents[0] if agents else "none",
                     args=list(args), adapter=adapter, live=live, pack=pack, path=path, raw=data,
                     cap_group=cap_group.strip() if cap_group else None,
                     aliases=[a.strip() for a in aliases], agents=agents, agent_args=agent_args,
                     role_args=role_args, delegates=delegates, allow_auto_merge=allow_auto_merge,
                     **texts, **words)


def bind_worker(w: WorkerDef, agent: AgentDef | None, role: str | None = None) -> WorkerDef:
    """`w` bound to one agent (and optional `role` for per-role model/effort overrides): `host` = the
    agent, `args` = role override args when defined else the agent's args, `{prefix}` filled in the
    kickoff, resume and cleanup texts. An agentless worker (or `agent` None) still resolves role_args
    when present."""
    if agent is None or not w.agents:
        if role and isinstance(w.role_args.get(role), list):
            return replace(w, args=list(w.role_args[role]))
        return w

    def fill(text):
        return text.replace("{prefix}", agent.prefix) if isinstance(text, str) else text

    chosen_args = None
    if role and isinstance(w.role_args.get(role), dict):
        chosen_args = w.role_args[role].get(agent.name)
    if chosen_args is None:
        chosen_args = w.agent_args.get(agent.name) or []
    return replace(w, host=agent.name, args=list(chosen_args),
                   kickoff=fill(w.kickoff), resume=fill(w.resume), cleanup=fill(w.cleanup))


# --- pack.toml -------------------------------------------------------------------------

def _rows(data, key, path, required: tuple, where: str = ""):
    """The tables under `key`. `where` is what an error puts before the key (`intake[0].`)."""
    rows = data.get(key, [])
    if not isinstance(rows, list):
        raise _err(path, where + key, "must be a list of tables")
    for i, r in enumerate(rows):
        if not isinstance(r, dict):
            raise _err(path, f"{where}{key}[{i}]", "must be a table")
        for k in required:
            if not isinstance(r.get(k), str) or not r[k]:
                raise _err(path, f"{where}{key}[{i}].{k}", "is required")
    return [dict(r) for r in rows]


# A named space group (`space = { ticket = "builds" }`): every goal of those kinds shares space
# `roci-<group>`, shown as "Roci · <group>".
_SPACE_GROUP = re.compile(r"[a-z][a-z0-9-]{0,23}")
_SPACE_INPUT = re.compile(r"[a-z][a-z0-9_]{0,31}")


# A field of an intake entry's start form (`fields`, optional): the board draws one box per field and
# sends the values as the goal's inputs under these names.
FIELD_KINDS = ("text", "long_text", "link", "links", "choice")
_FIELD_KEYS = {"name", "label", "kind", "required", "required_from", "watch", "options", "options_from"}
_FORM_INPUTS = ("agent", "ai", "machine")     # inputs the board's form sets with its own selectors


def _check_fields(entry: dict, path: str, where: str) -> None:
    rows = _rows(entry, "fields", path, ("name", "label", "kind"), where)
    seen = set()
    for i, f in enumerate(rows):
        at = f"{where}fields[{i}]"
        unknown = set(f) - _FIELD_KEYS
        if unknown:
            raise _err(path, f"{at}.{sorted(unknown)[0]}", "unknown key for a field")
        name, kind = f["name"], f["kind"]
        if not _SPACE_INPUT.fullmatch(name):
            raise _err(path, f"{at}.name", "must be an input key name (a-z 0-9 _)")
        if name in _FORM_INPUTS:
            raise _err(path, f"{at}.name", f"{name!r} is an input the form itself sets")
        if name in seen:
            raise _err(path, f"{at}.name", f"{name!r} is there twice")
        seen.add(name)
        if kind not in FIELD_KINDS:
            raise _err(path, f"{at}.kind", f"unknown kind {kind!r} (want one of {', '.join(FIELD_KINDS)})")
        for k in ("required", "watch"):
            if not isinstance(f.get(k, False), bool):
                raise _err(path, f"{at}.{k}", "must be true or false")
        _str(f, "required_from", path, f"{at}.required_from", required=False)
        given = [k for k in ("options", "options_from") if k in f]
        if kind != "choice":
            if given:
                raise _err(path, f"{at}.{given[0]}", "only a choice has options")
            continue
        if len(given) != 1:
            raise _err(path, f"{at}.options", "a choice needs either options or options_from")
        if "options_from" in f:
            _str(f, "options_from", path, f"{at}.options_from")
        elif not _str_list(f["options"], path, f"{at}.options"):
            raise _err(path, f"{at}.options", "needs at least one")


def option_names(value) -> list:
    """The options a choice field takes from a pack config value: a list of words, or of tables
    with a `name` (only the name is an option). Anything else gives none."""
    names = [x.get("name") if isinstance(x, dict) else x for x in (value if isinstance(value, list) else [])]
    return [n for n in names if isinstance(n, str) and n]


def parse_pack_toml(data: dict, path: str, folder: str) -> Pack:
    name = _str(data, "name", path, "name")
    version = str(data.get("version", "0"))
    intake = _rows(data, "intake", path, ("kind", "workflow"))
    for i, it in enumerate(intake):
        _check_fields(it, path, f"intake[{i}].")
    answerer = _str(data, "answerer", path, "answerer", required=False)
    space = data.get("space", "shared")
    space_by_input = _str(data, "space_by_input", path, "space_by_input", required=False)
    if space_by_input and not _SPACE_INPUT.fullmatch(space_by_input):
        raise _err(path, "space_by_input", "must be an input key name (a-z 0-9 _)")
    def _policy_ok(v):
        return v in ("per_goal", "shared") or (isinstance(v, str) and bool(_SPACE_GROUP.fullmatch(v))
                                               and not re.fullmatch(r"g\d+", v))
    if isinstance(space, dict):
        for k, v in space.items():
            if not _policy_ok(v):
                raise _err(path, f"space.{k}", "must be per_goal, shared or a group name (a-z 0-9 -)")
    elif not _policy_ok(space):
        raise _err(path, "space", "must be per_goal, shared, a group name, or a table of kind = policy")
    triggers = _rows(data, "trigger", path, ("name", "class"))
    for i, t in enumerate(triggers):
        iv = t.get("interval_s", 60)
        if not isinstance(iv, (int, float)) or isinstance(iv, bool) or iv <= 0:
            raise _err(path, f"trigger[{i}].interval_s", "must be a number > 0")
        if not isinstance(t.get("config", {}), dict):
            raise _err(path, f"trigger[{i}].config", "must be a table")
    effects = _rows(data, "effect", path, ("kind", "class"))
    for i, e in enumerate(effects):
        e.setdefault("policy", "tap")
        if e["policy"] not in ("auto", "tap"):
            raise _err(path, f"effect[{i}].policy", "must be auto or tap")
        if not isinstance(e.get("may_skip_tap", False), bool):
            raise _err(path, f"effect[{i}].may_skip_tap", "must be true or false")
    schedules = _rows(data, "schedule", path, ("name", "cron", "goal_kind"))
    for i, s in enumerate(schedules):
        if len(s["cron"].split()) != 5:
            raise _err(path, f"schedule[{i}].cron", "must have 5 fields")
        if not isinstance(s.get("inputs", {}), dict):
            raise _err(path, f"schedule[{i}].inputs", "must be a table")
    for i, cls in enumerate([t["class"] for t in triggers] + [e["class"] for e in effects]):
        _check_class_ref(folder, cls, path)
    was = data.get("old_names", [])
    if not isinstance(was, list) or not all(isinstance(n, str) and n and n != name for n in was):
        raise _err(path, "old_names", "must be a list of names this pack had before")
    doctor = data.get("doctor", {})
    if not isinstance(doctor, dict) or set(doctor) - {"check"}:
        raise _err(path, "doctor", "must be a table with the key check")
    if doctor:
        _check_class_ref(folder, _str(doctor, "check", path, "doctor.check"), path)
    config = data.get("config")
    return Pack(name=name, version=version, path=folder, intake=intake, answerer=answerer,
                space=space, space_by_input=space_by_input, triggers=triggers, effects=effects,
                schedules=schedules, raw=data, config=dict(config) if isinstance(config, dict) else {},
                roles=_parse_settings(data, path))


# --- settings: how a pack's config is checked and used ---------------------------------

def _parse_settings(data: dict, path: str) -> dict:
    """Check the optional `[settings]` table of pack.toml; returns its roles. `check` names the hook
    `(config) -> ["<key>: <problem>", ...]`, `files` the config keys that hold the path of a text file,
    `roles` the worker of each role (a job says its role in the input `role`)."""
    st = data.get("settings", {})
    if not isinstance(st, dict):
        raise _err(path, "settings", "must be a table")
    for k in st:
        if k not in ("check", "files", "roles"):
            raise _err(path, f"settings.{k}", "unknown field")
    _str(st, "check", path, "settings.check", required=False)
    _str_list(st.get("files", []), path, "settings.files")
    roles = st.get("roles", {})
    if not isinstance(roles, dict) or not all(isinstance(w, str) and w for w in roles.values()):
        raise _err(path, "settings.roles", "must be a table of role = worker")
    return dict(roles)


def instance_tables(raw, pack) -> list:
    """`[(name, table)]`: the instance's `[pack.<name>]` tables for this pack, the one that wins first: its own, then those
    of the names it had before (`old_names`)."""
    over = (raw or {}).get("pack")
    over = over if isinstance(over, dict) else {}
    return [(n, over[n]) for n in (pack.name, *((pack.raw or {}).get("old_names") or [])) if isinstance(over.get(n), dict)]


def _with_model(agent: AgentDef, args, model: str) -> list:
    """`args` with the agent's model flag set to `model`, in place of one they pin."""
    flag, out, args = agent.model_flag, [], list(args)
    while args:
        a = args.pop(0)
        if a in ("--model", "-m", flag):
            args = args[1:]
        elif flag.endswith("=") and a == "-c" and args and args[0].startswith(flag):
            args = args[1:]
        elif not a.startswith("--model="):
            out.append(a)
    return out + (["-c", flag + model] if flag.endswith("=") else [flag, model])


def apply_settings(packs, cfg=None) -> None:
    """Put the instance's `[pack.<name>]` tables on the packs' own `[config]` (`Pack.config`), and use
    the result as each pack's `[settings]` says: read its files, check it, and give each role its worker
    (`workers.<role>`) and model (`models.<role>`). A wrong value is a LoadError that names its key."""
    where = (cfg.path if cfg is not None else None) or "config"
    for p in packs:
        ptoml = os.path.join(p.path, "pack.toml")
        tables = instance_tables(cfg.raw if cfg is not None else None, p)
        mine = {k: n for n, t in reversed(tables) for k in t}       # key -> the name of the table that sets it
        for _, t in reversed(tables):
            p.config = {**p.config, **t}
        st = p.raw.get("settings") or {}

        def bad(key, msg, p=p, mine=mine, ptoml=ptoml):
            top = re.split(r"[.\[]", key)[0]
            if top in mine:
                return _err(where, f"pack.{mine[top]}.{key}", msg)
            return _err(ptoml, f"config.{key}", msg)

        for key in st.get("files", []):
            v = p.config.get(key)
            if not isinstance(v, str) or not v:
                raise bad(key, "must be the path of a text file")
            base = os.path.dirname(os.path.abspath(where)) if key in mine else p.path
            f = os.path.join(base, os.path.expanduser(v))
            try:
                with open(f, encoding="utf-8") as fh:
                    p.files[key] = fh.read()
            except (OSError, UnicodeDecodeError) as e:
                raise bad(key, f"{f}: {getattr(e, 'strerror', None) or e}") from None
        if st.get("check"):
            fn = getattr(p.hooks, st["check"], None)
            if not callable(fn):
                raise _err(ptoml, "settings.check", f"hook {st['check']!r} is not in hooks.py")
            for problem in fn(p.config) or []:
                key, _, msg = problem.partition(": ")
                raise bad(key, msg)
        if p.roles:
            _apply_roles(p, packs, ptoml, bad)


def _apply_roles(p: Pack, packs, ptoml: str, bad) -> None:
    named = {}
    for key in ("workers", "models"):
        named[key] = table = p.config.get(key) or {}
        if not isinstance(table, dict):
            raise bad(key, "must be a table of role = name")
        for role, v in table.items():
            if role not in p.roles:
                raise bad(f"{key}.{role}", f"no such role (the roles are {', '.join(p.roles)})")
            if not isinstance(v, str) or not v:
                raise bad(f"{key}.{role}", f"must be the name of a {key[:-1]}")
    agents = {**load_builtin_agents(), **{a.name: a for q in packs for a in q.agents.values()}}
    for role, own in p.roles.items():
        want = named["workers"].get(role, own)
        q, w = next(((q, w) for q in packs for w in q.workers.values() if want == w.name or want in w.aliases),
                    (None, None))
        if w is None:
            why = f"no loaded pack defines worker {want!r}"
            raise bad(f"workers.{role}", why) if role in named["workers"] else _err(ptoml, f"settings.roles.{role}", why)
        p.roles[role] = w.name
        model = named["models"].get(role)
        if not model or (not w.agents and (w.raw.get("agents") or w.raw.get("host", "none") != "none")):
            # no model, or all its agents are off here, and then it is not live
            continue
        agent = agents.get(w.default_agent)
        if agent is None:
            raise bad(f"models.{role}", f"worker {w.name} runs no agent, so it takes no model")
        now = w.role_args.get(role) or {}
        args = _with_model(agent, now.get(agent.name) or w.agent_args.get(agent.name) or [], model)
        q.workers[w.name] = replace(w, role_args={**w.role_args, role: {**now, agent.name: args}})


def _split_class(ref: str):
    if ":" in ref:
        mod, attr = ref.split(":", 1)
    else:
        mod, _, attr = ref.rpartition(".")
    return mod, attr


def _check_class_ref(folder, ref, path):
    mod, attr = _split_class(ref)
    if not mod or not attr:
        raise _err(path, "class", f"{ref!r} is not a dotted class name")
    if mod.startswith("adapters."):
        f = os.path.join(folder, *mod.split(".")) + ".py"
        if not os.path.isfile(f):
            raise _err(path, "class", f"{ref!r}: no file {os.path.relpath(f, folder)}")


def _import_file(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, file)
    mod = importlib.util.module_from_spec(spec)
    # registered before it runs: a dataclass resolves its module through sys.modules (Python 3.14)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return mod


def _mod_prefix(folder: str) -> str:
    h = hashlib.sha1(os.path.abspath(folder).encode()).hexdigest()[:8]
    return f"roci_pack_{h}"


def load_class(pack: Pack, ref: str):
    """Import an adapter class named in a pack (pack-relative or an importable module path)."""
    mod_name, attr = _split_class(ref)
    try:
        if mod_name.startswith("adapters."):
            file = os.path.join(pack.path, *mod_name.split(".")) + ".py"
            mod = _import_file(f"{_mod_prefix(pack.path)}.{mod_name}", file)
        else:
            mod = importlib.import_module(mod_name)
    except Exception as e:
        raise LoadError(f"{os.path.join(pack.path, 'pack.toml')}: class: cannot import {ref!r}: {e}") from None
    cls = getattr(mod, attr, None)
    if cls is None:
        raise LoadError(f"{os.path.join(pack.path, 'pack.toml')}: class: {mod_name} has no {attr!r}")
    return cls


# --- whole pack ---------------------------------------------------------------------------

def load_pack(folder: str, *, import_adapters: bool = False) -> Pack:
    """Load and check one pack folder (checks that need other packs are in `load_packs`)."""
    folder = os.path.abspath(os.path.expanduser(folder))
    ptoml = os.path.join(folder, "pack.toml")
    if not os.path.isfile(ptoml):
        raise LoadError(f"{ptoml}: file: missing")
    pack = parse_pack_toml(_read_toml(ptoml), ptoml, folder)
    hooks_file = os.path.join(folder, "hooks.py")
    if os.path.isfile(hooks_file):
        try:
            pack.hooks = _import_file(f"{_mod_prefix(folder)}.hooks", hooks_file)
        except Exception as e:
            raise LoadError(f"{hooks_file}: import: {type(e).__name__}: {e}") from None
    for f in sorted(glob.glob(os.path.join(folder, "agents", "*.toml"))):
        a = parse_agent(_read_toml(f), f, pack.name)
        if a.name in pack.agents:
            raise _err(f, "name", f"agent {a.name!r} is defined twice")
        pack.agents[a.name] = a
    for f in sorted(glob.glob(os.path.join(folder, "workers", "*.toml"))):
        w = parse_worker(_read_toml(f), f, pack.name)
        if w.name in pack.workers:
            raise _err(f, "name", f"worker {w.name!r} is defined twice")
        pack.workers[w.name] = w
    for f in sorted(glob.glob(os.path.join(folder, "workflows", "*.toml"))):
        wf = parse_workflow(_read_toml(f), f, pack.name, pack.hooks)
        if wf.name in pack.workflows:
            raise _err(f, "name", f"workflow {wf.name!r} is defined twice")
        pack.workflows[wf.name] = wf
    for i, it in enumerate(pack.intake):
        if it["workflow"] not in pack.workflows:
            raise _err(ptoml, f"intake[{i}].workflow", f"no workflow {it['workflow']!r} in this pack")
    pack.tests = sorted(glob.glob(os.path.join(folder, "tests", "*.json")))
    pack.prompts = {os.path.splitext(os.path.basename(p))[0]: p
                    for p in sorted(glob.glob(os.path.join(folder, "prompts", "*.md")))}
    if import_adapters:
        for row in pack.triggers + pack.effects:
            load_class(pack, row["class"])
        if pack.raw.get("doctor"):
            load_class(pack, pack.raw["doctor"]["check"])
        for w in pack.workers.values():
            if w.adapter != "native":
                load_class(pack, w.adapter)
    return pack


class Registry:
    """All loaded packs, checked together. The engine and the runtime look things up here."""

    def __init__(self, packs=(), builtin_agents=None):
        self.packs = {}
        self.workflows = {}
        self.workers = {}           # name -> the worker bound to its default agent
        self.defs = {}              # name -> the worker as its file says it (unbound)
        self.aliases = {}           # an older worker name -> the worker that answers to it
        self.pins = {}              # an alias of the form <worker>-<agent> -> that agent
        self.agents = dict(load_builtin_agents() if builtin_agents is None else builtin_agents)
        self.effects = {k: dict(v) for k, v in BUILTIN_EFFECTS.items()}
        self.kinds = {}
        self._bound = {}
        for p in packs:
            self.packs[p.name] = p
            self.agents.update(p.agents)
        for p in packs:
            for wf in p.workflows.values():
                self.workflows[wf.name] = wf
                for k in wf.handles:
                    self.kinds[k] = wf.name
            self.defs.update(p.workers)
            for w in p.workers.values():
                for a in w.aliases:
                    self.aliases[a] = w.name
                    pin = a[len(w.name) + 1:] if a.startswith(w.name + "-") else None
                    if pin in w.agents:
                        self.pins[a] = pin
            for e in p.effects:
                self.effects[e["kind"]] = {**e, "pack": p.name}
        for name, w in self.defs.items():
            for a in w.agents:
                self._bound[(name, a)] = bind_worker(w, self.agents.get(a))
            self.workers[name] = self._bound.get((name, w.default_agent), w)

    def pack(self, name):
        return self.packs.get(name)

    def workflow(self, name):
        return self.workflows.get(name)

    def workflow_for_kind(self, kind):
        name = self.kinds.get(kind)
        return self.workflows.get(name) if name else None

    def hooks_for(self, workflow_name):
        wf = self.workflows.get(workflow_name)
        p = self.packs.get(wf.pack) if wf else None
        return p.hooks if p else None

    def worker(self, name, agent: str | None = None, role: str | None = None):
        """The worker named `name` (or the one that lists `name` in its `aliases`), bound to
        `agent` when it runs on it (else the alias's pinned agent, else its default), with optional
        `role` applying `[role_args.<role>]` overrides when defined."""
        w, pin = self.resolve(name)
        if w is None:
            return None
        chosen = None
        for a in (agent, pin):
            if a and a in w.agents:
                chosen = a
                break
        if role:
            base = self.defs.get(w.name, w)
            target_agent = chosen or (w.host if w.agents else None)
            if role in (base.role_args or {}):
                return bind_worker(base, self.agents.get(target_agent) if target_agent else None, role=role)
        if chosen:
            if chosen == w.host:
                return w
            return self._bound.get((w.name, chosen)) or bind_worker(self.defs.get(w.name, w), self.agents.get(chosen))
        return w

    def delegate_worker(self, role: str, *, live_only: bool = True):
        """Resolve the worker serving delegation `role` (workers listing `role` in `delegates`,
        or a worker named `delegate-<role>`). Prefers live workers when `live_only`."""
        r = str(role or "").strip().lower()
        if not r:
            return None
        cands = [w for w in self.workers.values() if r in [d.lower() for d in (w.delegates or [])]]
        if live_only:
            cands = [w for w in cands if w.live]
        if cands:
            cands.sort(key=lambda w: w.name)
            return cands[0]
        w = self.worker(f"delegate-{r}")
        if w is not None and (not live_only or w.live):
            return w
        return None

    def resolve(self, name):
        """`(worker, pinned agent | None)`: `build` -> (build, None), the alias
        `build-claude` -> (build, "claude"). The worker comes bound to its default agent
        (its `agents` and `agent_args` list them all); (None, None) for an unknown name."""
        canon = self.canonical(name) if isinstance(name, str) else None
        w = self.workers.get(canon) if canon else None
        if w is None:
            return None, None
        return w, (self.pins.get(name) if name != canon else None)

    def canonical(self, name):
        """A worker name with an alias resolved; an unknown name comes back unchanged."""
        return name if name in self.workers else self.aliases.get(name, name)

    # --- agents ----------------------------------------------------------------------------

    def agent(self, name_or_word):
        """The agent named, or whose `words` hold the word (case and spaces ignored); else None."""
        w = str(name_or_word or "").strip().lower()
        if not w:
            return None
        if w in self.agents:
            return self.agents[w]
        for a in self.agents.values():
            if w in a.words:
                return a
        return None

    def agent_title(self, name) -> str:
        a = self.agent(name)
        return a.shown if a is not None else str(name or "")

    def _titles(self, names) -> str:
        t = [self.agent_title(n) for n in names]
        return t[0] if len(t) == 1 else ", ".join(t[:-1]) + " or " + t[-1]

    def unsupported_text(self, worker_name, agent_name) -> str:
        """The plain refusal: "review runs only on Claude; it cannot run on Codex." """
        w, _ = self.resolve(worker_name)
        shown = w.name if w is not None else str(worker_name)
        a = self.agent(agent_name)
        if a is None:
            known = ", ".join(sorted(self.agents)) or "none"
            return f"the agent {str(agent_name)[:40]!r} is not known (known: {known})."
        return f"{shown} runs only on {self._titles(w.agents if w else [])}; it cannot run on {a.shown}."

    def pick_agent(self, worker_name, inputs=None, pin: str | None = None, *, auto_default: bool = False):
        """`(agent, None)` or `(None, refusal text)` for a job of `worker_name` on a goal with these
        inputs: `inputs.agent`, else `inputs.ai` (the old key), else `pin` (the agent of the job
        `@same` repeats) or the agent the alias `worker_name` pins (`build-claude`), else `"auto"`
        when `auto_default` is enabled on a multi-agent worker, else the worker's default.
        `(None, None)` for an agentless worker (a plain program)."""
        w, alias_pin = self.resolve(worker_name)
        if w is None:
            return None, f"no loaded pack defines worker {worker_name!r}."
        if not w.agents:
            return None, None
        inputs = inputs if isinstance(inputs, dict) else {}
        asked = next((inputs[k] for k in ("agent", "ai") if inputs.get(k) not in (None, "")), None)
        if asked is not None:
            if str(asked).strip().lower() == "auto":
                return "auto", None
            a = self.agent(asked)
            if a is None or a.name not in w.agents:
                return None, self.unsupported_text(w.name, asked)
            return a.name, None
        for p in (pin, alias_pin):
            if p and p in w.agents:
                return p, None
        if auto_default and len(w.agents) > 1:
            return "auto", None
        return w.agents[0], None

    def job_agent(self, job) -> str | None:
        """A job's agent: its `agent`, else the agent its worker name pins (an old job of
        `build-codex`), else the worker's default. None for an agentless or unknown worker."""
        if not isinstance(job, dict):
            return None
        if job.get("agent"):
            return job["agent"]
        w, pin = self.resolve(job.get("worker"))
        if w is None or not w.agents:
            return None
        return pin or w.agents[0]

    def job_view(self, job: dict) -> dict:
        """A job row as the API shows it: `worker` with an alias resolved, `agent` filled."""
        if not isinstance(job, dict):
            return job
        out = dict(job)
        out["agent"] = self.job_agent(job)
        out["worker"] = self.canonical(job.get("worker")) if job.get("worker") else job.get("worker")
        return out

    def cap_key(self, name) -> str:
        """The name whose cap a job of worker `name` counts against: its `cap_group`, else its own name."""
        w, _ = self.resolve(name)
        return (w.cap_group or w.name) if w is not None else name

    def effect_def(self, kind):
        return self.effects.get(kind)

    def effect_policy(self, kind) -> str:
        e = self.effects.get(kind)
        return e["policy"] if e else "tap"

    def intake(self) -> list:
        """Goal kinds the front door may create: `[{kind, workflow, describe, pack}]`."""
        return [{**it, "pack": p.name} for p in self.packs.values() for it in p.intake]

    def load_class(self, ref: str, pack_name: str):
        return load_class(self.packs[pack_name], ref)


def question_view(store, registry, question: dict) -> dict:
    """Display a saved question with the asking job's agent title when available."""
    jid = question.get("job")
    job = store.get_job(jid) if jid else None
    if not job:
        return question
    resolve = getattr(registry, "job_agent", None)
    agent = resolve(job) if resolve else job.get("agent")
    if not agent or agent == "auto":
        return question
    title = getattr(registry, "agent_title", None)
    return {**question, "agent_title": title(agent) if title else agent}


def check_registry(packs) -> Registry:
    """The checks that need every pack: duplicates, worker names, effect kinds, goal kinds."""
    seen_packs, seen_wf, seen_workers, seen_effects, seen_kinds = {}, {}, {}, {}, {}
    seen_agents = {}
    for p in packs:
        ptoml = os.path.join(p.path, "pack.toml")
        if p.name in seen_packs:
            raise _err(ptoml, "name", f"pack {p.name!r} is loaded twice")
        seen_packs[p.name] = p
        for a in p.agents.values():
            if a.name in seen_agents:
                raise _err(a.path, "name", f"agent {a.name!r} is also in {seen_agents[a.name].path}")
            seen_agents[a.name] = a
        for wf in p.workflows.values():
            if wf.name in seen_wf:
                raise _err(wf.path, "name", f"workflow {wf.name!r} is also in {seen_wf[wf.name].path}")
            seen_wf[wf.name] = wf
            for k in wf.handles:
                if k in seen_kinds:
                    raise _err(wf.path, "handles", f"goal kind {k!r} is also handled by {seen_kinds[k]}")
                seen_kinds[k] = wf.name
        for w in p.workers.values():
            if w.name in seen_workers:
                raise _err(w.path, "name", f"worker {w.name!r} is also in {seen_workers[w.name].path}")
            seen_workers[w.name] = w
    builtin = load_builtin_agents()
    known_agents = {**builtin, **seen_agents}
    for w in seen_workers.values():
        for a in w.agents:
            if a not in known_agents:
                raise _err(w.path, "agents", f"no loaded pack defines agent {a!r}")
    groups = {}
    for w in seen_workers.values():
        if w.cap_group:
            first = groups.setdefault(w.cap_group, w)
            if first.cap != w.cap:
                raise _err(w.path, "cap", f"cap_group {w.cap_group!r} needs one cap: {w.name} has {w.cap}, "
                                          f"{first.name} has {first.cap}")
    seen_aliases = {}
    for p in packs:
        for w in p.workers.values():
            for a in w.aliases:
                if a in seen_workers or a in seen_aliases:
                    other = seen_workers[a].path if a in seen_workers else seen_aliases[a].path
                    raise _err(w.path, "aliases", f"{a!r} is already a worker name or alias in {other}")
                seen_aliases[a] = w
    for p in packs:
        ptoml = os.path.join(p.path, "pack.toml")
        for i, e in enumerate(p.effects):
            if e["kind"] in seen_effects:
                raise _err(ptoml, f"effect[{i}].kind", f"effect kind {e['kind']!r} is also in pack {seen_effects[e['kind']]}")
            seen_effects[e["kind"]] = p.name
    effect_kinds = set(seen_effects) | set(BUILTIN_EFFECTS)
    for p in packs:
        ptoml = os.path.join(p.path, "pack.toml")
        if p.answerer and p.answerer not in seen_workers:
            raise _err(ptoml, "answerer", f"no loaded pack defines worker {p.answerer!r}")
        for i, s in enumerate(p.schedules):
            if s["goal_kind"] not in seen_kinds:
                raise _err(ptoml, f"schedule[{i}].goal_kind", f"no workflow handles {s['goal_kind']!r}")
        for wf in p.workflows.values():
            for s in wf.steps.values():
                if s.worker and not s.worker.startswith("@") and s.worker not in seen_workers \
                        and s.worker not in seen_aliases:
                    raise _err(wf.path, f"step.{s.id}.worker", f"no loaded pack defines worker {s.worker!r}")
                kinds = [(f"step.{s.id}.enter", k) for k, _ in s.enter]
                if s.effect:
                    kinds.append((f"step.{s.id}.effect", s.effect))
                kinds += [(f"step.{s.id}.fires", k.partition(":")[0]) for k in s.fires]
                for field_name, k in kinds:
                    if k not in effect_kinds:
                        raise _err(wf.path, field_name, f"no loaded pack defines effect kind {k!r}")
    return Registry(packs, builtin_agents=builtin)


def load_packs(folders, *, import_adapters: bool = False, agents_off=(), agents_allow=None, cfg=None) -> Registry:
    """`agents_off` (`[packs] agents_off` of roci.toml): agents this install does not have. They
    are taken out of every worker's `agents` (and args), except workers named in `agents_allow`
    (`[packs] agents_allow = { <agent> = ["<worker>"] }`), so an alias that pinned one falls back
    to the worker's next agent, and a worker left with none is not live. The pack files stay as
    they are, so another install with the agent keeps it. `cfg`: the instance config, whose
    `[pack.<name>]` tables go on the packs' own config (`apply_settings`)."""
    packs = [load_pack(f, import_adapters=import_adapters) for f in folders]
    return registry_without(packs, agents_off, agents_allow=agents_allow, cfg=cfg)


def registry_without(packs, agents_off=(), agents_allow=None, cfg=None) -> Registry:
    """`check_registry(packs)` with the `agents_off` agents taken out (see `load_packs`)."""
    off = {str(a) for a in (agents_off or ())}
    allow = {str(k): {str(w) for w in (v or ())} for k, v in (agents_allow or {}).items()}
    kept_agents: set[str] = set()
    if off:
        for p in packs:
            for name, w in list(p.workers.items()):
                strip = {a for a in off if name not in allow.get(a, ())}
                kept_agents.update(a for a in w.agents if a in (off - strip))
                if not any(a in strip for a in w.agents):
                    continue
                keep = [a for a in w.agents if a not in strip]
                p.workers[name] = replace(
                    w, agents=keep, live=w.live and bool(keep),
                    host=(keep[0] if keep else "none") if w.host in strip else w.host,
                    agent_args={k: v for k, v in w.agent_args.items() if k not in strip},
                    role_args={r: ({k: v for k, v in t.items() if k not in strip} if isinstance(t, dict) else t)
                               for r, t in w.role_args.items()})
            drop_agents = off - kept_agents
            p.agents = {k: v for k, v in p.agents.items() if k not in drop_agents}
    apply_settings(packs, cfg)
    reg = check_registry(packs)
    for a in (off - kept_agents):
        reg.agents.pop(a, None)
    return reg


def load_registry(cfg, *, import_adapters: bool = False, paths=None) -> Registry:
    """The packs of an instance config, with its `[packs] agents_off` and `agents_allow` and its
    `[pack.<name>]` tables applied."""
    return load_packs(paths if paths is not None else cfg.pack_paths, import_adapters=import_adapters,
                      agents_off=agents_off(cfg), agents_allow=agents_allow(cfg), cfg=cfg)


def agents_off(cfg) -> list:
    v = (cfg.section("packs") if cfg is not None else {}).get("agents_off")
    return [str(x) for x in v] if isinstance(v, list) else []


def agents_allow(cfg) -> dict:
    """Optional `[packs] agents_allow = { <agent> = ["<worker>", ...] }` overrides for `agents_off`."""
    raw = (cfg.section("packs") if cfg is not None else {}).get("agents_allow")
    if not isinstance(raw, dict):
        return {}
    out = {}
    for k, v in raw.items():
        ag = str(k).strip().lower()
        if not ag or not isinstance(v, list):
            continue
        ws = [str(x).strip() for x in v if isinstance(x, str) and x.strip()]
        if ws:
            out[ag] = ws
    return out


def agent_disabled(cfg, agent: str, worker: str | None = None) -> bool:
    """True when `agent` is in `[packs] agents_off` and not exempted for `worker`."""
    ag = str(agent or "").strip().lower()
    if not ag or ag not in set(agents_off(cfg)):
        return False
    if worker and str(worker).strip() in set(agents_allow(cfg).get(ag) or ()):
        return False
    return True


def agents_fully_off(cfg) -> list:
    """Agents in `[packs] agents_off` with no allowed worker overrides."""
    allow = agents_allow(cfg)
    return [a for a in agents_off(cfg) if not allow.get(str(a).strip().lower())]
