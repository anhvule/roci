import os
from types import SimpleNamespace

from roci.engine.sim import Simulator
from roci.model import Pack, WorkerDef
from roci.packs import check_registry, parse_workflow

FIXTURES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures")
SAMPLE = os.path.join(FIXTURES, "pack_sample")
UNTIL = "2026-01-01T00:01:30Z"


def registry(*workflows, hooks=None, workers=("w", "w2"), effects=None, space="shared",
             space_by_input=None):
    """A registry from workflow dicts (the parsed TOML shape), built without files."""
    effects = effects or {"note.send": "tap", "linear.status": "auto"}
    pack = Pack(name="t", version="1", path="/virtual/t", space=space,
                space_by_input=space_by_input,
                effects=[{"kind": k, "class": "adapters.x.Y", "policy": p} for k, p in effects.items()])
    pack.hooks = hooks if hooks is None or not isinstance(hooks, dict) else SimpleNamespace(**hooks)
    for name in workers:
        pack.workers[name] = WorkerDef(name=name, backend="fake", pack="t")
    for d in workflows:
        wf = parse_workflow(d, f"/virtual/t/workflows/{d['name']}.toml", "t", pack.hooks)
        pack.workflows[wf.name] = wf
    return check_registry([pack])


def job_flow(**step):
    s = {"type": "job", "worker": "w", "on": {"ok": "end.done", "partial": "end.parked",
                                               "failed": "end.dropped", "lost": "manager"}}
    s.update(step)
    return {"name": "flow", "handles": ["thing"], "start": "build", "step": {"build": s}}


def sim_for(test, reg, workflow="flow", **goal):
    """A simulator with one started goal. Its store closes when `test` ends."""
    sim = Simulator(reg)
    test.addCleanup(sim.store.close)
    gid = sim.start_goal(workflow, **goal)
    return sim, gid


def run(sim, job, *more):
    """Lease and start a job, then feed `more` events for it: (type, body) pairs."""
    sim.feed({"type": "job.leased", "job": job, "body": {"runner": "r1", "until": UNTIL}})
    sim.feed({"type": "job.started", "job": job, "body": {"session": "S-1"}})
    out = []
    for t, b in more:
        out += sim.feed({"type": t, "job": job, "body": b})
    return out


def types(cmds):
    return [(c["type"], c.get("to") or c.get("state") or c.get("worker") or c.get("job")) for c in cmds]
