"""Telegram transport (CONTRACTS § 14): long poll, send, edit, answer a tap. It decides nothing.

`Bot` talks to the Bot API with the token from `secret("roci-telegram")` (Keychain, then
`ROCI_TELEGRAM_TOKEN`). The token lives only inside the request URL; errors never carry the URL.
`ConsoleBot` has the same surface for tests and for a core with no token.

Messages: `send(..., html=True)` / `edit(..., html=True)` use `parse_mode = "HTML"` (the markup
comes from render.py; the scrub runs over its text nodes only, html.scrub_html). When Telegram
refuses the markup ("can't parse entities") the same message goes once more as plain text
(html.to_plain: links keep their URL), never dropped. Link previews are always off. `thread` sends
into a topic (`message_thread_id`). Also: the command menu (`set_commands`, scoped to the owner's
chat), the menu button (`set_menu_board`), `create_topic`, and `enable_topics` (setMySettings;
never called by the service, only by an explicit decision).

`whitelist(update, user_id)` is the first thing done with any update: `from.id` must be the
owner's id and the chat must be private, otherwise the update is dropped. It cannot be turned
off. `normalize()` applies it and turns an update into a small dict:

    {"type": "tap",  "update_id", "callback_id", "msg_id", "data"}
    {"type": "text", "update_id", "msg_id", "text", "reply_to", "thread"}   reply_to = replied msg id or None
    {"type": "photo", "update_id", "msg_id", "caption", "file_id", "reply_to", "thread"}
    {"type": "other", "update_id", "msg_id", "reply_to", "thread"}          a sticker, a forward …

`thread` is the topic's `message_thread_id` when the message was written inside a topic, else None.
"""

from __future__ import annotations

import io
import json
import re
import threading
import urllib.error
import urllib.request
from http.client import HTTPException
from pathlib import Path

from . import html as H
from .render import COPY_MAX, LABEL_MAX, STYLES, TEXT_MAX, clip

API_BASE = "https://api.telegram.org"
PHOTO_MAX_BYTES = 20 * 1024 * 1024  # Bot API getFile limit
IGNORABLE_EDIT = ("message is not modified", "message to edit not found", "message can't be edited")
PARSE_ERROR = "can't parse entities"
THREAD_GONE = ("message thread not found", "topic_deleted", "topic deleted", "thread not found")
FORWARD_KEYS = ("forward_origin", "forward_from", "forward_from_chat", "forward_sender_name", "forward_date")


ACCOUNT_ERRORS = ("chat not found", "bot was blocked", "unauthorized", "forbidden", "user is deactivated")


def parse_error(e) -> bool:
    return PARSE_ERROR in str(e).lower()


TOPICS_REFUSED = ("not enough rights", "topics are disabled", "topics disabled", "not a forum",
                  "forum topics", "topics are not enabled", "not allowed", "chat is not a forum")


def topics_refused(e) -> bool:
    """createForumTopic said topics are off or not allowed for this bot or chat."""
    low = str(e).lower()
    return any(s in low for s in TOPICS_REFUSED)


def thread_gone(e) -> bool:
    low = str(e).lower()
    return any(s in low for s in THREAD_GONE)


