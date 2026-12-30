"""The simulator behind `roci test` and `roci replay`: feed events, collect commands.

It runs the real store (SQLite in memory), the real fold and the real engine, with no session,
network, file or clock: time moves only when an event or the test says so.

A pack test is a JSON file in `<pack>/tests/`:

    {"workflow": "build-ticket",
     "goal": {"title": "…", "inputs": {…}, "links": {…}},     # optional; the goal is G-1
     "now": "2026-01-01T00:00:00Z",                             # optional start time
     "packs": ["jira"],                                         # optional: built-in packs to load besides, for this test
     "config": {"max_items": 3},                               # optional: put on the pack's [config], for its hooks
     "events": [
        {"type": "job.leased", "job": "J-1", "body": {"runner": "r", "until": "…"}},
        {"type": "@advance", "by": "6m"},                       # move the clock, run the core
        {"type": "@at", "ts": "2026-01-01T03:00:00Z"},
        {"type": "@goal", "workflow": "…", "title": "…", "inputs": {…}, "links": {…}}],  # another goal
     "expect_commands": [{"type": "StartJob", "key": "G-1:build:job:1", "worker": "w"}, …],
     "match": "exact",                                         # or "subset": expected in order, extras allowed
     "expect_goal": {"state": "done", "step": "end.done"},     # optional, checks G-1 (or "id")
     "expect_goals": {"G-2": {"state": "done"}}}               # optional

The goal is created before the first event (unless the first event is a `goal.created`) and
the core runs after every event. Each expected command is matched against the applied command
at the same position: every field it names must be equal (objects match as subsets).
Events default to `source: "test"`; an event without `ts` happens at the current time.
"""

from __future__ import annotations

import copy
import json
import os
from dataclasses import dataclass, field, replace

from .. import ids
from ..model import Event, Workflow
from ..store import Store
from .core import Core, goal_created_event

DEFAULT_NOW = "2026-01-01T00:00:00Z"
BUILT_IN = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "packs")


@dataclass
class SimResult:
    name: str
    ok: bool
    failures: list = field(default_factory=list)
    commands: list = field(default_factory=list)
    events: list = field(default_factory=list)


class Simulator:
    """A throwaway store plus a strict core. Use it directly in unit tests:

        sim = Simulator(registry)
        g = sim.start_goal("sample-flow", inputs={...})
        sim.feed({"type": "you.tapped", "body": {"ref": "Q-1", "option": "yes", "via": "telegram"}})
        sim.commands                  # every applied command so far, as dicts
    """

    def __init__(self, registry, now: str = DEFAULT_NOW):
        self.registry = registry
        self.store = Store.open(":memory:")
        self.core = Core(self.store, registry, strict=True)
        self.now = now
        self.commands: list = []
        self._rowid = 0

    def _collect(self) -> list:
        rows = self.store.commands(after_rowid=self._rowid)
        new = []
        for r in rows:
            self._rowid = r["rowid"]
            new.append({"type": r["type"], "key": r["key"], **(r["body"] or {})})
        self.commands.extend(new)
        return new

    def step(self) -> list:
        """Run the core at the current time; returns the commands it applied."""
        self.core.step(self.now)
        return self._collect()

    def start_goal(self, workflow: str, title: str = "test goal", inputs=None, links=None,
                   words: str = "", kind: str | None = None) -> str:
        wf = self.registry.workflow(workflow)
        if wf is None:
            raise KeyError(f"no workflow {workflow!r}")
        kind = kind or (wf.handles[0] if wf.handles else wf.name)
        ev = goal_created_event(self.registry, kind, title, inputs=inputs, links=links, words=words,
                                source="test", actor="you", ts=self.now, workflow=workflow)
        stored = self.store.record(ev)
        self.step()
        return stored.goal

    def feed(self, event) -> list:
        """Append one event (dict or Event) and run the core; returns new commands."""
        if isinstance(event, dict):
            if event.get("type") == "@advance":
                return self.advance(ids.parse_duration(event["by"]))
            if event.get("type") == "@at":
                self.now = event["ts"]
                return self.step()
            if event.get("type") == "@goal":
                before = len(self.commands)
                self.start_goal(event["workflow"], title=event.get("title", "test goal"),
                                inputs=event.get("inputs"), links=event.get("links"),
                                words=event.get("words", ""), kind=event.get("kind"))
                return self.commands[before:]
            d = dict(event)
            d.setdefault("source", "test")
            event = Event.from_dict(d)
        else:
            event = event.copy()
        if event.ts:
            self.now = event.ts
        else:
            event.ts = self.now
        self.store.record(event)
        return self.step()

    def advance(self, seconds: float) -> list:
        self.now = ids.add_seconds(self.now, seconds)
        return self.step()

    def goal(self, gid: str = "G-1"):
        return self.store.get_goal(gid)


