"""Terminal names, labels, space ids and agent command lines (CONTRACTS § 11). Pure."""

from __future__ import annotations

import re

from .. import ids, instance

NAME_MAX = 32
TITLE_MAX = 60
TAB_TITLE_MAX = 40


def short_word(worker: str) -> str:
    """`build-worker` -> `build-worker`; anything outside a-z 0-9 - becomes `-`."""
    s = re.sub(r"[^a-z0-9-]+", "-", (worker or "").lower())
    return re.sub(r"-{2,}", "-", s).strip("-")


def session_name(goal: str, worker: str, job: str, attempt: int = 1) -> str:
    """`g<goal n>-<short>-j<job n>` plus `-a<attempt>` after the first, at most 32 characters.
    The short word is cut (or dropped) to fit; the numbers are never cut."""
    head = instance.terminal(f"g{ids.id_num(goal)}")
    tail = f"j{ids.id_num(job)}" + (f"-a{int(attempt)}" if int(attempt or 1) > 1 else "")
    room = NAME_MAX - len(head) - len(tail) - 2
    short = short_word(worker)[:max(room, 0)].strip("-")
    name = f"{head}-{short}-{tail}" if short else f"{head}-{tail}"
    if len(name) > NAME_MAX:
        raise ValueError(f"terminal name {name!r} is longer than {NAME_MAX} characters")
    return name


def space_id(goal: dict, policy: str, pack: str) -> str:
    """The goal's own `space` when the store set one; else `roci-g<n>` for `per_goal`, and
    `roci-<pack>` for the shared space."""
    if goal.get("space"):
        return goal["space"]
    if policy == "per_goal":
        return instance.space(f"g{ids.id_num(goal['id'])}")
    if policy != "shared":
        return instance.space(policy)
    return instance.space(short_word(pack) or "shared")


def worker_labels(*, goal: str, job: str, worker: str, pack: str, space: str | None,
                  tab: str | None) -> dict:
    labels = {"roci": instance.label(), "roci.goal": goal, "roci.job": job, "roci.worker": worker,
              "roci.pack": pack or "", "roci.role": "worker"}
    if space:
        labels["herdr.space"] = space
        labels["herdr.tab"] = tab or ""
    return labels


def system_labels(role: str = "system", **extra) -> dict:
    """The `roci.*` labels of a system terminal (`roci-core`, a runner). `bin/start.sh` starts those
    two itself and adds `herdr.space=roci herdr.tab=<name>`, so they sit in the window's "Roci" space;
    this helper returns no Herdr labels."""
    labels = {"roci": instance.label(), "roci.role": role}
    labels.update({f"roci.{k}": str(v) for k, v in extra.items()})
    return labels


def tab_title(*parts: str) -> str:
    return " ".join(" ".join(parts).split())[:TAB_TITLE_MAX].rstrip()


def ticket_tab_text(job: dict, worker: str) -> str:
    ticket = (job.get("inputs") or {}).get("ticket")
    return " ".join(f"{ticket} {worker}".split()) if isinstance(ticket, str) and ticket else ""


def job_tab_title(goal: str, job: dict, worker: str, goal_title: str) -> str:
    """The generated Herdr tab name, shared by the runner and saved session views."""
    text = ticket_tab_text(job, worker) or " ".join(goal_title.split()[:6])
    return tab_title(goal, text)


def saved_tab_title(session: dict, job: dict) -> str | None:
    """Recover the generated name from the original session and its immutable tab label."""
    labels = session.get("labels") or {}
    if session.get("backend") != "hc" or not labels.get("herdr.tab"):
        return None
    saved = session.get("title") or ""
    prefix = job["id"] + " "
    worker = labels.get("roci.worker") or job["worker"]
    if saved.startswith(prefix):
        return job_tab_title(job["goal"], job, worker, saved[len(prefix):])
    text = ticket_tab_text(job, worker)
    return tab_title(job["goal"], text) if text else None


def session_title(job: str, goal_title: str) -> str:
    t = " ".join(f"{job} {goal_title or ''}".split())
    return t[:TITLE_MAX].rstrip()


def _fill(parts, **values) -> list:
    out = []
    for p in parts or []:
        for k, v in values.items():
            p = p.replace("{" + k + "}", str(v))
        out.append(p)
    return out


def agent_argv(agent, args: list, *, session_id: str | None = None, title: str | None = None,
               resume_id: str | None = None, headless: bool = False) -> list:
    """The program a session runs, without its first message, from the agent's registry entry
    (`model.AgentDef`; CONTRACTS § 8, § 11):

        <program> <base_args> <args> <start_session_args> <title_args>     start
        <program> <base_args> <args> <resume_args>                         resume
        <program> <headless_args> <args> [<start_session_args> | <resume_args>]   headless

    For example claude: `claude <args> --session-id <uuid> --name <title>`, resume `claude <args>
    --resume <uuid>`, headless `claude -p <args>`; codex: `codex --no-daemon <args>`, resume `codex
    --no-daemon <args> resume <id>`, headless `codex exec <args>`. A token of base_args or
    headless_args already in `args` is not repeated. `agent` None or "none": the worker's `args`
    are the program and its arguments.
    """
    args = list(args or [])
    if agent is None or agent == "none":
        if not args:
            raise ValueError("a worker with no agent needs args (the program to run)")
        return args
    if isinstance(agent, str):
        raise ValueError(f"agent_argv needs the agent's registry entry, not the name {agent!r}")
    lead = list(agent.headless_args if headless else agent.base_args)
    skip = set(agent.base_args) | set(agent.headless_args)
    if headless and any(a in args for a in agent.headless_args):
        lead = []
        skip = set(agent.base_args)
    argv = [agent.program, *lead, *[a for a in args if a not in skip]]
    if resume_id:
        return argv + _fill(agent.resume_args, id=resume_id)
    if session_id and agent.session == "assign":
        argv += _fill(agent.start_session_args, id=session_id)
    if title and not headless:
        argv += _fill(agent.title_args, title=title)
    return argv


def resumable(agent, agent_session: str | None) -> bool:
    """True when the agent resumes a session by id (`session` assign or lookup) and there is one.
    `agent` is the registry entry; a bare name (no registry at hand) counts as not resumable."""
    return bool(agent_session) and getattr(agent, "session", "none") in ("assign", "lookup")
