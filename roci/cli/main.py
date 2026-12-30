"""`roci` — the command line (CONTRACTS § 16).

Most commands are thin HTTP clients of the API at `ROCI_URL` (default
`http://127.0.0.1:7624`). `serve` and `runner` start the long-running processes, and `test`,
`replay`, `backup` and `rebuild` work on files directly and need no server.

Inside a job session (`ROCI_JOB` set) the commands that speak for the owner (`answer`, `say`,
`msg`, `pause`, `resume`, `stop`, `retry`, `clean` and the rest of `OWNER_ONLY`) refuse to run, and `result`, `ask`, `handoff`, `progress`, `file` use `ROCI_TOKEN`.
`title` gives the current hc job's Herdr tab a short title.

Exit codes: 0 done, 1 failed (server error, failed test), 2 refused or bad usage.
"""

from __future__ import annotations

import argparse
import inspect
import json
import os
import sys

from .. import asks, ids
from ..model import goal_docs_namespace
from .client import DEFAULT_URL, Client, ClientError
from . import text

CORE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_CONFIG = os.path.normpath(os.path.join(CORE_DIR, "..", "instance", "roci.toml"))

# Commands a job session may not run: they speak for the owner (CONTRACTS § 15).
OWNER_ONLY = {"answer": "answering a question", "say": "speaking for the owner",
              "msg": "messaging a job as the owner", "open": "opening a goal's session as the owner",
              "approve": "approving an effect",
              "notify": "messaging the owner", "set": "changing a goal's inputs",
              "edit": "updating a goal's message", "restart": "restarting Roci",
              "pause": "pausing work", "resume": "resuming paused work",
              "stop": "dropping a goal", "retry": "retrying a job", "clean": "closing a goal's sessions"}
JOB_COMMANDS = ("result", "ask", "handoff", "progress", "title", "file", "doc", "delegate")