def _subset(expected, actual) -> bool:
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(k in actual and _subset(v, actual[k])
                                                for k, v in expected.items())
    return expected == actual


def _match(expected: list, actual: list, mode: str) -> list:
    fails = []
    if mode == "subset":
        i = 0
        for n, exp in enumerate(expected):
            while i < len(actual) and not _subset(exp, actual[i]):
                i += 1
            if i == len(actual):
                fails.append(f"expected command #{n + 1} not found in order: {json.dumps(exp, sort_keys=True)}")
                break
            i += 1
        return fails
    for n in range(max(len(expected), len(actual))):
        exp = expected[n] if n < len(expected) else None
        act = actual[n] if n < len(actual) else None
        if exp is None:
            fails.append(f"extra command #{n + 1}: {json.dumps(act, sort_keys=True)}")
        elif act is None:
            fails.append(f"missing command #{n + 1}: {json.dumps(exp, sort_keys=True)}")
        elif not _subset(exp, act):
            fails.append(f"command #{n + 1} differs:\n  want {json.dumps(exp, sort_keys=True)}\n"
                         f"  got  {json.dumps(act, sort_keys=True)}")
    return fails


def _with_config(registry, workflow: str, config: dict):
    """The registry with `config` on the config of the workflow's pack: what its hooks see."""
    p = registry.packs[registry.workflow(workflow).pack]
    reg = copy.copy(registry)
    reg.packs = {**registry.packs, p.name: replace(p, config={**p.config, **config})}
    return reg


def run_test(registry, test: dict, name: str = "test") -> SimResult:
    """Run one test dict (the JSON format above) in a fresh simulator."""
    res = SimResult(name=name, ok=False)
    try:
        if "config" in test:
            registry = _with_config(registry, test["workflow"], test["config"])
        sim = Simulator(registry, now=test.get("now", DEFAULT_NOW))
        events = list(test.get("events", []))
        if not (events and events[0].get("type") == "goal.created"):
            g = test.get("goal", {})
            sim.start_goal(test["workflow"], title=g.get("title", "test goal"),
                           inputs=g.get("inputs"), links=g.get("links"), words=g.get("words", ""),
                           kind=g.get("kind"))
        for ev in events:
            sim.feed(ev)
        res.commands = sim.commands
        res.events = [e.to_dict() for e in sim.store.events()]
        res.failures += _match(test.get("expect_commands", []), sim.commands, test.get("match", "exact"))
        checks = dict(test.get("expect_goals", {}))
        if "expect_goal" in test:
            eg = dict(test["expect_goal"])
            checks[eg.pop("id", "G-1")] = eg
        for gid, want in checks.items():
            got = sim.goal(gid)
            if got is None:
                res.failures.append(f"goal {gid} does not exist")
                continue
            for k, v in want.items():
                if not _subset(v, got.get(k)):
                    res.failures.append(f"goal {gid} {k}: want {v!r}, got {got.get(k)!r}")
    except Exception as e:      # a broken test or workflow is a failure, not a crash
        res.failures.append(f"{type(e).__name__}: {e}")
    res.ok = not res.failures
    return res


def run_test_file(registry, path: str) -> SimResult:
    name = os.path.basename(path)
    try:
        with open(path, encoding="utf-8") as f:
            test = json.load(f)
    except (OSError, ValueError) as e:
        return SimResult(name=name, ok=False, failures=[f"{path}: {e}"])
    return run_test(registry, test, name)


