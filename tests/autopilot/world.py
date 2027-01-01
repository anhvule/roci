"""The pack `autopilot` on the core's real store, engine, trigger runner, `on_event` rows and effect worker, with a
database file that a restart opens again. Autopilot is `standin.py`; Telegram is a list."""
import json
import os
import shutil
import tempfile
from unittest import mock

from roci import ids
from roci.config import parse_config
from roci.engine.core import Core, goal_created_event
from roci.model import Event
from roci.packs import load_packs
from roci.runtime.ctx import Ctx
from roci.runtime.effects import EffectWorker
from roci.runtime.on_event import OnEvent
from roci.runtime.triggers import TriggerRunner
from roci.store import Store

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.dirname(os.path.dirname(HERE))
CORE_PACK, PACK = (os.path.join(CORE, "packs", p) for p in ("core", "autopilot"))
NAMES = ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID")
LIVE = '["telegram.send", "autopilot.start", "autopilot.answer", "autopilot.look"]'
PR = "https://github.com/o/r/pull/12"
Q1 = {"mark": "aaa111", "verb": "clear", "label": "Clear the wait"}
Q2 = {"mark": "bbb222", "verb": "clear", "label": "Clear the wait"}


class Crash(BaseException):
    """The process dies here."""


class Telegram:
    def __init__(self, world):
        self.world = world

    def send(self, payload, ctx):
        if not payload["text"].strip():
            raise Crash("the core refuses a message without text")
        self.world.sent.append(payload)
        return {"message_id": len(self.world.sent)}


class World:
    def __init__(self, test, live=LIVE, config="", table="autopilot", packs=(), db=None):
        """`table`: the name of the config table that holds the path. `db`: start from a copy of this database."""
        self.dir = tempfile.mkdtemp()
        test.addCleanup(shutil.rmtree, self.dir)
        env = mock.patch.dict(os.environ)
        env.start()
        test.addCleanup(env.stop)
        for n in NAMES:
            os.environ.pop(n, None)
        shutil.copy(os.path.join(HERE, "standin.py"), self.dir)
        self.now, self.sent, self.packs = "2026-01-01T12:00:00Z", [], [CORE_PACK, PACK, *packs]
        if db:
            shutil.copy(db, os.path.join(self.dir, "roci.db"))
        self.toml = f'[effects]\nlive = {live}\n[pack.{table}]\nautopilot = "{self.dir}/standin.py"\n{config}'
        self.canned = {"start": {"out": "APP-7: asked for. A pass takes it within seconds\n"},
                       "answer": {"out": "APP-7: the wait is cleared\n"}}
        self.status()
        self.store = None
        self.restart()
        test.addCleanup(lambda: self.store.close())

    def restart(self):
        """A new process on the same database."""
        if self.store is not None:
            self.store.close()
        clock = lambda: self.now  # noqa: E731
        self.config = parse_config(self.toml, None)
        self.registry = load_packs(self.packs, import_adapters=True, cfg=self.config)
        self.store = Store.open(os.path.join(self.dir, "roci.db"))
        self.ctx = Ctx(self.config, self.store, name="core", clock=clock)
        self.core = Core(self.store, self.registry, strict=True)
        self.effects = EffectWorker(self.store, self.registry, self.config, self.ctx, clock=clock)
        self.effects.register_effect("telegram.send", Telegram(self))
        self.triggers = TriggerRunner(self.store, self.registry, self.ctx, clock=clock)
        self.rows = OnEvent(self.store, self.registry, config=self.config, clock=clock)

    # Autopilot
    def say(self, command, **what):
        try:
            with open(os.path.join(self.dir, "canned.json"), encoding="utf-8") as f:
                self.canned = json.load(f)                  # an answer may have changed the status
        except FileNotFoundError:
            pass
        self.canned[command] = what
        with open(os.path.join(self.dir, "canned.json"), "w", encoding="utf-8") as f:
            json.dump(self.canned, f)

    def status(self, *tickets, refusals=(), requests=(), version=1, **top):
        data = {"version": version, **top, "tickets": list(tickets), "refusals": list(refusals)}
        if requests:
            data["requests"] = list(requests)
        self.say("status", out=json.dumps(data))

    def calls(self, command=None):
        try:
            with open(os.path.join(self.dir, "calls.jsonl"), encoding="utf-8") as f:
                rows = [json.loads(x) for x in f]
        except FileNotFoundError:
            return []
        return [r["argv"] for r in rows if command is None or r["argv"][0] == command]

    # Roci
    def settle(self):
        """The core loop and the effect worker, until nothing moves."""
        for _ in range(30):
            before = self.store.last_seq()
            self.core.step(self.now)
            self.rows.run(self.now)
            self.effects.process(self.now)
            if self.store.last_seq() == before:
                return
        raise AssertionError("it never settles")

    def poll(self, times=1):
        for _ in range(times):
            self.now = ids.add_seconds(self.now, 30)
            slot, = [s for s in self.triggers.slots if s.pack == "autopilot"]
            self.triggers.poll(slot, self.now)
            error = (self.store.cursor_get(slot.cursor) or {}).get("last_error")
            if error:
                raise AssertionError(error)
            self.settle()

    def later(self, minutes):
        self.now = ids.add_seconds(self.now, minutes * 60)
        self.poll()

    def pause(self, scope, paused=True):
        self.store.record(Event("core.paused" if paused else "core.resumed", {"scope": scope}, source="cli", actor="owner",
                                ts=self.now))
        if not paused:
            self.settle()

    def ask(self, ticket="APP-7", **inputs):
        ev = goal_created_event(self.registry, "autopilot-ticket", f"Build {ticket}", inputs={"ticket": ticket, **inputs},
                                source="test", actor="you", ts=self.now)
        gid = self.store.record(ev).goal
        self.settle()
        return gid

    def tap(self, question, via="telegram", option="1"):
        ev = self.store.record(Event("you.tapped", {"ref": question["id"], "option": option, "via": via}, source=via,
                                     actor="owner", ts=self.now))
        self.settle()
        return ev

    def write(self, question, text, via="telegram", settle=True, **more):
        """The owner's reply to a card, as the core stores it."""
        self.store.record(Event("question.answered", {"answer": text, "by": "you", "source": via, **more}, source="core",
                                actor="owner", question=question["id"], ts=self.now))
        if settle:
            self.settle()

    def resume(self, gid):
        self.store.record(Event("goal.state", {"state": "open", "reason": "resumed"}, source="telegram", actor="owner",
                                goal=gid, ts=self.now))
        self.settle()

    def goal(self, gid):
        g = self.store.get_goal(gid)
        return g["state"], g["step"]

    def reason(self, gid):
        return [e.body.get("reason") for e in self.store.events(goal=gid, type="goal.state")][-1]

    def open(self):
        return self.store.list_questions(state="open")

    def goals(self, kind):
        return self.store.list_goals(kind=kind)

    def by_itself(self):
        """The goals of tickets that no goal followed."""
        return [g for g in self.goals("autopilot-ticket") if g["inputs"].get("picked_up")]

    def titles(self):
        return [p["title"] for p in self.sent]