class Usage(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Usage(message)


def build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog="roci", description="Roci: goals, jobs and sessions from the command line.")
    sub = p.add_subparsers(dest="cmd", metavar="<command>", parser_class=_Parser)

    def cmd(name, help_):
        return sub.add_parser(name, help=help_, description=help_)

    for name, h in (("serve", "run the core (rocid): store, loops and the API"),
                    ("runner", "run this machine's runner")):
        c = cmd(name, h)
        c.add_argument("args", nargs=argparse.REMAINDER)
    c = cmd("doctor", "check the install, the packs and the running core")
    c.add_argument("--config")
    c.add_argument("--live", action="store_true", help="also call Telegram getMe")
    c = cmd("backup", "copy the database to the backups folder")
    c.add_argument("--config")
    c.add_argument("--db")
    c.add_argument("--to")
    c = cmd("rebuild", "fold every event again into fresh projections (core must be stopped)")
    c.add_argument("--config")
    c.add_argument("--db")

    c = cmd("restart", "restart Roci (core and runner) once nothing in flight would be lost")
    c.add_argument("--status", action="store_true", help="only show whether a restart is safe now")
    c.add_argument("--now", action="store_true", help="also when [restart] auto = false")
    c.add_argument("--reason")
    c = cmd("say", "say something to Roci, as on Telegram")
    c.add_argument("text")
    c.add_argument("--reply-to")
    c = cmd("notify", "send the owner one Telegram message (a goal of kind 'notify')")
    c.add_argument("text", nargs="?")
    c.add_argument("--file", help="read the text from this file ('-' = stdin)")
    c = cmd("build", "hand tickets to Roci: one goal of kind 'ticket' per id")
    c.add_argument("tickets", nargs="+")
    c.add_argument("--stacked", action="store_true", help="put stacked=true in each goal's inputs")
    c.add_argument("--mc", metavar="SLUG", help="put mc=SLUG in each goal's inputs")
    c.add_argument("--repo", metavar="NAME", help="put repo=NAME in each goal's inputs: the repo whose "
                   "harness builds it, when its team or prefix does not say")
    c.add_argument("--agent", "--ai", dest="agent", metavar="NAME",
                   help="put agent=NAME in each goal's inputs: claude, codex, agy or auto "
                        "(--ai is the old name)")
    c.add_argument("--machine", metavar="NAME", help="put machine=NAME in each goal's inputs: its jobs run only "
                   "on that machine's runner, or 'auto' for any capable machine (default: the core's machine)")
    c = cmd("set", "change a goal's agent (ai= is the old name), mc, stacked or agent_session input "
            "(name=value; name= removes it); refused while one of its jobs runs, or when its worker does "
            "not run on that agent")
    c.add_argument("goal")
    c.add_argument("pairs", nargs="+", metavar="NAME=VALUE")
    cmd("now", "what waits on you, what is active, what is running")
    cmd("workers", "the workers: their agents (default first), cap and whether they are live")
    cmd("machines", "each machine's live capabilities: online state, workers, agents and free slots")
    c = cmd("quotas", "per-(account, agent) quota state, cooldowns, rolling usage and cost estimates")
    c.add_argument("--json", action="store_true", help="print raw JSON")
    c.add_argument("--refresh", action="store_true",
                   help="ask the agent CLIs for their live limits first (this machine now, runners next heartbeat)")
    for aname in ("routing-audit", "audit-routing"):
        c = cmd(aname, "inspect structured routing and execution audit records (or export JSONL)")
        c.add_argument("--limit", type=int, default=50)
        c.add_argument("--worker")
        c.add_argument("--role")
        c.add_argument("--agent")
        c.add_argument("--goal")
        c.add_argument("--job")
        c.add_argument("--jsonl", action="store_true", help="print newline-delimited JSON records")
        c.add_argument("--export", metavar="PATH", help="write JSONL audit records to PATH")
    c = cmd("delegate", "delegate a bounded sub-task (e.g. review, fresh-eyes, design, plan-critique) to another provider")
    c.add_argument("role", help="delegation role, e.g. review, fresh-eyes, design, plan-critique")
    c.add_argument("--run-dir", dest="run_dir", help="absolute path to the calling run folder")
    c.add_argument("--root", help="absolute path to the git worktree/repository root")
    c.add_argument("--range", dest="git_range", help="git diff range, e.g. origin/main...HEAD")
    c.add_argument("--mode", choices=["FULL", "FINAL", "DELTA", "QUICK", "full", "final", "delta", "quick"], default="FULL",
                   help="review mode (FULL/FINAL, DELTA, QUICK)")
    c.add_argument("--round", dest="round_num", type=int, default=1, help="review round number")
    c.add_argument("--report", dest="report_path", help="expected report file path to write")
    c.add_argument("--surface", help="surface name for design reviews (used for default report filename)")
    c.add_argument("--prior", action="append", default=[], metavar="PATH", help="prior report path (repeatable)")
    c.add_argument("--prompt", help="extra instructions for the delegated worker")
    c.add_argument("--prompt-file", dest="prompt_file", help="read extra instructions from PATH")
    c.add_argument("--harness", "--source-worker", dest="harness", metavar="NAME",
                   help="source harness/worker name (optional; inherited from parent job in a Roci session)")
    c.add_argument("--worker", help="explicit worker name (default: resolved from role)")
    c.add_argument("--agent", default="auto", help="target agent: auto (default), claude, codex, agy")
    c.add_argument("--exclude-agent", dest="exclude_agents", action="append", default=[], metavar="NAME",
                   help="exclude this agent from routing ('self' excludes caller's agent; repeatable)")
    c.add_argument("--exclude-self", dest="exclude_self", action="store_true",
                   help="exclude the calling job's own agent for cross-provider delegation")
    c.add_argument("--machine", help="target machine or 'auto' (default: parent job's machine)")
    c.add_argument("--goal", help="goal id (G-n) when invoked outside a Roci job session")
    c.add_argument("--no-wait", dest="no_wait", action="store_true", help="return immediately with the child job id")
    c.add_argument("--timeout", type=int, default=900, help="seconds to wait before timing out (default 900)")
    c.add_argument("--poll-s", dest="poll_s", type=float, default=1.0, help=argparse.SUPPRESS)
    c.add_argument("--json", action="store_true", help="print structured JSON result")
    c = cmd("goals", "list goals")
    c.add_argument("--state", help="comma list, e.g. open,waiting_you")
    c = cmd("goal", "show one goal")
    c.add_argument("id")
    c = cmd("why", "the events that led to the current state of a goal or job")
    c.add_argument("id")
    c = cmd("answer", "answer a question with an option id or --text; an ask with several questions with "
                      "<question>=<option> or --text <question>=\"words\" for each")
    c.add_argument("question")
    c.add_argument("option", nargs="*")
    c.add_argument("--text", action="append")
    c = cmd("pause", "pause everything, a pack, a worker, a goal, or turn a machine off for new jobs")
    c.add_argument("scope", nargs="?")
    c.add_argument("--until-back", action="store_true",
                   help="a machine only: turn it on again by itself when it reconnects after being away")
    c = cmd("resume", "resume everything, a pack, a worker or a goal (also reopens a parked goal)")
    c.add_argument("scope", nargs="?")
    c = cmd("stop", "stop (drop) a goal")
    c.add_argument("goal")
    c = cmd("retry", "retry a failed, lost or waiting job (a fresh session)")
    c.add_argument("job")
    c = cmd("msg", "send text to a goal (its live session, or a resumed or fresh one) or to a job's session")
    c.add_argument("target", metavar="G-n|J-n")
    c.add_argument("text")
    c = cmd("edit", "update a queued goal's message before it starts")
    c.add_argument("goal", metavar="G-n")
    c.add_argument("text")
    c = cmd("open", "show a goal's terminal and space, or start its session when none is live")
    c.add_argument("goal")
    c = cmd("clean", "cancel a goal's active jobs so the runner closes their sessions")
    c.add_argument("goal")
    c = cmd("test", "run a pack's tests on the simulator")
    c.add_argument("pack")
    c.add_argument("--with", dest="extra", action="append", default=[],
                   help="another pack folder to load first (repeatable)")
    c = cmd("replay", "re-run a goal's recorded events on the simulator")
    c.add_argument("goal")
    c.add_argument("--workflow")
    c.add_argument("--config")
    c.add_argument("--db")
    c.add_argument("--pack", action="append", default=[], help="pack folder (default: the config's)")

    c = cmd("result", "report this job's result (inside a job session)")
    g = c.add_mutually_exclusive_group(required=True)
    for v in ("ok", "partial", "failed"):
        g.add_argument(f"--{v}", dest="verdict", action="store_const", const=v)
    c.add_argument("--summary", required=True)
    c.add_argument("--output", action="append", default=[], metavar="NAME=URL")
    c.add_argument("--file", action="append", default=[], metavar="PATH")
    c.add_argument("--data", metavar="JSON", help="a JSON object for the workflow ('-' = stdin): the output `data`")
    c.add_argument("--needs-you", action="append", default=[], metavar="TAG:TEXT")
    c.add_argument("--next", action="append", default=[], metavar="KIND:JSON")
    c.add_argument("--decided", action="append", default=[])
    c.add_argument("--answer", help="an answerer worker's answer to the question it was given")
    c.add_argument("--source", help="where the answer comes from")
    c = cmd("ask", "ask a question this job cannot settle (inside a job session)")
    c.add_argument("--text", required=True)
    c.add_argument("--tried")
    c.add_argument("--tag", action="append", default=[])
    c.add_argument("--option", action="append", default=[], metavar="ID:LABEL")
    c.add_argument("--effect", action="append", default=[], metavar="ID:WHAT_HAPPENS",
                   help="what happens next if this option is chosen (shown beside the option)")
    c.add_argument("--recommended", metavar="ID")
    c.add_argument("--non-blocking", action="store_true")
    c.add_argument("--assumed")
    c = cmd("handoff", "hand a piece of work back to the workflow (inside a job session)")
    c.add_argument("--kind", required=True)
    c.add_argument("--inputs", default="{}")
    c.add_argument("--note")
    c = cmd("progress", "report a progress line (inside a job session)")
    c.add_argument("text")
    c = cmd("title", "name the current job's Herdr tab")
    c.add_argument("title")
    c = cmd("file", "put or get a result file of this job (inside a job session)")
    c.add_argument("action", choices=["put", "get"])
    c.add_argument("name")
    c.add_argument("path", nargs="?")
    c = cmd("doc", "list, put or get the documents of this job's goal (inside a job session)")
    c.add_argument("action", choices=["list", "put", "get"])
    c.add_argument("name", nargs="?", help="for example plan.md or tickets/01-first.md")
    c.add_argument("--text", help="put: the document (default: stdin)")
    c.add_argument("--goal", metavar="G-n", help="list, get: the documents of the parent of the job's goal")
    return p


