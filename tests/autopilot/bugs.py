"""The investigator and the fixer with the packs they work beside, `jira` and `bug`, on the core's real parts. Autopilot is
`standin.py`; Jira is a list, but each payload goes through the Jira pack's own checks. No agent runs, and no runner: a job's
result is what the worker's own code gives for its inputs."""
import importlib.util
import json
import os
import sys
from unittest import mock

from roci import ids
from roci.engine.core import goal_created_event
from roci.model import Event
from roci.runtime.effects import EffectError

from .world import CORE, PACK, World, ticket

BUG_PACK, JIRA_PACK = (os.path.join(CORE, "packs", p) for p in ("bug", "jira"))
LIVE = '["telegram.send", "autopilot.start", "autopilot.answer", "autopilot.look", "autopilot.investigate", "autopilot.gate", "jira.create", "jira.update"]'
KEYS = ["verdict", "reproduction", "control", "suspect", "tried", "evidence", "notes"]
RESULT = {"verdict": "fix", "reproduction": "proven", "control": "passed", "suspect": "The total is nil. src/cart.py:2",
          "tried": ["steps: reproduced"], "evidence": ["/state/run/evidence/recording.mp4"], "notes": ""}
SHOP = """
[pack.autopilot.investigate.shop]
project = "APP"
type = "Bug"
labels = ["from-roci"]
autopilot_repo = "my-app"
reality = { "The checkout screen" = "Sources/Checkout.swift:1", "The cart" = "MISSING — prerequisite: APP-1" }
"""
BUG = """
[[pack.bug.repos]]
name = "shop"
path = "/work/shop"
tag = "v{release}"

[pack.bug.investigator]
kind = "autopilot-investigate"

[pack.bug.investigator.inputs]
repo = "{repo}"
release = "{release}"
tag = "{tag}"
good_release = "{good_release}"
good_tag = "{good_tag}"
diagnosis = "{diagnosis}"
observation = "{observation}"
investigation = "{goal}"

[pack.bug.fixer]
kind = "autopilot-fix"

[pack.bug.fixer.inputs]
diagnosis = "{diagnosis}"
result = "{result}"
repo = "{repo}"
release = "{release}"
issue = "{issue}"
"""
JIRA = '[pack.jira]\nsite = "https://x.example"\n'
ME = "acc-1"            # the account of the stand-in's token
DIAGNOSIS = "# Checkout closes the app\n\nTHE-WHOLE-DIAGNOSIS\n"
FOUND = {"title": "Checkout closes the app", "verdict": "fix", "crash": True, "confidence": "high", "what": "It closes.",
         "affected": "", "steps": "1. Tap Pay.", "observation": "The app closes.", "cause": "- The total is nil. [src/cart.py:2]",
         "tried": "", "do": "", "intended": ""}
REPORT = {"title": "Checkout closes the app", "text": "**Reproduction:** not verified"}


def module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def gate(mark="ccc333", status="blocked", **more):
    """An investigation at its Diagnosis gate."""
    return ticket(status, **{"detail": "APP-7 needs you: diagnosis",
                  "gate": "waiting", "gate_mark": mark, "verdict": "fix", "result": "/run/task/APP-7/result.json", **more})


