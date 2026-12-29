"""Cases for sessions that sleep and wake (`roci.sleep`), with a runner (`SleepRunnerCase` and the ones after
it) or with a `SessionSleeper` alone (`SleeperCase`)."""

import os
import shutil
import types
from unittest import mock

from roci import ids
from roci.backends.base import BackendError, SessionSpec
from roci.backends.fake import FakeBackend
from roci.engine import talk as talk_apply
from roci.packs import load_packs
from roci.runner.client import ClientError
from roci.runner.runner import Runner
from roci.runner.session_ids import SessionIds
from roci.runner.sleeping import SessionSleeper

from ._util import PACK, T0, WORDS, RunnerCase, Stopped, Worlds

NAPPER = """
name = "napper"
backend = "fake"
host = "claude"
cap = 2
kickoff = "Build ticket {ticket}."
resume = "Continue ticket {ticket}."
live = true

[sleep]
after_min = 10
wake = "fresh"
while_waiting = ["parent"]
"""
CMD = "Continue ticket X-1."
READY = CMD + " — Roci: stacked parent is ready."
SLEPT, WOKE, CLOSED, RESUMED = "session.slept", "session.woke", "session.closed", "session.resumed"
EVER = 10_000
PASS_S = 20         # longer than `SLEEP_EVERY_S`: every tick is a sleep pass
GOAL, JOB, SID, NAME = "G-1", "J-1", "S-1", "term-1"
SLEEP = {"after_min": 10, "wake": "fresh", "while_waiting": ["parent"]}


class SleepRunnerCase(RunnerCase):
    def setUp(self):
        super().setUp()
        pack = os.path.join(self.tmp, "pack")
        shutil.copytree(PACK, pack)
        with open(os.path.join(pack, "workers", "napper.toml"), "w") as f:
            f.write(NAPPER)
        self.registry = load_packs([pack])
        n = iter(range(1, 10_000))
        self.runner = Runner(self.client, self.registry, {"fake": self.backend}, machine=self.machine,
                             state_dir=self.tmp, clock=self.clock,
                             new_uuid=lambda: f"00000000-0000-4000-8000-{next(n):012d}",
                             log=self.logs.append, workdir_exists=lambda p: True,
                             spawn=lambda fn: fn(), sleep=self._nap, mono=lambda: self._mono,
                             session_ids=SessionIds(codex_db=self.codex_db, agy_db=self.agy_db))

    def slept(self, j, s):
        return self.record("session.slept", {"session": s["id"], "job": j, "wake": "fresh", "after_min": 10},
                           job=j, key=f"{s['id']}:slept:{len(self.store.events(type='session.woke'))}")

    def queue(self, j, text=WORDS, sender="owner"):
        return self.record("session.input.queued", {"job": j, "text": text, "from": sender}, job=j,
                           key=f"q:{j}:{text}")


