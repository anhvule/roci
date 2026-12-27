"""The runner's own Telegram line, for the one thing the core cannot report: the core being down.

Only the owner's private chat (`[telegram] user_id`, the same whitelist id the bot uses) gets it.
The token comes from the Keychain item `[telegram] keychain` (default `roci-telegram`) through
`roci.secrets`, is read per send and never kept, and every text passes the shared scrub with
the token as a known value. No user id: `make_tell` returns None (log only); no token at send
time: `NoToken`. In `[telegram] quiet` hours (local to `[schedule] tz`) the message goes silently.
"""

from __future__ import annotations

from .. import ids
from .. import scrub as _scrub


class NoToken(Exception):
    pass


def make_tell(config, *, secret=None, bot_factory=None, clock=ids.utc_now, log=None):
    tg = getattr(config, "telegram", None) or {}
    user_id = tg.get("user_id")
    if not isinstance(user_id, int) or isinstance(user_id, bool):
        return None
    item = tg.get("keychain") or "roci-telegram"
    if secret is None:
        from ..secrets import secret as secret_fn
        secret = secret_fn
    if bot_factory is None:
        def bot_factory(token, uid, scrub):
            from ..telegram.bot import Bot, BotAPI
            return Bot(BotAPI(token), uid, scrub=scrub)

    def quiet() -> bool:
        try:
            from ..runtime.schedule import local_tz
            from ..telegram.service import in_quiet
            return in_quiet(tg.get("quiet"), clock(), local_tz(config))
        except Exception as e:  # noqa: BLE001 — a bad quiet setting never stops the message
            if log is not None:
                log(f"quiet hours not read, sending with sound: {type(e).__name__}: {e}")
            return False

    def tell(text: str) -> bool:
        token = secret(item)
        if not token:
            raise NoToken(f"no Telegram token (Keychain item {item}, or its env variable)")
        try:
            bot = bot_factory(token, user_id, lambda s: _scrub.scrub(s, (token,)))
            bot.send(_scrub.scrub(text, (token,)), quiet=quiet())
            return True
        except Exception as e:  # noqa: BLE001 — never let the error text carry the token out
            raise RuntimeError(_scrub.scrub(str(e), (token,))[:200]) from None
        finally:
            token = None

    return tell
