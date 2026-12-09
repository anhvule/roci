"""The `telegram.send` effect (CONTRACTS § 10, § 14): one message to the owner.

Payload: `{text, kind?, goal?, reply_to?, max_age?, title?, status?, items?, detail?, links?, footer?}`;
`kind` (default `brief`) names the message in `tg_sent`, whose ref is the effect id. `text` is
plain; the card fields are optional (render.render_send: a bold title, a status emoji, a numbered
list, folded detail, link buttons). `goal` picks the goal's topic when topics are on. `reply_to` is a `you.said` seq; when that message came from
Telegram the send is threaded under it. `max_age` (`"90s"`, `"1h"`, `"1d"`): a send tried later than
that after the effect was requested fails without retries ("out of date"). A retry after a message
already went out returns that message instead of sending it again. Saved quota warning
effects are skipped when `[quotas] warn_alerts = false`. Unsent saved replies to direct questions
about an approval's solution use the current solution brief.
"""

from __future__ import annotations

from .. import ids
from ..agents.intake import approval_solution
from ..config import quota_config
from ..runtime.effects import EffectError
from .bot import TelegramError
from .render import render_send


class TelegramSend:
    kind = "telegram.send"

    def __init__(self, service):
        self.service = service

    def _skip_quota_warning(self, payload: dict, effect: dict) -> bool:
        # Match tracker-generated effects only, including payloads saved before warn_alerts existed.
        return ((effect.get("key") or "").startswith("quota:alert:")
                and (payload.get("title") or "").startswith("Quota warn: ")
                and quota_config(self.service.config).get("warn_alerts") is False)

    def describe(self, payload: dict, ctx) -> dict:
        payload = payload or {}
        effect = getattr(ctx, "effect", None) or {}
        draft = ("Quota warning disabled" if self._skip_quota_warning(payload, effect)
                 else str(payload.get("text") or ""))
        return {"target": "Telegram: the owner", "draft": draft}

    def send(self, payload: dict, ctx) -> dict:
        payload = payload or {}
        effect = getattr(ctx, "effect", None) or {}
        if self._skip_quota_warning(payload, effect):
            return {"skipped": "quota warning disabled"}
        text = payload.get("text")
        if not isinstance(text, str) or not text.strip():
            raise EffectError("telegram.send needs text", retryable=False)
        kind = str(payload.get("kind") or "brief")
        ref = effect.get("id") or payload.get("ref") or payload.get("goal") or "-"
        row = self.service.find(ref, kind)
        if row is not None:
            return {"msg_id": row["msg_id"], "row": row["id"], "again": True}
        self._check_age(payload.get("max_age"), effect, ctx)
        said_seq = payload.get("reply_to")
        if kind == "reply" and isinstance(said_seq, int):
            said = self.service.store.get_event(said_seq)
            if said is not None and said.type == "you.said":
                brief = approval_solution(self.service.store, said, self.service.describe)
                if brief:
                    payload = {**payload, "text": brief}
        reply_to = self.service.msg_for_said(said_seq)
        try:
            view = render_send(dict(payload, kind=kind), getattr(self.service, "fmt", None))
            gid = payload.get("goal") if isinstance(payload.get("goal"), str) else None
            rid = self.service.post(ref, kind, view, reply_to=reply_to, goal=gid)
        except TelegramError as e:
            raise EffectError(str(e), retryable=e.retryable or e.account) from None
        row = self.service.row(rid) or {}
        return {"msg_id": row.get("msg_id"), "row": rid}

    def _check_age(self, max_age, effect: dict, ctx) -> None:
        if not max_age or not effect.get("created"):
            return
        try:
            limit = ids.parse_duration(str(max_age))
        except ValueError:
            raise EffectError(f"telegram.send: bad max_age {max_age!r}", retryable=False) from None
        now = getattr(ctx, "now", None) or self.service.clock()
        age = ids.seconds_between(now, effect["created"])
        if age > limit:
            raise EffectError(f"out of date: not sent within {max_age} of the request "
                              f"({int(age // 60)} min ago)", retryable=False)