class WakeCase(SleepRunnerCase):
    """A sleeping session that words wake. `arrived` lists what reached a terminal, as a first message or typed;
    `did` counts what the runner did to terminals."""

    wake = "fresh"

    def setUp(self):
        super().setUp()
        self.registry.worker("napper").raw["sleep"]["wake"] = self.wake
        self.arrived = []
        start, send = self.backend.start, self.backend.send

        def started(spec):
            ref = start(spec)
            if spec.first_message:
                self.arrived.append(spec.first_message)
            return ref

        def typed(ref, text, only_if=None):
            turn = send(ref, text, only_if)
            self.arrived.append(text)
            return turn
        self.backend.start, self.backend.send = started, typed

    def asleep(self, *texts, sender="owner"):
        """A waiting job whose session is asleep, then `texts` queued for it."""
        self.g, self.j, s = self.started(worker="napper")
        self.sid, self.name = s["id"], s["terminal_name"]
        self.backend.set_status(self.name, "done", turn=2)
        self.record("job.waiting", {"on": "parent"}, job=self.j)
        self.tick(5)
        self.slept(self.j, s)
        self.tick(20)
        self.assertIsNotNone(self.row()["closed"], self.logs)
        self.arrived.clear()
        self.queued = [self.queue(self.j, t, sender=sender).seq for t in texts]

    def row(self):
        return self.store.get_session(self.sid)

    def restart(self):
        n = iter(range(5000, 10_000))
        self.runner = Runner(self.client, self.registry, {"fake": self.backend}, machine=self.machine,
                             state_dir=self.tmp, clock=self.clock,
                             new_uuid=lambda: f"00000000-0000-4000-8000-{next(n):012d}",
                             log=self.logs.append, workdir_exists=lambda p: True,
                             session_ids=SessionIds(codex_db=self.codex_db, agy_db=self.agy_db))
        self.clock.advance(2)
        self.runner.start()

    def passes(self, n=8):
        """Passes 20 s apart; the agent answers what reached it and is at rest again."""
        for _ in range(n):
            self.tick(20)
            t = self.backend.find(self.name)
            if t is not None and t.status == "working":
                self.backend.set_status(t.name, "done", turn=t.turn)

    def quick(self, n=10):
        """Passes 5 s apart, so most of them are no sleep pass."""
        for _ in range(n):
            self.tick(5)
            t = self.backend.find(self.name)
            if t is not None and t.agent and t.status == "working":
                self.backend.set_status(t.name, "done", turn=t.turn)

    # --- what goes wrong ---------------------------------------------------------------

    def stop_when(self, type_):
        """The runner stops when it is about to store an event of this type."""
        append = self.client.append

        def die(ev):
            if ev["type"] == type_:
                self.client.append = append
                raise Stopped
            return append(ev)
        self.client.append = die

    def stop_after(self, type_):
        """The runner stops right after the core stored an event of this type."""
        append = self.client.append

        def die(ev):
            out = append(ev)
            if ev["type"] == type_:
                self.client.append = append
                raise Stopped
            return out
        self.client.append = die

    def fault(self, type_, how, times=EVER):
        """What the core does with the next `times` events of this type: it refuses them, does not
        answer, or stores them and its answer is lost. Returns the function that ends it."""
        append, left = self.client.append, [times]

        def faulty(ev):
            if ev["type"] != type_ or not left[0]:
                return append(ev)
            left[0] -= 1
            if how == "refused":
                return {**ev, "body": {**ev["body"], "_rejected": "409 no"}}
            if how == "lost":
                append(ev)
            raise ClientError("the core does not answer")
        self.client.append = faulty
        return lambda: left.__setitem__(0, 0)

    # --- what is looked at -------------------------------------------------------------

    def did(self):
        return tuple(sum(c[0] == k for c in self.backend.calls) - self.before[k] for k in ("start", "stop"))

    def count_from_here(self):
        self.before = {k: sum(c[0] == k for c in self.backend.calls) for k in ("start", "stop")}

    def told(self):
        for _ in range(2):          # the same events again tell nothing new
            talk_apply.tell_unsure(self.store, self.registry, self.store.events(), self.clock())
        return [e["payload"]["text"].split("It was: ")[1]
                for e in self.store.list_effects(goal=self.g, kind="telegram.send")]

    def ends(self, *arrived, told=()):
        """`arrived` reached the agent in this order, also after a restart; `told` is what the owner hears."""
        self.passes()
        self.restart()
        self.passes()
        self.assertEqual(self.arrived, list(arrived), self.logs[-5:])
        self.assertEqual(self.told(), list(told))
        self.assertEqual(self.store.inbox(self.j), [])
        self.assertIsNone(self.row()["closed"], "the session is awake")
        self.assertEqual(self.store.get_job(self.j)["state"], "waiting")
        self.assertEqual((self.runner._open, self.runner._unsure), ({}, {}))


class RotationCase(WakeCase):
    """A session whose agent can be over the context cap, so that the runner starts a fresh one in its place."""

    def setUp(self):
        super().setUp()
        self.registry.worker("napper").raw["sleep"]["max_context_tokens"] = 100
        self.old, self.reads = None, []
        self.runner.context_reader = self.read

    def read(self, host, agent_session, cwd):
        """Only the agent from before (`old`) is over the cap."""
        self.reads.append(agent_session)
        return 500 if agent_session == self.old else 1

    def restart(self):
        with mock.patch("roci.runner.runner.read_context_tokens", self.read):     # also for its first pass
            super().restart()

    def waiting(self):
        """A job that waits quietly, its session at rest."""
        self.g, self.j, s = self.started(worker="napper")
        self.sid, self.name = s["id"], s["terminal_name"]
        self.backend.set_status(self.name, "done", turn=2)
        self.record("job.waiting", {"on": "parent"}, job=self.j)
        self.arrived.clear()
        self.count_from_here()
        self.queued = []
        return s

    def over(self):
        """`waiting`, over the context cap, with words to type: the next pass rotates."""
        self.old = self.waiting()["agent_session"]
        self.queued = [self.queue(self.j, WORDS).seq]

    def terminals(self):
        return [t for t in self.backend.terminals.values() if t.labels.get("roci.job") == self.j]

    def rotated(self, starts=1, stops=None, stored=True):
        """The words were typed once into the one terminal that runs, and no pass does it again."""
        self.quick(30)
        self.assertEqual(self.did(), (starts, starts if stops is None else stops), self.logs[-5:])
        self.assertEqual((self.arrived.count(WORDS), self.store.inbox(self.j)), (1, []), self.logs[-5:])
        [t] = self.terminals()
        self.assertEqual(t.name, self.name)
        self.assertIsNone(self.row()["closed"])
        if stored:
            self.assertEqual(self.row()["terminal_address"], t.address)
            self.assertNotEqual(self.row()["agent_session"], self.old)
            self.assertIn(self.row()["agent_session"], t.argv)


