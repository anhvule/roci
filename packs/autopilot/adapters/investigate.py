"""The two commands of Autopilot for a bug: `start --investigate` with the evidence, and `answer --gate` at the Diagnosis
gate. How a command is run and what its exit means is in `autopilot.py` beside this file."""

from __future__ import annotations

import importlib.util
import os
import shlex
import stat
import tempfile

_spec = importlib.util.spec_from_file_location(__name__ + "_commands", os.path.join(os.path.dirname(os.path.abspath(__file__)), "autopilot.py"))
autopilot = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(autopilot)

DIAGNOSIS_MAX = 1024 * 1024


def read_diagnosis(path):
    """The bytes of the bug pack's diagnosis.md. ValueError says why they cannot be had."""
    path = str(path or "")
    if not os.path.isabs(path):
        raise ValueError("the investigation names no diagnosis (inputs.diagnosis must be a full path)")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("the diagnosis is no plain file")
            data = f.read(DIAGNOSIS_MAX + 1)
    except OSError as e:
        raise ValueError(f"the diagnosis cannot be read: {e.strerror}") from None
    if not data.strip() or len(data) > DIAGNOSIS_MAX:
        raise ValueError("the diagnosis is empty" if not data.strip() else "the diagnosis is larger than 1 MB")
    return data


def request_text(ticket, told):
    """What Autopilot's run is asked for. The tags are quoted, because the run may paste the command into a shell."""
    good, good_tag = told["good_release"] or told["good_tag"], told["good_tag"]
    out = [f"# What Roci asks for {ticket}", "",
           f"Roci's bug investigation {told['investigation'] or 'without a number'} read the evidence and the code, and ran nothing. "
           "Its diagnosis is `diagnosis.md`, beside this file. Files that it cites are not here.", "",
           f"- Reproduce the bug on release {told['release'] or 'not named'}, tag or commit `{told['tag'] or 'not named'}`."]
    if good_tag:
        out += [f"- The bug is believed not to be in release {good}. Use `{good_tag}` as the control ref:",
                f"  `harness prove {ticket} A1 --method <unit|e2e|api> --reproduction --good {shlex.quote(good_tag)} --cmd \"<the check>\"`"]
    else:
        out.append("- No good release is known, so there is no control ref.")
    out.append(f"- It counts as reproduced when this is seen: {told['observation'] or 'what the diagnosis says happens'}")
    return "\n".join(out) + "\n"


class AutopilotInvestigate:
    def send(self, payload, ctx):
        goal = ctx.state.get_goal(payload["goal"]) or {}
        ticket = str((goal.get("facts") or {}).get("ticket") or "")
        if not autopilot.TICKET.fullmatch(ticket):
            return {"outcome": "unfit", "said": "the goal has no ticket"}
        parent = ctx.state.get_goal(goal["parent"]) if goal.get("parent") else None
        if parent and parent["state"] in autopilot.GOAL_FINAL:
            return {"outcome": "none", "said": f"The bug investigation {parent['id']} is over, so {ticket} was not given to Autopilot"}
        inputs = goal.get("inputs") or {}
        try:
            diagnosis = read_diagnosis(inputs.get("diagnosis"))
        except ValueError as e:
            return {"outcome": "unfit", "said": str(e)}
        # Autopilot copies the folder before the command ends.
        with tempfile.TemporaryDirectory(prefix="roci-evidence-") as folder:
            for name, data in (("diagnosis.md", diagnosis), ("request.md", request_text(ticket, ctx.pack.hooks.told(inputs)).encode())):
                with open(os.path.join(folder, name), "wb") as f:
                    f.write(data)
            return autopilot.command(ctx, "start", ticket, "--investigate", "--evidence", folder)

    def describe(self, payload, ctx):
        return {"target": "Autopilot", "draft": f"Investigate the ticket of {payload.get('goal')}"}


class AutopilotGate:
    """`arg` is `go` for a fix, whose ticket is that of the newest investigation beside it, or `stop`."""

    def send(self, payload, ctx):
        goal, arg = ctx.state.get_goal(payload["goal"]) or {}, payload.get("arg")
        if arg == "go":
            return self._go(goal, ctx)
        if arg == "stop":
            return self._stop(goal.get("inputs") or {}, ctx)
        return {"outcome": "broken", "said": f"this pack gives no {arg!r} at a Diagnosis gate"}

    def _go(self, goal, ctx):
        parent = goal.get("parent")
        # Of whatever pack: a home's own may have made it. `parent=None` would mean every goal.
        beside = ctx.state.list_goals(kind="autopilot-investigate", parent=parent) if parent else []
        found = [g for g in beside if isinstance((g.get("facts") or {}).get("ticket"), str) and g["facts"].get("asked")]
        if not found:
            return {"outcome": "none", "said": f"There is no investigation at Autopilot under {parent or 'this goal'}, so there is no "
                                               "gate to answer and nothing is fixed"}
        facts = max(found, key=lambda g: int(g["id"].split("-")[1]))["facts"]
        ticket = facts["ticket"]
        try:
            now = autopilot.read_status(ctx)
        except autopilot.Unusable as e:
            return {"outcome": "broken", "said": str(e), "ticket": ticket, "ours": isinstance(e, autopilot.NotThere)}
        mark = autopilot.at_gate(now.get(ticket)) or facts.get("gate_mark")
        if not mark:
            return {"outcome": "refused", "said": "it does not wait at its Diagnosis gate", "ticket": ticket}
        words = f"Go: the owner chose Fix it in Roci, on the bug investigation {parent}."
        return {**self._answer(ctx, ticket, mark, "go", words), "ticket": ticket}

    def _stop(self, inputs, ctx):
        parent = inputs.get("investigation")
        if not autopilot.abandoned(ctx.state, parent):      # a fix may have come since the event
            return {"outcome": "kept", "said": "a fix was asked for"}
        return self._answer(ctx, inputs["ticket"], inputs["mark"], "stop", f"Stop: Roci's bug investigation {parent} ended without a fix.")

    @staticmethod
    def _answer(ctx, ticket, mark, gate, words):
        return autopilot.command(ctx, "answer", ticket, "--question", mark, "--via", "roci", "--gate", gate, "--words", words)

    def describe(self, payload, ctx):
        return {"target": "Autopilot", "draft": f"The answer {payload.get('arg')} at the Diagnosis gate, for {payload.get('goal')}"}
