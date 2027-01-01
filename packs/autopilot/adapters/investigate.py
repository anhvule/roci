"""The answer at a Diagnosis gate: `answer --gate`. How a command is run and what its exit means is in `autopilot.py` beside
this file."""

from __future__ import annotations

import importlib.util
import os

_spec = importlib.util.spec_from_file_location(__name__ + "_commands", os.path.join(os.path.dirname(os.path.abspath(__file__)), "autopilot.py"))
autopilot = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(autopilot)


class AutopilotGate:
    """`arg` is `stop`: the bug investigation above this one ended without a fix."""

    def send(self, payload, ctx):
        if payload.get("arg") != "stop":        # a store may hold another one, from a home's own pack
            return {"outcome": "broken", "said": f"this pack gives no {payload.get('arg')!r} at a Diagnosis gate"}
        inputs = (ctx.state.get_goal(payload["goal"]) or {}).get("inputs") or {}
        parent = inputs.get("investigation")
        if not autopilot.abandoned(ctx.state, parent):      # a fix may have come since the event
            return {"outcome": "kept", "said": "a fix was asked for"}
        return self._answer(ctx, inputs["ticket"], inputs["mark"], "stop", f"Stop: Roci's bug investigation {parent} ended without a fix.")

    @staticmethod
    def _answer(ctx, ticket, mark, gate, words):
        return autopilot.command(ctx, "answer", ticket, "--question", mark, "--via", "roci", "--gate", gate, "--words", words)

    def describe(self, payload, ctx):
        return {"target": "Autopilot", "draft": f"The answer {payload.get('arg')} at the Diagnosis gate, for {payload.get('goal')}"}
