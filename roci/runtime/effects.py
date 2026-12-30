"""The effect worker (CONTRACTS § 10): sends `pending` effects, waits on `waiting_tap` ones.

Policy is decided when the effect is requested (`roci.engine.apply`): `auto` effects start
`pending`, `tap` effects start `waiting_tap` and become `pending` only through a `you.tapped` /
`effect.approved` with `via` `telegram` or `board` (the fold refuses `cli`). The worker checks
that approval again before it sends a tap effect.

For each pending effect:

- its kind is not in `[effects] live` -> `effect.sent{dry_run: true}` with what it would have
  done (`describe()`); `send()` is never called.
- live -> `send(payload, ctx)`; `ctx.effect` is the effect row, whose `key` is stable across
  retries and can serve as an idempotency key. `EffectError(retryable=…)` or any other error
  -> `effect.failed{attempt, retryable, result?}`; the fold puts a retryable failure back to `pending`
  for attempts 1-3 and marks the 4th `failed`. Retries wait `RETRY_S[attempt - 1]` seconds.
- a live kind with no implementation fails at once, not retryable.
- `/pause all`, or a pause of its pack or goal, holds it `pending` until resumed.

`describe(effect)` gives `{target, draft}` and optional `preview` and `solution` text for a tap message
(Telegram, the board) and caches it in kv `effect:describe:<E>`. Implementations come from the pack's `[[effect]] class`, or are
registered by a service (`register_effect("telegram.send", impl)`) for the built-in kinds. Optional
`reconcile(payload, ctx)` may return a confirmed receipt for a failed live effect. It must be
read-only and never repeat the external action.
"""

from __future__ import annotations

import json
import logging
import threading

from .. import ids
from ..model import GOAL_ACTIVE, PICK_VIA, TAP_VIA, Event


class EffectError(Exception):
    """Raised by `Effect.send`. `retryable` says whether trying again may help; `result` what the effect
    had done before it failed, which a workflow then finds in the effect's result."""

    def __init__(self, message: str = "", retryable: bool = False, result: dict | None = None):
        super().__init__(message)
        self.retryable, self.result = retryable, result


RETRY_S = (15, 60, 240)
DESCRIBE_KV = "effect:describe:"
RECONCILED_KV = "effect:reconcile_done:"
RECONCILE_MAX_AGE_S = 24 * 3600


def retry_ready(effect: dict, now: str, retry_s=RETRY_S) -> bool:
    """A pending effect that failed before waits before its next attempt. Pure."""
    n = effect.get("attempts") or 0
    if n <= 0:
        return True
    wait = retry_s[min(n, len(retry_s)) - 1]
    return ids.seconds_between(now, effect.get("updated") or now) >= wait


def fallback_describe(effect: dict) -> dict:
    payload = effect.get("payload") or {}
    return {"target": effect.get("kind") or "?",
            "draft": json.dumps(payload, sort_keys=True, ensure_ascii=False)[:3000]}


def self_fix_status(store, gid: str | None, *, since: str | None = None) -> dict | None:
    """Status of an automatic fix for `gid`: running, queued (deferred), or ended after `since`."""
    if not gid or store is None:
        return None
    subj = f"self-fix:{gid}"
    peers = store.peer_goals([subj], exclude=gid) if callable(getattr(store, "peer_goals", None)) else []
    peers = [g for g in peers if isinstance(g, dict) and g.get("id") != gid]
    active = [g for g in peers if g.get("state") in GOAL_ACTIVE]
    if active:
        g = active[-1]
        return {"status": "running", "id": g["id"], "state": g.get("state") or "open",
                "title": g.get("title") or ""}
    raw = store.kv_get("on_event:defer") if callable(getattr(store, "kv_get", None)) else None
    if raw:
        try:
            q = json.loads(raw)
        except (TypeError, ValueError):
            q = []
        get_ev = getattr(store, "get_event", None)
        for item in q if isinstance(q, list) else []:
            if not (isinstance(item, list) and len(item) >= 3 and callable(get_ev)):
                continue
            try:
                ev = get_ev(int(item[2]))
            except (TypeError, ValueError):
                ev = None
            b = (ev.body if ev is not None else None) or {}
            if b.get("subject") == subj or (b.get("goal") == gid and str(b.get("subject") or "").startswith("self-fix:")):
                return {"status": "queued"}
    ended = [g for g in peers if g.get("state") not in GOAL_ACTIVE
             and (not since or (g.get("created") or "") >= since)]
    if ended:
        g = ended[-1]
        return {"status": "ended", "id": g["id"], "state": g.get("state") or "done",
                "title": g.get("title") or ""}
    return None


