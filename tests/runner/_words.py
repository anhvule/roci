"""Cases for words that Roci types into a session, and for what happens when the typing, the runner or the core
fails. Each builds on the one before: `TalkCase` queues words, `TypingCase` makes their typing fail, `CoreCase`
steps the core beside the runner, `ClosingCase` has a dialog that the runner closes."""

from roci.backends.base import BackendError
from roci.engine import talk as talk_apply
from roci.engine.core import Core
from roci.runner.client import ClientError
from roci.runner.runner import Runner
from roci.runner.session_ids import SessionIds

from ._util import CLAUDE_ID, OPTS, UNCONFIRMED, WORDS, Cards, RunnerCase, Stopped, result_card

NUDGE = "Continue ticket X-1."
V1, V2 = "Owner chose A: v1", "Owner chose B: v2"
BY_MANAGER = "Answer (agent:manager, source PRD.md): v2"
KINDS = ("result", "choice")


class TalkCase(RunnerCase):
    def talk(self, goal, worker="agent", agent="claude", resume=None, reason="message", text=WORDS):
        body = {"step": "talk", "kind": "talk", "mode": "talk", "worker": worker, "agent": agent,
                "inputs": {"ticket": "X-1", "resume": resume, "reason": reason}, "attempt": 1}
        j = self.record("job.created", body, goal=goal).job
        if text is not None:
            self.queue(j, text)
        return j

    def queue(self, j, text=WORDS, sender="owner", key=None):
        return self.record("session.input.queued", {"job": j, "text": text, "from": sender}, job=j,
                           key=key or f"q:{j}:{text}")

    def session(self, j):
        return self.store.session_for_job(j)

    def t(self, j):
        s = self.session(j)
        return self.backend.find(s["terminal_name"]) if s else None


