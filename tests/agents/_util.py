import json
import logging
import os
import tempfile

from roci.agents.service import AgentService
from roci.agents.turn import TurnRunner, TurnSettings
from roci.backends.headless import HeadlessResult
from roci.config import parse_config
from roci.engine.core import Core, goal_created_event
from roci.model import Event
from roci.packs import load_packs
from roci.store import Store

TESTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORE = os.path.dirname(TESTS)
FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
SAMPLE = os.path.join(TESTS, "fixtures", "pack_sample")
CORE_PACK = os.path.join(CORE, "packs", "core")
T0 = "2026-01-01T00:00:00Z"

logging.getLogger("roci.agents").addHandler(logging.NullHandler())
logging.getLogger("roci.agents").propagate = False

PACK = """
name = "work"
version = "1"
space = "shared"
intake = [{ kind = "task", workflow = "task-flow", describe = "Do one task" },
          { kind = "idle", workflow = "idle-flow", describe = "Idle" }]
"""
WORKER = 'name = "w"\nbackend = "fake"\nlive = true\nresume = "Continue {topic}."\n'
IDLE_WORKER = 'name = "idle"\nbackend = "fake"\nlive = false\n'
FLOW = """
name = "task-flow"
handles = ["task"]
start = "build"
manager_may = ["build"]

[step.build]
type = "job"
worker = "w"
inputs = { topic = "{goal.inputs.topic}" }
on.ok = "end.done"
on.partial = "end.done"
on.failed = "manager"
on.lost = "manager"

[step.review]
type = "job"
worker = "w"
inputs = { topic = "{goal.inputs.topic}" }
on.ok = "end.done"
on.partial = "end.done"
on.failed = "manager"
on.lost = "manager"
"""
IDLE_FLOW = """
name = "idle-flow"
handles = ["idle"]
start = "build"

[step.build]
type = "job"
worker = "idle"
on.ok = "end.done"
on.partial = "end.done"
on.failed = "manager"
on.lost = "manager"
"""
OWNER = '[owner]\nactor = "pat"\nname = "Pat"\n'


def later(minutes):
    h, m = divmod(minutes, 60)
    return f"2026-01-01T{h:02d}:{m:02d}:00Z"


class Clock:
    def __init__(self, now=T0):
        self.now = now

    def __call__(self):
        return self.now


def write_pack(root, files):
    for rel, text in files.items():
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    return root


def cli_out(structured, cost=0.01):
    return json.dumps({"type": "result", "subtype": "success", "is_error": False,
                       "total_cost_usd": cost, "structured_output": structured, "result": ""})


class FakeClaude:
    """Stands in for the headless backend: returns fixed CLI output, records every call."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def add(self, *replies):
        self.replies.extend(replies)

    def run(self, argv, *, cwd=None, env=None, timeout=None, input=None):
        self.calls.append({"argv": list(argv), "input": input, "cwd": cwd, "timeout": timeout})
        r = self.replies.pop(0) if self.replies else {"actions": [{"type": "none"}]}
        if isinstance(r, HeadlessResult):
            return r
        if isinstance(r, Exception):
            return HeadlessResult(None, "", "", 5, error=str(r))
        if isinstance(r, str):
            return HeadlessResult(0, r, "", 5)
        return HeadlessResult(0, cli_out(r), "", 5)

    @property
    def prompts(self):
        return [c["input"] for c in self.calls]


def load_fixture(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return json.load(f)


class World:
    """A store, a registry with the test pack, a core and an agent service on a fake claude."""

    def __init__(self, test, *, turns_per_hour=40, config_text="", extra_packs=(), files=None):
        d = tempfile.TemporaryDirectory()
        test.addCleanup(d.cleanup)
        pack = {"pack.toml": PACK, "workers/w.toml": WORKER, "workers/idle.toml": IDLE_WORKER,
                "workflows/task-flow.toml": FLOW, "workflows/idle-flow.toml": IDLE_FLOW}
        pack.update(files or {})
        root = write_pack(os.path.join(d.name, "work"), pack)
        self.reg = load_packs([CORE_PACK, root, *extra_packs])
        self.config = parse_config(OWNER + f"state_dir = \"{d.name}\"\n"
                                   + f"[agents]\nturns_per_hour = {turns_per_hour}\n" + config_text)
        self.store = Store.open(":memory:", self.config.owner_actor)
        test.addCleanup(self.store.close)
        self.clock = Clock(T0)
        self.core = Core(self.store, self.reg)
        self.claude = FakeClaude()
        self.turns = TurnRunner(self.store, self.config, backend=self.claude, clock=self.clock,
                                settings=TurnSettings.from_config(self.config))
        self.svc = AgentService(self.store, self.reg, self.config, turns=self.turns, clock=self.clock)

    def step(self):
        self.core.step(self.clock())

    def goal(self, kind="task", title="demo", **inputs):
        gid = self.store.record(goal_created_event(self.reg, kind, title, inputs=inputs or {"topic": "x"},
                                                   ts=self.clock())).goal
        self.step()
        return gid

    def ev(self, type_, body=None, **kw):
        kw.setdefault("source", "test")
        kw.setdefault("ts", self.clock())
        return self.store.record(Event(type_, body or {}, **kw))

    def run_job(self, jid):
        self.ev("job.leased", {"runner": "r1", "until": later(30)}, job=jid)
        self.ev("job.started", {"session": None}, job=jid)

    def say(self, text, reply_to=None, via="telegram", **extra):
        body = {"text": text, "via": via, **extra}
        if reply_to is not None:
            body["reply_to"] = reply_to
        return self.store.record(Event("you.said", body, source=via, actor="pat", ts=self.clock()))

    def once(self):
        self.svc.run_once(self.clock())
        self.step()

    def turns_of(self, agent=None):
        return [e for e in self.store.events(type="agent.turn") if agent is None or e.body.get("agent") == agent]
