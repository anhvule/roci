"""Pressing the owner's queued keys (`roci.keypress`): the runner's part.

`KeyPresses` is built once by `Runner` (`runner.presses`). Per pass: `load` reads new presses, `tend` presses
the waiting ones of one held job, `settle` follows up those that may not have arrived.

A press is made at most once. The runner first stores `session.keys.sent` (key `keys:<seq>:claim`; `by` names
this process) and presses only when the core confirms that this process holds it. Then one outcome follows
(key `keys:<seq>:outcome`): `session.keys.pressed`, or `session.keys.missed`, with `unsure` when the key may have
been pressed. A press that is not made gets `session.keys.missed` in place of the claim. When the core refuses the
claim nothing was pressed either; the refused event may keep the claim's key, so the miss is stored as the outcome.

It asks the runner through the callables it was given and holds no store."""

from __future__ import annotations

import uuid

from .. import ids
from ..backends.base import BackendError
from ..keypress import (ALLOWED_KEYS, MISSED, NOT_PRESSED, PRESSED, QUEUED, SENT, WAIT_S, claim_key, outcome_key,
                        same_screen)
from .client import ClientError
from .scrub import scrub

INTERRUPTS = ("esc", "ctrl-c")      # what also makes sense while the agent works


class KeyPresses:
    def __init__(self, *, now, client, emit, log, secrets, source, wait_s):
        self._now, self._client, self._emit, self._log = now, client, emit, log
        self._secrets, self._source, self._wait_s = secrets, source, wait_s
        self._by = uuid.uuid4().hex     # this process: another one on this machine may still be at work
        self._after = 0
        self._seeded = False
        self._waiting: dict = {}        # seq -> its event, not claimed yet
        self._unsure: dict = {}         # seq -> (its event, since when a sign is awaited)
        self._outcomes: dict = {}       # seq -> (job, type, body) the core has not taken yet
        self._new_dialog: set = set()   # jobs whose open dialog has no card yet
        self._watch: dict = {}          # job -> seq of the press whose dialog may be followed by another in the same
                                        # turn; None once that press was missed: looked at one last time
        self._last: dict = {}           # job -> seq of its newest claim: older presses saw an older screen

    # --- one pass --------------------------------------------------------------------

    def load(self) -> None:
        """New presses. At the first call also what an earlier process left without an outcome."""
        self._flush()
        new = self._client().events(type=QUEUED, after=self._after, all_pages=True)
        if not new:
            self._seeded = True
            return
        claims, over = {}, set()
        if not self._seeded:
            claims = {self._seq(e): e for e in self._client().events(type=SENT, all_pages=True) if not self._refused(e)}
            over = {self._seq(e) for t in (PRESSED, MISSED) for e in self._client().events(type=t, all_pages=True)
                    if not self._refused(e)}
            self._seeded = True
        for e in new:
            n = int(e.get("seq") or 0)
            self._after = max(self._after, n)
            claim = claims.get(n)
            if claim is not None:
                self._claimed(e["job"], claim)
            if n in over or self._refused(e) or (e.get("body") or {}).get("keys") not in ALLOWED_KEYS:
                continue
            if claim is None:
                self._waiting[n] = e
            elif claim.get("source") == self._source():
                self._unsure[n] = (e, self._now())
                self._watch[e["job"]] = n

    def tend(self, job: dict, s: dict, ref, info, backend) -> bool:
        """The presses of a held job whose session was just looked at. True when a key was pressed or may have
        been: what was seen of the terminal is then out of date."""
        jid = job["id"]
        if info.status != "blocked":
            self._watch.pop(jid, None)
        elif jid in self._watch:
            if self._no_card(job, ref, backend):
                del self._watch[jid]
                self._new_dialog.add(jid)
                for n in [n for n, (e, _) in self._unsure.items() if e["job"] == jid]:
                    self._arrived(n)
            elif self._watch[jid] is None:
                del self._watch[jid]
        for n in sorted(n for n, e in self._waiting.items() if e["job"] == jid):
            e = self._waiting[n]
            if self._too_old(e):
                continue
            why = self._why_not(job, s, n, e["body"], ref, info, backend)
            try:
                if why:
                    self._emit(MISSED, {"job": jid, "keys_seq": n, "reason": why}, job=jid, key=claim_key(n))
                    del self._waiting[n]
                    continue
                claim = self._emit(SENT, {"job": jid, "keys_seq": n, "session": s["id"], "by": self._by}, job=jid,
                                   key=claim_key(n))
            except ClientError as x:        # nothing was pressed: looked at again on the next pass
                self._log(f"{jid}: key press {n} waits, the core did not answer: {x}")
                return False
            del self._waiting[n]
            if self._refused(claim):
                self._outcomes[n] = (jid, MISSED, {"job": jid, "keys_seq": n, "reason": "the core refused it"})
                continue
            if (claim.get("body") or {}).get("by") != self._by:
                if claim.get("type") == SENT and claim.get("source") == self._source():
                    self._unsure[n] = (e, self._now())      # another process of this machine may have pressed it
                    self._watch[jid] = n
                continue
            self._claimed(jid, claim)
            for m in [m for m, (o, _) in self._unsure.items() if o["job"] == jid]:
                self._missed(m)             # what the agent does from here on says nothing about an earlier one
            self._press(jid, n, e, ref, info, backend)
            return True
        return False

    def new_dialog(self, jid: str) -> bool:
        """Whether the dialog that is open now needs a card: the runner did not see the agent at work between
        this dialog and the last one, so it looks like the same block. Asked once."""
        if jid not in self._new_dialog:
            return False
        self._new_dialog.discard(jid)
        return True

    def settle(self) -> None:
        """Presses that may not have arrived: a session that moved on since is a sign that they did; without
        one he is told after the wait. A press that waited too long is dropped, also one for a job that is not
        held here: the core gives up on it and tells him."""
        self._waiting = {n: e for n, e in self._waiting.items() if not self._too_old(e)}
        for n, (e, since) in list(self._unsure.items()):
            b = e["body"]
            s = next((s for s in self._client().all_sessions(e["job"]) if s["id"] == b.get("session")), None)
            if s and not s.get("closed") and (s.get("status"), s.get("turn") or 0) != (b.get("status"), b.get("turn")):
                self._arrived(n)
            elif ids.seconds_between(self._now(), since) >= self._wait_s():
                self._missed(n)
        self._flush()

    # --- parts -----------------------------------------------------------------------

    def _press(self, jid: str, n: int, e: dict, ref, info, backend) -> None:
        self._unsure[n] = (e, self._now())
        if info.status == "blocked":
            self._watch[jid] = n
        try:
            backend.keys(ref, list(ALLOWED_KEYS[e["body"]["keys"]]), only_if=info.status)
        except NotImplementedError:
            self._end(n, MISSED, reason="this terminal takes no keys from Roci")
        except BackendError as x:
            self._log(f"{jid}: pressing {e['body']['keys']} failed: {x}")
            if x.kind in NOT_PRESSED:
                self._end(n, MISSED, reason="the agent moved on just before" if x.kind == "status_mismatch"
                          else "its terminal could not be reached")
            else:
                self._unsure[n] = (e, self._now())      # the call may have taken long
        else:
            self._end(n, PRESSED)
        self._flush()

    def _why_not(self, job: dict, s: dict, n: int, b: dict, ref, info, backend) -> str | None:
        """Why the key may be meant for something else than what he saw, or None."""
        if self._last.get(job["id"], 0) > n:
            return "another key was pressed in between"
        if b.get("session") != s["id"]:
            return "the job has another session now"
        if not (info.exists and info.alive and info.agent) or (info.labels or {}).get("roci.job") != job["id"]:
            return "the agent is not running"
        if not getattr(backend, "rest_status", True):
            return "this terminal does not say what the agent waits for"
        if info.turn != b.get("turn"):
            return "the agent has moved on"
        card = b.get("question")
        if info.status == "working" and b.get("status") == "working" and not card and b["keys"] in INTERRUPTS:
            return None
        if info.status != "blocked":
            return "no dialog is open"
        if not card:
            return "Roci has no card for the dialog that is open"
        evs = self._client().events(goal=job["goal"], all_pages=True)
        asked = next((e for e in evs if e.get("type") == "question.asked" and e.get("question") == card), None)
        if asked is None or any(
                e["seq"] > asked["seq"] and e.get("type") == "session.status" and e.get("job") == job["id"]
                and (e.get("body") or {}).get("status") != "blocked" for e in evs):
            return "the dialog has changed"
        try:
            screen = scrub(backend.read(ref, 0), self._secrets())
        except BackendError:
            return "the screen could not be read"
        if same_screen(asked["body"].get("text"), screen):
            return None
        if self._no_card(job, ref, backend):
            self._new_dialog.add(job["id"])
        return "the dialog has changed"

    def _no_card(self, job: dict, ref, backend) -> bool:
        """The agent is blocked on a dialog that is not the one on the job's newest card."""
        cards = [q for q in self._client().events(goal=job["goal"], type="question.asked", all_pages=True)
                 if q.get("job") == job["id"] and "blocked" in ((q.get("body") or {}).get("tags") or [])]
        try:
            screen = scrub(backend.read(ref, 0), self._secrets())
        except BackendError:
            return False
        return bool(cards) and bool(screen.strip()) and not same_screen(cards[-1]["body"].get("text"), screen)

    def _too_old(self, e: dict) -> bool:
        return ids.seconds_between(self._now(), e["ts"]) >= WAIT_S

    @staticmethod
    def _seq(e: dict) -> int:
        return int((e.get("body") or {}).get("keys_seq") or 0)

    @staticmethod
    def _refused(e: dict) -> bool:
        return bool((e.get("body") or {}).get("_rejected"))

    def _claimed(self, jid: str, claim: dict) -> None:
        self._last[jid] = max(self._last.get(jid, 0), int(claim.get("seq") or 0))

    def _arrived(self, n: int) -> None:
        self._end(n, PRESSED, seen=True)

    def _missed(self, n: int) -> None:
        self._end(n, MISSED, unsure=True, reason="Roci could not confirm it")

    def _end(self, n: int, type_: str, **more) -> None:
        jid = self._unsure.pop(n)[0]["job"]
        if type_ == MISSED and self._watch.get(jid) == n:
            self._watch[jid] = None
        self._outcomes[n] = (jid, type_, {"job": jid, "keys_seq": n, **more})

    def _flush(self) -> None:
        """Outcomes for the core; what it does not take is kept for the next pass."""
        for n, (jid, type_, body) in list(self._outcomes.items()):
            try:
                self._emit(type_, body, job=jid, key=outcome_key(n))
            except ClientError as x:
                self._log(f"{jid}: the outcome of key press {n} is not stored yet: {x}")
                return
            del self._outcomes[n]