class TypingCase(TalkCase):
    """Typing a text of `fails` fails. A job is active or `done`, a run job or a talk job, its session at rest."""

    ONE = "The message may not have reached the agent; it was not typed again"
    ONE_OF_TWO = "1 of 2 messages may not have reached the agent; not typed again"

    def setUp(self):
        super().setUp()
        self.fails = {}             # text -> "lost" (never arrives) | "late" (arrives, then the call fails)
        self.kind = "timeout"
        self.tried = []
        real = self.backend.send

        def send(ref, text, only_if=None):
            self.tried.append(text)
            how = self.fails.get(text)
            if how == "late":
                real(ref, text, only_if)
            if how:
                raise BackendError("send failed", self.kind)
            return real(ref, text, only_if)
        self.backend.send = send

    def at_rest(self, j, turn, status="idle"):
        self.backend.set_status(self.t(j).name, status, turn=turn)

    def restart(self):
        self.runner = Runner(self.client, self.registry, {"fake": self.backend}, machine="m1",
                             state_dir=self.tmp, clock=self.clock, log=self.logs.append,
                             session_ids=SessionIds(codex_db=self.codex_db))
        self.clock.advance(2)
        self.runner.start()

    # --- the job ---------------------------------------------------------------------

    def fresh(self):
        """An active run job at rest before its first turn: Roci does not nudge it."""
        self.g, j, _ = self.started()
        self.at_rest(j, 0)
        return j

    def active_run(self):
        self.g, j, _ = self.started()
        self.at_rest(j, 1)
        return j

    def active_talk(self):
        self.g = self.goal()
        j = self.talk(self.g, resume={"agent": "claude", "id": CLAUDE_ID, "cwd": self.tmp}, text=None)
        self.runner.start()
        self.at_rest(j, 0)
        return j

    def done_run(self):
        g, j, _ = self.started()
        self.record("job.result", {"verdict": "ok", "summary": "delivered"}, job=j, key=f"{j}:result:1")
        return self.rest(g, j)

    def done_talk(self):
        g = self.goal()
        j = self.talk(g, resume={"agent": "claude", "id": CLAUDE_ID, "cwd": self.tmp}, text=None)
        self.runner.start()
        self.at_rest(j, 0)
        self.tick(61)
        return self.rest(g, j)

    def rest(self, g, j):
        """The job is done and its session at rest on turn 1."""
        self.at_rest(j, 1)
        self.tick(2)
        self.tick(2)
        self.before = self.store.get_job(j)
        self.assertEqual(self.before["state"], "done", self.logs[-3:])
        self.g = g
        return j

    def done(self, *fails):
        """The done job of this class; typing each `(text, how)` of `fails` fails."""
        self.fails = dict(fails)
        return self.make()

    # --- what goes wrong ---------------------------------------------------------------

    def stop_at(self, text, arrived=False):
        """The runner stops while it types `text`: before the words reach the terminal, or after."""
        send = self.backend.send

        def die(ref, words, only_if=None):
            if words != text:
                return send(ref, words, only_if)
            self.backend.send = send
            if arrived:
                send(ref, words, only_if)
            else:
                self.tried.append(words)
            raise Stopped
        self.backend.send = die

    def stopped(self, seconds=2):
        with self.assertRaises(Stopped):
            self.tick(seconds)

    def refuse(self, *types, answer_lost=False):
        """The core does not answer when one of `types` is stored; with `answer_lost` it did store it.
        Returns a function that ends this."""
        append = self.client.append

        def down(ev):
            if ev["type"] in types:
                if answer_lost:
                    append(ev)
                raise ClientError("no answer")
            return append(ev)
        self.client.append = down
        return lambda: setattr(self.client, "append", append)

    def core_down(self):
        """No call to the core is answered until the returned function is called."""
        self.assertNotIn("append", vars(self.client))
        names = [n for n in dir(type(self.client)) if not n.startswith("_") and callable(getattr(self.client, n))]

        def no(*a, **kw):
            raise ClientError("no answer")
        for n in names:
            setattr(self.client, n, no)
        return lambda: [delattr(self.client, n) for n in names]

    def down_tick(self, seconds):
        try:
            self.tick(seconds)
        except ClientError:         # `run_forever` logs it and goes on
            pass

    def wait(self):
        for _ in range(3):
            self.tick(61)

    # --- what is looked at -------------------------------------------------------------

    def seq(self, j, text):
        return next(e.seq for e in self.store.events(job=j, type="session.input.queued") if e.body["text"] == text)

    def seqs(self, type_):
        return [e.body["input_seq"] for e in self.store.events(type=type_)]

    def told(self):
        for _ in range(2):          # the same events again tell nothing new
            talk_apply.tell_unsure(self.store, self.registry, self.store.events(), self.clock())
        return [e["payload"]["text"].split("It was: ")[1]
                for e in self.store.list_effects(goal=self.g, kind="telegram.send")]

    def notes(self, j):
        return [e.key for e in self.store.events(job=j, type="job.progress")
                if "may not have reached" in e.body["text"] and not e.rejected]

    def nudged(self, j):
        return self.t(j).sent.count(NUDGE)

    def running(self, j):
        self.assertEqual(self.store.get_job(j)["state"], "running", self.logs[-3:])

    def ended_ok(self, j):
        job = self.store.get_job(j)
        self.assertEqual(job["state"], "done", self.logs[-3:])
        self.assertEqual(job["result"], {"verdict": "ok", "summary": "talk turn delivered"})

    def ends(self, j, *texts):
        """`texts` are told, once each; nothing was typed twice; the job is as it was."""
        self.assertEqual(self.told(), list(texts))
        self.assertEqual(self.seqs(UNCONFIRMED), [self.seq(j, t) for t in texts])
        self.assertEqual(self.runner._unsure, {}, "settled: not looked at again")
        for text in set(self.tried):
            self.assertEqual(self.tried.count(text), 1, "never typed again")
        job = self.store.get_job(j)
        self.assertEqual((job["state"], job["result"]), (self.before["state"], self.before["result"]))