class Bugs(World):
    """`World`, with the packs `jira` and `bug` and the config of an instance."""

    def __init__(self, test, live=LIVE, config=SHOP + BUG, jira=True, table="autopilot"):
        self.jira, self.created, self.answer, self.partly = jira, [], None, None
        self.me, self.issues, self.puts, self.no_update = ME, {}, [], None
        super().__init__(test, live=live, config=config + JIRA, table=table, packs=[BUG_PACK])
        self.diagnosis = os.path.join(self.dir, "diagnosis.md")
        with open(self.diagnosis, "w", encoding="utf-8") as f:
            f.write(DIAGNOSIS)
        self.say("start", out="APP-7: asked for, as an investigation. A pass takes it within seconds\n")
        self.poll(2)

    def restart(self):
        world = self
        self.packs = [p for p in self.packs if p != JIRA_PACK] + ([JIRA_PACK] if self.jira else [])
        super().restart()
        if not self.jira:
            return
        checks = self.registry.load_class("adapters.jira.JiraCreate", "jira")

        class Jira:
            def send(self, payload, ctx):
                if world.answer:
                    raise EffectError(world.answer, result=world.partly)
                rows = sys.modules[checks.__module__].tickets_of(payload, {})
                world.created += rows
                key = f"APP-{6 + len(world.created)}"
                world.issues[key] = {"summary": rows[0]["title"], "assignee": None}
                return {"created": [{"ref": r["ref"], "ticket": key, "url": f"https://x.example/browse/{key}"} for r in rows]}

            def describe(self, payload, ctx):
                return checks().describe(payload, ctx)
        self.effects.register_effect("jira.create", Jira())
        base = self.registry.load_class("adapters.jira.JiraUpdate", "jira")
        jira = sys.modules[base.__module__]

        def call(ctx, path, body=None, method=None, file=None):
            """Jira's REST API, for what `jira.update` calls."""
            if world.no_update:
                raise jira.JiraError(world.no_update, 400)
            if path == "myself":
                return {"accountId": world.me}
            assert method == "PUT", (method, path)
            world.puts.append((path, body))
            world.issues.setdefault(path.removeprefix("issue/"), {}).update(body["fields"])
            return {}

        class Update(base):
            """The real effect. Only the call over the network is the stand-in's."""

            def send(self, payload, ctx):
                with mock.patch.object(jira, "call", call):
                    return super().send(payload, ctx)
        self.effects.register_effect("jira.update", Update())

    # goals
    def make(self, kind, parent=None, title="Checkout closes the app", **inputs):
        ev = goal_created_event(self.registry, kind, title, inputs=inputs, parent=parent, source="test", actor="core", ts=self.now)
        gid = self.store.record(ev).goal
        self.settle()
        return gid

    def bug(self):
        """A parent for the goals below: a bug investigation that stands at its first job."""
        return self.make("bug-investigation", repo="shop", release="4.2.0", crash="https://c.example/1", issue="", description="",
                         good_release="", attachments="")

    def investigate(self, parent=None, **more):
        """An investigator's goal as the bug pack makes it. It stands at the owner's tap for the ticket."""
        self.parent = parent or self.bug()
        return self.make("autopilot-investigate", self.parent, **{
            "repo": "shop", "release": "4.2.0", "tag": "v4.2.0", "good_release": "4.1.0", "good_tag": "v4.1.0",
            "diagnosis": self.diagnosis, "observation": "The app closes.", "investigation": self.parent, **more})

    def allow(self, option="send"):
        e, = self.store.list_effects(state="waiting_tap", kind="jira.create")
        self.store.record(Event("you.tapped", {"ref": e["id"], "option": option, "via": "telegram"}, source="telegram", actor="owner", ts=self.now))
        self.settle()

    def following(self, **more):
        g = self.investigate(**more)
        self.allow()
        return g

    def state(self, gid, state):
        self.store.record(Event("goal.state", {"state": state, "reason": "test"}, source="cli", actor="owner", goal=gid, ts=self.now))
        self.settle()

    def facts(self, gid):
        return self.store.get_goal(gid)["facts"]

    def job(self, gid):
        return self.store.list_jobs(goal=gid)[-1]

    def reports(self, job, verdict="ok", summary="s", data=None):
        for t, b in (("job.leased", {"runner": "local", "until": ids.add_seconds(self.now, 90)}), ("job.started", {"session": "S-" + job["id"]}),
                     ("job.result", {"verdict": verdict, "summary": summary, "outputs": [] if data is None else [{"name": "data", "data": data}]})):
            self.store.record(Event(t, b, source="runner:local", job=job["id"], ts=self.now))
            self.settle()

    def run_result_job(self, gid):
        """What the runner and the worker `autopilot-result` do with the job of the step `report`."""
        job, worker = self.job(gid), module(os.path.join(PACK, "adapters", "result.py"), "result_worker")
        try:
            data = worker.read(job["inputs"]["result"])
        except ValueError as e:
            return self.reports(job, "failed", str(e))
        self.reports(job, "ok", "The result is read.", data)

    def result_file(self, content=RESULT, name="result.json"):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content if isinstance(content, str) else json.dumps(content))
        return path

    def at_gate(self, gid=None, **more):
        """The investigator's goal has reported, and Autopilot's run waits at its gate."""
        gid = gid or self.following()
        self.status(gate(result=self.result_file(), **more))
        self.poll()
        self.run_result_job(gid)
        return gid