# --- helpers ------------------------------------------------------------------------

def _json_object(value: str, what: str) -> dict:
    try:
        obj = json.loads(sys.stdin.read() if value == "-" else value)
    except ValueError as e:
        raise Usage(f"{what}: not JSON ({e})") from None
    if not isinstance(obj, dict):
        raise Usage(f"{what} must be a JSON object")
    return obj


def _config(path, env):
    from ..config import Config, load_config
    if not path:
        from ..config import default_config_path
        path = default_config_path(env)
        path = path if os.path.exists(path) else None
    return load_config(path) if path else Config()


def _skipped(what: str, e: Exception, err=None) -> None:
    """One line on stderr about an error the command goes on from: the CLI has no log."""
    print(f"roci: {what}: {type(e).__name__}: {' '.join(str(e).split())[:300]}", file=err or sys.stderr)


def _default_url(env) -> str:
    if env.get("ROCI_URL"):
        return env["ROCI_URL"]
    try:
        cfg = _config(None, env)
    except Exception as e:  # noqa: BLE001
        _skipped(f"config not read, using {DEFAULT_URL}", e)
        return DEFAULT_URL
    if cfg.path:
        import socket
        machines = cfg.section("machines") or {}
        want = (env.get("ROCI_MACHINE") or "").strip()
        if want and want != cfg.machine:
            tbl = machines.get(want)
            if isinstance(tbl, dict) and tbl.get("url"):
                return str(tbl["url"])
        host = socket.gethostname().lower()
        short = host.split(".")[0]
        for name, tbl in machines.items():
            if name == cfg.machine or not isinstance(tbl, dict) or not tbl.get("url"):
                continue
            hn = str(tbl.get("hostname") or "").strip().lower()
            hns = [str(x).strip().lower() for x in (tbl.get("hostnames") or []) if isinstance(x, str)]
            if name.lower() in host or (hn and hn in (host, short)) or any(x in (host, short) for x in hns):
                return str(tbl["url"])
        if cfg.machine.lower() not in host:
            for name, tbl in machines.items():
                if name != cfg.machine and isinstance(tbl, dict) and tbl.get("url"):
                    return str(tbl["url"])
        # the home machine: this instance's own port, never the first instance's 7624
        api = cfg.api_host if cfg.api_host not in ("0.0.0.0", "") else "127.0.0.1"
        return f"http://{api}:{cfg.api_port}"
    return DEFAULT_URL


def _client(env, token=False) -> Client:
    return Client(_default_url(env), token=env.get("ROCI_TOKEN") if token else None)


def _job_env(env) -> tuple[str, str]:
    job, tok = env.get("ROCI_JOB"), env.get("ROCI_TOKEN")
    if not job or not tok:
        raise Usage("this command runs inside a Roci job session (ROCI_JOB and ROCI_TOKEN are not set)")
    return job, tok


def _pair(value: str, sep: str, what: str) -> tuple[str, str]:
    if sep not in value:
        raise Usage(f"{what} must look like a{sep}b, got {value!r}")
    a, b = value.split(sep, 1)
    if not a:
        raise Usage(f"{what} needs text before {sep!r}")
    return a, b


