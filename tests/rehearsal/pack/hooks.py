"""The hook of the rehearsal pack. Pure: no I/O, no clock, no globals."""


def route(view):
    """The worker of a `rehearsal-open` job: the one the test names, else the stub on the hc backend."""
    return (view.inputs or {}).get("worker") or "stub-hc"
