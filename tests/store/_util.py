from roci.model import Event
from roci.store import Store

T0 = "2026-01-01T00:00:00Z"


def new_store(test):
    """A store in memory, closed when `test` ends."""
    st = Store.open(":memory:")
    test.addCleanup(st.close)
    return st


def ev(type_, body=None, ts=T0, **kw):
    kw.setdefault("source", "test")
    return Event(type_, dict(body or {}), ts=ts, **kw)


def make_goal(store, kind="sample", step="build", parent=None, links=None, ts=T0):
    return store.record(ev("goal.created", {"kind": kind, "pack": "p", "workflow": "wf", "title": "t",
                                            "parent": parent, "inputs": {}, "links": links or {},
                                            "space": "roci-p", "step": step}, ts=ts)).goal


def make_job(store, goal, step="build", ts=T0):
    return store.record(ev("job.created", {"step": step, "worker": "w", "mode": "run", "inputs": {},
                                           "attempt": 1}, goal=goal, ts=ts)).job


def run_job(store, job, until="2026-01-01T00:01:30Z"):
    store.append(ev("job.leased", {"runner": "r1", "until": until}, job=job))
    store.append(ev("job.started", {"session": "S-1"}, job=job))