def _call_main(fn, args):
    """Call a process `main`, passing argv when it takes one."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        params = {}
    rc = fn(list(args)) if params else fn()
    return rc if isinstance(rc, int) else 0


# --- commands -----------------------------------------------------------------------

def _process(a, env, out, err, module: str, what: str) -> int:
    import importlib
    import types
    try:
        mod = importlib.import_module(module)
        fn = getattr(mod, "main", None)
        if isinstance(fn, types.ModuleType) or fn is None:
            fn = getattr(importlib.import_module(module + ".main"), "main", None)
    except ModuleNotFoundError as e:
        if e.name in (module, module + ".main"):
            err.write(f"roci {what}: {module} is not installed\n")
            return 2
        raise
    if not callable(fn):
        err.write(f"roci {what}: {module} has no main()\n")
        return 2
    return _call_main(fn, a.args)


def c_serve(a, env, out, err):
    return _process(a, env, out, err, "roci.daemon", "serve")


def c_runner(a, env, out, err):
    return _process(a, env, out, err, "roci.runner", "runner")


def c_doctor(a, env, out, err):
    from . import doctor
    try:
        cfg = _config(a.config, env)
    except Exception as e:
        out.write(f"FAIL config: {e}\n")
        return 1
    url = env.get("ROCI_URL") or f"http://{cfg.api_host}:{cfg.api_port}"
    rep = doctor.run_doctor(cfg, live=a.live, client=Client(url, timeout=5), err=err)
    sd = cfg.state_dir
    rep.check("state dir", os.path.isdir(sd) and os.access(sd, os.W_OK), sd)
    out.write("\n".join(rep.lines) + "\n")
    return 1 if rep.failed else 0


def _db_and_owner(a, env):
    cfg = _config(a.config, env)
    return a.db or cfg.db_path, cfg.owner_actor


def c_backup(a, env, out, err):
    from ..store import Store
    from ..runtime import backup
    from ..runtime.schedule import local_tz
    cfg = _config(a.config, env)
    db = a.db or cfg.db_path
    if not os.path.exists(db):
        err.write(f"no database at {db}\n")
        return 1
    with Store.open(db, cfg.owner_actor) as st:
        if a.to:
            path = st.vacuum_into(a.to)
        else:
            folder = os.path.join(os.path.dirname(os.path.abspath(db)), "backups")
            path = backup.write_backup(st, folder, backup.local_day(ids.utc_now(), local_tz(cfg)))
    out.write(f"backup written: {path}\n")
    return 0


def c_rebuild(a, env, out, err):
    from ..store import Store
    try:
        _client(env).get("/v1/health")
        err.write("roci rebuild: the core is running; stop it first (it is the only writer)\n")
        return 2
    except ClientError:
        pass
    db, owner = _db_and_owner(a, env)
    if not os.path.exists(db):
        err.write(f"no database at {db}\n")
        return 1
    with Store.open(db, owner) as st:
        n = st.rebuild()
    out.write(f"rebuilt projections from {n} events\n")
    return 0


def c_say(a, env, out, err):
    body = {"text": a.text, "via": "cli"}
    if a.reply_to:
        body["reply_to"] = a.reply_to
    r = _client(env).post("/v1/say", body)
    out.write(f"said (event #{r['seq']})\n")
    return 0


def c_restart(a, env, out, err):
    c = _client(env)
    if a.status:
        st = c.get("/v1/restart")
    else:
        st = c.post("/v1/restart", {"reason": a.reason or "roci restart", "now": bool(a.now)})
    w, bl = st.get("wanted"), st.get("blockers") or []
    out.write(f"safe now: {'yes' if st.get('safe') else 'no' if st.get('safe') is False else 'not checked yet'}\n")
    for b in bl:
        out.write(f"  would lose: {b}\n")
    if w:
        out.write(f"restart asked since {w.get('at')}" + (f" for {', '.join(w['goals'])}" if w.get("goals") else "")
                  + "; it runs at the first safe moment\n")
    elif not a.status:
        out.write("restart starting\n")
    return 0


def c_notify(a, env, out, err):
    if bool(a.text) == bool(a.file):
        raise Usage("give the text or --file, not both")
    if a.file:
        if a.file == "-":
            body = sys.stdin.read()
        else:
            with open(a.file, encoding="utf-8") as f:
                body = f.read()
    else:
        body = a.text
    if not body.strip():
        raise Usage("the text is empty")
    first = body.strip().splitlines()[0]
    title = first if len(first) <= 60 else first[:59] + "…"
    r = _client(env).post("/v1/goals", {"kind": "notify", "title": title, "inputs": {"text": body},
                                        "words": f"roci notify {title}", "via": "cli"})
    out.write(f"notify: started {r['goal']}\n")
    return 0


def _run_pre_build_hooks(extra: dict, client: Client, cfg, err=None) -> None:
    """Optional `[store] pre_build = "adapters.mod.fn"` hook on configured packs: runs before
    `roci build` creates any goal (e.g. mandatory sync of pack documents to the core). Only runs
    for packs actually loaded on the target server; fails loudly if the server is unreachable."""
    if not cfg.pack_paths:
        return
    from ..packs import load_registry
    try:
        reg = load_registry(cfg)
    except Exception as e:  # noqa: BLE001
        _skipped("packs not loaded, no pre-build hook runs", e, err)
        return
    hooks = []
    for p in reg.packs.values():
        sc = (p.raw or {}).get("store")
        ref = sc.get("pre_build") if isinstance(sc, dict) else None
        if isinstance(ref, str) and ref:
            hooks.append((p, ref))
    if not hooks:
        return
    wf = client.get("/v1/workflows")
    server_packs = {row.get("name") for row in (wf.get("packs") or []) if isinstance(row, dict)}
    for p, ref in hooks:
        if p.name not in server_packs:
            continue
        fn = reg.load_class(ref, p.name)
        if callable(fn):
            fn(extra, client, cfg)


def _ticket_input_hooks(client: Client, cfg, err=None) -> list:
    """Optional `[build] ticket_inputs = "adapters.mod.fn"` hooks on configured packs that the
    target server runs: `fn(ticket, extra, cfg) -> dict | None` adds inputs to one ticket's goal
    (e.g. the repo its spec names). Best effort: a pack that does not load adds nothing."""
    if not cfg.pack_paths:
        return []
    from ..packs import load_registry
    try:
        reg = load_registry(cfg)
    except Exception as e:  # noqa: BLE001
        _skipped("packs not loaded, no ticket input hook runs", e, err)
        return []
    refs = []
    for p in reg.packs.values():
        bc = (p.raw or {}).get("build")
        ref = bc.get("ticket_inputs") if isinstance(bc, dict) else None
        if isinstance(ref, str) and ref:
            refs.append((p, ref))
    if not refs:
        return []
    try:
        wf = client.get("/v1/workflows")
    except ClientError:
        return []
    server_packs = {row.get("name") for row in (wf.get("packs") or []) if isinstance(row, dict)}
    out = []
    for p, ref in refs:
        if p.name not in server_packs:
            continue
        try:
            fn = reg.load_class(ref, p.name)
        except Exception as e:  # noqa: BLE001
            _skipped(f"ticket input hook of pack {p.name} not loaded", e, err)
            continue
        if callable(fn):
            out.append(fn)
    return out


def _ticket_inputs(t: str, extra: dict, hooks: list, cfg, err) -> dict:
    """One ticket's goal inputs: the flags, then what the pack hooks add. A flag the owner typed
    is never overridden; a failing hook is reported and skipped."""
    inputs = {"ticket": t, **extra}
    for fn in hooks:
        try:
            add = fn(t, dict(extra), cfg)
        except Exception as e:  # noqa: BLE001
            err.write(f"{t}: input hook failed: {e}\n")
            continue
        if not isinstance(add, dict):
            continue
        for k, v in add.items():
            if k not in inputs and v not in (None, ""):
                inputs[k] = v
    return inputs


def c_build(a, env, out, err):
    c = _client(env)
    rc = 0
    extra = {}
    if getattr(a, "stacked", False):
        extra["stacked"] = True
    if getattr(a, "mc", None):
        extra["mc"] = a.mc
    if getattr(a, "repo", None):
        extra["repo"] = a.repo.strip().lower()
    if getattr(a, "agent", None):
        # the API maps the owner's words (`gpt`, `opus`) to an agent and refuses an unknown one
        extra["agent"] = a.agent.strip().lower()
    cfg = _config(None, env)
    if getattr(a, "machine", None):
        extra["machine"] = a.machine.strip()
        if cfg.path:            # the API checks it too; this says so before any goal is made
            from ..config import AUTO_MACHINE, machine_names
            if extra["machine"] not in machine_names(cfg) and extra["machine"] != AUTO_MACHINE:
                err.write(f"unknown machine {extra['machine']!r} (known: {', '.join(machine_names(cfg))})\n")
                return 2
    if extra and cfg.path:
        try:
            _run_pre_build_hooks(extra, c, cfg, err)
        except Exception as e:  # noqa: BLE001 — mandatory handoff sync refuses to create goals on failure
            err.write(f"roci build: {e}\n")
            return 1
    hooks = _ticket_input_hooks(c, cfg, err) if cfg.path else []
    flags = ((" --stacked" if extra.get("stacked") else "") + (f" --mc {a.mc}" if extra.get("mc") else "")
             + (f" --repo {extra['repo']}" if extra.get("repo") else "")
             + (f" --agent {extra['agent']}" if extra.get("agent") else "")
             + (f" --machine {extra['machine']}" if extra.get("machine") else ""))
    for t in a.tickets:
        try:
            r = c.post("/v1/goals", {"kind": "ticket", "title": t, "inputs": _ticket_inputs(t, extra, hooks, cfg, err),
                                     "links": {"ticket": t}, "words": f"roci build {t}{flags}", "via": "cli"})
            out.write(f"{t}: started {r['goal']}\n")
        except ClientError as e:
            if e.status is None:
                raise
            err.write(f"{t}: {e.message}\n")
            rc = 1
    return rc


def c_set(a, env, out, err):
    from ..model import validate_inputs_set
    sets = {}
    for pair in a.pairs:
        k, v = _pair(pair, "=", "an input")
        if v == "":
            sets[k] = None
        elif k in ("stacked", "auto_merge"):
            if v.lower() not in ("true", "false", "yes", "no"):
                raise Usage(f"{k} must be true or false, not {v!r}")
            sets[k] = v.lower() in ("true", "yes")
        else:
            sets[k] = v.strip().lower() if k in ("ai", "agent") else v.strip() if k == "agent_session" else v
    if "ai" in sets and "agent" not in sets:
        sets["agent"] = sets.pop("ai")
    # agent words are checked by the API, which knows the loaded agents
    rest = {k: v for k, v in sets.items() if k != "agent"}
    errs = validate_inputs_set(rest) if rest or not sets else []
    if errs:
        raise Usage("; ".join(errs))
    r = _client(env).post(f"/v1/goals/{a.goal}/inputs", {"set": sets, "via": "cli"})
    shown = ", ".join(f"{k}={v}" if v is not None else f"{k} removed" for k, v in sets.items())
    out.write(f"{a.goal}: {shown}. It applies to the next job this goal starts, and moves a job that has not "
              f"started or that will be retried; inputs now {json.dumps(r.get('inputs') or {}, sort_keys=True)}\n")
    return 0


def c_edit(a, env, out, err):
    words = str(a.text or "").strip()
    if not words:
        raise Usage("text must not be empty")
    r = _client(env).post(f"/v1/goals/{a.goal}/words", {"words": words, "via": "cli"})
    out.write(f"{a.goal}: updated ({r.get('title') or a.goal})\n")
    return 0


def c_workers(a, env, out, err):
    out.write(text.format_workers(_client(env).get("/v1/workers")["workers"]) + "\n")
    return 0


def c_machines(a, env, out, err):
    out.write(text.format_machines(_client(env).get("/v1/machines")["machines"]) + "\n")
    return 0


def c_quotas(a, env, out, err):
    data = _client(env).post("/v1/quotas/refresh", {}) if getattr(a, "refresh", False) \
        else _client(env).get("/v1/quotas")
    if getattr(a, "json", False):
        out.write(json.dumps(data, indent=2, sort_keys=True) + "\n")
    else:
        out.write(text.format_quotas(data) + "\n")
    return 0


def c_routing_audit(a, env, out, err):
    q = {k: getattr(a, k, None) for k in ("limit", "worker", "role", "agent", "goal", "job")}
    data = _client(env).get("/v1/routing/audit", **q)
    records = data.get("records") or []
    if getattr(a, "export", None):
        with open(a.export, "w", encoding="utf-8") as f:
            for r in records:
                f.write(json.dumps(r, sort_keys=True) + "\n")
        out.write(f"exported {len(records)} routing audit record(s) to {a.export}\n")
        return 0
    if getattr(a, "jsonl", False):
        for r in records:
            out.write(json.dumps(r, sort_keys=True) + "\n")
        return 0
    out.write(text.format_routing_audit(data) + "\n")
    return 0


def c_audit_routing(a, env, out, err):
    return c_routing_audit(a, env, out, err)


def c_delegate(a, env, out, err):
    import time
    in_job = bool(env.get("ROCI_JOB") and env.get("ROCI_TOKEN"))
    if not in_job and not getattr(a, "goal", None):
        raise Usage("run inside a Roci job session (ROCI_JOB/ROCI_TOKEN) or pass --goal G-n")
    instructions = a.prompt or ""
    if a.prompt_file:
        with open(a.prompt_file, encoding="utf-8") as f:
            extra = f.read()
        instructions = f"{instructions}\n\n{extra}".strip() if instructions else extra
    inputs = {"mode": (a.mode or "FULL").upper(), "round": int(a.round_num or 1)}
    if a.run_dir:
        inputs["run_dir"] = os.path.abspath(os.path.expanduser(a.run_dir))
    if a.root:
        inputs["root"] = os.path.abspath(os.path.expanduser(a.root))
    if a.git_range:
        inputs["range"] = a.git_range
    if a.report_path:
        inputs["report_path"] = os.path.abspath(os.path.expanduser(a.report_path))
    if getattr(a, "surface", None):
        inputs["surface"] = a.surface.strip()
    if a.prior:
        inputs["prior_reports"] = [os.path.abspath(os.path.expanduser(p)) for p in a.prior]
    if instructions:
        inputs["instructions"] = instructions
    if getattr(a, "harness", None):
        inputs["harness"] = a.harness.strip()
    body = {
        "role": a.role.strip().lower(),
        "agent": (a.agent or "auto").strip().lower(),
        "exclude_agents": list(a.exclude_agents or []),
        "exclude_self": bool(a.exclude_self),
        "inputs": inputs,
    }
    if getattr(a, "harness", None):
        body["source_worker"] = a.harness.strip()
    if a.worker:
        body["worker"] = a.worker.strip()
    if a.machine:
        body["machine"] = a.machine.strip()
    c = _client(env, token=in_job)
    if in_job:
        resp = c.post(f"/v1/jobs/{env['ROCI_JOB']}/delegate", body)
    else:
        body["goal"] = a.goal.strip().upper()
        body["via"] = "cli"
        resp = c.post("/v1/delegate", body)
    child_id = resp["job"]
    if a.no_wait:
        if a.json:
            out.write(json.dumps(resp, indent=2, sort_keys=True) + "\n")
        else:
            out.write(f"delegated {child_id} (role={resp['role']}, worker={resp['worker']}, "
                      f"agent={resp['agent']}, machine={resp['machine']})\n")
        return 0

    # Wait & stream progress until the delegated child job reaches a terminal state.
    deadline = time.monotonic() + max(int(a.timeout or 900), 1)
    poll_s = max(float(getattr(a, "poll_s", 1.0) or 1.0), 0.05)
    last_seq = 0
    last_state = None
    stream_to = err if a.json else out
    while True:
        detail = c.get(f"/v1/jobs/{child_id}")
        job = detail["job"]
        st = job.get("state")
        if st != last_state:
            last_state = st
            ag = job.get("agent") or resp.get("agent")
            mc = job.get("machine") or resp.get("machine")
            stream_to.write(f"[{child_id}] state={st} agent={ag} machine={mc}\n")
            stream_to.flush()
        evs = c.get("/v1/events", job=child_id, after=last_seq, limit=100).get("events") or []
        for ev in evs:
            last_seq = max(last_seq, int(ev.get("seq") or 0))
            if ev.get("type") == "job.progress":
                txt = (ev.get("body") or {}).get("text") or ""
                if txt:
                    stream_to.write(f"[{child_id}] {txt}\n")
                    stream_to.flush()
        if st in ("done", "failed", "lost", "cancelled", "cleaned"):
            res = job.get("result") or {}
            payload = {
                "job": child_id,
                "goal": job.get("goal"),
                "parent_job": job.get("parent_job"),
                "parent_worker": (job.get("inputs") or {}).get("parent_worker") or resp.get("parent_worker"),
                "worker": job.get("worker"),
                "role": resp.get("role"),
                "agent": job.get("agent"),
                "machine": job.get("machine"),
                "state": st,
                "verdict": res.get("verdict") or ("ok" if st == "done" else "failed"),
                "summary": res.get("summary") or "",
                "outputs": res.get("outputs") or [],
                "result": res,
            }
            if a.json:
                out.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
            else:
                out.write(text.format_delegate_result(payload) + "\n")
            return 0 if st == "done" and payload["verdict"] in ("ok", "partial") else 1
        if time.monotonic() >= deadline:
            err.write(f"roci delegate: timed out waiting for {child_id} (last state: {st})\n")
            return 1
        time.sleep(poll_s)


def c_now(a, env, out, err):
    out.write(text.format_now(_client(env).get("/v1/now")) + "\n")
    return 0


def c_goals(a, env, out, err):
    out.write(text.format_goals(_client(env).get("/v1/goals", state=a.state)["goals"]) + "\n")
    return 0


def c_goal(a, env, out, err):
    out.write(text.format_goal(_client(env).get(f"/v1/goals/{a.id}")) + "\n")
    return 0


def c_why(a, env, out, err):
    c = _client(env)
    if ids.is_id(a.id, "J"):
        subject, scope = c.get(f"/v1/jobs/{a.id}")["job"], {"job": a.id}
    elif ids.is_id(a.id, "G"):
        subject, scope = c.get(f"/v1/goals/{a.id}")["goal"], {"goal": a.id}
    else:
        raise Usage(f"why takes a goal (G-n) or job (J-n) id, got {a.id!r}")
    # Page to the end: the newest events are the ones that explain the current state.
    events, after = [], 0
    while True:
        page = c.get("/v1/events", after=after, limit=1000, **scope)["events"]
        events.extend(page)
        if len(page) < 1000:
            break
        after = page[-1]["seq"]
    out.write(text.format_why(subject, events) + "\n")
    return 0


def _several_answers(q: dict, options: list, texts: list) -> dict:
    """`api=B` and `--text name=Basket` as the `answers` of an ask with several questions."""
    answers = {}
    for kind, words in (("option", options), ("text", texts)):
        for w in words:
            qid, eq, value = w.partition("=")
            if not eq:
                break
            if qid in answers:
                raise Usage(f"{qid} is answered twice")
            answers[qid] = {kind: value}
    if len(answers) != len(options) + len(texts) or not answers:
        raise Usage(f"{q['id']} has {asks.count(q['questions'])}: answer each with <question>=<option> or "
                    f"--text <question>=\"words\" ({', '.join(p['id'] for p in q['questions'])})")
    return answers


def c_answer(a, env, out, err):
    options, texts = a.option, a.text or []
    one = len(options) < 2 and bool(options) != bool(texts and texts[-1])
    q = None
    if not one or any("=" in w for w in [*options, *texts]):
        q = next((q for q in _client(env).get("/v1/questions", state="open")["questions"]
                  if q["id"] == a.question and q.get("questions")), None)
    if q:
        body = {"via": "cli", "answers": _several_answers(q, options, texts)}
    elif not one:
        raise Usage("give an option id or --text, not both")
    else:
        body = {"via": "cli", **({"option": options[0]} if options else {"text": texts[-1]})}
    r = _client(env).post(f"/v1/questions/{a.question}/answer", body)
    out.write(f"answered {a.question} (event #{r['seq']})\n")
    return 0


def _scope_action(a, env, out, action):
    c = _client(env)
    if a.scope and ids.is_id(a.scope, "G"):
        c.post(f"/v1/goals/{a.scope}/{action}", {"via": "cli"})
    else:
        body = {"scope": a.scope, "via": "cli"}
        if getattr(a, "until_back", False):
            body["until_back"] = True
        c.post(f"/v1/admin/{action}", body)
    out.write(f"{action}d {a.scope or 'all'}\n")
    return 0


def c_pause(a, env, out, err):
    return _scope_action(a, env, out, "pause")


def c_resume(a, env, out, err):
    return _scope_action(a, env, out, "resume")


def c_stop(a, env, out, err):
    _client(env).post(f"/v1/goals/{a.goal}/stop", {"via": "cli"})
    out.write(f"stopped {a.goal}\n")
    return 0


def c_retry(a, env, out, err):
    r = _client(env).post(f"/v1/jobs/{a.job}/retry", {"via": "cli"})
    out.write(f"retrying {a.job} (attempt {r['event']['body'].get('attempt')})\n")
    return 0


def c_msg(a, env, out, err):
    target = a.target.strip().upper()
    if ids.is_id(target, "G"):
        r = _client(env).post(f"/v1/goals/{target}/message", {"text": a.text, "via": "cli"})
    elif ids.is_id(target, "J"):
        r = _client(env).post(f"/v1/jobs/{target}/message", {"text": a.text, "via": "cli"})
    else:
        raise Usage(f"msg takes a goal (G-n) or job (J-n) id, got {a.target!r}")
    plan = r.get("plan")
    if plan is None:            # a job that is still active: queued on it
        out.write(f"queued for {target}\n")
        return 0
    out.write(text.format_plan(r) + "\n")
    return 2 if plan.get("how") == "refuse" else 0


def c_open(a, env, out, err):
    gid = a.goal.strip().upper()
    if not ids.is_id(gid, "G"):
        raise Usage(f"open takes a goal id (G-n), got {a.goal!r}")
    r = _client(env).post(f"/v1/goals/{gid}/open", {"via": "cli"})
    out.write(text.format_plan(r) + "\n")
    return 2 if (r.get("plan") or {}).get("how") == "refuse" else 0


def c_clean(a, env, out, err):
    r = _client(env).post(f"/v1/goals/{a.goal}/clean", {"via": "cli"})
    out.write(f"cancelled: {', '.join(r['cancelled']) or 'none'}; "
              f"cleaned: {', '.join(r.get('cleaned') or []) or 'none'}; open sessions: "
              f"{', '.join(r['open_sessions']) or 'none'}\n")
    return 0


def c_test(a, env, out, err):
    from ..engine.sim import format_results, run_pack_tests
    if not os.path.isdir(a.pack):
        raise Usage(f"no pack folder {a.pack}")
    results = run_pack_tests(a.pack, extra_packs=a.extra)
    out.write(format_results(results) + "\n")
    return 0 if results and all(r.ok for r in results) else 1


def c_replay(a, env, out, err):
    from ..engine.sim import replay
    from ..packs import load_packs
    from ..store import Store
    cfg = _config(a.config, env)
    db = a.db or cfg.db_path
    if not os.path.exists(db):
        err.write(f"no database at {db}\n")
        return 1
    reg = load_packs(a.pack or cfg.pack_paths, cfg=cfg)
    with Store.open(db, cfg.owner_actor) as st:
        if st.get_goal(a.goal) is None:
            err.write(f"unknown goal {a.goal}\n")
            return 1
        events = st.goal_events(a.goal)
    cmds = replay(events, reg, workflow=a.workflow)
    for c in cmds:
        rest = {k: v for k, v in c.items() if k not in ("type", "key") and v not in (None, {}, [], "")}
        out.write(f"{c['type']:<14} {c['key']}  {json.dumps(rest, sort_keys=True)}\n")
    out.write(f"{len(cmds)} commands\n")
    return 0


def c_result(a, env, out, err):
    job, _ = _job_env(env)
    c = _client(env, token=True)
    extra = {}
    for name in ("answer", "source"):
        v = getattr(a, name)
        if v is not None:
            if not v.strip():
                raise Usage(f"--{name} needs text")
            extra[name] = v
    outputs = []
    for o in a.output:
        name, url = _pair(o, "=", "--output")
        outputs.append({"name": name, "url": url})
    if a.data is not None:
        outputs.append({"name": "data", "data": _json_object(a.data, "--data")})
    for path in a.file:
        name = os.path.basename(path)
        with open(path, "rb") as f:
            c.put_file(job, name, f.read())
        outputs.append({"name": name, "file": name})
    needs = [dict(zip(("tag", "text"), _pair(n, ":", "--needs-you"))) for n in a.needs_you]
    nxt = []
    for n in a.next:
        kind, raw = _pair(n, ":", "--next")
        try:
            obj = json.loads(raw) if raw.strip() else {}
        except ValueError as e:
            raise Usage(f"--next {kind}: not JSON ({e})") from None
        if not isinstance(obj, dict):
            raise Usage(f"--next {kind}: the JSON must be an object")
        item = ({"kind": kind, "inputs": obj.get("inputs") or {}, "blocked_by": obj.get("blocked_by") or []}
                if ("inputs" in obj or "blocked_by" in obj) else {"kind": kind, "inputs": obj, "blocked_by": []})
        nxt.append(item)
    body = {"verdict": a.verdict, "summary": a.summary, "outputs": outputs, "decided": a.decided,
            "needs_you": needs, "next": nxt, **extra}
    r = c.post(f"/v1/jobs/{job}/result", body)
    out.write(f"result recorded for {job}{' (already recorded)' if r.get('duplicate') else ''}\n")
    return 0


def c_ask(a, env, out, err):
    job, _ = _job_env(env)
    if a.non_blocking and not a.assumed:
        raise Usage("--non-blocking needs --assumed (what you will do meanwhile)")
    effects = {}
    for e in a.effect:
        oid, eff = _pair(e, ":", "--effect")
        effects[oid] = eff
    opts = []
    seen = set()
    for o in a.option:
        oid, label = _pair(o, ":", "--option")
        seen.add(oid)
        opt = {"id": oid, "label": label, "recommended": oid == a.recommended}
        if oid in effects:
            opt["effect"] = effects[oid]
        opts.append(opt)
    unknown = [oid for oid in effects if oid not in seen]
    if unknown:
        raise Usage(f"--effect {', '.join(unknown)} does not match any --option")
    q = {"text": a.text, "tags": a.tag, "options": opts, "blocking": not a.non_blocking, "allow_text": True}
    if a.tried:
        q["tried"] = a.tried
    if a.assumed:
        q["assumed"] = a.assumed
    r = _client(env, token=True).post(f"/v1/jobs/{job}/ask", q)
    tail = "the answer will be typed into this session" if not a.non_blocking else "carry on with your assumption"
    out.write(f"asked {r['question']}; {tail}\n")
    return 0


def c_handoff(a, env, out, err):
    job, _ = _job_env(env)
    try:
        inputs = json.loads(a.inputs)
    except ValueError as e:
        raise Usage(f"--inputs: not JSON ({e})") from None
    if not isinstance(inputs, dict):
        raise Usage("--inputs must be a JSON object")
    _client(env, token=True).post(f"/v1/jobs/{job}/handoff", {"kind": a.kind, "inputs": inputs,
                                                              "note": a.note or ""})
    out.write(f"handoff recorded for {job}\n")
    return 0


def c_progress(a, env, out, err):
    job, _ = _job_env(env)
    _client(env, token=True).post(f"/v1/jobs/{job}/progress", {"text": a.text})
    return 0


def c_title(a, env, out, err):
    from ..backends import BackendError, SessionRef, make_backend
    from ..config import ConfigError
    from ..runner import for_machine
    from ..runner.naming import session_title

    job, _ = _job_env(env)
    target = env.get("HC_TERMINAL_ID")
    if not target:
        raise Usage("this command needs a job running in hc")
    topic = "".join(c if c.isprintable() else " " for c in a.title).strip()
    if not topic:
        raise Usage("a title needs a short description of the job")
    try:
        config, _ = for_machine(_config(None, env), env.get("ROCI_MACHINE"))
        backend = make_backend("hc", config.machine, app_host=config.app_host,
                               options=config.runner.get("hc"))
        ref = SessionRef("hc", config.machine, "", target)
        backend.rename_tab(ref, job, session_title(job, topic))
    except (BackendError, ConfigError, ValueError) as e:
        err.write(f"roci title: {e}\n")
        return 1
    return 0


def c_file(a, env, out, err):
    job, _ = _job_env(env)
    c = _client(env, token=True)
    if a.action == "put":
        path = a.path or a.name
        with open(path, "rb") as f:
            r = c.put_file(job, a.name, f.read())
        out.write(f"stored {r['name']} ({r['size']} bytes)\n")
        return 0
    data = c.get_file(job, a.name)
    if a.path in (None, "-"):
        out.write(data.decode("utf-8", errors="replace"))
    else:
        with open(a.path, "wb") as f:
            f.write(data)
        out.write(f"saved {a.path} ({len(data)} bytes)\n")
    return 0


def c_doc(a, env, out, err):
    """The documents of the job's goal, in the pack document store (`goal_docs_namespace`)."""
    job, _ = _job_env(env)
    c = _client(env, token=True)
    if a.goal and a.action == "put":
        raise Usage("a job does not write documents of another goal")
    goal = c.get(f"/v1/goals/{c.get(f'/v1/jobs/{job}')['job']['goal']}")["goal"]
    if a.goal:
        if a.goal != goal.get("parent"):
            raise Usage(f"a job reads documents only of its own goal and of that goal's parent ({goal.get('parent') or 'it has none'})")
        goal = c.get(f"/v1/goals/{a.goal}")["goal"]
    pack, ns = goal["pack"], goal_docs_namespace(goal)
    if a.action == "list":
        found = (c.pack_store_manifest(pack, ns) or {}).get("files") or {}
        out.write("".join(f"{n}  {m.get('size')} bytes\n" for n, m in sorted(found.items())) or "no documents yet\n")
        return 0
    if not a.name:
        raise Usage(f"{a.action} needs the name of a document")
    if a.action == "put":
        text = a.text if a.text is not None else sys.stdin.read()
        if not text.strip():
            raise Usage(f"{a.name}: the document is empty (give it on stdin or with --text)")
        r = c.pack_store_put(pack, ns, a.name, text.encode("utf-8"))
        out.write(f"stored {r['name']} in {ns} ({r['size']} bytes)\n")
        return 0
    got = c.pack_store_get(pack, ns, a.name)
    if got is None:
        err.write(f"roci doc: no document {a.name}\n")
        return 1
    out.write(got[0].decode("utf-8", errors="replace"))
    return 0


