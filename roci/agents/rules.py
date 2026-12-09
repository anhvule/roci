"""The owner's standing rules (CONTRACTS § 4, § 13).

He tells the bot a rule in plain words; the front door returns `propose_rule{text}`; Roci asks
"Add this standing rule?" with Add rule / No (no goal, `holds_goal: false`); his Add tap stores it
as `rule.added{text}`. `/rules` lists them, `/rules delete <n>` appends `rule.deleted{rule}`.
The front door, manager and triage turns read them (`current()`), and a goal started by an
`[[on_event]]` row with `with_rules = true` carries them in `inputs.rules`.

Events are the truth; `<state_dir>/rules.md` is a readable copy rewritten after each change. A
pack may seed rules from a file named by `rules_seed` in its `pack.toml`: every line that starts
with `- ` becomes one `rule.added` keyed by its text, so a seeded rule he deleted stays deleted.
A rule's id is the seq of its `rule.added` event. The owner may also type a rule on the board or
the CLI (`POST /v1/rules`, key `rule:owner:…`); `DELETE /v1/rules/<id>` removes one. A `rule.added`
that is neither seeded, typed by the owner there, nor tied to an answered rule question counts for nothing.
"""

from __future__ import annotations

import hashlib
import os

from ..model import Ask, Event
from ..runner.scrub import scrub

CONFIRM = "rule"
ADD, NO = "add", "no"
TEXT_MAX = 300


def clean(text) -> str:
    t = " ".join(scrub(str(text or "")).split())
    return t if len(t) <= TEXT_MAX else t[: TEXT_MAX - 1].rstrip() + "…"


def current(store) -> list:
    """`[{"id": seq, "text"}]` in the order they were added."""
    gone = set()
    for e in store.events(type="rule.deleted"):
        if not e.rejected:
            try:
                gone.add(int((e.body or {}).get("rule")))
            except (TypeError, ValueError):
                continue
    out = []
    for e in store.events(type="rule.added"):
        text = clean((e.body or {}).get("text"))
        if not e.rejected and text and e.seq not in gone and confirmed(store, e):
            out.append({"id": e.seq, "text": text})
    return out


def confirmed(store, e) -> bool:
    """A rule counts only when it came from a pack's seed file (key `rule:seed:…`), from his own
    words on the board or the CLI (key `rule:owner:…`), or from the Add tap on a rule question
    (key `<Q>:rule`, that question answered `add`)."""
    key = e.key or ""
    if key.startswith("rule:seed:"):
        return True
    if key.startswith("rule:owner:"):
        return e.source in ("board", "cli")
    qid = (e.body or {}).get("question")
    if not qid or key != f"{qid}:rule":
        return False
    q = store.get_question(qid)
    return bool(q) and q.get("state") == "answered" and q.get("option") == ADD and "rule" in (q.get("tags") or [])


def texts(store) -> list:
    return [r["text"] for r in current(store)]


def write_file(store, state_dir: str | None) -> None:
    if not state_dir:
        return
    lines = ["# Standing rules", "",
             "The owner's standing rules, one per line. Change them with the bot: tell it a rule,",
             "or /rules delete <n>. This file is rewritten from Roci's events; edits here are lost.", ""]
    lines += [f"- {r['text']}" for r in current(store)]
    try:
        os.makedirs(state_dir, exist_ok=True)
        tmp = os.path.join(state_dir, ".rules.md.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        os.replace(tmp, os.path.join(state_dir, "rules.md"))
    except OSError:
        pass


def propose(key: str, text: str) -> Ask:
    """The one-tap question for a rule the front door heard."""
    return Ask(key=key, goal=None, note="standing rule", question={
        "text": f"Add this standing rule? {text}",
        "tried": "Roci's agents read every standing rule on each turn. /rules lists them; "
                 "/rules delete <n> removes one.",
        "options": [{"id": ADD, "label": "Add rule"}, {"id": NO, "label": "No"}],
        "tags": ["approval", "rule"], "allow_text": False, "blocking": False, "holds_goal": False})


def confirm_events(question: dict, record: dict, owner_actor: str, now: str) -> list:
    """`rule.added` once the proposal is answered Add. Pure."""
    if question.get("state") != "answered" or question.get("option") != ADD:
        return []
    text = clean(record.get("text"))
    if not text:
        return []
    return [Event("rule.added", {"text": text, "question": question["id"]}, source="core", actor=owner_actor,
                  key=f"{question['id']}:rule", ts=now)]


def seed(store, registry, now: str) -> int:
    """Seed rules from each pack's `rules_seed` file. Returns how many were added now."""
    n = 0
    for p in (getattr(registry, "packs", None) or {}).values():
        name = (getattr(p, "raw", None) or {}).get("rules_seed")
        if not isinstance(name, str) or not name:
            continue
        path = os.path.join(p.path, name)
        try:
            with open(path, encoding="utf-8") as f:
                lines = f.read().splitlines()
        except OSError:
            continue
        for line in lines:
            if not line.startswith("- "):
                continue
            text = clean(line[2:])
            if not text:
                continue
            h = hashlib.sha256(text.encode()).hexdigest()[:16]
            key = f"rule:seed:{p.name}:{h}"
            if store.event_by_key(key) is None:
                store.record(Event("rule.added", {"text": text, "seed": p.name}, source="core", actor="core",
                                   key=key, ts=now))
                n += 1
    return n


def listing(store) -> str:
    rows = current(store)
    if not rows:
        return "No standing rules. Tell me one in plain words (\"from now on, …\") and I will ask before adding it."
    lines = ["Standing rules:"] + [f"{i}. {r['text']}" for i, r in enumerate(rows, 1)]
    lines += ["", "Delete one: /rules delete <n>"]
    return "\n".join(lines)


def command(store, args: list, *, owner_actor: str, via: str, key: str, now: str) -> tuple:
    """`/rules` and `/rules delete <n>` -> `(events, reply)`."""
    if not args:
        return [], listing(store)
    if args[0].lower() in ("delete", "del", "remove", "rm") and len(args) == 2 and args[1].isdigit():
        rows = current(store)
        i = int(args[1])
        if not 1 <= i <= len(rows):
            return [], f"There is no rule {i}.\n\n{listing(store)}"
        r = rows[i - 1]
        ev = Event("rule.deleted", {"rule": r["id"], "text": r["text"], "via": via}, source=via if via in ("cli", "board", "telegram") else "core",
                   actor=owner_actor, key=key, ts=now)
        return [ev], f"Deleted rule {i}: {r['text']}"
    return [], "Usage: /rules, or /rules delete <n>"