class EffectWorker:
    POLL_S = 5

    def __init__(self, store, registry, config, ctx, *, clock=ids.utc_now, retry_s=RETRY_S,
                 log: logging.Logger | None = None):
        self.store, self.registry, self.config, self.ctx = store, registry, config, ctx
        self.clock, self.retry_s = clock, tuple(retry_s)
        self.log = log or logging.getLogger("roci.effects")
        self._impls: dict = {}
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # --- implementations ---------------------------------------------------------

    def register_effect(self, kind: str, impl) -> None:
        with self._lock:
            self._impls[kind] = impl

    def live(self, kind: str) -> bool:
        return kind in (getattr(self.config, "effects_live", None) or [])

    def impl(self, kind: str):
        with self._lock:
            if kind in self._impls:
                return self._impls[kind]
            d = self.registry.effect_def(kind) if self.registry is not None else None
            if not d or not d.get("class") or not d.get("pack"):
                return None
            obj = self.registry.load_class(d["class"], d["pack"])()
            self._impls[kind] = obj
            return obj

    def _ctx(self, effect: dict):
        if self.ctx is None:
            return None
        d = self.registry.effect_def(effect["kind"]) if self.registry is not None else None
        pack = self.registry.pack(d["pack"]) if d and d.get("pack") else None
        c = self.ctx.child(f"effect:{effect['kind']}", pack)
        c.effect = dict(effect)
        return c

    def _scrub(self, text: str) -> str:
        return self.ctx.scrub(text) if self.ctx is not None else text

    # --- describe ---------------------------------------------------------------------

    def describe(self, effect, refresh: bool = False) -> dict:
        """`{target, draft}` and optional preview and solution shown before a tap. Never sends anything."""
        if isinstance(effect, str):
            effect = self.store.get_effect(effect)
        if not effect:
            return {}
        if effect.get("describe"):
            return effect["describe"]
        cached = None if refresh else self.store.kv_get(DESCRIBE_KV + effect["id"])
        if cached:
            return json.loads(cached)
        d, broken = None, None
        try:
            impl = self.impl(effect["kind"])
            if impl is not None and hasattr(impl, "describe"):
                d = impl.describe(effect.get("payload") or {}, self._ctx(effect))
        except Exception as e:
            self.log.warning("describe %s failed: %s", effect["id"], self._scrub(f"{type(e).__name__}: {e}"))
            # The adapter refuses this payload, so Send can only fail. Say why instead of showing
            # the raw JSON, which he cannot judge (G-83, 2026-11-24).
            broken = self._scrub(str(e))[:300] or type(e).__name__
        if broken:
            d = {"target": effect.get("kind") or "?", "draft": "", "broken": broken}
        elif not isinstance(d, dict):
            d = fallback_describe(effect)
        d = {k: self._scrub(str(d[k])) for k in ("target", "draft", "why", "broken", "preview", "solution") if k in d}
        d.setdefault("target", "")
        d.setdefault("draft", "")
        self.store.kv_set(DESCRIBE_KV + effect["id"], json.dumps(d, sort_keys=True))
        return d

    # --- sending -------------------------------------------------------------------------

    def tap_approved(self, effect: dict) -> bool:
        """A tap effect was approved by an accepted event via telegram or board, or by the owner's
        pick in the job session's own dialog, which only the runner reports."""
        for ev in self.store.events(type=["you.tapped", "effect.approved"], goal=effect.get("goal")):
            b = ev.body or {}
            picked = b.get("via") == PICK_VIA and str(ev.source or "").startswith("runner:")
            if b.get("_rejected") or not (b.get("via") in TAP_VIA or picked):
                continue
            if ev.type == "you.tapped" and b.get("ref") == effect["id"] and b.get("option") in ("send", "approve", "yes"):
                return True
            if ev.type == "effect.approved" and b.get("effect") == effect["id"]:
                return True
        return False

    def process(self, now: str | None = None) -> list:
        """Describe taps, send due pending effects, and check for confirmed past sends. Returns `[(effect, outcome)]`."""
        now = now or self.clock()
        out = []
        # The first pass after a start describes every open tap again: a description cached by
        # older code (raw JSON before 2026-11-24, G-83's E-33) is rebuilt by the code now running.
        fresh = not getattr(self, "_redescribed", False)
        self._redescribed = True
        for e in self.store.list_effects(state="waiting_tap"):
            if not e.get("describe") and (fresh or self.store.kv_get(DESCRIBE_KV + e["id"]) is None):
                self.describe(e, refresh=fresh)
        for e in self.store.list_effects(state="pending"):
            if not retry_ready(e, now, self.retry_s):
                continue
            if self.paused(e):
                out.append((e["id"], "paused"))
                continue
            out.append((e["id"], self.send_one(e, now)))
        reconcile_cutoff = ids.add_seconds(now, -RECONCILE_MAX_AGE_S)
        for e in self.store.list_effects(state="failed", since=reconcile_cutoff):
            if self.store.kv_get(RECONCILED_KV + e["id"]) is not None:
                continue
            updated = e.get("updated") or e.get("created")
            if updated and ids.seconds_between(now, updated) > RECONCILE_MAX_AGE_S:
                continue
            if self.live(e["kind"]) and not self.paused(e) and self.reconcile_one(e, now):
                self.store.kv_set(RECONCILED_KV + e["id"], now)
                out.append((e["id"], "reconciled"))
        return out

    def reconcile_one(self, e: dict, now: str) -> bool:
        try:
            reconcile = getattr(self.impl(e["kind"]), "reconcile", None)
            if reconcile is None or (e.get("policy") == "tap" and not self.tap_approved(e)):
                return False
            receipt = reconcile(e.get("payload") or {}, self._ctx(e))
        except Exception as x:
            self.log.warning("reconcile %s failed: %s", e["id"], self._scrub(f"{type(x).__name__}: {x}"))
            return False
        if not isinstance(receipt, dict) or not receipt:
            return False
        event = self.store.record(Event("effect.reconciled", {"effect": e["id"], "result": receipt},
                                        goal=e.get("goal"), source=f"effect:{e['kind']}", actor="core",
                                        key=f"{e['id']}:reconciled", ts=now))
        return not event.rejected

    def paused(self, e: dict) -> bool:
        """`/pause all`, or a pause of the effect's goal or its pack, holds the effect."""
        g = self.store.get_goal(e["goal"]) if e.get("goal") else None
        return self.store.paused(g["pack"] if g else None, e.get("goal"))

    def send_one(self, e: dict, now: str) -> str:
        eid, kind = e["id"], e["kind"]
        if e.get("policy") == "tap" and not self.tap_approved(e):
            self.log.error("effect %s is pending without a tap approval; not sent", eid)
            return "unapproved"
        if not self.live(kind):
            d = self.describe(e)
            self.store.append(Event("effect.sent", {"effect": eid, "result": {"would": d}, "dry_run": True},
                                    source=f"effect:{kind}", actor="core", key=f"{eid}:sent", ts=now))
            return "dry_run"
        attempt = (e.get("attempts") or 0) + 1
        try:
            impl = self.impl(kind)
        except Exception as x:
            return self._failed(e, now, attempt, f"cannot load {kind}: {type(x).__name__}: {x}", False)
        if impl is None:
            return self._failed(e, now, attempt, f"no implementation for effect kind {kind!r}", False)
        try:
            result = impl.send(e.get("payload") or {}, self._ctx(e))
        except EffectError as x:
            return self._failed(e, now, attempt, str(x) or type(x).__name__, x.retryable, x.result)
        except Exception as x:
            return self._failed(e, now, attempt, f"{type(x).__name__}: {x}", True)
        try:
            json.dumps(result)
        except (TypeError, ValueError):
            result = {"repr": str(result)[:1000]}
        self.store.append(Event("effect.sent", {"effect": eid, "result": result, "dry_run": False},
                                source=f"effect:{kind}", actor="core", key=f"{eid}:sent", ts=now))
        return "sent"

    def _failed(self, e, now, attempt, error, retryable, result=None) -> str:
        msg = self._scrub(error)[:2000]
        self.store.append(Event("effect.failed", {"effect": e["id"], "error": msg, "attempt": attempt,
                                                  "retryable": bool(retryable),
                                                  **({"result": result} if isinstance(result, dict) else {})},
                                source=f"effect:{e['kind']}", actor="core",
                                key=f"{e['id']}:failed:{attempt}", ts=now))
        self.log.warning("effect %s attempt %d failed: %s", e["id"], attempt, msg)
        return "retry" if retryable and attempt <= 3 else "failed"

    # --- the thread ----------------------------------------------------------------------

    def wake(self, *_args) -> None:
        self._wake.set()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="roci-effects", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.process()
            except Exception:
                self.log.exception("effect pass failed")
            self._wake.wait(self.POLL_S)
            self._wake.clear()