class UnreadableCase(SleepRunnerCase):
    """Done jobs with open sessions. Reading a terminal of `errors` fails."""

    def setUp(self):
        super().setUp()
        self.errors = {}                    # terminal name -> what reading it raises
        self.real_info = self.backend.info
        self.backend.info = self.info

    def info(self, ref):
        if ref.terminal_name in self.errors:
            raise self.errors[ref.terminal_name]
        return self.real_info(ref)

    def done_sessions(self, n):
        """`n` done jobs at rest, each with an open session; none is marked asleep yet."""
        out = []
        for i in range(n):
            j = self.job(self.goal(), worker="napper")
            if i:
                self.tick(5)
            else:
                self.runner.start()
            s = self.store.session_for_job(j)
            self.assertIsNotNone(s, self.logs)
            self.record("job.result", {"verdict": "ok", "summary": "delivered"}, job=j, key=f"{j}:result:1")
            self.backend.set_status(s["terminal_name"], "done", turn=3)
            self.tick(5)
            out.append((j, s))
        return out

    def unreadable(self, s, error=None):
        self.errors[s["terminal_name"]] = error or BackendError("hc get timed out", "timeout")

    def restart(self):
        """The runner stops and a new one starts on the same store and terminals."""
        self.runner = Runner(self.client, self.registry, {"fake": self.backend}, machine=self.machine,
                             state_dir=self.tmp, clock=self.clock, log=self.logs.append,
                             workdir_exists=lambda p: True, spawn=lambda fn: fn(), sleep=self._nap,
                             mono=lambda: self._mono,
                             session_ids=SessionIds(codex_db=self.codex_db, agy_db=self.agy_db))
        self.clock.advance(PASS_S)
        self.runner.start()


class Client:
    """The reads the sleeper makes, from plain lists."""

    def __init__(self):
        self.log, self.words, self.asked = [], [], []
        self.job = {"id": JOB, "goal": GOAL, "state": "waiting", "waiting_on": {"on": "parent"}}
        self.session = {"id": SID, "job": JOB, "backend": "fake", "machine": "m1", "terminal_name": NAME,
                        "agent_host": "claude", "agent_session": "a-1", "closed": None}

    def add(self, type_, body, **kw):
        ev = {"type": type_, "body": dict(body), "seq": len(self.log) + 1, **kw}
        self.log.append(ev)
        return ev

    def events(self, *, goal=None, type=None, after=None, all_pages=False):
        return [e for e in self.log if type in (None, e["type"]) and e["seq"] > (after or 0)]

    def get_job(self, jid):
        return self.job if jid == JOB else None

    def sessions(self, jid):
        return [] if self.session["closed"] else [self.session]

    def inbox(self, jid):
        return self.words

    def questions(self, jid, state=None):
        return self.asked


class SleeperCase(Worlds):
    def setUp(self):
        self.now, self.machine, self.logs, self.unwatched, self.resumes = T0, "m1", [], [], []
        self.preflight, self.resumed, self.tokens, self.reads = True, True, None, 0
        self.client, self.backend = Client(), FakeBackend("m1")
        self.backends = {"fake": self.backend}
        self.backend.start(SessionSpec(name=NAME, cwd="/", argv=["x"], first_message="",
                                       labels={"roci": "1", "roci.job": JOB}))
        self.backend.set_status(NAME, "done", turn=2)
        self.worker = types.SimpleNamespace(host="claude", raw={"sleep": dict(SLEEP)})
        self.sleeper = SessionSleeper(
            now=lambda: self.now, client=lambda: self.client, backends=lambda: self.backends,
            machine=lambda: self.machine, context_reader=lambda: self.read_context, emit=self.emit,
            log=self.logs.append, adapter=lambda w: types.SimpleNamespace(resume_text=lambda job: "Go on."),
            locate=self.locate, drop_live_row=lambda *a: None, pending=lambda job: self.client.words,
            would_type=lambda job: self.client.words,
            preflight_ok=lambda *a: self.preflight, resume=self.resume, watching_stop=self.unwatched.append)

    def emit(self, type_, body, *, job=None, key=None):
        if type_ == "session.closed":
            self.client.session["closed"] = self.now
        return self.client.add(type_, body, job=job, key=key)

    def locate(self, backend, s, jid):
        ref = types.SimpleNamespace(target=NAME, terminal_address="", terminal_name=NAME)
        return ref, backend.info(ref)

    def resume(self, action, *a, first=None, before_emit=None, **kw):
        self.resumes.append((action.reason, action.fresh, first, kw))
        return self.resumed and (before_emit is None or before_emit())

    def read_context(self, host, agent_session, cwd):
        self.reads += 1
        return self.tokens

    def later(self, seconds):
        self.now = ids.add_seconds(self.now, seconds)

    def slept(self, **more):
        return self.client.add("session.slept", {"session": SID, "job": JOB, "after_min": 10, **more})

    def got(self, type_):
        return [e for e in self.client.log if e["type"] == type_]
