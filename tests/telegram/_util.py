import os

from roci.config import parse_config
from roci.engine.core import apply, goal_created_event
from roci.model import Ask, Event, RequestEffect
from roci.packs import load_packs
from roci.store import Store
from roci.telegram.bot import ConsoleBot
from roci.telegram.service import TelegramService

TESTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLE = os.path.join(TESTS, "fixtures", "pack_sample")
T0 = "2026-01-01T12:00:00Z"
OWNER_ID = 4242          # a made-up id; the real one lives only in the instance config
OTHER_ID = 777
TOKEN_LIKE = "123456789:AAEexampleexampleexampleexample_abcd"
PEM = "-----BEGIN RSA PRIVATE KEY-----\nMIIEexamplekeymaterial\n-----END RSA PRIVATE KEY-----"


def head(text: str) -> str:
    """A message's text without its leading status emoji (every template starts with one)."""
    t = str(text or "")
    return t.split(" ", 1)[1] if t and not t[0].isascii() and " " in t else t


class Clock:
    def __init__(self, now=T0):
        self.now = now

    def __call__(self):
        return self.now


def config(extra: str = "", user_id=OWNER_ID):
    text = ""
    if user_id is not None:
        text += f"[telegram]\nuser_id = {user_id}\nquiet = \"23:00-07:30\"\n"
    text += "[schedule]\ntz = \"UTC\"\n" + extra
    return parse_config(text)


def private(update_id, text=None, *, from_id=OWNER_ID, chat_type="private", chat_id=None, msg_id=None,
            reply_to=None, **extra):
    m = {"message_id": msg_id or 100 + update_id, "from": {"id": from_id, "is_bot": False},
         "chat": {"id": from_id if chat_id is None else chat_id, "type": chat_type}}
    if text is not None:
        m["text"] = text
    if reply_to is not None:
        m["reply_to_message"] = {"message_id": reply_to}
    m.update(extra)
    return {"update_id": update_id, "message": m}


def tap(update_id, data, msg_id, *, from_id=OWNER_ID, chat_type="private"):
    return {"update_id": update_id, "callback_query": {
        "id": f"cb{update_id}", "from": {"id": from_id}, "data": data,
        "message": {"message_id": msg_id, "chat": {"id": from_id, "type": chat_type}}}}


class World:
    """A store with the sample pack, a ConsoleBot and the service (no threads). The store closes
    when `test` ends."""

    def __init__(self, test, cfg=None, clock=None, describe=None):
        self.reg = load_packs([SAMPLE])
        self.store = Store.open(":memory:")
        test.addCleanup(self.store.close)
        self.clock = clock or Clock()
        self.bot = ConsoleBot()
        self.svc = TelegramService(self.store, cfg or config(), bot=self.bot, registry=self.reg,
                                   clock=self.clock, describe=describe)

    def goal(self, title="demo", actor="owner", source="cli"):
        ev = self.store.record(goal_created_event(self.reg, "sample", title, inputs={"count": 2, "parts": ["a"]},
                                                  source=source, actor=actor, ts=self.clock()))
        return ev.goal

    def ask(self, gid, key="k:ask", text="Which way?", options=None, tags=("risk",), allow_text=True):
        q = {"text": text, "tried": "looked around", "tags": list(tags), "blocking": True,
             "allow_text": allow_text,
             "options": options or [{"id": "A", "label": "Left"}, {"id": "B", "label": "Right"}]}
        apply(self.store, [Ask(key=key, goal=gid, question=q)], self.clock(), self.reg)
        return self.store.list_questions(goal=gid)[-1]["id"]

    def effect(self, gid, draft="hello", key="k:eff"):
        apply(self.store, [RequestEffect(key=key, goal=gid, kind="note.send", payload={"text": draft})],
              self.clock(), self.reg)
        return self.store.effect_by_key(key)["id"]

    def feed(self, update):
        return self.svc.handle_update(update)

    def events(self, type_=None):
        return self.store.events(type=type_)

    def record(self, type_, body, **kw):
        return self.store.record(Event(type_, body, source=kw.pop("source", "test"), ts=self.clock(), **kw))