class TelegramError(Exception):
    """A failed Bot API call. `retryable` for network errors, 429 and 5xx; `retry_after` in s.
    `account` when the cause is the bot or the chat, not the message (401, 403, chat not found):
    nothing can be sent until the owner or the token is fixed, so callers wait instead of giving up."""

    def __init__(self, message: str, retryable: bool = True, retry_after: float | None = None,
                 account: bool | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after
        low = message.lower()
        self.account = account if account is not None else any(s in low for s in ACCOUNT_ERRORS)


# --- the whitelist ---------------------------------------------------------------------------

def _sender_and_chat(update: dict):
    if "callback_query" in update:
        q = update.get("callback_query") or {}
        return q.get("from"), (q.get("message") or {}).get("chat")
    m = update.get("message") or update.get("edited_message")
    if m:
        return m.get("from"), m.get("chat")
    return None, None


def whitelist(update, user_id) -> bool:
    """True only for an update from `user_id` in a private chat. Anything malformed is False."""
    if not isinstance(update, dict) or not isinstance(user_id, int) or isinstance(user_id, bool):
        return False
    frm, chat = _sender_and_chat(update)
    if not isinstance(frm, dict) or not isinstance(chat, dict):
        return False
    fid = frm.get("id")
    return (isinstance(fid, int) and not isinstance(fid, bool) and fid == user_id
            and chat.get("type") == "private" and chat.get("id") == user_id)


QUOTE_MAX = 1500


def _quoted(m: dict) -> dict:
    """What he pointed at: the part he quoted (`quote.text`) and the text of the message he
    replied to (`reply_to_message.text` or its caption), clipped. Empty when neither is there."""
    out = {}
    q = (m.get("quote") or {}).get("text")
    if isinstance(q, str) and q.strip():
        out["quote"] = q[:QUOTE_MAX]
    r = m.get("reply_to_message") or {}
    t = r.get("text") if isinstance(r.get("text"), str) else r.get("caption")
    if isinstance(t, str) and t.strip():
        out["replied_text"] = t[:QUOTE_MAX]
    return out


def _user_label(u: dict | None) -> str:
    if not isinstance(u, dict):
        return ""
    name = " ".join(p for p in (u.get("first_name"), u.get("last_name"))
                    if isinstance(p, str) and p.strip()).strip()
    uname = u.get("username") if isinstance(u.get("username"), str) and u.get("username").strip() else ""
    if name and uname:
        return f"{name} (@{uname})"
    return name or (f"@{uname}" if uname else "")


def _chat_label(c: dict | None) -> str:
    if not isinstance(c, dict):
        return ""
    title = c.get("title") if isinstance(c.get("title"), str) and c.get("title").strip() else ""
    uname = c.get("username") if isinstance(c.get("username"), str) and c.get("username").strip() else ""
    if title and uname:
        return f"{title} (@{uname})"
    return title or (f"@{uname}" if uname else "")


def _forwarded(m: dict) -> dict:
    """Forwarded sender metadata when `m` is a forward, else empty."""
    if not any(k in m for k in FORWARD_KEYS):
        return {}
    who = ""
    origin = m.get("forward_origin")
    if isinstance(origin, dict):
        ot = origin.get("type")
        if ot == "user":
            who = _user_label(origin.get("sender_user"))
        elif ot == "hidden_user":
            who = str(origin.get("sender_user_name") or "").strip()
        elif ot == "chat":
            who = _chat_label(origin.get("sender_chat"))
        elif ot == "channel":
            who = _chat_label(origin.get("chat"))
    if not who:
        who = (_user_label(m.get("forward_from"))
               or _chat_label(m.get("forward_from_chat"))
               or str(m.get("forward_sender_name") or "").strip())
    out = {"forwarded": True}
    if who:
        out["forwarded_from"] = who[:120]
    return out


def photo_path(state_dir: str, message_id: int) -> Path:
    """A photo in the private state directory, named by its owner-chat message ID."""
    if type(message_id) is not int or message_id <= 0:
        raise ValueError("invalid Telegram message ID for photo")
    return Path(state_dir).expanduser().resolve() / "telegram-photos" / f"{message_id}.jpg"


def normalize(update, user_id) -> dict | None:
    """The update as a small dict, or None when the whitelist drops it or it carries nothing."""
    if not whitelist(update, user_id):
        return None
    uid = update.get("update_id")
    if "callback_query" in update:
        q = update["callback_query"]
        return {"type": "tap", "update_id": uid, "callback_id": q.get("id"),
                "msg_id": (q.get("message") or {}).get("message_id"), "data": str(q.get("data") or "")}
    m = update.get("message")
    if not m:
        # The owner's own edit passed the whitelist: not a drop, just nothing to act on.
        return {"type": "edit", "update_id": uid} if update.get("edited_message") else None
    thread = m.get("message_thread_id") if m.get("is_topic_message") or m.get("message_thread_id") else None
    base = {"update_id": uid, "msg_id": m.get("message_id"),
            "reply_to": (m.get("reply_to_message") or {}).get("message_id"),
            "thread": thread if isinstance(thread, int) and not isinstance(thread, bool) else None}
    quoted = _quoted(m)
    if quoted:
        base.update(quoted)
    fwd = _forwarded(m)
    if fwd:
        base.update(fwd)
    if isinstance(m.get("text"), str):
        return dict(base, type="text", text=m["text"])
    photos = m.get("photo")
    if isinstance(photos, list):
        sizes = [p for p in photos if isinstance(p, dict) and isinstance(p.get("file_id"), str)
                 and p["file_id"] and all(type(p.get(k)) is int for k in ("width", "height"))]
        if sizes:
            largest = max(sizes, key=lambda p: p["width"] * p["height"])
            caption = m.get("caption")
            return dict(base, type="photo", file_id=largest["file_id"],
                        caption=caption if isinstance(caption, str) else "")
    if fwd and isinstance(m.get("caption"), str) and m["caption"].strip():
        return dict(base, type="text", text=m["caption"])
    return dict(base, type="other")


# --- keyboards -------------------------------------------------------------------------------

def markup(rows) -> dict:
    """[[{text, data | url | copy, style?}]] -> Telegram's inline keyboard. `style` is
    success / danger / primary (Bot API 9.4); `copy` is a copy_text button (up to 256)."""
    kb = []
    for row in rows or []:
        out = []
        for b in row:
            text = clip(b.get("text"), LABEL_MAX)
            if b.get("url"):
                d = {"text": text, "url": b["url"]}
            elif b.get("copy"):
                d = {"text": text, "copy_text": {"text": clip(b["copy"], COPY_MAX)}}
            else:
                d = {"text": text, "callback_data": str(b["data"])[:64]}
            if b.get("style") in STYLES:
                d["style"] = b["style"]
            out.append(d)
        if out:
            kb.append(out)
    return {"inline_keyboard": kb}


# --- HTTP ------------------------------------------------------------------------------------

def _urlopen(req, timeout):
    return urllib.request.urlopen(req, timeout=timeout)


class BotAPI:
    """Calls the Bot API and downloads photos. Raises `TelegramError` without the URL."""

    def __init__(self, token: str, base: str = API_BASE, opener=_urlopen):
        self._url = f"{base}/bot{token}/"
        self._file_url = f"{base}/file/bot{token}/"
        self._token = token
        self._open = opener

    def _clean(self, text: str) -> str:
        return text.replace(self._token, "[secret]") if self._token else text

    def call(self, method: str, params: dict | None = None, timeout: float = 30):
        data = json.dumps({k: v for k, v in (params or {}).items() if v is not None}).encode()
        req = urllib.request.Request(self._url + method, data=data,
                                     headers={"Content-Type": "application/json"})
        try:
            with self._open(req, timeout) as r:
                body = json.loads(r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            try:
                body = json.loads((e.read() or b"{}").decode("utf-8", "replace"))
            except (OSError, ValueError):
                raise TelegramError(f"{method}: HTTP {e.code}", retryable=e.code >= 500 or e.code == 429,
                                    account=e.code in (401, 403)) from None
            finally:
                e.close()
        except (urllib.error.URLError, OSError, ValueError) as e:
            reason = getattr(e, "reason", None) or type(e).__name__
            raise TelegramError(self._clean(f"{method}: network error ({reason})")) from None
        if not isinstance(body, dict):
            raise TelegramError(f"{method}: bad reply")
        if not body.get("ok"):
            code = body.get("error_code") or 0
            after = (body.get("parameters") or {}).get("retry_after")
            raise TelegramError(self._clean(f"{method}: {body.get('description') or 'failed'}"),
                                retryable=code == 429 or code >= 500,
                                retry_after=float(after) if isinstance(after, (int, float)) else None,
                                account=True if code in (401, 403) else None)
        return body.get("result")

    def download_photo(self, file_id: str) -> bytes:
        info = self.call("getFile", {"file_id": file_id}, timeout=15)
        path = info.get("file_path") if isinstance(info, dict) else None
        if not isinstance(path, str) or not all(
                re.fullmatch(r"[A-Za-z0-9_.-]+", part) and part not in (".", "..")
                for part in path.split("/")):
            raise TelegramError("getFile: invalid photo path", retryable=False)
        try:
            req = urllib.request.Request(self._file_url + path)
            with self._open(req, 15) as response:
                data = response.read(PHOTO_MAX_BYTES + 1)
        except urllib.error.HTTPError as e:
            e.close()
            raise TelegramError(f"photo download: HTTP {e.code}",
                                retryable=e.code == 429 or e.code >= 500) from None
        except (HTTPException, OSError, ValueError):
            raise TelegramError("photo download: network error") from None
        if len(data) > PHOTO_MAX_BYTES:
            raise TelegramError("photo download: over the Bot API file size limit", retryable=False)
        if not data.startswith(b"\xff\xd8\xff"):
            raise TelegramError("photo download: expected JPEG data", retryable=False)
        return data


def _plain_of(text: str) -> str:
    return clip(H.to_plain(text), TEXT_MAX)


class Bot:
    def __init__(self, api: BotAPI, user_id: int, scrub=None):
        self.api, self.user_id = api, int(user_id)
        self.scrub = scrub or (lambda s: s)
        self.fallbacks = 0                       # messages resent as plain text after a parse error

    def get_me(self) -> dict:
        return self.api.call("getMe") or {}

    def get_updates(self, offset: int | None = None, timeout: int = 25) -> list:
        return self.api.call("getUpdates", {"offset": offset, "timeout": timeout, "limit": 50,
                                            "allowed_updates": ["message", "callback_query"]},
                             timeout=timeout + 10) or []

    def download_photo(self, file_id: str) -> bytes:
        return self.api.download_photo(file_id)

    def _text(self, text: str, html: bool) -> tuple:
        """(text, parse_mode) for a send or an edit: markup scrubbed node by node; markup whose
        visible text is over the limit goes as plain text instead of being cut inside a tag."""
        if not html:
            return clip(self.scrub(text), TEXT_MAX), None
        h = H.scrub_html(text, self.scrub)
        if H.units(H.visible(h)) > TEXT_MAX:
            return _plain_of(h), None
        return h, "HTML"

    def send(self, text: str, rows=None, *, quiet: bool = False, reply_to: int | None = None,
             html: bool = False, thread: int | None = None) -> int:
        body, mode = self._text(text, html)
        params = {"chat_id": self.user_id, "text": body, "parse_mode": mode,
                  "message_thread_id": thread or None,
                  "disable_notification": bool(quiet),
                  "reply_markup": markup(rows) if rows else None,
                  "reply_parameters": {"message_id": reply_to, "allow_sending_without_reply": True}
                  if reply_to else None,
                  "link_preview_options": {"is_disabled": True}}
        try:
            res = self.api.call("sendMessage", params)
        except TelegramError as e:
            if not (mode and parse_error(e)):
                raise
            self.fallbacks += 1
            res = self.api.call("sendMessage", dict(params, text=_plain_of(body), parse_mode=None))
        return (res or {}).get("message_id")

    def edit(self, msg_id: int, text: str, rows=None, *, html: bool = False) -> None:
        body, mode = self._text(text, html)
        params = {"chat_id": self.user_id, "message_id": msg_id, "text": body, "parse_mode": mode,
                  "reply_markup": markup(rows), "link_preview_options": {"is_disabled": True}}
        try:
            try:
                self.api.call("editMessageText", params)
            except TelegramError as e:
                if not (mode and parse_error(e)):
                    raise
                self.fallbacks += 1
                self.api.call("editMessageText", dict(params, text=_plain_of(body), parse_mode=None))
        except TelegramError as e:
            if not any(s in str(e) for s in IGNORABLE_EDIT):
                raise

    def edit_rows(self, msg_id: int, rows=None) -> None:
        """Change the buttons of a message, and leave its text."""
        try:
            self.api.call("editMessageReplyMarkup", {"chat_id": self.user_id, "message_id": msg_id,
                                                     "reply_markup": markup(rows)})
        except TelegramError as e:
            if not any(s in str(e) for s in IGNORABLE_EDIT):
                raise

    def answer_callback(self, callback_id: str | None, text: str = "") -> None:
        if callback_id:
            self.api.call("answerCallbackQuery", {"callback_query_id": callback_id,
                                                  "text": clip(self.scrub(str(text)), 190) or None})

    # --- chat setup (each idempotent) ---------------------------------------------------------

    def set_commands(self, commands) -> None:
        """The command menu, only in the owner's chat (BotCommandScopeChat)."""
        self.api.call("setMyCommands", {
            "commands": [{"command": c, "description": d[:256]} for c, d in commands][:100],
            "scope": {"type": "chat", "chat_id": self.user_id}})

    def set_menu_board(self, url: str, text: str = "Board") -> None:
        """The menu button opens `url` as a Web App (HTTPS only)."""
        if not str(url or "").startswith("https://"):
            raise ValueError("the menu button needs an https URL")
        self.api.call("setChatMenuButton", {"chat_id": self.user_id, "menu_button": {
            "type": "web_app", "text": text[:64], "web_app": {"url": url}}})

    def create_topic(self, name: str) -> int | None:
        """A topic in the owner's private chat (Bot API 9.4); its message_thread_id."""
        res = self.api.call("createForumTopic", {"chat_id": self.user_id, "name": clip(name, 128) or "Roci"})
        tid = (res or {}).get("message_thread_id")
        return tid if isinstance(tid, int) else None

    def enable_topics(self, sidebar: bool = True) -> None:
        """setMySettings (Bot API 10.5). Never called by the service: only by an explicit decision."""
        self.api.call("setMySettings", {"has_topics_enabled": True, "allows_users_to_create_topics": False,
                                        "has_topic_sidebar": bool(sidebar)})


class ConsoleBot:
    """The same surface with no network. `sent`, `edits`, `key_edits` (buttons alone) and `answers` keep what went out (`text`
    is what the owner would read, html.to_plain; `html` the markup); `feed(update)` queues an
    update for `get_updates`. Markup Telegram would refuse (html.check) goes as plain text, as the
    live bot's fallback does (`fallback: True`). `topics` is what getMe reports; `gone` holds
    topic ids that no longer exist. Writes to `out` when given. Each list keeps the last `KEEP`
    entries."""

    console = True
    KEEP = 200

    def __init__(self, out: io.TextIOBase | None = None, scrub=None, user_id: int | None = None,
                 topics: bool = False):
        self.out, self.user_id = out, user_id
        self.scrub = scrub or (lambda s: s)
        self.sent, self.edits, self.answers, self.key_edits = [], [], [], []
        self.calls: list = []                  # setMyCommands, setChatMenuButton, createForumTopic, …
        self.topics, self.gone = topics, set()
        self._queue: list = []
        self._n = 1000
        self._topic_n = 500
        self._cond = threading.Condition()

    def _show(self, head, text, rows):
        if self.out is None:
            return
        btns = "".join("  [" + " | ".join(b.get("text", "") for b in row) + "]\n" for row in rows or [])
        print(f"--- {head}\n{text}\n{btns}", file=self.out, flush=True)

    def get_me(self) -> dict:
        return {"username": "console", "is_bot": True, "has_topics_enabled": bool(self.topics)}

    def feed(self, update: dict) -> None:
        with self._cond:
            self._queue.append(update)
            self._cond.notify_all()

    def get_updates(self, offset: int | None = None, timeout: int = 25) -> list:
        with self._cond:
            if not self._queue:
                self._cond.wait(min(timeout, 1.0))
            out = [u for u in self._queue if offset is None or u.get("update_id", 0) >= offset]
            self._queue = []
            return out

    def _keep(self, lst: list, item: dict) -> None:
        # A console core can run for weeks: hold only the recent tail in memory.
        lst.append(item)
        if len(lst) > self.KEEP:
            del lst[:-self.KEEP]

    def _render(self, text: str, html: bool) -> dict:
        if not html:
            t = clip(self.scrub(text), TEXT_MAX)
            return {"text": t, "html": None, "fallback": False}
        h = H.scrub_html(text, self.scrub)
        if H.check(h) is not None or H.units(H.visible(h)) > TEXT_MAX:
            return {"text": _plain_of(h), "html": None, "fallback": True}
        return {"text": H.to_plain(h), "html": h, "fallback": False}

    def send(self, text: str, rows=None, *, quiet: bool = False, reply_to: int | None = None,
             html: bool = False, thread: int | None = None) -> int:
        if thread and thread in self.gone:
            raise TelegramError("sendMessage: Bad Request: message thread not found", retryable=False)
        self._n += 1
        r = self._render(text, html)
        self._keep(self.sent, dict(r, msg_id=self._n, rows=rows or [], quiet=quiet, reply_to=reply_to,
                                   thread=thread))
        self._show(f"message {self._n}" + (" (quiet)" if quiet else "") + (f" topic {thread}" if thread else ""),
                   r["text"], rows)
        return self._n

    def edit(self, msg_id: int, text: str, rows=None, *, html: bool = False) -> None:
        r = self._render(text, html)
        self._keep(self.edits, dict(r, msg_id=msg_id, rows=rows or []))
        self._show(f"edit {msg_id}", r["text"], rows)

    def edit_rows(self, msg_id: int, rows=None) -> None:
        self._keep(self.key_edits, {"msg_id": msg_id, "rows": rows or []})
        self._show(f"buttons {msg_id}", "", rows)

    def answer_callback(self, callback_id: str | None, text: str = "") -> None:
        self._keep(self.answers, {"callback_id": callback_id, "text": text})

    def set_commands(self, commands) -> None:
        self.calls.append(("setMyCommands", {"commands": [c for c, _ in commands],
                                             "scope": {"type": "chat", "chat_id": self.user_id}}))

    def set_menu_board(self, url: str, text: str = "Board") -> None:
        if not str(url or "").startswith("https://"):
            raise ValueError("the menu button needs an https URL")
        self.calls.append(("setChatMenuButton", {"url": url, "text": text}))

    def create_topic(self, name: str) -> int | None:
        self._topic_n += 1
        self.calls.append(("createForumTopic", {"name": clip(name, 128), "id": self._topic_n}))
        return self._topic_n

    def enable_topics(self, sidebar: bool = True) -> None:
        self.calls.append(("setMySettings", {"has_topics_enabled": True}))
        self.topics = True
