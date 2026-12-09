"""Hooks of the core pack. Pure: no I/O, no clock, no globals."""


def route(view):
    """The `answer` workflow runs the worker the question router named in the goal's inputs."""
    return (view.inputs or {}).get("worker")


def brief_gate(view, event, now):
    """daily-brief `check`: send only a brief that has something to say."""
    summary = (view.results().get("write") or {}).get("summary")
    has_text = isinstance(summary, str) and summary.strip() != ""
    to = "send" if has_text else "end.done"
    reason = "brief written" if has_text else "ok brief with an empty summary, nothing sent"
    return [{"type": "Advance", "key": view.key("goto"), "goal": view.id, "to": to, "reason": reason}]
