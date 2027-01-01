"""The hooks of `harness-build`. A home keeps the `hooks.py` of its old pack for them. That file is not in this repo, so this one takes
what is the same from the built-in pack, and has only what differs."""
import importlib.util
import os

from roci.model import Advance, CancelJob

_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), *[os.pardir] * 3, "packs", "autopilot", "hooks.py")
_spec = importlib.util.spec_from_file_location("hooks_of_the_built_in_pack", _FILE)
_built_in = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_built_in)
follow = _built_in.follow


def route(view):
    return "build-site" if (view.goal.get("inputs") or {}).get("repo") == "site" else "autopilot"


def hand_over(view, job, now):
    if job["worker"] != "autopilot":
        return []
    return [Advance(key=view.key("goto"), goal=view.id, to="asking", reason="Autopilot builds it"),
            CancelJob(job=job["id"], reason="Autopilot builds it")]