def run_pack_tests(pack_dir: str, extra_packs=()) -> list:
    """Load `extra_packs` + `pack_dir` together and run every `tests/*.json` of `pack_dir`.
    A load error is returned as one failed result."""
    from ..packs import LoadError, load_packs
    try:
        reg = load_packs([*extra_packs, pack_dir])
    except LoadError as e:
        return [SimResult(name="load", ok=False, failures=[str(e)])]
    target = os.path.abspath(os.path.expanduser(pack_dir))
    pack = next(p for p in reg.packs.values() if p.path == target)
    out = []
    for t in pack.tests:
        try:
            more = [n for n in _packs_of(t) if n not in reg.packs]
            r = load_packs([*extra_packs, *(os.path.join(BUILT_IN, n) for n in more), pack_dir]) if more else reg
        except LoadError as e:
            out.append(SimResult(name=os.path.basename(t), ok=False, failures=[str(e)]))
            continue
        out.append(run_test_file(r, t))
    return out


def _packs_of(path: str) -> list:
    """The `packs` of a test file; none when it cannot be read (running it says why)."""
    try:
        with open(path, encoding="utf-8") as f:
            return list(json.load(f).get("packs") or [])
    except (OSError, ValueError, AttributeError, TypeError):
        return []


def format_results(results) -> str:
    lines = []
    for r in results:
        lines.append(f"{'ok  ' if r.ok else 'FAIL'} {r.name}")
        for f in r.failures:
            lines.extend("     " + ln for ln in f.splitlines())
    passed = sum(r.ok for r in results)
    lines.append(f"{passed}/{len(results)} passed")
    return "\n".join(lines)


# --- replay ------------------------------------------------------------------------------

def _remap(value, idmap):
    if isinstance(value, str):
        return idmap.get(value, value)
    if isinstance(value, dict):
        return {k: _remap(v, idmap) for k, v in value.items()}
    if isinstance(value, list):
        return [_remap(v, idmap) for v in value]
    return value


def _with_workflow(registry, wf: Workflow):
    reg = copy.copy(registry)
    reg.workflows = dict(registry.workflows)
    reg.workflows[wf.name] = wf
    reg.kinds = dict(registry.kinds)
    for k in wf.handles:
        reg.kinds[k] = wf.name
    return reg


def replay(events, registry, workflow=None) -> list:
    """Re-run a goal's recorded events against the engine (optionally with another workflow,
    a `Workflow` or a path to a workflow file) and return the commands it would apply.

    Only events from outside the core are fed; the engine makes the rest again. Ids the
    engine assigns are mapped from the recorded ones by event key.
    """
    if workflow is not None and not isinstance(workflow, Workflow):
        from ..packs import _read_toml, parse_workflow
        path = os.path.abspath(workflow)
        data = _read_toml(path)
        name = data.get("name")
        old = registry.workflow(name)
        hooks = registry.hooks_for(name) if old else None
        workflow = parse_workflow(data, path, old.pack if old else None, hooks)
    reg = _with_workflow(registry, workflow) if workflow is not None else registry
    recorded = [e if isinstance(e, Event) else Event.from_dict(e) for e in events]
    by_key = {e.key: e for e in recorded if e.key}
    sim = Simulator(reg, now=recorded[0].ts if recorded and recorded[0].ts else DEFAULT_NOW)
    idmap: dict = {}
    seen = sim.store.last_seq()
    for e in recorded:
        if e.source == "core":
            continue
        d = e.to_dict()
        d.pop("seq", None)
        d["body"] = {k: v for k, v in d["body"].items() if not k.startswith("_")}
        sim.feed(_remap(d, idmap))
        for new in sim.store.events(after=seen):
            old = by_key.get(new.key) if new.key else None
            if old is not None:
                for a, b in ((old.goal, new.goal), (old.job, new.job), (old.question, new.question)):
                    if a and b and a != b:
                        idmap[a] = b
                for f in ("effect", "timer", "session"):
                    a, b = old.body.get(f), new.body.get(f)
                    if a and b and a != b:
                        idmap[a] = b
        seen = sim.store.last_seq()
    return sim.commands