class CoreCase(TypingCase):
    """The core steps beside the runner. The job can ask the owner a question."""

    tell_undelivered = False

    def setUp(self):
        super().setUp()
        self.new_core()
        self.core.step(self.clock())        # the first step with this version

    def new_core(self):
        self.core = Core(self.store, self.registry, strict=True, keep_sessions=False,
                         tell_undelivered=self.tell_undelivered)

    def ask(self, j, text="Which API?"):
        q = self.record("question.asked", {"text": text, "options": [
            {"id": "A", "label": "v1"}, {"id": "B", "label": "v2"}]}, job=j).question
        self.record("question.routed", {"to": "you"}, question=q)
        return q

    def tap(self, q, option="B"):
        self.record("you.tapped", {"ref": q, "option": option, "via": "telegram"})

    def manager(self, q):
        self.record("question.answered", {"answer": "v2", "by": "agent:manager", "source": "PRD.md"}, question=q)

    def close(self, j):
        """The terminal of the job is gone."""
        del self.backend.terminals[self.t(j).address]

    def passes(self, n=3):
        for _ in range(n):
            self.tick(61)
            self.core.step(self.clock())

    def messages(self):
        for _ in range(2):
            self.core.step(self.clock())
        return [e["payload"]["text"] for e in self.store.list_effects(kind="telegram.send")
                if "may not have reached" in e["payload"]["text"]]


class ClosingCase(CoreCase):
    """The job's session shows a card as a dialog. The card is answered in Roci, so the runner closes the dialog
    and queues a line for the agent."""

    tell_undelivered = True

    def setUp(self):
        super().setUp()
        self.install()

    def install(self):
        self.cards = Cards(self.registry.worker("agent"))
        self.runner.adapters["agent"] = self.cards

    def restart(self):
        super().restart()
        self.install()

    # --- how a line comes to be queued -------------------------------------------------

    def result(self, j, kind, verdict="failed"):
        """The job's result, and what its card waits on in Roci: a tap effect, or the workflow's question."""
        body = {"verdict": verdict, "summary": "one ticket"}
        if kind == "choice":
            body["choice"] = {"options": OPTS}
        self.record("job.result", body, job=j, actor="worker:agent")
        self.record("goal.state", {"state": "parked", "reason": "test"}, goal=self.g)   # no next step here
        if kind == "result":
            return self.record("effect.requested", {"kind": "linear.create", "policy": "tap"}, goal=self.g).body["effect"]
        q = self.record("question.asked", {"text": "Which option?", "options": OPTS}, goal=self.g,
                        key=f"{self.g}:choose:ask:2").question
        self.record("question.routed", {"to": "you"}, question=q)
        return q

    def dialog(self, j, kind):
        """The job's session shows the card as a dialog and is blocked on it."""
        card = result_card() if kind == "result" else {**result_card(), "kind": "choice", "key": f"{self.g}:choose:ask:"}
        self.clock.advance(1)
        self.cards.cards = [{**card, "since": self.clock()}]
        self.at_rest(j, 0, "blocked")
        self.tick(5)

    def answer(self, kind, ref):
        """The owner answers the card in Roci."""
        if kind == "result":
            self.record("you.tapped", {"ref": ref, "option": "send", "via": "telegram"})
            self.record("effect.sent", {"effect": ref, "result": {}}, goal=self.g)
        else:
            self.record("you.tapped", {"ref": ref, "option": "B", "via": "board"})

    def second(self, kind="result", closing=True):
        """The dialog is open in the second attempt, and the result of the first settles its card. The job is
        running, so it can be lost. With `closing` the runner has closed the dialog and queued the line."""
        self.g, j, _ = self.started()
        ref = self.result(j, kind)
        self.retry(j)
        self.dialog(j, kind)
        self.answer(kind, ref)
        if closing:
            self.tick(5)
            self.cards.cards = []
        return j

    def retry(self, j, attempt=2, lost=False):
        """The job is started again: a new session, with no dialog."""
        if lost:
            self.assertIsNone(self.record("job.lost", {"reason": "lease"}, job=j).rejected)
        self.record("goal.state", {"state": "open", "reason": "test"}, goal=self.g)
        self.assertIsNone(self.record("job.retry", {"attempt": attempt}, job=j).rejected)
        self.tick(5)
        self.record("goal.state", {"state": "parked", "reason": "test"}, goal=self.g)
        self.assertEqual(int(self.session(j)["attempt"]), attempt, self.logs[-3:])

    # --- what is looked at ----------------------------------------------------------------

    def lines(self):
        """Every try to type such a line, into any terminal."""
        return [t for t in self.tried if "Roci handles this result" in t or t.startswith("Roci: the card")]

    def keys(self):
        return [c for c in self.backend.calls if c[0] == "keys"]

    def typed_into(self, j):
        return [t for t in self.t(j).sent if "Roci handles this result" in t or t.startswith("Roci: the card")]