def ticket(status, tid="APP-7", **more):
    return {"id": tid, "repo": "my-app", "title": "Add a greeting", "status": status, **more}


def blocked(question=None, why="is the copy right?", **more):
    return ticket("blocked", detail=f"APP-7 needs you: {why}", **({"question": question} if question else {}), **more)


VERIFY = "harness approve-config && harness verify APP-7"
SINCE = "2026-12-31T18:40:00+08:00"


def unapproved(**more):
    """What only the owner's terminal can settle, as Autopilot says it since 0.7.109."""
    return ticket("blocked", **{"detail": f"APP-7 not verified {PR}: no config is approved", "pr": PR, "command": VERIFY,
                                "happened": "The Verifier could not check the pull request: no config is approved", **more})


def checked(**more):
    """The same while a Verifier works on it: Autopilot names no command then."""
    return {k: v for k, v in unapproved(verifying={"since": SINCE}, **more).items() if k != "command"}


def request(tid="APP-7", **more):
    return {"id": tid, "asked_at": "2026-12-31T18:40:00+08:00", **more}


RELEASE = {"mark": "eee555", "id": "Q1", "text": "Which release branch should the Hotfix PR target?", "choices": [
    {"text": "release/1.4", "owner_said": 'task/adhoc-old/inputs.md:3: "Hotfixes of 1.4 go to release/1.4"'}, {"text": "release/2.0"}]}
OPEN_END = {k: v for k, v in RELEASE.items() if k != "choices"}
PORT = {"mark": "fff444", "id": "forward-port", "text": "forward-port conflict in the cart: nothing to port, or bring it to main?", "choices": [
    {"text": "Nothing to port", "means": "No second pull request. The Hotfix's own says that main does not need it."},
    {"text": "Bring it to main", "means": "A second pull request carries the Hotfix to main."}]}


def asks(question, **more):
    """A ticket that waits on a question no single tap answers, as Autopilot says it since 0.7.107."""
    return blocked(why=f"{question['id']}: {question['text']}", blocking_question=question, **more)
