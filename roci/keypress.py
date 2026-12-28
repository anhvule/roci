"""Key presses the owner makes for a job's terminal (y, enter, esc, ctrl-c), from the board or Telegram.

`press` is the way in, for `POST /v1/jobs/{id}/keys` and for the buttons of a Telegram card. A session on the
core's own machine gets the key at once (`hc keys`). Else, or when that certainly did not press it, the press
is stored as `session.keys.queued` with what he saw (`queued_body`) and the runner of that machine presses it
(`runner/presses.py`). The core gives up on one that waits too long and tells him (`engine/presses.py`).

It is no input: `session.input.queued` holds words to type, and an older runner would type the key as text.
A press that an older core stored there (`keys` in its body, `old_press`) is never typed or pressed.
"""

from __future__ import annotations

import subprocess

from .backends.hc import _error_kind
from .scrub import scrub

ALLOWED_KEYS = {
    "y": ("y", "enter"),
    "enter": ("enter",),
    "esc": ("esc",),
    "ctrl-c": ("ctrl+c",),
}
LABELS = {"y": "y", "enter": "Enter", "esc": "Esc", "ctrl-c": "Ctrl+C"}
QUEUED, SENT, PRESSED, MISSED = (
    "session.keys.queued", "session.keys.sent", "session.keys.pressed", "session.keys.missed")
WAIT_S = 60                 # a press older than this is not pressed any more
DIRECT_TIMEOUT_S = 5
CARD_SCREEN_MAX = 1500      # how much of the screen the card of a blocked agent shows (its end)
CARD_SCREEN = "Its screen:\n"
# `BackendError` kinds of a `keys` call after which certainly nothing was pressed
NOT_PRESSED = frozenset({"spawn", "not_found", "status_mismatch", "unsupported"})


def claim_key(seq: int) -> str:
    """One key for `sent` and for a `missed` that comes instead of it, so only one of the two is ever stored:
    either the runner may press, or the press is over."""
    return f"keys:{seq}:claim"


def outcome_key(seq: int) -> str:
    return f"keys:{seq}:outcome"


def on_card(screen: str) -> str:
    """The part of a (scrubbed) screen that the card of a blocked agent shows."""
    return screen.strip()[-CARD_SCREEN_MAX:]


def same_screen(card_text, screen: str) -> bool:
    """Whether the card shows this (scrubbed) screen. False for a card without one."""
    shown = str(card_text or "").partition(CARD_SCREEN)[2]
    return bool(shown.strip()) and shown == on_card(screen)


def open_card(store, jid: str) -> dict | None:
    """The card of the job's newest dialog, while it is open."""
    cards = [q for q in store.list_questions(job=jid) if "blocked" in (q.get("tags") or [])]
    return cards[-1] if cards and cards[-1].get("state") == "open" else None


def queued_body(j: dict, s: dict | None, key: str, sender: str, card: str | None) -> dict:
    """What he pressed and what he saw: the session with its status and turn, and the card of its dialog."""
    body = {"job": j["id"], "keys": key, "from": sender}
    if s:
        body.update(session=s["id"], status=s.get("status"), turn=s.get("turn") or 0)
    if card:
        body["question"] = card
    return body


def old_press(get, seq) -> bool:
    """Whether the input with event `seq` is a key press stored by an older core. One that was queued again or
    moved may have lost its `keys`: the input it stands for (`order`, `rehomed_from`) still has it. `get(seq)`
    gives the body of a `session.input.queued`, or None."""
    seen = set()
    while isinstance(seq, int) and seq not in seen:
        seen.add(seq)
        body = get(seq) or {}
        if body.get("keys"):
            return True
        seq = body.get("rehomed_from", body.get("order"))
    return False


def stored_old_press(store, seq) -> bool:
    def body(n):
        ev = store.get_event(n)
        return ev.body if ev is not None and ev.type == "session.input.queued" else None
    return old_press(body, seq)


def send_direct(hc: str, target, keys) -> bool | None:
    """`hc keys`: True when pressed, False when certainly not, None when it may have been."""
    if not target or str(target).startswith("-"):
        return False
    try:
        p = subprocess.run([hc, "keys", str(target), *[str(k) for k in keys]],
                           capture_output=True, text=True, timeout=DIRECT_TIMEOUT_S)
    except OSError:
        return False
    except subprocess.SubprocessError:
        return None
    if p.returncode == 0:
        return True
    return False if _error_kind((p.stderr or p.stdout or "").strip()) in NOT_PRESSED else None


def press(store, j: dict, s: dict | None, key: str, *, sender: str, question: str | None, local: bool,
          read, send) -> tuple:
    """`(how, body)` for a press of `key` on the active job `j` with the open session `s`: `pressed`; `unsure`
    (it may have been; never queued, or it could be pressed twice); `gone` (he used the card `question`, and
    it is not the newest or not open any more: nothing is pressed); or `queue`, with the body to store for the
    runner, also when another dialog than the one on the newest card is open: the runner then raises its card.
    `local`: the terminal is on this machine; `read(lines)` gives its screen (0: all) or None, `send(keys)` is
    `send_direct`."""
    card = open_card(store, j["id"])
    if question and (card is None or card["id"] != question):
        return "gone", None
    if not question and not (s and s.get("status") == "blocked"):
        card = None                 # he looks at an agent at work: a card left open is about the past
    how = "queue"
    if local:
        seen = True
        if card:
            screen = read(0)
            seen = None if screen is None else same_screen(asked_text(store, card), scrub(screen))
        if seen:
            how = {True: "pressed", None: "unsure", False: "queue"}[send(list(ALLOWED_KEYS[key]))]
    return how, queued_body(j, s, key, sender, card and card["id"]) if how == "queue" else None


def asked_text(store, q: dict) -> str:
    """The text the question was asked with; the manager may have worded it anew since."""
    for e in store.events(goal=q["goal"], type="question.asked"):
        if e.question == q["id"]:
            return str((e.body or {}).get("text") or "")
    return ""
