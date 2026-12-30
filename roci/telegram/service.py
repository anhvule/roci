"""The Telegram service (CONTRACTS § 12, § 14), registered with the daemon by `create_service`.

Out: state becomes messages, one per ref, tracked in `tg_sent`; a later change edits it.
Question cards resolve the asking agent from the saved question's job on each render.

    open question asked of the owner   -> question  (ref Q-n, a button per option)
    effect waiting for a tap           -> approval  (ref E-n, Send / Skip)
    a top-level goal the owner started -> started   (ref G-n, Stop); `result` when it is done
    a job result with a PR             -> pr_ready  (ref J-n, a link)
    a goal parked by the core, a runner paused by its preflight -> problem
    the `telegram.send` effect         -> brief (or the payload's kind)

In: every update passes the whitelist first (bot.normalize); a dropped one only bumps a counter.
A tap `t:<tg_sent id>:<index>` appends `you.tapped` for that row's ref, once per message. Typed
text appends `you.said` (with `reply_to` = the replied message's ref); `/commands` of § 14 are
handled here in code. An intake row with `telegram_photo = true` accepts a photo caption
as its command and saves the JPEG in the instance's private state directory before queuing.
No agent runs in this module.

Messages are HTML (render.py); a message Telegram refuses as HTML goes once more as plain text.
Status changes edit the tracked message (the goal card follows started -> in review -> merged on
`goal.step`, `goal.fact` and `job.result`; a problem becomes "Resumed." when it is fixed).

Quiet hours (`[telegram] quiet = "23:00-07:30"`, local to `[schedule] tz`) send silently; outside
them the low-priority kinds are silent (render.QUIET_KINDS: started, brief, progress, resumed);
questions, approvals, problems and stack ready ring.

At start (`setup`, each step logged and never fatal): the command menu for the owner's chat
(setMyCommands, BotCommandScopeChat); with `[telegram] menu_board = true` the menu button opens
`board_url` (setChatMenuButton, HTTPS); with `[telegram] topics = true` and getMe reporting
`has_topics_enabled`, each owner goal gets a topic "G-n <title>" when its card is first sent
(createForumTopic) and every later message for that goal or its child goals goes there
(`message_thread_id`). Text typed inside a topic routes like a reply to that goal's card (his words
unchanged); taps are unchanged. A topic that no longer exists falls back to the main chat for good.
setMySettings is never called here (bot.enable_topics, by an explicit decision only).
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import tempfile
import threading

from .. import asks, ids, keypress
from ..cli.text import format_goals, format_now
from ..engine.announce import announce_of, announce_text
from ..keypress import ALLOWED_KEYS
from ..model import JOB_ACTIVE, Event
from ..once import Once
from ..packs import question_view
from ..runtime.effects import self_fix_status
from ..runtime.schedule import local_tz, to_local
from . import render as R
from .bot import BotAPI, Bot, ConsoleBot, TelegramError, normalize, photo_path, thread_gone, topics_refused

CURSOR_UPDATES = "telegram:updates"        # cursors row: the next getUpdates offset
KV_CURSOR = "telegram:cursor"              # last event seq the sync has looked at
KV_ROW = "telegram:row:"                   # per tg_sent row: {"digest", "reason"}
KV_PROBLEM = "telegram:problem:"           # per event seq that raised a problem message
KV_GAVEUP = "telegram:gaveup:"             # <kind>:<ref> a send the message itself made fail
KV_CONSOLE = "telegram:console:"           # per tg_sent row sent by ConsoleBot (a fake msg_id)
KV_DROPPED = "telegram:dropped"            # count of updates the whitelist dropped
KV_PARTS = "telegram:parts:"               # per tg_sent row: parts 2..n not sent yet
KV_STALE = "telegram:stale:"               # per live row a console run left unedited
KV_TOPIC = "telegram:topic:"               # per root goal: its topic's message_thread_id, or "gone"
KV_THREAD = "telegram:thread:"             # per message_thread_id: the goal it belongs to
PART_TRIES = 3                            # message-specific failures before one part is let go
COMMANDS = ("now", "goals", "pause", "resume", "stop", "edit", "screen", "retry", "cancel",
            "quotas", "machines", "rules", "help", "start")
MACHINE_ONLINE_S = 120
UPDATE_TRIES = 3                           # store failures on one update before it is let go
ACCOUNT_WAIT_S = 300                       # back-off after a 401 / 403 / chat not found
_TIME = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*$")
_PROPOSAL_KEY = re.compile(r"^(Q-\d+):start$")


def _waits(e: TelegramError) -> bool:
    """The pass should back off and retry, not give the item up."""
    return bool(e.retryable or getattr(e, "account", False))


def _hm(s: str) -> int | None:
    m = _TIME.match(s or "")
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def in_quiet(spec, now: str, tz=None) -> bool:
    """`spec` = "HH:MM-HH:MM" local time (may wrap past midnight). A bad spec is never quiet."""
    if not isinstance(spec, str) or "-" not in spec:
        return False
    a, b = (_hm(x) for x in spec.split("-", 1))
    if a is None or b is None or a == b:
        return False
    t = to_local(ids.parse_ts(now), tz)
    m = t.hour * 60 + t.minute
    return a <= m < b if a < b else (m >= a or m < b)


def parse_command(text: str) -> tuple | None:
    """`/pause@bot dev` -> ("pause", "dev"); not a command -> None."""
    t = (text or "").strip()
    if not t.startswith("/") or len(t) < 2:
        return None
    head, _, rest = t[1:].partition(" ")
    return head.split("@", 1)[0].lower(), rest.strip()


def make_bot(config, *, secret_fn=None, scrub=None, log=None):
    """A live `Bot` when `[telegram] user_id` is set and the token can be read, else `ConsoleBot`.
    Without a user id the token is never read."""
    log = log or logging.getLogger("roci.telegram")
    tg = getattr(config, "telegram", None) or {}
    uid = tg.get("user_id")
    if not isinstance(uid, int) or isinstance(uid, bool):
        log.info("no [telegram] user_id: console only")
        return ConsoleBot(scrub=scrub)
    token = None
    if secret_fn is not None:
        try:
            token = secret_fn(tg.get("keychain") or "roci-telegram")
        except Exception as e:
            log.warning("cannot read the Telegram token (%s): console only",
                        (scrub or R.default_scrub)(f"{type(e).__name__}: {e}"))
    if not token:
        log.warning("no Telegram token (Keychain %s or ROCI_TELEGRAM_TOKEN): console only",
                    tg.get("keychain") or "roci-telegram")
        return ConsoleBot(scrub=scrub, user_id=uid)
    return Bot(BotAPI(token), uid, scrub=scrub)


class TelegramService:
    POLL_TIMEOUT = 25
    SYNC_S = 2.0
    BATCH = 500
    BROKEN_GRACE_S = 90

    def __init__(self, store, config, *, bot=None, registry=None, describe=None, clock=ids.utc_now,
                 log: logging.Logger | None = None, scrub=None, secret_fn=None):
        self.store, self.config, self.registry, self.clock = store, config, registry, clock
        self.log = log or logging.getLogger("roci.telegram")
        self.scrub = scrub or R.default_scrub
        tg = getattr(config, "telegram", None) or {}
        uid = tg.get("user_id")
        self.user_id = uid if isinstance(uid, int) and not isinstance(uid, bool) else None
        self.quiet_spec = tg.get("quiet")
        self.tz = local_tz(config) if config is not None else None
        self.owner = getattr(config, "owner_actor", "owner") if config is not None else "owner"
        self.bot = bot if bot is not None else make_bot(config, secret_fn=secret_fn, scrub=self.scrub, log=self.log)
        self.fmt = R.Fmt.from_config(config, self.scrub)
        self.topics_wanted = tg.get("topics") is True
        self.menu_board = tg.get("menu_board") is True
        self.topics_on = False                  # set by setup(): wanted and getMe says enabled
        self._describe = describe
        self.dropped = 0
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._threads: list = []
        self._backoff_until: str | None = None
        self._once = Once()                     # what `_log_once` logged, by what was read
        self._skipped = Once()                  # steps of the sync that were skipped, as logged (`_guarded`)
        self._tried: set = set()                # the steps of this sync
        self._update_fails: dict = {}
        if self.store.kv_get(KV_CURSOR) is None:
            self.store.kv_set(KV_CURSOR, str(self.store.last_seq()))

    @property
    def console(self) -> bool:
        return bool(getattr(self.bot, "console", False))

    # --- threads ---------------------------------------------------------------------------

    def setup(self) -> None:
        """Once at start: command menu, menu button, topics check. Idempotent; never raises."""
        set_commands = getattr(self.bot, "set_commands", None)
        if set_commands is not None:
            try:
                set_commands(R.COMMAND_MENU + [(c["command"].replace("-", "_"), c["menu"])
                                               for c in self.goal_commands()])
            except Exception as e:
                self.log.warning("telegram command menu not set: %s", self.scrub(f"{type(e).__name__}: {e}"))
        if self.menu_board:
            url = self.fmt.board_url
            setter = getattr(self.bot, "set_menu_board", None)
            if not url or not url.startswith("https://"):
                self.log.warning("telegram menu_board needs an https [telegram] board_url")
            elif setter is not None:
                try:
                    setter(url)
                except Exception as e:
                    self.log.warning("telegram menu button not set: %s", self.scrub(f"{type(e).__name__}: {e}"))
        self.topics_on = False
        if self.topics_wanted:
            try:
                self.topics_on = bool((self.bot.get_me() or {}).get("has_topics_enabled"))
            except Exception as e:
                self.log.warning("telegram getMe failed; no topics: %s", self.scrub(f"{type(e).__name__}: {e}"))
            if not self.topics_on:
                self.log.info("telegram topics are on in the config but not enabled for the bot: main chat only")

    @property
    def help_text(self) -> str:
        extra = "".join(
            f"\n/{c['command']} {'[words]' if c.get('allow_empty') else '<words>'} — {c['menu']}"
            for c in self.goal_commands()
        )
        text = R.HELP.replace("\n/help —", extra + "\n/help —", 1) if extra else R.HELP
        return text + (R.HELP_BOARD if self.menu_board and self.fmt.board_url else "")

    def goal_commands(self) -> list:
        """Pack intake rows with `command = "<name>"`: `/<name> <words>` starts a goal of that kind
        with his words, no front door turn (the dev pack's `/roci-fix`). `menu` is its menu line.
        Optional `allow_empty = true` lets bare `/<name>` start with `default_title`."""
        if self.registry is None:
            return []
        out = []
        try:
            rows = self.registry.intake()
        except Exception as e:
            self._log_once("pack commands not read", e)
            return []
        self._once.forget("pack commands not read")
        for r in rows:
            c = str(r.get("command") or "").strip().lstrip("/").lower()
            if c and c not in COMMANDS:
                out.append({"command": c, "kind": r["kind"], "workflow": r.get("workflow"),
                            "menu": str(r.get("menu") or r.get("describe") or c)[:60],
                            "telegram_photo": r.get("telegram_photo") is True,
                            "allow_empty": r.get("allow_empty") is True,
                            "default_title": str(r.get("default_title") or "").strip()})
        return out

    def _goal_command(self, name: str) -> dict | None:
        want = name.replace("_", "-")
        return next((c for c in self.goal_commands() if c["command"].replace("_", "-") == want), None)

    def _start_goal(self, gc: dict, words: str, key: str, *, inputs=None) -> str:
        from ..engine.core import goal_created_event
        words = words.strip()
        if not words and not gc.get("allow_empty"):
            return f"Usage: /{gc['command']} <what to do>"
        if words:
            first = words.splitlines()[0]
            title = first if len(first) <= 60 else first[:59] + "…"
        else:
            title = (gc.get("default_title") or gc["command"])[:60]
        ahead = [g for g in self.store.active_goals() if g.get("kind") == gc["kind"]]
        try:
            ev = self.store.record(goal_created_event(self.registry, gc["kind"], title, words=words, inputs=inputs,
                                                      workflow=gc.get("workflow"), source="telegram",
                                                      actor=self.owner, key=key, ts=self.clock(), by="you"))
        except Exception as e:
            self.log.exception("/%s started no goal", gc["command"])
            return f"Not done: {R.short(str(e), 150)}"
        if ev.rejected:
            return f"Not done: {R.short(ev.rejected, 150)}"
        gid = ev.goal or "the goal"
        return f"Queued {gid}: {title}" + (f" ({len(ahead)} ahead of it)." if ahead else " (next up).")

    def start(self) -> None:
        self.setup()
        self._stop.clear()
        for name, fn in (("roci-telegram-poll", self._poll_loop), ("roci-telegram-sync", self._sync_loop)):
            t = threading.Thread(target=fn, name=name, daemon=True)
            t.start()
            self._threads.append(t)
        self.log.info("telegram service started (%s)", "console" if self.console else "live")

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        for t in self._threads:
            t.join(3)
        self._threads = []

    def wake(self, *_args) -> None:
        self._wake.set()

    def _poll_loop(self) -> None:
        fails = 0
        while not self._stop.is_set():
            try:
                self.poll_once(self.POLL_TIMEOUT)
                fails = 0
            except Exception as e:
                fails += 1
                self.log.warning("telegram poll failed: %s", self.scrub(f"{type(e).__name__}: {e}"))
                self._stop.wait(min(60, 2 ** min(fails, 6)))

    def _sync_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.sync()
            except Exception:
                self.log.exception("telegram sync failed")
            self._wake.wait(self.SYNC_S)
            self._wake.clear()

    # --- incoming --------------------------------------------------------------------------

    def poll_once(self, timeout: int = 0) -> int:
        row = self.store.cursor_get(CURSOR_UPDATES)
        offset = int(row["value"]) if row and row.get("value") else None
        updates = self.bot.get_updates(offset, timeout)
        for u in updates or []:
            uid = u.get("update_id") if isinstance(u, dict) else None
            try:
                self.handle_update(u)
                self._update_fails.pop(uid, None)
            except Exception:
                self.log.exception("telegram update failed")
                tries = self._update_fails.get(uid, 0) + 1
                if isinstance(uid, int) and tries < UPDATE_TRIES:
                    # Keep the offset: the next poll fetches it again (event keys make a replay safe).
                    self._update_fails[uid] = tries
                    raise
                self._update_fails.pop(uid, None)
                self.say("Not received, please try again.")
            if isinstance(uid, int):
                self.store.cursor_set(CURSOR_UPDATES, str(uid + 1), last_poll=self.clock())
        return len(updates or [])

    def handle_update(self, update) -> dict | None:
        """The whitelist runs first; a dropped update is counted and nothing else happens."""
        n = normalize(update, self.user_id)
        if n is None:
            self.dropped += 1
            self.store.kv_set(KV_DROPPED, str(int(self.store.kv_get(KV_DROPPED) or 0) + 1))
            self.log.info("telegram: dropped an update (%d so far)", self.dropped)
            return None
        if n["type"] == "tap":
            self.on_tap(n)
        elif n["type"] == "text":
            self.on_text(n)
        elif n["type"] == "photo":
            self.on_photo(n)
        elif n["type"] == "edit":
            pass
        else:
            self.say("Roci reads text and button taps only.", reply_to=n.get("msg_id"), thread=n.get("thread"))
        return n

    def _save_photo(self, n: dict):
        mid = n["msg_id"]
        download = getattr(self.bot, "download_photo", None)
        if download is None:
            raise TelegramError("photo download unavailable", retryable=False)
        state_dir = getattr(self.config, "state_dir", None)
        if not state_dir:
            raise ValueError("missing state_dir")
        path = photo_path(state_dir, mid)
        data = download(n["file_id"])
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            temp_path = tmp.name
            try:
                tmp.write(data)
                tmp.close()
                os.replace(temp_path, path)
            finally:
                if os.path.exists(temp_path):
                    os.unlink(temp_path)
        return path

    def _reply_context(self, n: dict, body: dict) -> None:
        replied = self.row_by_msg(n.get("reply_to")) if n.get("reply_to") else None
        if n.get("quote"):
            body["quote"] = n["quote"]
        if replied is not None:
            body["reply_to"] = replied["ref"]
        elif n.get("replied_text"):
            # a message Roci does not track (his own, a forward): keep what it said
            body["replied_text"] = n["replied_text"]
        elif n.get("thread"):
            # Typed inside a goal's topic: the same as a reply to that goal's card.
            gid = self.store.kv_get(KV_THREAD + str(n["thread"]))
            if gid:
                body["reply_to"] = gid

    @staticmethod
    def _forward_prefix(n: dict) -> str:
        if not n.get("forwarded"):
            return ""
        who = str(n.get("forwarded_from") or "").strip()
        return f"[Forwarded from {who}]\n" if who else "[Forwarded]\n"

    def on_photo(self, n: dict) -> None:
        caption = str(n.get("caption") or "")
        mid = n["msg_id"]
        if n.get("forwarded"):
            self.say("Roci does not download forwarded photos. Send the screenshot directly or forward text.",
                     reply_to=mid, thread=n.get("thread"))
            return
        cmd = parse_command(caption)
        goal_command = self._goal_command(cmd[0]) if cmd else None
        if cmd and not (goal_command and goal_command["telegram_photo"] and cmd[1]):
            self.say("Roci reads text and button taps only.", reply_to=mid, thread=n.get("thread"))
            return
        key = f"tg:msg:{mid}"
        if self.store.event_by_key(key) is not None:
            return
        if goal_command and goal_command["telegram_photo"] and cmd[1]:
            try:
                self._save_photo(n)
            except (TelegramError, OSError, ValueError) as e:
                self.log.warning("telegram photo not saved: %s", self.scrub(str(e)))
                text = "Photo could not be saved. Please resend the photo with its caption."
            else:
                text = self._start_goal(goal_command, cmd[1], key, inputs={"telegram_photo": mid})
            self.say(text, reply_to=mid, thread=n.get("thread"))
            return
        try:
            path = self._save_photo(n)
        except (TelegramError, OSError, ValueError) as e:
            self.log.warning("telegram photo not saved: %s", self.scrub(str(e)))
            self.say("Photo could not be saved. Please resend it.", reply_to=mid, thread=n.get("thread"))
            return
        cap = caption.strip()
        prefix = self._forward_prefix(n)
        text = f"{prefix}{cap}\n[photo: {path}]" if cap else f"{prefix}[photo: {path}]"
        body = {"text": text, "via": "telegram", "photo_path": str(path)}
        if n.get("forwarded"):
            body["forwarded"] = True
            if n.get("forwarded_from"):
                body["forwarded_from"] = n["forwarded_from"]
        self._reply_context(n, body)
        self._you("you.said", body, key=key)

    def _you(self, type_: str, body: dict, key: str, **refs) -> Event:
        return self.store.record(Event(type_, body, source="telegram", actor=self.owner, key=key,
                                       ts=self.clock(), **refs))

    def _hc_bin(self) -> str:
        if self.config is not None and hasattr(self.config, "section"):
            r = self.config.section("runner")
            hc = r.get("hc") if isinstance(r, dict) else None
            if isinstance(hc, dict) and hc.get("bin"):
                return str(hc["bin"])
        return os.environ.get("HC") or "hc"

    def _read_hc_screen(self, target: str, lines: int = 60) -> str | None:
        if not target or str(target).startswith("-"):
            return None
        try:
            p = subprocess.run([self._hc_bin(), "read", "--lines", str(int(lines)), str(target)],
                               capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return None
        if p.returncode != 0:
            return None
        return p.stdout

    def _send_hc_keys(self, target: str, keys: list[str]) -> bool | None:
        return keypress.send_direct(self._hc_bin(), target, keys)

    def _send_job_key(self, jid: str, key_name: str, key: str, question: str) -> tuple[bool, str]:
        """Press a key for the dialog on the card of `question` (`keypress.press`)."""
        if key_name not in ALLOWED_KEYS:
            return False, f"Unsupported key {key_name!r}."
        j = self.store.get_job(jid)
        if j is None:
            return False, f"No job {jid}."
        if j["state"] not in JOB_ACTIVE:
            return False, f"{jid} is {j['state']}."
        s = self.store.session_for_job(jid)
        target = (s.get("terminal_address") or s.get("terminal_name")) if s else None
        local_m = getattr(self.config, "machine", None)
        mach = (s.get("machine") if s else None) or j.get("machine")
        backend = (s.get("backend") or "hc") if s else None
        how, body = keypress.press(
            self.store, j, s, key_name, sender=self.owner, question=question,
            local=bool(s and not s.get("closed") and backend == "hc" and target
                       and (not local_m or not mach or mach == local_m)),
            read=lambda lines: self._read_hc_screen(target, lines), send=lambda keys: self._send_hc_keys(target, keys))
        if how == "gone":
            return False, "Not pressed: this dialog is not open any more. Look at the session."
        if how == "unsure":
            return True, f"{key_name} may not have been pressed for {jid}. Look at the session."
        if how == "pressed":
            return True, f"Sent {key_name} to {jid}"
        ev = self._you(keypress.QUEUED, body, key=key, job=jid)
        if ev.rejected:
            return False, f"Not done: {R.short(ev.rejected, 150)}"
        return True, f"Queued {key_name} for {jid}"

    def _mark_tapped(self, row_id: int, label: str) -> None:
        with self.store.tx() as c:
            c.execute("UPDATE tg_sent SET tapped = ? WHERE id = ? AND tapped IS NULL", (label, row_id))

    def _button_msgs(self, row: dict) -> tuple:
        """The messages a tap on `row` may come from: the tracked one, and the last part of a long one."""
        return (row["msg_id"], self._meta(row["id"]).get("keys")) if row.get("msg_id") else ()

    def on_tap(self, n: dict) -> None:
        qid = n.get("callback_id")
        parsed = R.parse_callback(n.get("data"))
        row = self.row(parsed[0]) if parsed else None
        if row is None or (n.get("msg_id") is not None and n["msg_id"] not in self._button_msgs(row)):
            return self._answer(qid, "This button is no longer in use.")
        if row.get("tapped"):
            return self._answer(qid, f"Already chosen: {row['tapped']}")
        buttons = row.get("buttons") or []
        if parsed[1] >= len(buttons):
            return self._answer(qid, "This button is no longer in use.")
        b = buttons[parsed[1]]
        opt = str(b.get("option") or "")
        ref = row["ref"]
        tap_key = f"tg:tap:{row['id']}"
        if ids.is_id(ref, "Q") and opt.startswith("key:"):
            q = self.store.get_question(ref)
            jid = (q or {}).get("job")
            if not jid:
                return self._answer(qid, "No job linked to this question.")
            key_name = opt[4:]
            ok, msg = self._send_job_key(jid, key_name, f"{tap_key}:key:{key_name}:{n.get('update_id') or ''}", ref)
            self._answer(qid, msg)
            if ok:
                self.wake()
            return
        if ids.is_id(ref, "G") and opt in ("retry", "resume"):
            msg = self._retry(ref, tap_key) if opt == "retry" else self._pause("resume", ref, tap_key)
            if msg.startswith(("Not done:", "No ")):
                self._answer(qid, R.short(msg, 150))
            else:
                self._mark_tapped(row["id"], b["label"])
                self._answer(qid, R.short(msg, 150))
        elif opt.startswith("goal:"):
            parts = opt.split(":", 2)
            if len(parts) != 3 or not ids.is_id(parts[1], "G") or parts[2] not in ("retry", "resume", "stop"):
                return self._answer(qid, "This button is no longer in use.")
            _, gid, act = parts
            if act == "retry":
                msg = self._retry(gid, tap_key)
            elif act == "resume":
                msg = self._pause("resume", gid, tap_key)
            else:
                msg = self._stop_goal(gid, tap_key)
            if msg.startswith(("Not done:", "No ")):
                self._answer(qid, R.short(msg, 150))
            else:
                self._mark_tapped(row["id"], b["label"])
                self._answer(qid, R.short(msg, 150))
        else:
            q = self.store.get_question(ref) if opt == R.ACCEPT_ALL and ids.is_id(ref, "Q") else None
            if q and q.get("questions"):
                ev = self._you("question.answered", asks.body(q["questions"], asks.recommended(q["questions"]),
                                                              "telegram"), key=tap_key, question=ref)
            else:
                ev = self._you("you.tapped", {"ref": ref, "option": opt, "via": "telegram"}, key=tap_key)
            if ev.rejected:
                self._answer(qid, f"Not done: {R.short(ev.rejected, 150)}")
            else:
                self._mark_tapped(row["id"], b["label"])
                self._answer(qid, f"Chosen: {b['label']}")
        try:
            self.refresh(self.row(row["id"]))
        except TelegramError as e:
            self.log.info("edit after a tap failed (the sync retries): %s", self.scrub(str(e)))
        self.wake()

    def _answer(self, qid, text: str) -> None:
        try:
            self.bot.answer_callback(qid, text)
        except TelegramError as e:
            self.log.info("answerCallbackQuery failed: %s", self.scrub(str(e)))

    def on_text(self, n: dict) -> None:
        if not n.get("forwarded"):
            cmd = parse_command(n["text"])
            if cmd is not None:
                return self.on_command(n, *cmd)
        text = self._forward_prefix(n) + n["text"]
        body = {"text": text, "via": "telegram"}
        if n.get("forwarded"):
            body["forwarded"] = True
            if n.get("forwarded_from"):
                body["forwarded_from"] = n["forwarded_from"]
        self._reply_context(n, body)
        self._you("you.said", body, key=f"tg:msg:{n['msg_id']}")

    # --- commands --------------------------------------------------------------------------

    def on_command(self, n: dict, name: str, arg: str) -> None:
        key, mid = f"tg:msg:{n['msg_id']}", n.get("msg_id")
        s = self.store
        html = False
        if name == "now":
            text = format_now({"time": self.clock(), "paused": self._paused(), "goals": s.active_goals(),
                               "parked": s.list_goals(state="parked"),
                               "questions": s.list_questions(state="open", asked_of="you"),
                               "effects": s.list_effects(state="waiting_tap"),
                               "jobs": s.list_jobs(state=list(JOB_ACTIVE))})
        elif name == "goals":
            text = format_goals(s.active_goals() + s.list_goals(state="parked"))
        elif name in ("pause", "resume"):
            text = self._pause(name, arg.split()[0] if arg else None, key)
        elif name == "stop":
            text = self._stop_goal(arg.split()[0] if arg else "", key)
        elif name == "edit":
            text = self._edit_goal(n, arg, key)
        elif name == "screen":
            text, html = self._screen_cmd(n, arg)
        elif name == "retry":
            ref = arg.split()[0] if arg else self._reply_ref(n)
            text = self._retry(ref, key)
        elif name == "cancel":
            ref = arg.split()[0] if arg else self._reply_ref(n)
            text = self._cancel_job(ref, key)
        elif name == "quotas":
            text = self._quotas_summary()
        elif name == "machines":
            text = self._machines_summary()
        elif name == "rules":
            from ..agents import rules as _rules     # standing rules (piece C): list / delete
            evs, text = _rules.command(s, arg.split(), owner_actor=self.owner, via="telegram", key=key,
                                       now=self.clock())
            for e in evs:
                if s.record(e).rejected:
                    text = "Not done."
            if evs:
                _rules.write_file(s, getattr(self.config, "state_dir", None))
        elif name in ("help", "start"):
            text = self.help_text
        elif self._goal_command(name) is not None:
            text = self._start_goal(self._goal_command(name), arg, key)
        else:
            text = f"Unknown command /{name}.\n\n{self.help_text}"
        self.say(text, reply_to=mid, thread=n.get("thread"), html=html)

    def _reply_ref(self, n: dict) -> str:
        if n.get("reply_to"):
            replied = self.row_by_msg(n.get("reply_to"))
            ref = replied["ref"] if replied else None
            if isinstance(ref, str):
                if ids.is_id(ref, "Q"):
                    q = self.store.get_question(ref) or {}
                    return q.get("job") or q.get("goal") or ""
                return ref
        if n.get("thread"):
            gid = self.store.kv_get(KV_THREAD + str(n["thread"]))
            if gid:
                return gid
        return ""

    def _screen_cmd(self, n: dict, arg: str) -> tuple[str, bool]:
        ref = (arg.split()[0] if arg else self._reply_ref(n)).upper()
        if not (ids.is_id(ref, "G") or ids.is_id(ref, "J")):
            return "Usage: /screen G-<n> | J-<n>", False
        s = self.store
        job = None
        goal = None
        if ids.is_id(ref, "J"):
            job = s.get_job(ref)
            if job is None:
                return f"No job {ref}.", False
            goal = s.get_goal(job["goal"]) if job.get("goal") else None
        else:
            goal = s.get_goal(ref)
            if goal is None:
                return f"No goal {ref}.", False
            jobs = s.list_jobs(goal=ref)
            active = [j for j in jobs if j.get("state") in JOB_ACTIVE]
            with_open = [j for j in jobs if s.session_for_job(j["id"]) is not None]
            work = [j for j in jobs if j.get("mode") != "cleanup"]
            job = (active or with_open or work or jobs)[-1] if jobs else None
        sess = None
        if job is not None:
            sess = s.session_for_job(job["id"])
            if sess is None:
                all_s = s.list_sessions(job=job["id"])
                sess = all_s[-1] if all_s else None
        target = (sess.get("terminal_address") or sess.get("terminal_name")) if sess else None
        local_m = getattr(self.config, "machine", None)
        mach = (sess.get("machine") if sess else None) or (job.get("machine") if job else None)
        backend = (sess.get("backend") or "hc") if sess else None
        raw = None
        if sess and not sess.get("closed") and backend == "hc" and target and (not local_m or not mach or mach == local_m):
            raw = self._read_hc_screen(target, lines=60)
        if raw is not None:
            tail = "\n".join(R._scrubbed(self.scrub, raw).rstrip().splitlines()[-60:])
        else:
            bits = []
            if goal:
                bits.append(f"Goal {goal['id']}: {goal.get('state')} (step {goal.get('step') or '-'})")
            if job:
                bits.append(f"Job {job['id']}: {job.get('state')} (worker {job.get('worker') or '-'})")
            if sess:
                st = sess.get("status") or ("closed" if sess.get("closed") else "unknown")
                bits.append(f"Session {sess['id']} ({sess.get('terminal_name') or target or '-'}): {st}")
            if job and job.get("progress"):
                bits.append(f"Progress: {job['progress']}")
            res = (job or {}).get("result") or {}
            if isinstance(res, dict) and res.get("summary"):
                bits.append(f"Summary: {res['summary']}")
            tail = R._scrubbed(self.scrub, "\n".join(bits) or "No screen available.")
        if len(tail) > 3200:
            tail = "…\n" + tail[-3200:]
        label_id = job["id"] if job else ref
        title = (sess or {}).get("title") or (sess or {}).get("terminal_name") or (goal or {}).get("title") or ""
        head = f"<b>Screen {R.H.code(label_id)}</b>" + (f" · {R.H.esc(R.short(title, 60))}" if title else "")
        return f"{head}\n<pre>{R.H.esc(tail or '(empty)')}</pre>", True

    def _retry(self, ref: str, key: str) -> str:
        ref = str(ref or "").strip().upper()
        s = self.store
        if ids.is_id(ref, "J"):
            j = s.get_job(ref)
            if j is None:
                return f"No job {ref}."
            g = s.get_goal(j["goal"]) if j.get("goal") else None
        elif ids.is_id(ref, "G"):
            g = s.get_goal(ref)
            if g is None:
                return f"No goal {ref}."
            cands = [x for x in s.list_jobs(goal=ref) if x.get("state") in ("failed", "lost", "waiting")]
            if not cands:
                if g.get("state") == "parked":
                    ev = self._you("goal.state", {"state": "open", "reason": "reopened by the owner via telegram"},
                                   key=f"{key}:open", goal=ref)
                    return f"Not done: {R.short(ev.rejected, 150)}" if ev.rejected else f"Reopened {ref}."
                return f"No failed, lost, or waiting job on {ref}."
            j = cands[-1]
        else:
            return "Usage: /retry G-<n> | J-<n>"
        if j["state"] not in ("failed", "lost", "waiting"):
            return f"{j['id']} is {j['state']} (cannot retry)."
        attempt = (j.get("attempt") or 1) + 1
        ev = self._you("job.retry", {"attempt": attempt}, key=key, job=j["id"])
        if ev.rejected:
            return f"Not done: {R.short(ev.rejected, 150)}"
        if g and g.get("state") == "parked":
            self._you("goal.state", {"state": "open", "reason": "retried by the owner via telegram"},
                      key=f"{key}:open", goal=g["id"])
        return f"Retrying {j['id']} (attempt {attempt})."

    def _cancel_job(self, jid: str, key: str) -> str:
        jid = str(jid or "").strip().upper()
        if not ids.is_id(jid, "J"):
            return "Usage: /cancel J-<n>"
        j = self.store.get_job(jid)
        if j is None:
            return f"No job {jid}."
        if j["state"] not in JOB_ACTIVE:
            return f"{jid} is already {j['state']}."
        ev = self._you("job.cancelled", {"reason": "cancelled by the owner via telegram"}, key=key, job=jid)
        return f"Not done: {R.short(ev.rejected, 150)}" if ev.rejected else f"Cancelled {jid}."

    def _quotas_summary(self) -> str:
        from ..quota import QuotaTracker
        now = self.clock()
        tracker = QuotaTracker(self.store, self.config, clock=self.clock)
        rows = tracker.all_effective(now, registry=self.registry)
        if not rows:
            return "No quota data recorded yet."
        lines = ["Quotas:"]
        for r in rows:
            ag = r.get("agent") or "?"
            acct = r.get("account") or "default"
            st = r.get("status") or "unknown"
            pct = r.get("effective_remaining_pct")
            if st == "cooldown":
                tail = f"cooldown ({r.get('cooldown_in') or r.get('cooldown_until') or 'active'})"
            elif pct is not None:
                reset = f", resets in {r['resets_in']}" if r.get("resets_in") else ""
                tail = f"{round(pct)}% left · {st}{reset}"
            else:
                tail = st
            lines.append(f"- {ag} ({acct}): {tail}")
        return "\n".join(lines)

    def _machines_summary(self) -> str:
        now = self.clock()
        seen: dict[str, str] = {}
        for prefix in ("fold:runner:", "api:machine:"):
            for k in self.store.kv_keys(prefix):
                m, ts = k[len(prefix):], self.store.kv_get(k)
                if ts and ts > seen.get(m, ""):
                    seen[m] = ts
        names = []
        if self.config is not None:
            from ..config import machine_names
            for m in [getattr(self.config, "machine", None), *machine_names(self.config)]:
                if m and m not in names:
                    names.append(m)
        for k in self.store.kv_keys("api:caps:"):
            m = k[len("api:caps:"):]
            if m not in names:
                names.append(m)
        for m in sorted(seen):
            if m not in names:
                names.append(m)
        if not names:
            return "No machines registered."
        lines = ["Machines:"]
        for m in names:
            raw = self.store.kv_get(f"api:caps:{m}")
            try:
                caps = json.loads(raw) if raw else {}
            except ValueError:
                caps = {}
            last = seen.get(m) or caps.get("ts")
            online = bool(last and ids.seconds_between(now, last) <= MACHINE_ONLINE_S)
            paused = bool(self.store.paused("all", m) or caps.get("paused"))
            state = "paused" if paused else ("online" if online else "offline")
            workers = caps.get("workers") if isinstance(caps.get("workers"), dict) else {}
            slots = []
            for wn, w in sorted(workers.items()):
                if isinstance(w, dict):
                    cap = w.get("cap")
                    free = w.get("free")
                    if isinstance(cap, int) and isinstance(free, int):
                        slots.append(f"{wn} {free}/{cap} free")
            detail = f" · {', '.join(slots)}" if slots else ""
            lines.append(f"- {m}: {state}{detail}")
        return "\n".join(lines)

    def _paused(self) -> list:
        return [k[len("fold:paused:"):] for k in self.store.kv_keys("fold:paused:")]

    def _pause(self, name: str, scope: str | None, key: str) -> str:
        if scope and ids.is_id(scope.upper()):
            scope = scope.upper()
        body = {"scope": scope} if scope else {}
        ev = self._you("core.paused" if name == "pause" else "core.resumed", body, key=key)
        if ev.rejected:
            return f"Not done: {ev.rejected}"
        what = scope or "all"
        if name == "resume" and ids.is_id(scope, "G"):
            g = self.store.get_goal(scope)
            if g and g["state"] == "parked":
                self._you("goal.state", {"state": "open", "reason": "resumed by the owner via telegram"},
                          key=f"{key}:open", goal=scope)
        return f"{'Paused' if name == 'pause' else 'Resumed'} {what}."

    def _stop_goal(self, gid: str, key: str) -> str:
        gid = gid.upper()
        if not ids.is_id(gid, "G"):
            return "Usage: /stop G-<n>"
        g = self.store.get_goal(gid)
        if g is None:
            return f"No goal {gid}."
        if g["state"] in ("done", "dropped"):
            return f"{gid} is already {g['state']}."
        ev = self._you("goal.state", {"state": "dropped", "reason": "stop by the owner via telegram"},
                       key=key, goal=gid)
        return f"Not done: {ev.rejected}" if ev.rejected else f"Stopped {gid}."

    def _edit_goal(self, n: dict, arg: str, key: str) -> str:
        """`/edit G-n <new words>` (or replying to a goal card with `/edit <new words>`):
        updates a queued goal's message before it starts."""
        arg = arg.strip()
        gid, words = "", ""
        parts = arg.split(None, 1)
        if parts and ids.is_id(parts[0].upper(), "G"):
            gid = parts[0].upper()
            words = parts[1].strip() if len(parts) > 1 else ""
        elif n.get("reply_to"):
            replied = self.row_by_msg(n.get("reply_to"))
            ref = replied["ref"] if replied else None
            if isinstance(ref, str) and ids.is_id(ref, "G"):
                gid, words = ref, arg
        if not gid or not words:
            return "Usage: /edit G-<n> <new message> (or reply to a goal card with /edit <new message>)"
        g = self.store.get_goal(gid)
        if g is None:
            return f"No goal {gid}."
        if g["state"] in ("done", "dropped"):
            return f"{gid} is already {g['state']}."
        wf = self._workflow(g.get("workflow"), g.get("kind"))
        if wf is not None and not getattr(wf, "allow_edit_words", False):
            return f"{gid} ({g.get('workflow')}) does not support updating its message."
        ev = self._you("goal.words", {"words": words}, key=key, goal=gid)
        if ev.rejected:
            return f"Not done: {R.short(ev.rejected, 150)}"
        ng = self.store.get_goal(gid) or g
        return f"Updated {gid}: {ng.get('title') or gid}"

    # --- tg_sent rows ----------------------------------------------------------------------

    @staticmethod
    def _row_dict(cur, r) -> dict:
        d = dict(zip([c[0] for c in cur.description], r))
        try:
            d["buttons"] = json.loads(d["buttons"]) if d.get("buttons") else []
        except ValueError:
            d["buttons"] = []
        return d

    def _rows(self, sql: str, args=()) -> list:
        with self.store._lock:
            cur = self.store.conn.execute(sql, args)
            return [self._row_dict(cur, r) for r in cur.fetchall()]

    def row(self, rid) -> dict | None:
        r = self._rows("SELECT * FROM tg_sent WHERE id = ?", (rid,))
        return r[0] if r else None

    def find(self, ref: str, kind: str) -> dict | None:
        r = self._rows("SELECT * FROM tg_sent WHERE ref = ? AND kind = ? AND msg_id IS NOT NULL "
                       "ORDER BY id DESC LIMIT 1", (ref, kind))
        return r[0] if r else None

    def row_by_msg(self, msg_id) -> dict | None:
        r = self._rows("SELECT * FROM tg_sent WHERE msg_id = ? ORDER BY id DESC LIMIT 1", (msg_id,))
        return r[0] if r else None

    def _meta(self, rid) -> dict:
        v = self.store.kv_get(KV_ROW + str(rid))
        return json.loads(v) if v else {}

    def _set_meta(self, rid, **kw) -> None:
        m = self._meta(rid)
        m.update(kw)
        self.store.kv_set(KV_ROW + str(rid), json.dumps(m, sort_keys=True))

    # --- outgoing --------------------------------------------------------------------------

    def quiet(self, view: R.View, now: str | None = None) -> bool:
        return view.quiet or in_quiet(self.quiet_spec, now or self.clock(), self.tz)

    def msg_for_said(self, ref) -> int | None:
        """The Telegram message id of a `you.said` seq (its event key is `tg:msg:<id>`), else None."""
        try:
            seq = int(ref)
        except (TypeError, ValueError):
            return None
        ev = self.store.get_event(seq) if seq > 0 else None
        key = getattr(ev, "key", None) or ""
        if getattr(ev, "type", None) != "you.said" or not key.startswith("tg:msg:"):
            return None
        try:
            return int(key[len("tg:msg:"):])
        except ValueError:
            return None

    def say(self, text: str, reply_to=None, thread=None, *, html: bool = False) -> int | None:
        """An untracked message (a command reply). Never raises."""
        mid = None
        try:
            parts = (R.finish(R.View("text", text), 0, self.scrub).parts
                     if html else R.plain(text, self.scrub))
            for i, part in enumerate(parts):
                m = self._send(part, None, quiet=i > 0 or in_quiet(self.quiet_spec, self.clock(), self.tz),
                               reply_to=reply_to if i == 0 else mid, thread=thread)
                mid = mid or m
        except TelegramError as e:
            self.log.warning("telegram send failed: %s", self.scrub(str(e)))
        return mid

    # --- topics ------------------------------------------------------------------------------

    def _root(self, gid) -> str | None:
        """The top goal of `gid` (a child goal shares its parent's topic)."""
        seen = set()
        while gid and gid not in seen and len(seen) < 20:
            seen.add(gid)
            g = self.store.get_goal(gid)
            if g is None:
                return None
            if not g.get("parent"):
                return gid
            gid = g["parent"]
        return None

    def _goal_of(self, kind: str, ref: str) -> str | None:
        s = self.store
        if ids.is_id(ref, "G"):
            return ref
        if kind == "question":
            return (s.get_question(ref) or {}).get("goal")
        if kind == "approval":
            return (s.get_effect(ref) or {}).get("goal")
        if kind == "pr_ready":
            return (s.get_job(ref) or {}).get("goal")
        return None

    def thread_for(self, gid, *, create: bool = False, title: str = "") -> int | None:
        """The topic of `gid`'s root goal; created when `create` (its card's first send). None when
        topics are off, the goal has none, or its topic is gone."""
        if not self.topics_on or not gid:
            return None
        root = self._root(gid)
        if not root:
            return None
        v = self.store.kv_get(KV_TOPIC + root)
        if v == "gone":
            return None
        if v:
            return int(v)
        if not create or root != gid:
            return None
        g = self.store.get_goal(root) or {}
        name = R.short(self.fmt.plain(f"{root} {title or g.get('title') or ''}"), 128)
        try:
            tid = self.bot.create_topic(name)
        except TelegramError as e:
            if _waits(e):
                raise
            if topics_refused(e):
                # Topics are off for the bot: main chat for the rest of this run, no goal marked.
                self.topics_on = False
                self.log.warning("telegram topics refused; main chat until restart: %s", self.scrub(str(e)))
            else:
                self.log.warning("telegram topic for %s not created: %s", root, self.scrub(str(e)))
            return None
        if not tid:
            return None
        self.store.kv_set(KV_TOPIC + root, str(tid))
        self.store.kv_set(KV_THREAD + str(tid), root)
        return tid

    def _topic_gone(self, thread) -> None:
        gid = self.store.kv_get(KV_THREAD + str(thread))
        if gid:
            self.store.kv_set(KV_TOPIC + gid, "gone")
        self.log.info("telegram topic %s is gone: main chat from now on", thread)

    def _send(self, text: str, rows, *, quiet: bool, reply_to=None, thread=None) -> int:
        """One HTML message; into `thread` when given, the main chat when that topic is gone."""
        try:
            return self.bot.send(text, rows, quiet=quiet, reply_to=reply_to, html=True, thread=thread)
        except TelegramError as e:
            if not thread or not thread_gone(e):
                raise
            self._topic_gone(thread)
            return self.bot.send(text, rows, quiet=quiet, reply_to=None, html=True, thread=None)

    def post(self, ref: str, kind: str, view: R.View, *, reply_to=None, meta: dict | None = None,
             goal: str | None = None) -> int:
        """Send `view` as a new tracked message; returns its tg_sent id. Raises TelegramError
        (and then leaves no row: there is never a row for a message the owner did not get).
        `goal` (default: the ref's own goal) picks the topic when topics are on."""
        with self._lock:
            now = self.clock()
            gid = goal or self._goal_of(kind, ref)
            thread = self.thread_for(gid, create=kind == "started") if gid else None
            with self.store.tx() as c:
                rid = c.execute("INSERT INTO tg_sent(ts, msg_id, ref, kind, buttons, tapped) VALUES(?,?,?,?,?,?)",
                                (now, None, ref, kind, "[]", None)).lastrowid
            out = R.finish(view, rid, self.scrub)
            several = len(out.parts) > 1        # then the last part gets the buttons: there the reading ends
            try:
                mid = self._send(out.parts[0], None if several else out.rows, quiet=self.quiet(view, now), reply_to=reply_to,
                                 thread=thread)
            except BaseException:
                with self.store.tx() as c:
                    c.execute("DELETE FROM tg_sent WHERE id = ?", (rid,))
                raise
            with self.store.tx() as c:
                c.execute("UPDATE tg_sent SET msg_id = ?, buttons = ? WHERE id = ?",
                          (mid, json.dumps(out.buttons, sort_keys=True), rid))
            if meta:
                self._set_meta(rid, **meta)
            if self.console:
                self.store.kv_set(KV_CONSOLE + str(rid), "1")
            if several:
                self.store.kv_set(KV_PARTS + str(rid), json.dumps(
                    {"ref": ref, "kind": kind, "reply_to": mid, "next": 2, "tries": 0, "thread": thread,
                     "parts": out.parts[1:], "rows": out.rows}, sort_keys=True))
            # After the queue: stopped before it, the row has no digest, and the next sync puts the buttons on part 1.
            self._set_meta(rid, digest=out.digest())
            if several:
                try:
                    self.send_parts(rid)
                except TelegramError as e:
                    self.log.warning("telegram parts of %s %s wait for the next sync: %s", kind, ref,
                                     self.scrub(str(e)))
            if self.console:
                self.log.info("telegram (console) %s %s: %s", kind, ref, R.short(out.parts[0], 200))
            return rid

    def send_parts(self, rid) -> None:
        """Send the queued parts 2..n of row `rid` in order. A failed part stays queued with the
        ones after it and the next sync tries again; a part the message itself makes fail is let
        go after PART_TRIES. The last one gets the buttons; when it is let go, the first part does.
        Raises the TelegramError of the part that failed."""
        key = KV_PARTS + str(rid)
        with self._lock:
            raw = self.store.kv_get(key)
            if not raw or (self.console and not self.store.kv_get(KV_CONSOLE + str(rid))):
                return          # nothing waits, or a live bot sent the message: its parts are for that one
            q = json.loads(raw)
            moves = "rows" in q         # not in the queue of an older core: its first part has the buttons
            while q["parts"]:
                last = moves and len(q["parts"]) == 1
                rows = self._rows_now(rid, q["rows"]) if last else None
                try:
                    pm = self._send(q["parts"][0], rows, quiet=True,
                                    reply_to=q["reply_to"], thread=q.get("thread"))
                except TelegramError as e:
                    q["tries"] += 1
                    if not _waits(e) and q["tries"] >= PART_TRIES:
                        self.log.warning("telegram gave up on part %d of %s %s: %s", q["next"], q["kind"],
                                         q["ref"], self.scrub(str(e)))
                        q["parts"].pop(0)
                        q["next"] += 1
                        q["tries"] = 0
                        continue
                    self.store.kv_set(key, json.dumps(q, sort_keys=True))
                    raise
                with self.store.tx() as c:
                    prid = c.execute("INSERT INTO tg_sent(ts, msg_id, ref, kind, buttons, tapped) "
                                     "VALUES(?,?,?,?,?,?)", (self.clock(), pm, q["ref"], f"part:{q['kind']}",
                                                             "[]", None)).lastrowid
                if self.console:
                    self.store.kv_set(KV_CONSOLE + str(prid), "1")
                if last:
                    moves = False
                    if rows:
                        self._set_meta(rid, keys=pm)
                q["parts"].pop(0)
                q["next"] += 1
                q["tries"] = 0
                self.store.kv_set(key, json.dumps(q, sort_keys=True) if q["parts"] else None)
            if moves:
                self._rows_to_first(rid, key, q)
            self.store.kv_set(key, None)

    def _rows_now(self, rid, rows: list) -> list:
        """The buttons of row `rid` as they are now: it may have been answered since it was queued.
        `rows` when its kind is not rendered from state."""
        row = self.row(rid)
        view = self.view_for(row) if row else None
        return R.finish(view, rid, self.scrub, show_buttons=not row.get("tapped")).rows if view else rows

    def _rows_to_first(self, rid, key: str, q: dict) -> None:
        """The last part could not be sent: its buttons go to the first. Tried again like a part."""
        try:
            self.bot.edit_rows(q["reply_to"], self._rows_now(rid, q["rows"]))
        except TelegramError as e:
            q["tries"] += 1
            if _waits(e) or q["tries"] < PART_TRIES:
                self.store.kv_set(key, json.dumps(q, sort_keys=True))
                raise
            self.log.warning("telegram gave up on the buttons of %s %s: %s", q["kind"], q["ref"], self.scrub(str(e)))

    def refresh(self, row: dict | None) -> bool:
        """Re-render a tracked message from state and edit it when it changed."""
        if row is None or not row.get("msg_id"):
            return False
        if self.console and not self.store.kv_get(KV_CONSOLE + str(row["id"])):
            # A live bot sent it: leave it and its digest alone; the next live sync edits it.
            self.store.kv_set(KV_STALE + str(row["id"]), "1")
            return False
        view = self.view_for(row)
        if view is None:
            return False
        if row.get("tapped") and row["kind"] != "question":
            view.footer = f"Chosen: {row['tapped']}" + (f" · {view.footer}" if view.footer else "")
        with self._lock:
            out = R.finish(view, row["id"], self.scrub, show_buttons=not row.get("tapped"))
            digest_changed = self._meta(row["id"]).get("digest") != out.digest()
            buttons_changed = bool(out.buttons) and (row.get("buttons") or []) != out.buttons
            if not digest_changed and not buttons_changed:
                return False
            if digest_changed:
                keys = self._meta(row["id"]).get("keys")
                queued = "rows" in json.loads(self.store.kv_get(KV_PARTS + str(row["id"])) or "{}")
                if keys:
                    self.bot.edit_rows(keys, out.rows)
                self.bot.edit(row["msg_id"], out.parts[0], None if keys or queued else out.rows, html=True)
                self._set_meta(row["id"], digest=out.digest())
            if buttons_changed:
                with self.store.tx() as c:
                    c.execute("UPDATE tg_sent SET buttons = ? WHERE id = ?",
                              (json.dumps(out.buttons, sort_keys=True), row["id"]))
            return True

    def view_for(self, row: dict) -> R.View | None:
        """The current view of a tracked message, from state."""
        kind, ref, s = row["kind"], row["ref"], self.store
        if kind == "question":
            q = s.get_question(ref)
            if q is None:
                return None
            goal = s.get_goal(q["goal"]) if q.get("goal") else None
            qv = question_view(s, self.registry, q)
            parent_goal = s.get_goal(goal["parent"]) if goal and goal.get("parent") else None
            if parent_goal:
                qv = {**qv, "parent_id": parent_goal.get("id"), "parent_title": parent_goal.get("title")}
            return R.render_question(qv, goal, self.fmt)
        if kind == "approval":
            e = s.get_effect(ref)
            if not e:
                return None
            d = self.describe(e)
            fx = self_fix_status(s, e.get("goal"), since=e.get("created")) if isinstance(d, dict) and d.get("broken") else None
            return R.render_approval(e, d, s.get_goal(e["goal"]) if e.get("goal") else None,
                                     self.fmt, self_fix=fx)
        if kind == "started":
            g = s.get_goal(ref)
            return R.render_started(g, self._announce_text(g), self.fmt) if g else None
        if kind == "result":
            g = s.get_goal(ref)
            return R.render_result(g, self._last_result(ref), self.fmt, effects=s.list_effects(goal=ref),
                                   children=s.list_goals(parent=ref)) if g else None
        if kind == "pr_ready":
            j = s.get_job(ref)
            return R.render_pr_ready(j, s.get_goal(j["goal"]) if j.get("goal") else None, self.fmt) if j else None
        if kind == "problem":
            reason = self._meta(row["id"]).get("reason", "")
            if ids.is_id(ref, "G"):
                g = s.get_goal(ref)
                return R.render_goal_problem(g, reason, self.fmt) if g else None
            if ref.startswith("runner:"):
                resolved = "" if s.kv_get("fold:paused:" + ref) else "Resumed."
                return R.render_problem(reason, resolved, self.fmt)
        return None

    def describe(self, effect: dict) -> dict:
        if self._describe is not None:
            try:
                return self._describe(effect)
            except Exception as e:
                self.log.warning("describe %s failed: %s", effect.get("id"), self.scrub(f"{type(e).__name__}: {e}"))
                # Never the raw payload: he cannot judge JSON (G-83, 2026-11-24). Its adapter
                # refuses this payload, so Send would only fail; the card says why instead.
                return effect.get("describe") or {"broken": self.scrub(str(e))[:300]}
        return effect.get("describe") or {"target": effect.get("kind"), "draft": json.dumps(
            effect.get("payload") or {}, sort_keys=True)[:3000]}     # no describer: only in tests

    def _last_result(self, gid: str) -> dict | None:
        # a talk job's "talk turn delivered" is not the goal's result (round 3 keep/talk jobs)
        jobs = [j for j in self.store.list_jobs(goal=gid) if j.get("result") and j.get("mode") != "talk"]
        # a cleanup job's "cleaned" says nothing about the work; the job before it does (G-116)
        work = [j for j in jobs if j.get("step") != "cleanup"]
        return (work or jobs)[-1] if jobs else None

    # --- sync: state -> messages -------------------------------------------------------------

    def _defer_broken_approval(self, eid: str) -> bool:
        """Hold a brand-new broken tap card on Telegram while auto-fix starts or runs."""
        e = self.store.get_effect(eid)
        if not e or e.get("state") != "waiting_tap":
            return False
        d = self.describe(e)
        if not isinstance(d, dict) or not d.get("broken"):
            return False
        fx = self_fix_status(self.store, e.get("goal"), since=e.get("created"))
        if fx and fx.get("status") in ("running", "queued"):
            return True
        if fx and fx.get("status") == "ended":
            return False
        if self.BROKEN_GRACE_S > 0 and e.get("created"):
            age = ids.seconds_between(self.clock(), e["created"])
            if 0 <= age < self.BROKEN_GRACE_S:
                return True
        return False

    def ensure(self, ref: str, kind: str, view_fn, meta: dict | None = None) -> None:
        """One message per ref: edit the tracked one, or send it when there is none."""
        row = self.find(ref, kind)
        if row is not None:
            self.refresh(row)
            return
        if self.store.kv_get(f"{KV_GAVEUP}{kind}:{ref}"):
            return
        if kind == "approval" and self._defer_broken_approval(ref):
            return
        view = view_fn()
        if view is None:
            return
        try:
            self.post(ref, kind, view, meta=meta)
        except TelegramError as e:
            if _waits(e):
                raise
            self.store.kv_set(f"{KV_GAVEUP}{kind}:{ref}", self.scrub(str(e))[:500])
            self.log.warning("telegram gave up on %s %s: %s", kind, ref, self.scrub(str(e)))

    def _post_once(self, done_key: str, ref: str, kind: str, view: R.View, meta: dict) -> None:
        """A message raised by one event (a problem): sent once, even across restarts."""
        if self.store.kv_get(done_key):
            return
        try:
            self.post(ref, kind, view, meta=meta)
        except TelegramError as e:
            if _waits(e):
                raise
            self.log.warning("telegram gave up on %s %s: %s", kind, ref, self.scrub(str(e)))
        self.store.kv_set(done_key, "1")

    def _refresh_card(self, gid: str) -> None:
        """The goal card follows its step, facts and links (one edit, only when it changed)."""
        row = self.find(gid, "started")
        if row is not None:
            self.refresh(row)

    def _refresh_ref(self, ref: str) -> None:
        for kind in ("question", "approval", "started", "result", "pr_ready", "problem"):
            row = self.find(ref, kind)
            if row is not None:
                self.refresh(row)

    def _owner_goal(self, ev) -> bool:
        b = ev.body
        if b.get("parent") or not self._announced(b.get("kind"), b.get("workflow")):
            return False
        # A front door CreateGoal comes back as actor/source "core"; only goals started from the
        # owner's words carry `words` (schedule and child goals do not).
        if (ev.actor in (self.owner, "you", "agent:frontdoor")
                or ev.source in ("telegram", "cli", "board")
                or bool(str(b.get("words") or "").strip())):
            return True
        if b.get("by") == "you":
            return True
        # Fallback for goals recorded before `by`: a proposal the owner tapped `start` on (key `<Q-n>:start`).
        m = _PROPOSAL_KEY.match(ev.key or "")
        q = self.store.get_question(m.group(1)) if m else None
        return bool(q and q.get("asked_of") == "you" and q.get("state") == "answered")

    def _log_once(self, what: str, e: Exception) -> None:
        """For an error that would come back every sync: each distinct line is logged once, until it works."""
        line = f"{what}: {type(e).__name__}: {e}"
        if self._once.first(what, line):
            self.log.exception("telegram: %s", self.scrub(line))

    def _workflow(self, name=None, kind=None):
        if self.registry is None:
            return None
        what = f"workflow {name or kind} not looked up"
        try:
            wf = (self.registry.workflow(name) if name else None) or \
                (self.registry.workflow_for_kind(kind) if kind else None)
        except Exception as e:
            self._log_once(what, e)
            return None
        self._once.forget(what)
        return wf

    def _announced(self, kind, workflow=None) -> bool:
        """A workflow with `announce = false` (the core pack's `notify`), or an intake row with
        `announce = false`, gets no Started or Result message: its goal is itself one message."""
        if announce_of(self._workflow(workflow, kind)) is False:
            return False
        if self.registry is None or not kind:
            return True
        try:
            rows = self.registry.intake()
        except Exception as e:
            self._log_once("intake rows not read", e)
            return True
        self._once.forget("intake rows not read")
        return not any(r.get("kind") == kind and r.get("announce") is False for r in rows)

    def _announce_text(self, goal: dict) -> str | None:
        """The workflow's own `announce` text for this goal (it replaces "Started"), or None."""
        try:
            return announce_text(self._workflow(goal.get("workflow"), goal.get("kind")), goal)
        except Exception:
            self.log.exception("announce text of %s failed", goal.get("id"))
            return None

    def _retire_console_rows(self) -> None:
        """Live again after a console period: those rows hold fake msg_ids that may match unrelated
        real messages, so they lose their msg_id (no edit, tap or reply can reach them) and what is
        still current is sent for real. Open questions and approvals come back through the sweep."""
        for key in self.store.kv_keys(KV_CONSOLE):
            self.store.kv_set(KV_PARTS + key[len(KV_CONSOLE):], None)
            row = self.row(key[len(KV_CONSOLE):])
            if row is not None:
                with self.store.tx() as c:
                    c.execute("UPDATE tg_sent SET msg_id = NULL WHERE id = ?", (row["id"],))
                kind, ref = row["kind"], row["ref"]
                if kind == "started":
                    g = self.store.get_goal(ref)
                    if g and g["state"] not in ("done", "dropped"):
                        self.ensure(ref, kind, self._view(kind, ref))
                elif kind == "pr_ready":
                    j = self.store.get_job(ref)
                    g = self.store.get_goal(j["goal"]) if j and j.get("goal") else None
                    if j and (g is None or g["state"] not in ("done", "dropped")):
                        self.ensure(ref, kind, self._view(kind, ref))
            self.store.kv_set(key, None)

    def sync(self, now: str | None = None) -> None:
        """One pass: events since the cursor, then every open item that has no message yet."""
        now = now or self.clock()
        if self._backoff_until and now < self._backoff_until:
            return
        self._backoff_until = None
        self._tried = set()
        try:
            if not self.console:
                self._retire_console_rows()
                for key in self.store.kv_keys(KV_STALE):
                    rid = key[len(KV_STALE):]
                    self._guarded(f"stale {rid}", self.refresh, self.row(rid))
                    self.store.kv_set(key, None)
            for key in self.store.kv_keys(KV_PARTS):
                rid = key[len(KV_PARTS):]
                self._guarded(f"parts {rid}", self.send_parts, rid)
            self._sync_events()
            s = self.store
            for q in s.list_questions(state="open", asked_of="you"):
                self._guarded(f"question {q['id']}", self.ensure, q["id"], "question", self._view("question", q["id"]))
            for e in s.list_effects(state="waiting_tap"):
                self._guarded(f"approval {e['id']}", self.ensure, e["id"], "approval", self._view("approval", e["id"]))
            self._skipped.keep(self._tried)     # the others are over: their event is behind the cursor, say
        except TelegramError as e:
            wait = e.retry_after or (ACCOUNT_WAIT_S if getattr(e, "account", False) else 30)
            self._backoff_until = ids.add_seconds(now, wait)
            self.log.warning("telegram send failed; waiting %ss: %s", wait, self.scrub(str(e)))

    def _sync_events(self) -> None:
        cursor = int(self.store.kv_get(KV_CURSOR) or 0)
        while True:
            evs = self.store.events(after=cursor, limit=self.BATCH)
            if not evs:
                return
            for ev in evs:
                if not ev.rejected:
                    self._guarded(f"event {ev.seq} ({ev.type})", self._on_event, ev)
                cursor = ev.seq
                self.store.kv_set(KV_CURSOR, str(cursor))

    def _guarded(self, what: str, fn, *args) -> None:
        """Run one step of the sync. A TelegramError that means "wait" goes up (the pass backs off);
        any other error, a message-specific Telegram one included, is logged once per item and
        skipped, so one bad row cannot stall the rest."""
        self._tried.add(what)
        try:
            fn(*args)
        except TelegramError as e:
            if _waits(e):
                raise
            if self._skipped.first(what):
                self.log.warning("telegram sync skipped %s: %s", what, self.scrub(str(e)))
        except Exception:
            if self._skipped.first(what):
                self.log.exception("telegram sync skipped %s", what)

    def _view(self, kind: str, ref: str):
        return lambda: self.view_for({"kind": kind, "ref": ref, "id": 0})

    def _refresh_stuck_approvals(self, gid: str) -> None:
        g = self.store.get_goal(gid)
        stuck = ((g or {}).get("inputs") or {}).get("stuck")
        if not stuck:
            return
        for e in self.store.list_effects(goal=str(stuck), state="waiting_tap"):
            self._refresh_ref(e["id"])

    def _find_pr_ready_for_goal(self, gid: str) -> dict | None:
        jobs = [j["id"] for j in self.store.list_jobs(goal=gid) if j.get("id")]
        if not jobs:
            return None
        placeholders = ",".join("?" for _ in jobs)
        rows = self._rows(
            f"SELECT * FROM tg_sent WHERE kind = 'pr_ready' AND msg_id IS NOT NULL "
            f"AND ref IN ({placeholders}) ORDER BY id DESC LIMIT 1",
            tuple(jobs),
        )
        return rows[0] if rows else None

    def _sync_pr_ready(self, jid: str, gid: str | None) -> None:
        """One `pr_ready` card per goal: follow-up jobs (e.g. talk/restack rounds) edit the
        existing card in place instead of ringing with a duplicate; already-merged or finished
        goals send no `pr_ready` card."""
        j = self.store.get_job(jid)
        goal_id = gid or (j or {}).get("goal")
        if goal_id:
            g = self.store.get_goal(goal_id)
            if g is not None:
                pr_state = str(((g.get("facts") or {}).get("pr") or {}).get("state") or "").lower()
                if g.get("state") in ("done", "dropped") or pr_state == "merged":
                    return
            existing = self._find_pr_ready_for_goal(goal_id)
            if existing is not None:
                if existing.get("ref") != jid:
                    with self._lock:
                        with self.store.tx() as c:
                            c.execute("UPDATE tg_sent SET ref = ? WHERE id = ?", (jid, existing["id"]))
                        existing = dict(existing, ref=jid)
                self.refresh(existing)
                return
        self.ensure(jid, "pr_ready", self._view("pr_ready", jid))

    def _on_event(self, ev) -> None:
        t, b = ev.type, ev.body
        if t == "goal.created" and ev.goal:
            if self._owner_goal(ev):
                self.ensure(ev.goal, "started", self._view("started", ev.goal))
            self._refresh_stuck_approvals(ev.goal)
        elif t == "goal.state" and ev.goal:
            if b.get("state") == "parked" and ev.actor not in (self.owner, "you"):
                k = KV_PROBLEM + str(ev.seq)
                g = self.store.get_goal(ev.goal)
                if g:
                    reason = str(b.get("reason") or "")
                    self._post_once(k, ev.goal, "problem", R.render_goal_problem(g, reason, self.fmt),
                                    {"reason": reason})
            if b.get("state") == "done" and self.find(ev.goal, "started"):
                self.ensure(ev.goal, "result", self._view("result", ev.goal))
            self._refresh_ref(ev.goal)
            self._refresh_stuck_approvals(ev.goal)
        elif t == "question.routed" and ev.question:
            if b.get("to") == "you":
                q = self.store.get_question(ev.question)
                if q and q["state"] == "open":
                    self.ensure(ev.question, "question", self._view("question", ev.question))
            else:
                self._refresh_ref(ev.question)
        elif t in ("question.answered", "question.withdrawn", "you.tapped") and (ev.question or b.get("ref")):
            self._refresh_ref(ev.question or b.get("ref"))
        elif t.startswith("effect.") and b.get("effect"):
            e = self.store.get_effect(b["effect"])
            if t == "effect.requested" and e and e["state"] == "waiting_tap":
                self.ensure(e["id"], "approval", self._view("approval", e["id"]))
            else:
                self._refresh_ref(b["effect"])
            if t == "effect.reconciled" and e and e.get("goal"):
                gid = e["goal"]
                row = self.find(gid, "result")
                if row:
                    self.refresh(row)
                elif self.find(gid, "started") and (self.store.get_goal(gid) or {}).get("state") == "done":
                    self.ensure(gid, "result", self._view("result", gid))
        elif t in ("goal.step", "goal.fact", "goal.words") and ev.goal:
            self._refresh_card(ev.goal)
        elif t == "job.result" and ev.job and R.pr_output(b):
            self._sync_pr_ready(ev.job, ev.goal)
            if ev.goal:
                self._refresh_card(ev.goal)
        elif t in ("core.paused", "core.resumed") and str(b.get("scope") or "").startswith("runner:"):
            scope = b["scope"]
            if t == "core.paused":
                k = KV_PROBLEM + str(ev.seq)
                reason = str(b.get("text") or b.get("reason") or f"{scope} paused")
                self._post_once(k, scope, "problem", R.render_problem(reason, "", self.fmt), {"reason": reason})
            else:
                row = self.find(scope, "problem")
                if row:
                    self.refresh(row)


def create_service(daemon):
    """The daemon's hook: the service, with `telegram.send` registered on the effect worker."""
    from .effect import TelegramSend
    svc = TelegramService(daemon.store, daemon.config, registry=daemon.registry,
                          describe=daemon.effects.describe, clock=daemon.clock,
                          log=daemon.log.getChild("telegram"), scrub=daemon.scrubber,
                          secret_fn=daemon.ctx.secret)
    daemon.effects.register_effect("telegram.send", TelegramSend(svc))
    daemon.loop.after_step.append(svc.wake)
    return svc
