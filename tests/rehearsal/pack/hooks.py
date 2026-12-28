"""Hooks of the rehearsal pack. Pure: no I/O, no clock, no globals."""

ROUTE_BY_PREFIX = {"REH": "builder"}        # ticket prefix -> worker


def route(view):
    """The worker of a ticket, by its prefix; None for an unknown one."""
    return ROUTE_BY_PREFIX.get(str((view.inputs or {}).get("ticket") or "").partition("-")[0])