# --- entry ------------------------------------------------------------------------

def main(argv=None, *, env=None, out=None, err=None) -> int:
    env = dict(os.environ) if env is None else env
    out = out or sys.stdout
    err = err or sys.stderr
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    if argv and argv[0] in ("serve", "runner"):      # pass every later argument through untouched
        return globals()["c_" + argv[0]](argparse.Namespace(cmd=argv[0], args=argv[1:]), env, out, err)
    try:
        a = parser.parse_args(argv)
    except Usage as e:
        err.write(f"roci: {e}\n")
        return 2
    except SystemExit as e:      # --help
        return int(e.code or 0)
    if not a.cmd:
        parser.print_help(out)
        return 2
    if env.get("ROCI_JOB") and a.cmd in OWNER_ONLY:
        err.write(f"roci {a.cmd}: refused inside a job session (ROCI_JOB={env['ROCI_JOB']}): "
                  f"{OWNER_ONLY[a.cmd]} is the owner's call. Use `roci ask` to put a question to them.\n")
        return 2
    try:
        return globals()["c_" + a.cmd.replace("-", "_")](a, env, out, err)
    except Usage as e:
        err.write(f"roci {a.cmd}: {e}\n")
        return 2
    except ClientError as e:
        err.write(f"roci {a.cmd}: {e.message}\n")
        return 1
    except OSError as e:
        err.write(f"roci {a.cmd}: {e.strerror or e}: {getattr(e, 'filename', '') or ''}\n")
        return 1
