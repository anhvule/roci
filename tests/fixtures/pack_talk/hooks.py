"""Hooks of the talk test pack."""


def route(view):
    """`inputs.worker` when given, else the codex worker."""
    w = (view.inputs or {}).get("worker")
    return w or "app-north-codex"
