"""Sleeping sessions on the runner's side (`roci.sleep` has the rules).

`SessionSleeper` closes the terminal of a session the core marked asleep (or cancels the sleep when
the agent turned busy or words wait for it), wakes an asleep waiting job once words are queued for it,
and rotates a session whose context window reached its worker's cap. The runner holds one as
`runner.sleeping` and calls it from its pass; starting the new terminal stays with the runner.

The event is stored first and the terminal changes after it: a core that does not take `session.slept` or
`session.woke` costs no terminal. What is left when the runner stops in between is read from the events:
a mark whose terminal still runs, or is gone, is carried out by `tend_sleep`; a wake whose terminal never
started (`waking`) is started again by `tend_asleep`, a few times and further and further apart; after that
(`gave_up`) the runner treats it as a session it cannot recover.
"""

from __future__ import annotations

from .. import ids, sleep as sleep_rules
from ..backends.base import BackendError, SessionRef
from ..once import Once
from . import recovery
from .client import ClientError

WAKE_LABEL = "roci.wake"    # on a terminal a wake started: it holds no queued words (an older runner sets none)
WAKE_WAIT_S = 30            # after a wake's first start that failed; doubled after each one that follows
WAKE_WAIT_MAX_S = 600


class SessionSleeper:
    """Sleep, wake and context rotation of the sessions on one machine.

    Every argument is a function that asks the runner when it is called. The first five return what the
    runner has at that moment (a pass sets its `now`; a client or context reader can be set on a running
    runner); the others call the runner's method of the same name, which its other code uses too.
    `would_type` is `pending` for a look only: the words it leaves out are not withdrawn."""

    def __init__(self, *, now, client, backends, machine, context_reader, emit, log, adapter, locate,
                 drop_live_row, pending, would_type, preflight_ok, resume, watching_stop):
        self._now, self._client, self._backends = now, client, backends
        self._machine, self._context_reader = machine, context_reader
        self.emit, self.log, self.adapter = emit, log, adapter
        self._locate, self._drop_live_row, self._pending = locate, drop_live_row, pending
        self._would_type = would_type
        self._preflight_ok, self._resume, self._watching_stop = preflight_ok, resume, watching_stop
        self._sleep_at: str | None = None   # when `tend_sleep` last ran
        self._slept_seq = 0                 # last `session.slept` handled (`tend_sleep`)
        self._slept_todo: dict = {}         # session id -> the `session.slept` event still to carry out
        self._slept_logged = Once()         # session id -> the lines `_log_once` wrote about this sleep
        self._ctx_checked: dict = {}        # session id -> (agent_session, turn, ts)
        self._ctx_waits = Once()            # job -> the session and agent session whose rotation waits, as logged
        self._refused = Once()              # job -> keys of the events whose refusal is logged
        self._start_fails: dict = {}        # key of a wake -> (its starts that failed, when the last one did)

    @property
    def now(self) -> str:
        return self._now()

    @property
    def client(self):
        return self._client()

    @property
    def backends(self) -> dict:
        return self._backends()

    @property
    def machine(self) -> str:
        return self._machine()

    @property
    def context_reader(self):
        return self._context_reader()

    SLEEP_EVERY_S = 15

    def asleep(self, s: dict, job: dict) -> bool:
        evs = self.client.events(goal=job["goal"], type=sleep_rules.SLEPT, all_pages=True) + \
            self.client.events(goal=job["goal"], type=sleep_rules.WOKE, all_pages=True)
        evs.sort(key=lambda e: int(e.get("seq") or 0))
        return s["id"] in sleep_rules.asleep_ids(evs)

    def crashed(self, s: dict, job: dict) -> bool:
        """Whether session `s` of an active job, whose terminal is gone, was at work when it went: its last stored
        status is not at rest, or words were typed into it after that status. Then it did not go to sleep, whatever
        its mark says. The session of a job that is over is never recovered, so it just closes."""
        if job.get("state") not in ("running", "waiting"):
            return False
        if s.get("status") not in recovery.AT_REST:
            return True
        sent = self._newest(job, s["id"], "session.input.sent")
        status = self._newest(job, s["id"], "session.status")
        return sent is not None and (status is None or int(sent["seq"]) > int(status["seq"]))

    def _log_once(self, sid: str, msg: str) -> None:
        """For what would come back every pass: each distinct line once per sleep of the session."""
        if self._slept_logged.first(sid, msg):
            self.log(msg)

    def jobs(self) -> set:
        """The jobs of the sleeps still to carry out."""
        return {(e.get("body") or {}).get("job") or e.get("job") for e in self._slept_todo.values()}

    def noted(self) -> tuple:
        """What is kept by job, for `Runner._forget_gone`."""
        return self._refused, self._ctx_waits

    def _taken(self, ev: dict, jid: str, key: str, what: str) -> bool:
        """Whether the core took this event of job `jid`; a refusal that comes back on every try is logged once."""
        why = (ev.get("body") or {}).get("_rejected")
        if why and self._refused.first(jid, key):
            self.log(f"{what} refused by the core, tried again later: {why}")
        return not why

    def tend_sleep(self) -> None:
        """Carry out the core's `session.slept` marks for terminals on this machine: close one that
        is still at rest with nothing to type (`session.closed`, reason `sleep`); cancel with
        `session.woke` when the agent turned busy or words wait for it, only such that would be typed into it
        (`would_type`: looking withdraws nothing). One whose terminal is gone already is closed even when
        words wait: they wake it like any sleeping session. When it went while the agent was
        at work (`crashed`), the mark is cancelled and the runner recovers it like any other crash. A session
        that goes wrong (its terminal cannot be read, say) stays as it is until a later pass, and the others
        go on. Only a core that does not answer (or answers 5xx) ends the pass: the others would wait too."""
        last = self._sleep_at
        if last is not None and ids.seconds_between(self.now, last) < self.SLEEP_EVERY_S:
            return
        self._sleep_at = self.now
        self._slept_logged.keep(self._slept_todo)
        for e in self.client.events(type=sleep_rules.SLEPT, after=self._slept_seq, all_pages=True):
            self._slept_seq = max(self._slept_seq, int(e.get("seq") or 0))
            b = e.get("body") or {}
            if not b.get("_rejected") and b.get("session"):
                self._slept_todo[b["session"]] = e
        for sid, e in list(self._slept_todo.items()):
            b = e.get("body") or {}
            jid = b.get("job") or e.get("job")
            name = sid                      # for the log, until the terminal's name is known
            try:
                job = self.client.get_job(jid) if jid else None
                rows = [r for r in (self.client.sessions(jid) if job else []) if r.get("id") == sid]
                s = rows[0] if rows else None
                name = (s or {}).get("terminal_name") or sid
                if job is None or s is None or s.get("closed"):
                    self._slept_todo.pop(sid, None)
                    continue
                if s.get("machine") not in (None, self.machine):
                    self._slept_todo.pop(sid, None)
                    continue
                if not self.asleep(s, job):
                    self._slept_todo.pop(sid, None)
                    continue
                backend = self.backends.get(s.get("backend"))
                if backend is None:
                    self._slept_todo.pop(sid, None)
                    continue
                ref, info = self._locate(backend, s, jid)
                busy = info.exists and info.alive and not recovery.at_rest(info.status, info.agent)
                pending = info.exists and bool(self._would_type(job))
                crashed = not info.exists and self.crashed(s, job)
                if busy or pending or crashed:
                    why = "the agent turned busy" if busy else "words wait for it" if pending \
                        else "its terminal went while the agent was at work"
                    key = f"{sid}:woke:cancel:{e.get('seq')}"
                    woke = self.emit(sleep_rules.WOKE, {"session": sid, "reason": f"sleep cancelled: {why}"},
                                     job=jid, key=key)
                    if self._taken(woke, jid, key, f"{jid}: cancelling the sleep of {name}"):
                        self._slept_todo.pop(sid, None)
                    continue
                if info.exists:
                    try:
                        backend.stop(ref)
                    except BackendError as err:
                        if err.kind != "not_found":
                            self._log_once(sid, f"{jid}: sleep stop {s.get('terminal_name')} failed: {err}")
                            continue
                    self._drop_live_row(backend.name, info.name, info.address)
                n = len([x for x in self.client.events(goal=job["goal"], type=sleep_rules.WOKE, all_pages=True)
                         if (x.get("body") or {}).get("session") == sid])
                key = f"{sid}:closed:sleep:{n}"
                closed = self.emit("session.closed", {"session": sid, "reason": "sleep"}, job=jid, key=key)
                if not self._taken(closed, jid, key, f"{jid}: closing {name} for its sleep"):
                    continue
                self._slept_todo.pop(sid, None)
                self._watching_stop(jid)
                self.log(f"{jid}: {s.get('terminal_name')} asleep after {int(b.get('after_min') or 0)} min at rest; "
                         f"terminal closed (wakes {b.get('wake') or 'fresh'})")
            except Exception as err:  # noqa: BLE001 — one bad session must not stop the others
                if isinstance(err, ClientError) and (err.code is None or err.code >= 500):
                    raise
                self._log_once(sid, f"{jid}: sleep of {name} failed, tried again later: {type(err).__name__}: {err}")

    def _newest(self, job, sid: str, type_: str) -> dict | None:
        """The session's newest event of this type that the core took."""
        evs = [e for e in self.client.events(goal=job["goal"], type=type_, all_pages=True)
               if (e.get("body") or {}).get("session") == sid and not e["body"].get("_rejected")]
        return max(evs, key=lambda e: int(e.get("seq") or 0), default=None)

    def waking(self, job, s) -> dict | None:
        """The `session.woke` that opened session `s` again while nothing is stored about its new terminal
        yet, else None: the start failed, or the runner stopped, or `session.resumed` was not stored. The
        first status of a terminal ends it (the row is no longer `starting`)."""
        if s.get("closed") or s.get("status") != "starting":
            return None
        woke = self._newest(job, s["id"], sleep_rules.WOKE)
        if woke is None or not woke["body"].get("reopen"):
            return None
        resumed = self._newest(job, s["id"], "session.resumed")
        return woke if resumed is None or int(resumed["seq"]) < int(woke["seq"]) else None

    def start_failed(self, key: str, what: str, error, at: str) -> None:
        """The terminal of the wake stored as `key` did not start. Logged for the first one only."""
        n = self._start_fails.get(key, (0, at))[0] + 1
        self._start_fails[key] = (n, at)
        if n == 1:
            self.log(f"{what} did not start for its wake, tried again later: {error}")

    def gave_up(self, woke: dict, max_resumes: int) -> bool:
        """Whether the wake and `max_resumes` more starts for it failed. Counted by this runner: one that
        restarted tries again."""
        return self._start_fails.get(woke.get("key"), (0, None))[0] > max_resumes

    def _start_waits(self, woke: dict) -> bool:
        n, at = self._start_fails.get(woke.get("key"), (0, None))
        return n > 0 and ids.seconds_between(self.now, at) < min(WAKE_WAIT_S * 2 ** (n - 1), WAKE_WAIT_MAX_S)

    @staticmethod
    def woken_terminal(s, info) -> bool:
        """Whether this is the terminal a wake started, not one from before the sleep (same address)."""
        return info.exists and (WAKE_LABEL in (info.labels or {}) or info.address != s.get("terminal_address"))

    def found_started(self, job, s, info, worker, woke: dict) -> bool:
        """The terminal of a wake runs although its `session.resumed` is not stored (the start timed out, the
        runner stopped, or the core did not answer): it is stored now, so the terminal is kept. The id of a
        fresh agent is not known; the one of the agent before the sleep would give its context for this one's."""
        body = {"session": s["id"], "how": "new_terminal", "status": "starting",
                "terminal_name": s.get("terminal_name"), "terminal_address": info.address}
        if (sleep_rules.config(worker) or {"wake": "fresh"})["wake"] == "fresh":
            body.update(how="fresh", agent_session=None)
        key = f"{woke.get('key')}:resumed"
        what = f"{job['id']}: the terminal {s.get('terminal_name')} of a wake"
        if not self._taken(self.emit("session.resumed", body, job=job["id"], key=key), job["id"], key, what):
            return False
        self.log(f"{what} was already started: kept")
        return True

    def tend_asleep(self, job, s, backend, worker, woke: dict | None = None) -> None:
        """An active (waiting) job whose session is asleep: nothing happens until words are queued
        for it; then the same session row opens again (`session.woke{reopen}`) and, once the core took that,
        a new terminal starts (`session.resumed`). `woke`: the row is open since that event but the terminal
        did not start (`waking`): only the start is tried again, once its wait is over. The queued words are
        never its first message: the runner types them at rest like any others (`Runner._type_input`), so
        `session.input.sent` is stored first and a start that fails or is repeated types nothing twice. The
        first message is the worker's resume command; words that begin with it bring it themselves, so for
        them it is empty."""
        pending = self._pending(job)
        if not pending or (woke is not None and self._start_waits(woke)):
            return
        if worker is None:
            return
        if not self._preflight_ok(worker, s.get("agent_host") or worker.host):
            return
        cfg = sleep_rules.config(worker) or {"wake": "fresh"}
        jid = job["id"]
        try:
            resume_text = self.adapter(worker).resume_text(job).strip()
        except Exception as e:  # noqa: BLE001 — a template the job lacks: no command, his words only
            self.log(f"{jid}: resume text: {type(e).__name__}: {e}")
            resume_text = ""
        item = pending[0]
        brings = bool(resume_text) and str(item.get("text") or "").startswith(resume_text)
        # a backend without a rest status types only once the worker reported something: never start it empty
        # an older runner gave these words to a terminal that is gone since: `typed_before` keeps them from being
        # typed, so the new agent gets the command
        gave = woke is not None and woke.get("key") == self._woke_key(s, item) \
            and woke["body"].get("typed") is not False
        first = "" if brings and not gave and getattr(backend, "rest_status", True) else resume_text
        s_open = dict(s, closed=None, status="starting")
        ref = SessionRef(backend.name, self.machine, s.get("terminal_name") or "", None)
        info = backend.info(ref)
        fresh = cfg["wake"] == "fresh"

        def _reopen() -> str | None:
            """The key of the stored wake, or None when the core does not take it."""
            if woke is not None:
                return woke.get("key") or self._woke_key(s, item)
            body = {"session": s["id"], "reopen": True, "reason": f"input {item['seq']} queued"}
            if brings and not older:
                body["typed"] = False       # tells it from an older runner's wake (`typed_before`)
            key = self._woke_key(s, item)
            ev = self.emit(sleep_rules.WOKE, body, job=jid, key=key)
            what = f"{jid}: waking {s.get('terminal_name')} for input {item['seq']}"
            return key if self._taken(ev, jid, key, what) else None

        # an older runner stopped after it started this terminal with the words as its first message: keep it
        # and only reopen the session. The address of before the sleep: a terminal that was never closed.
        labels = info.labels or {}
        older = brings and info.exists and labels.get("roci.job") == jid and WAKE_LABEL not in labels \
            and bool(s.get("terminal_address")) and info.address != s["terminal_address"]
        if older:
            self.log(f"{jid}: {s.get('terminal_name')} was already started for input {item['seq']}")
            _reopen()
            return

        ok = self._resume(recovery.Action(kind="new_terminal", reason="woke from sleep", fresh=fresh),
                          job, s_open, ref, info, backend, worker, first=first, before_emit=_reopen)
        if not ok:
            return
        self.log(f"{jid}: woke {s.get('terminal_name')} for input {item['seq']} ({'fresh' if fresh else 'by id'})")

    @staticmethod
    def _woke_key(s, item) -> str:
        return f"{s['id']}:woke:{item['seq']}"

    def typed_before(self, job, s, item, worker) -> bool:
        """An older runner woke session `s` with these words as the first message and stopped before it
        stored `session.input.sent`. That is stored now as it would have been, without `tracked`: they are
        never typed again and nobody is told. Only its `session.woke` has no `typed: false`."""
        if worker is None or not s:
            return False
        key = self._woke_key(s, item)
        woke = next((e for e in self.client.events(goal=job["goal"], type=sleep_rules.WOKE, all_pages=True)
                     if e.get("key") == key), None)
        body = (woke or {}).get("body") or {}
        if woke is None or body.get("typed") is False or body.get("_rejected"):
            return False
        try:
            resume_text = self.adapter(worker).resume_text(job).strip()
        except Exception as e:  # noqa: BLE001 — no command: the words were not the first message
            self.log(f"{job['id']}: resume text: {type(e).__name__}: {e}")
            return False
        if not resume_text or not str(item.get("text") or "").startswith(resume_text):
            return False
        self.emit("session.input.sent", {"job": job["id"], "input_seq": item["seq"], "turn": 0, "session": s["id"]},
                  job=job["id"], key=f"inbox:{item['seq']}:sent")
        self.log(f"{job['id']}: input {item['seq']} was typed by an older runner when it woke the session")
        return True

    CONTEXT_CHECK_S = 60

    def _rotation_waits(self, jid: str, s, msg: str) -> None:
        """Logged for the first try of this agent's rotation only."""
        if self._ctx_waits.changed(jid, (s["id"], s.get("agent_session"))):
            self.log(msg)

    def maybe_rotate_context(self, job, s, ref, info, backend, worker, pending) -> bool:
        """Close or rotate an at-rest session whose worker sets `[sleep] max_context_tokens` with
        `wake = "fresh"` once its context window reaches that cap. With pending words (or a running
        job), spawns a fresh session immediately; while waiting quietly on listed waits, puts the
        session to sleep so the next event wakes a fresh session. True: the terminal changed, or may have,
        and this pass of the job is over. A rotation that cannot go ahead (the runner is paused, the agent
        cannot start, the old terminal does not stop) is tried again at a later check; until then the job is
        tended as if it were under the cap, so its words go into the terminal that runs."""
        if worker is None:
            return False
        cfg = sleep_rules.config(worker)
        limit = (cfg or {}).get("max_context_tokens")
        if not cfg or cfg.get("wake") != "fresh" or not limit:
            return False
        if not (info.exists and info.alive and info.agent and recovery.at_rest(info.status, info.agent)):
            return False
        jid = job["id"]
        if job.get("state") == "waiting":
            on = (job.get("waiting_on") or {}).get("on") if isinstance(job.get("waiting_on"), dict) else None
            if on in sleep_rules.NEVER_WAIT_ON:
                return False
        else:
            on = None
        if self.client.questions(jid, state="open"):
            return False
        sid = s["id"]
        sig = (s.get("agent_session"), info.turn)
        prev = self._ctx_checked.get(sid)
        if prev is not None and prev[0] == sig and ids.seconds_between(self.now, prev[1]) < self.CONTEXT_CHECK_S:
            return False
        self._ctx_checked[sid] = (sig, self.now)
        try:
            tokens = self.context_reader(s.get("agent_host"), s.get("agent_session"), s.get("cwd") or "")
        except Exception as e:  # noqa: BLE001 — never break tending on a transcript read error
            self.log(f"{jid}: context read failed: {type(e).__name__}: {e}")
            return False
        if tokens is None or tokens < limit:
            return False
        if pending or job.get("state") == "running" or on not in cfg["while_waiting"]:
            if not self._preflight_ok(worker, s.get("agent_host") or worker.host):
                self._rotation_waits(jid, s, f"{jid}: context rotation of {s.get('terminal_name')} waits: the runner is "
                                             "paused or its agent cannot start now")
                return False
            ok = self._resume(recovery.Action(kind="new_terminal", reason="context_limit", fresh=True),
                              job, s, ref, info, backend, worker, count_resume=False, resume_reason="context_limit")
            if not ok:
                self._rotation_waits(jid, s, f"{jid}: context rotation of {s.get('terminal_name')} did not complete")
                return True
            self._ctx_checked.pop(sid, None)
            self.emit("job.progress", {
                "text": f"Rotated {s.get('terminal_name')} to a fresh session "
                        f"(context {tokens // 1000}k >= {limit // 1000}k tokens)."},
                job=jid, key=f"{sid}:ctx:rotate:{s.get('agent_session') or info.turn}")
            self.log(f"{jid}: rotated {s.get('terminal_name')} to fresh session (context {tokens} >= {limit})")
            return True
        wakes = len([x for x in self.client.events(goal=job["goal"], type=sleep_rules.WOKE, all_pages=True)
                     if (x.get("body") or {}).get("session") == sid])
        key = f"{sid}:slept:{wakes}"
        slept = self.emit(sleep_rules.SLEPT,
                          {"session": sid, "job": jid, "wake": "fresh", "after_min": cfg["after_min"],
                           "reason": "context_limit", "context_tokens": tokens},
                          job=jid, key=key)
        if not self._taken(slept, jid, key, f"{jid}: context sleep of {s.get('terminal_name')}"):
            return False
        self._ctx_checked.pop(sid, None)
        # from here on `tend_sleep` closes it too, should this not get to the end
        try:
            backend.stop(ref)
        except BackendError as e:
            if e.kind != "not_found":
                self.log(f"{jid}: context sleep stop {s.get('terminal_name')} failed: {e}")
                return False
        self._drop_live_row(backend.name, info.name, info.address)
        self.emit("session.closed", {"session": sid, "reason": "context_limit"}, job=jid,
                  key=f"{sid}:closed:sleep:{wakes}")
        self.emit("job.progress", {
            "text": f"Closed {s.get('terminal_name')} at rest "
                    f"(context {tokens // 1000}k >= {limit // 1000}k tokens); next event wakes a fresh session."},
            job=jid, key=f"{sid}:ctx:sleep:{wakes}")
        self._watching_stop(jid)
        self.log(f"{jid}: closed {s.get('terminal_name')} at context {tokens} >= {limit} (wakes fresh)")
        return True
