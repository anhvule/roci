"""The delivery of queued input (the owner's words, answers, workflow input) into a job's session, and what became
of it.

`InputDelivery` types one input at most once and follows it until its outcome is stored: typed, queued again, or
unsure and then settled. The runner holds one as `runner.delivery` and calls it from its pass; which input is next
and whether it may be typed now stay with the runner (`Runner._pending`, `Runner._next_input`). The rules without
state come first: `open_inputs` and `unsure_inputs` read from the stored events what became of a job's inputs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Protocol

from .. import ids
from ..backends.base import BackendError
from ..model import JOB_ACTIVE
from ..talk import TALK
from . import recovery
from .client import ClientError

NO_OUTCOME = "the runner stopped or the core did not answer"    # why typed input has no stored outcome
# the fold's own `by` for a tap (§ 4 `you.tapped`), beside the configured owner actor
TAP_BY = "you"
# keys of input whose typing failed: `unsure` is the note that it may have arrived (`InputDelivery._note_unsure`),
# `again` queues what certainly was not typed once more (`InputDelivery.type_input`, `_queue_untyped`)
_NOTED = re.compile(r"inbox:(\d+):(unsure|again)")
QUEUED = "session.input.queued"
SENT = "session.input.sent"                 # stored before the typing; `tracked`: its outcome is stored too;
#                                             `nudged`: into an active run job, true while a nudge is unanswered
TYPED = "session.input.typed"               # the typing worked, or (`seen`) the agent was seen to act on it
UNSURE = "session.input.unsure"             # typing into a run job or a done job failed: it may have arrived
UNCONFIRMED = "session.input.unconfirmed"   # and no sign came that it did: the core tells the owner


def _mine(events, jid: str) -> list:
    return [e for e in events if e.get("job") == jid and not (e.get("body") or {}).get("_rejected")]


def open_inputs(events, jid: str) -> set:
    """The seqs of job `jid`'s inputs with no stored outcome: the runner stopped before it knew whether
    typing them worked, or the core did not take what it stored. Only a `session.input.sent` marked
    `tracked` promises an outcome; one without (an older runner's) is never open. One with `nudged` (an
    active run job's) promises more than the note: `session.input.unsure`. Pure."""
    sent, known, followed = set(), set(), set()
    for e in _mine(events, jid):
        t, b = e.get("type"), e.get("body") or {}
        m = _NOTED.fullmatch(str(e.get("key") or ""))
        if t == SENT and b.get("tracked") is True:
            sent.add(b.get("input_seq"))
            if "nudged" in b:
                followed.add(b.get("input_seq"))
        elif m and m[2] == "unsure" and int(m[1]) in followed:
            pass
        elif m:
            known.add(int(m[1]))
        elif t in (TYPED, UNSURE):
            known.add(b.get("input_seq"))
        elif t == "job.result":
            known.update(b.get("unsure_inputs") or ())
    return sent - known


def unsure_inputs(events, jid: str) -> tuple:
    """`(unsure, typed, since)` of job `jid`, from its goal's events in order: the seqs of the inputs
    that may not have reached the agent (typing them failed: the `:unsure` note of an active job, the
    `session.input.unsure` event of a run or done one; or it has no stored outcome: `open_inputs`), how many
    inputs were typed or tried, and when the last one failed while it is the last one, else None.

    An unsure input counts as arrived once the agent is seen busy or on a later turn. That says
    something about it only while nothing else could be the cause: no input typed before it is still
    unanswered (a nudge neither: `nudged`), none was typed after it, and its terminal was not started
    again. Read from the stored events, so a runner restart loses nothing. Pure."""
    mine = _mine(events, jid)
    unknown = open_inputs(mine, jid)
    noted: dict = {"unsure": {}, "again": {}}
    for e in mine:
        m = _NOTED.fullmatch(str(e.get("key") or ""))
        if m:
            noted[m[2]][int(m[1])] = e.get("ts")
        elif e.get("type") == UNSURE:
            noted["unsure"][(e.get("body") or {}).get("input_seq")] = e.get("ts")
        elif e.get("type") == SENT and (e.get("body") or {}).get("input_seq") in unknown:
            noted["unsure"][e["body"]["input_seq"]] = e.get("ts")
    unsure, typed = [], 0
    last, alone = None, False       # the last input while it is unsure; whether a sign is about it
    waits, turn = False, 0          # an input is not answered yet; the turn it was typed on
    for e in mine:
        t, b = e.get("type"), e.get("body") or {}
        if t == SENT:
            seq = b.get("input_seq")
            if seq in noted["again"]:
                continue            # not typed: queued again under a new seq
            typed += 1
            last, alone = (seq, not waits and b.get("nudged") is not True) if seq in noted["unsure"] else (None, False)
            if last is not None:
                unsure.append(seq)
            waits, turn = True, int(b.get("turn") or 0)
        elif t in ("session.started", "session.resumed"):
            waits, alone = False, False
        elif t == "session.status" and waits:
            if b.get("status") in ("working", "blocked") or \
                    (b.get("status") != "gone" and int(b.get("turn") or 0) > turn):
                waits = False
                if last is not None and alone:
                    unsure.remove(last)
                    last = None
    return unsure, typed, noted["unsure"][last] if last is not None else None


def rest_guard(backend, ref, info) -> str | None:
    """The `only_if` for a send into an agent at rest: `idle`, `""` (none), or None when it
    is not at rest. `hc send --if` knows only `idle` and `working`, so for `done` (Claude
    after a turn) the guard is a fresh look before the send. The gap is that one hc call, and for queued
    input also storing its `session.input.sent` (`InputDelivery.type_input`)."""
    if info.status == "idle":
        return "idle"
    now = backend.info(ref)
    if now.alive and now.status == "idle" and now.agent:
        return "idle"
    if now.alive and recovery.at_rest(now.status, now.agent):
        return ""
    return None


@dataclass
class Input:
    """One input that is followed."""

    job: str
    goal: str
    since: str | None = None        # when the wait for a sign of it, or for a retry of its job, began
    error: str | None = None        # why typing it failed, when that is known
    again: dict | None = None       # the body that queues it again: it was never typed


@dataclass
class Outcome:
    """The event of an outcome that the core did not take yet: the arguments of `emit`."""

    type: str
    body: dict
    kw: dict


@dataclass
class Untold:
    """The words of a job that will not be typed, until their owner is told."""

    why: str
    seqs: list | None = None        # None: the words still in its inbox once the job is over
    over: tuple | None = None       # (attempt, since when it is over)


class Host(Protocol):
    """What `InputDelivery` uses of the runner. It asks at each use, so what is set on a running runner counts
    at once."""

    now: str                        # the time of this pass
    client: Any
    source: str                     # of the events this runner stores
    owner_actor: str
    resume_wait_s: int              # the start grace
    log: Any

    def clock(self) -> str: ...

    def emit(self, type_: str, body: dict, *, job=None, key=None) -> dict: ...


class InputDelivery:
    """The input typed into the sessions of one machine. The stores are by input seq, `untold` by job."""

    def __init__(self, host: Host):
        self.host = host
        self.open: dict[int, Input] = {}        # typed or tried, no outcome stored
        self.open_seeded = False                # what an earlier runner left was read (`seed_open`, `_seed_unsure`)
        self.unsure: dict[int, Input] = {}      # stored as unsure, may be lost
        self.untyped: dict[int, Input] = {}     # `sent` was not answered, so this runner never typed it
        self.outbox: dict[int, Outcome] = {}
        self.no_sign: set[int] = set()          # not settled before a nudge: the agent's turn is no sign
        # job whose wake did not start, or a done one whose words cannot be typed (`give_up`)
        self.untold: dict[str, Untold] = {}

    # --- what the pass calls ---------------------------------------------------------

    def type_input(self, job, backend, ref, info, item, session: dict | None = None, *, nudged: bool = False) -> bool:
        """Type one queued input at most once: `session.input.sent` is stored before the text is
        typed, and nothing is typed when storing it fails (§ 12). Then the core may still have stored it: such
        words are queued again (`_queue_untyped`). `nudged`: a nudge on this turn is not answered yet."""
        jid, seq = job["id"], item["seq"]
        guard = None
        if getattr(backend, "rest_status", True):
            guard = rest_guard(backend, ref, info)
            if guard is None:
                self.log(f"{jid}: input {seq} waits: the agent is no longer at rest")
                return False
        try:
            body = {"job": jid, "input_seq": seq, "turn": info.turn}
            if session and session.get("id"):
                body["session"] = session["id"]     # typed input counts per session (talk.unused_fresh)
            if job.get("state") in JOB_ACTIVE and job.get("mode") != TALK and item.get("text"):
                body["nudged"] = nudged     # a lost one is followed up, not only noted
            # `tracked`: an outcome follows, so a stop before it can be told from a success
            ev = self.emit(SENT, {**body, "tracked": True}, job=jid, key=f"inbox:{seq}:sent")
        except Exception as e:  # noqa: BLE001 — not recorded means not typed
            self.log(f"{jid}: input {seq} not typed: recording it failed: {type(e).__name__}: {e}")
            self.untyped.setdefault(seq, Input(jid, job["goal"], again=self._again(job, item)))
            self._queue_untyped()
            return False
        self.open.pop(seq, None)
        self.untyped.pop(seq, None)
        if (ev.get("body") or {}).get("_rejected"):
            self.log(f"{jid}: input {seq} not typed: {ev['body']['_rejected']}")
            return False
        try:
            backend.send(ref, item["text"], only_if=guard or None)
        except BackendError as e:
            self.log(f"{jid}: input {seq} recorded as sent but not typed: {e}")
            if e.kind == "status_mismatch":
                # the check refused it, so nothing reached the terminal: queue it again
                self._outcome(seq, QUEUED, self._again(job, item), job=jid, key=f"inbox:{seq}:again")
            else:
                # at most once: it is not typed again, but the board says it may be lost
                self._failed_typing(job, seq, body, e.kind or "error")
            return False
        except Exception as e:  # noqa: BLE001 — no backend should raise it, and it may have arrived
            self.log(f"{jid}: input {seq} recorded as sent but not typed: {type(e).__name__}: {e}")
            self._failed_typing(job, seq, body, type(e).__name__)
            return False
        self._outcome(seq, TYPED, {"job": jid, "input_seq": seq}, job=jid, key=f"inbox:{seq}:typed")
        return True

    def held_back(self, jid: str, pending: list) -> bool:
        """Whether input of job `jid` that was not typed still has to be queued again: what waits behind it is
        not typed first, and the job is neither nudged nor ended."""
        here = {i["seq"] for i in pending}
        return any(item.job == jid and seq not in here for seq, item in self.untyped.items()) or \
            any(o.type == QUEUED and o.kw.get("job") == jid for o in self.outbox.values())

    def unsure_of(self, job) -> tuple:
        """What of a job's input may not have arrived (`unsure_inputs`)."""
        return unsure_inputs(self.client.events(goal=job["goal"], all_pages=True), job["id"])

    def store_outcomes(self) -> None:
        """Before anything is typed in a pass: queue untyped input again, store the outcomes the core did not
        take, and after a restart find this machine's inputs that have none, or that are unsure and not settled."""
        self._queue_untyped()
        self._tell_untold()
        try:
            for seq, o in sorted(self.outbox.items()):
                self.emit(o.type, o.body, **o.kw)
                del self.outbox[seq]
            if not self.open_seeded:
                self.seed_open()
                self._seed_unsure()
                self.open_seeded = True
        except Exception as e:  # noqa: BLE001 — the rest of the pass goes on
            self.log(f"what typed input came to is not stored or read, again next tick: {type(e).__name__}: {e}")

    def settle(self, skip=()) -> None:
        """Look at each input that is open or unsure, but those of the jobs in `skip`, whose session's status of
        this pass is not stored."""
        self._settle_open(skip=skip)
        self._settle_unsure(skip=skip)

    def followed(self) -> set:
        """The jobs whose input `settle` would look at."""
        return {item.job for d in (self.open, self.unsure) for item in d.values()}

    def last_look(self, jid: str) -> set:
        """Settle the job's input now: Roci is about to nudge the agent. Returns the seqs the core did not take."""
        self._settle_open(only=jid, last_look=True)
        self._settle_unsure(only=jid, last_look=True)
        return {seq for d in (self.open, self.unsure) for seq, item in d.items() if item.job == jid}

    def mark_no_sign(self, left: set) -> None:
        """The nudge was typed, or may have been: what the agent does now says nothing about `left` (`last_look`)."""
        self.no_sign |= left

    def not_woken(self, jid: str) -> None:
        """The job's session could not be woken for its words: they are told if the job ends so (`_tell_untold`)."""
        self.untold.setdefault(jid, Untold("its session could not be woken"))

    def woken(self, jid: str) -> None:
        self.untold.pop(jid, None)

    def give_up(self, jid: str, seqs: list, why: str) -> None:
        """These words will not be typed: they are withdrawn and the owner is told."""
        self.untold[jid] = Untold(why, seqs)
        self._tell_untold()

    # --- asked of the runner ---------------------------------------------------------

    @property
    def now(self) -> str:
        return self.host.now

    @property
    def client(self):
        return self.host.client

    @property
    def source(self) -> str:
        return self.host.source

    @property
    def owner_actor(self) -> str:
        return self.host.owner_actor

    @property
    def resume_wait_s(self) -> int:
        return self.host.resume_wait_s

    def clock(self) -> str:
        return self.host.clock()

    def log(self, msg: str) -> None:
        self.host.log(msg)

    def emit(self, type_: str, body: dict, **kw) -> dict:
        return self.host.emit(type_, body, **kw)

    # --- what became of it -----------------------------------------------------------

    @staticmethod
    def _again(job, item) -> dict:
        """The body that queues an input which certainly was not typed again: as it was, in its old place."""
        return {**(item.get("body") or {}), "job": job["id"], "text": item["text"],
                "from": item.get("sender") or "runner", "order": item.get("order") or item["seq"]}

    def _outcome(self, seq: int, type_: str, body: dict, **kw) -> None:
        """Store what typing input `seq` came to. What the core does not take is stored on a later
        pass (`store_outcomes`); a runner that stops before that finds the input open again."""
        try:
            self.emit(type_, body, **kw)
        except Exception as e:  # noqa: BLE001 — the words are typed or refused either way
            self.log(f"{kw.get('job')}: what typing input {seq} came to is not stored, again next tick: "
                     f"{type(e).__name__}: {e}")
            self.outbox[seq] = Outcome(type_, body, kw)

    def _failed_typing(self, job, seq: int, sent: dict, error: str) -> None:
        """`_note_unsure`; when the core does not take it, the input stays open (`_settle_open`)."""
        try:
            self._note_unsure(job, seq, sent, error)
        except Exception as e:  # noqa: BLE001 — the failure is kept, whatever the core said
            self.log(f"{job['id']}: that typing input {seq} failed is not stored, again next tick: "
                     f"{type(e).__name__}: {e}")
            self.open[seq] = Input(job["id"], job["goal"], error=error)

    def _queue_untyped(self) -> None:
        """Input this runner did not type because the core did not answer when it stored
        `session.input.sent`. When the core did store it, it cannot be taken back, so the input is queued again
        (`inbox:<seq>:again`; the key makes a second try harmless) and typed once. When it did not, the input
        still waits in the inbox and is typed as usual; it is looked at until then, because the core may store
        it late. A runner that stops first cannot know that nothing was typed (`seed_open`)."""
        for seq, item in sorted(self.untyped.items()):
            jid = item.job
            try:
                # the inbox is read first, so a `sent` the core stores in between is seen in the events
                if any(i["seq"] == seq for i in self.client.inbox(jid)):
                    continue
                sent = next((e for e in self.client.events(goal=item.goal, type=SENT, all_pages=True)
                             if e["body"].get("input_seq") == seq and not e["body"].get("_rejected")), None)
                job = self.client.get_job(jid)
                if sent is None or sent.get("source") != self.source or job is None:
                    pass                    # withdrawn, or another machine's runner has it
                elif not self._told_when_over(job, item.again):
                    self.emit(QUEUED, item.again, job=jid, key=f"inbox:{seq}:again")
                else:
                    item.since = item.since or self.now
                    if ids.seconds_between(self.now, item.since) < self.resume_wait_s:
                        continue            # the job may be retried at once: then they are typed
                    self.no_sign.add(seq)   # nothing the agent did is about them
                    self.open[seq] = Input(jid, item.goal, item.since, "the core did not answer")
            except Exception as e:  # noqa: BLE001 — kept, and nothing else is typed into its job until then
                self.log(f"{jid}: untyped input {seq} is not queued again, again next tick: {type(e).__name__}: {e}")
                continue
            del self.untyped[seq]

    def _tell_untold(self) -> None:
        """The owner's own words to a job that is cancelled, failed or lost while its session could not be
        woken for them. They were never typed: unless the job is retried within the start grace they are
        withdrawn, so a later retry does not type them, and the core tells him (`session.input.unconfirmed`).
        The same, at once, for the words `give_up` names."""
        for jid, item in sorted(self.untold.items()):
            try:
                if item.seqs is None:
                    job = self.client.get_job(jid)
                    if job is None or job.get("state") == "done":
                        del self.untold[jid]
                        continue
                    if job.get("state") in JOB_ACTIVE:
                        continue
                    if item.over is None or item.over[0] != job.get("attempt"):
                        item.over = (job.get("attempt"), self.now)   # a retry that ended too waits again
                    if ids.seconds_between(self.now, item.over[1]) < self.resume_wait_s:
                        continue
                    item.seqs = [i["seq"] for i in self.client.inbox(jid)
                                 if self._told_when_over(job, {"from": i.get("sender")})]
                for seq in item.seqs:
                    ev = self.emit("session.input.withdrawn", {
                        "job": jid, "input_seq": seq, "reason": f"not delivered: {item.why}"},
                        job=jid, key=f"inbox:{seq}:withdrawn")
                    if not (ev.get("body") or {}).get("_rejected"):
                        self.emit(UNCONFIRMED, {"job": jid, "input_seq": seq}, job=jid, key=f"inbox:{seq}:unconfirmed")
            except Exception as e:  # noqa: BLE001 — kept, and the rest of the pass goes on
                self.log(f"{jid}: that its words were not typed is not stored, again next tick: "
                         f"{type(e).__name__}: {e}")
                continue
            del self.untold[jid]

    def _told_when_over(self, job, body: dict) -> bool:
        """Untyped input of a job that is cancelled, failed or lost, which is followed up like one that may be
        lost instead of being queued again. That is the owner's own words, because nobody would tell him about
        them in the inbox of such a job; a failed or lost talk job is the other way round (`rehome` tells him
        about everything in it, as his words). His answers are told from the inbox (`undelivered`)."""
        sender = str(body.get("from") or "")
        if job.get("state") in JOB_ACTIVE or job.get("state") == "done" or sender.startswith("answer:"):
            return False
        return (sender in (self.owner_actor, TAP_BY)) != (job.get("mode") == TALK and job["state"] != "cancelled")

    def seed_open(self) -> None:
        """After a restart: this machine's tracked inputs with no outcome (`open_inputs`)."""
        typed = {(e.get("body") or {}).get("input_seq") for e in self.client.events(type=TYPED, all_pages=True)}
        for e in self.client.events(type=SENT, all_pages=True):
            b = e.get("body") or {}
            if b.get("tracked") is True and e.get("source") == self.source and not b.get("_rejected") \
                    and b.get("input_seq") not in typed and b.get("input_seq") not in self.untyped:
                self.open.setdefault(b["input_seq"], Input(e.get("job"), e.get("goal")))

    def _seed_unsure(self) -> None:
        """After a restart: this machine's unsure inputs with no outcome stored wait again."""
        over = {(e.get("body") or {}).get("input_seq") for e in self.client.events(type=UNCONFIRMED, all_pages=True)}
        for e in self.client.events(type=UNSURE, all_pages=True):
            seq = (e.get("body") or {}).get("input_seq")
            if e.get("source") == self.source and isinstance(seq, int) and seq not in over:
                self.unsure.setdefault(seq, Input(e.get("job"), e.get("goal"), self.now))

    def _settle_open(self, only: str | None = None, last_look: bool = False, skip=()) -> None:
        """Each input with no stored outcome gets one. The agent was seen to act on it
        (`unsure_inputs`): `session.input.typed {seen}`. Else, on a job that is over:
        `session.input.unsure`, which `_settle_unsure` follows up. On an active run job what a known failure
        gets (`_note_unsure`), once the start grace has passed since the core could be asked, or now with
        `last_look` (Roci is about to nudge the agent, so the agent's next turn is no sign); that was the
        wait, so `_settle_unsure` does not wait again. An active talk job settles it when it ends
        (`TalkJobs._end`)."""
        for seq, item in sorted(self.open.items()):
            jid = item.job
            if (only is not None and jid != only) or jid in skip:
                continue
            try:
                job = self.client.get_job(jid)
                evs = self.client.events(goal=item.goal, all_pages=True)
                item.since = item.since or self.now
                waited = last_look or ids.seconds_between(self.now, item.since) >= self.resume_wait_s
                sent = next((e for e in evs if e.get("type") == SENT and e.get("job") == jid
                             and (e.get("body") or {}).get("input_seq") == seq), None)
                if job is None or (sent is not None and seq not in open_inputs(evs, jid)):
                    # nothing to follow up, or its outcome is stored; the core may have stored
                    # `session.input.unsure` and only its answer was lost
                    if sent is not None and self._stored(evs, UNSURE, seq) \
                            and not self._stored(evs, UNCONFIRMED, seq):
                        self.unsure.setdefault(seq, Input(jid, item.goal, item.since))
                elif sent is None:
                    if not waited:
                        continue            # the core may still be storing it
                elif seq not in self.no_sign and seq not in unsure_inputs(evs, jid)[0]:
                    self.emit(TYPED, {"job": jid, "input_seq": seq, "seen": True}, job=jid, key=f"inbox:{seq}:typed")
                elif job.get("state") in JOB_ACTIVE and (job.get("mode") == TALK or not waited):
                    continue
                else:
                    body = {k: v for k, v in sent["body"].items() if k != "tracked"}
                    self._note_unsure(job, seq, body, item.error or NO_OUTCOME, item.since)
            except ClientError as e:
                self.log(f"{jid}: what typing input {seq} came to is not settled, again next tick: {e}")
                continue
            del self.open[seq]
            if seq not in self.unsure:
                self.no_sign.discard(seq)

    @staticmethod
    def _stored(evs, type_: str, seq: int) -> bool:
        return any(e.get("type") == type_ and (e.get("body") or {}).get("input_seq") == seq for e in evs)

    def _note_unsure(self, job, seq: int, sent: dict, error: str, since: str | None = None) -> None:
        """Typing input `seq` failed and it may have arrived: a progress note on an active job. On an active
        run job (`nudged` in `sent`), and on a job that is over and takes no note (it may also have ended
        during the typing), `session.input.unsure`, which `_settle_unsure` follows up. `since`: when the
        wait for a sign began on an active job, else now."""
        jid = job["id"]
        followed = "nudged" in sent
        sent = {k: v for k, v in sent.items() if k != "nudged"}
        if job.get("state") in JOB_ACTIVE:
            ev = self.emit("job.progress", {"text": f"Queued input {seq} may not have reached the "
                                                    f"agent: typing it failed ({error})."},
                           job=jid, key=f"inbox:{seq}:unsure")
            if not followed and not (ev.get("body") or {}).get("_rejected"):
                return
        else:
            since = None
        self.emit(UNSURE, {**sent, "error": error}, job=jid, key=f"inbox:{seq}:unsure:done")
        # the clock, not this pass's time: the failed call itself can take longer than the wait
        self.unsure[seq] = Input(jid, job["goal"], since or self.clock())

    def _settle_unsure(self, only: str | None = None, last_look: bool = False, skip=()) -> None:
        """Each input stored as unsure, once the start grace has passed since, or now with `last_look` (as
        in `_settle_open`): `session.input.unconfirmed` unless the agent was seen to act on it
        (`unsure_inputs`). The core tells the owner about his own."""
        for seq, item in sorted(self.unsure.items()):
            jid = item.job
            if (only is not None and jid != only) or jid in skip:
                continue
            if not last_look and ids.seconds_between(self.now, item.since) < self.resume_wait_s:
                continue
            try:
                if seq in self.no_sign or \
                        seq in unsure_inputs(self.client.events(goal=item.goal, all_pages=True), jid)[0]:
                    self.emit(UNCONFIRMED, {"job": jid, "input_seq": seq}, job=jid, key=f"inbox:{seq}:unconfirmed")
            except ClientError as e:
                self.log(f"{jid}: whether input {seq} arrived is not settled, again next tick: {e}")
                continue
            del self.unsure[seq]
            self.no_sign.discard(seq)
