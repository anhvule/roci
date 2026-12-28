"""Hooks of the rehearsal pack. Pure: no I/O, no clock, no globals."""

ROUTE_BY_PREFIX = {"REH": "builder"}        # ticket prefix -> worker


def route(view):
    """The worker of a `ticket` goal, by its ticket's prefix; None for an unknown one. Of a
    `rehearsal-open` goal: the one the test names, else the stub on the hc backend."""
    inputs = view.inputs or {}
    if view.goal.get("kind") == "ticket":
        return ROUTE_BY_PREFIX.get(str(inputs.get("ticket") or "").partition("-")[0])
    return inputs.get("worker") or "stub-hc"
