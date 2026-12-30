"""Telegram messages (CONTRACTS § 14). Pure: rows in, HTML and buttons out; no I/O, no clock.

Every message is HTML (`parse_mode = "HTML"`, html.py). One template per kind, all alike: a bold
title line with one leading status emoji; ids (G-n, Q-n, J-n, E-n, tickets, PR numbers) in
`<code>`; links to the PR, the ticket and the board goal on one line; long detail (drafts, logs,
reports) folded in `<blockquote expandable>`. Link previews are off (bot.py).

A renderer returns a `View` (the HTML text, action buttons, link buttons, copy buttons, a short
status footer, `quiet`). Renderers escape every dynamic value through `Fmt`, which scrubs the plain
value first. `finish(view, row_id, scrub)` turns a view into what the bot sends: the scrub once
more over every text node (html.scrub_html: it cannot cut a tag), the text split into parts of at
most PART_CHARS visible UTF-16 units, each part valid HTML ("Full text i/n" when there is more
than one), the footer on the first part, and the buttons on the first part as
`t:<tg_sent id>:<index>`.

Message kinds (tg_sent): question, approval, started, pr_ready, result, problem, brief, and any
kind a `telegram.send` payload names. Templates: question, approval, started (also the adopted
notice: a workflow's `announce`), pr_ready, result, problem (login needed when the text says a host
is logged out), brief / notify / reply, and `telegram.send` cards with a title, a numbered list
and folded detail (stack ready, chain report). Quiet (no sound): started, brief, progress,
resumed; questions, approvals, problems and stack ready ring. Question cards show the asking
agent when their view supplies an agent title. Approvals can show a short preview above the draft or a solution brief linked to the full draft on the board.

Config (`[telegram]`, all optional): `board_url` (the board's base URL; a goal links to
`<board_url>#goal-G-n`), `ticket_url` (a template with `{id}` for a ticket id), and
`[telegram.custom_emoji]` (status name -> custom emoji id; needs the bot owner's Premium, plain
Unicode emoji otherwise).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field

from .. import asks
from ..runtime.ctx import Scrubber
from ..scrub import scrub as shared_scrub
from . import html as H

TEXT_MAX = 4000
PART_CHARS = 3800                                   # visible UTF-16 units per part
LABEL_MAX = 60
FOOTER_MAX = 150
CALLBACK_MAX = 64
COPY_MAX = 256
TITLE_MAX = 120
FOLD_OVER = 600                                     # longer detail is folded
QUESTION_LEAD_MAX = 420                             # longer question bodies fold extra detail
QUESTION_LEAD_PARA = 380                            # max units for a whole first paragraph as lead
QUESTION_LEAD_CUT = 320                             # target units when cutting inside a paragraph
_ASK_TRIED_NOISE = re.compile(
    r"^\s*\S+\s+(?:run\s+asked\s+in\s+(?:logs|reports)/ask(?:-\d+)?\.json|asked\s+via\s+mc-ask)\s*$", re.I
)
KINDS = ("question", "approval", "started", "pr_ready", "result", "problem", "brief")
QUIET_KINDS = ("started", "brief", "progress", "resumed", "notify")
STYLES = ("success", "danger", "primary")

EMOJI = {
    "question": "❓", "answered": "✅", "approval": "✍️", "started": "\U0001F680",
    "review": "\U0001F440", "adopted": "\U0001F4E5", "done": "✅", "merged": "✅",
    "stopped": "⏹️", "parked": "⏸️", "pr_ready": "\U0001F500", "stack": "\U0001F4DA",
    "result": "✅", "failed": "❌", "problem": "⚠️", "resolved": "✅",
    "login": "\U0001F511", "brief": "☀️", "chain": "\U0001F517", "notify": "\U0001F514",
    "reply": "\U0001F4AC", "progress": "⏳", "sample": "\U0001F9EA", "info": "ℹ️",
}

default_scrub = Scrubber()


def _scrubbed(scrub, text) -> str:
    # The caller's scrub (known values) runs first: a pattern that masks part of a known secret
    # would stop the known-value match. The shared scrub always runs after it.
    return shared_scrub(scrub(str(text if text is not None else "")))


# --- plain-text helpers (lengths in UTF-16 units) ------------------------------------------------

units = H.units
_fit = H.fit


def clip(text, n: int) -> str:
    t = str(text or "")
    return t[:_fit(t, n)]


def short(text, n: int = TITLE_MAX) -> str:
    s = " ".join(str(text or "").split())
    return s if units(s) <= n else clip(s, n - 1) + "…"


def solution_brief(text) -> str:
    text = str(text or "").strip()
    return text if units(text) <= 700 else clip(text, 699).rstrip() + "…"


def label(text) -> str:
    return short(text, LABEL_MAX)


def split(text: str, n: int = PART_CHARS) -> list:
    """Plain text in chunks of at most `n` UTF-16 units, broken at a newline near the end."""
    t = str(text or "")
    out = []
    while True:
        end = max(1, _fit(t, n))
        if end >= len(t):
            break
        cut = t.rfind("\n", max(0, end - 400), end)
        cut = cut if cut > 0 else end
        out.append(t[:cut])
        t = t[cut:].lstrip("\n")
    out.append(t)
    return out


# --- formatting --------------------------------------------------------------------------------

class Fmt:
    """Escaping with the scrub built in, plus the install's links and emoji. `t()` is the one way a
    dynamic plain value enters markup: scrubbed, then escaped once."""

    def __init__(self, scrub=None, *, board_url=None, ticket_url=None, custom_emoji=None):
        self.scrub = scrub or default_scrub
        b = H.safe_url(board_url)
        self.board_url = (b if b.endswith("/") else b + "/") if b else None
        self.ticket_url = str(ticket_url) if ticket_url and "{id}" in str(ticket_url) else None
        self.custom = {str(k): str(v) for k, v in (custom_emoji or {}).items()}

    @classmethod
    def from_config(cls, config, scrub=None) -> "Fmt":
        tg = getattr(config, "telegram", None) or {}
        ce = tg.get("custom_emoji")
        return cls(scrub, board_url=tg.get("board_url"), ticket_url=tg.get("ticket_url"),
                   custom_emoji=ce if isinstance(ce, dict) else None)

    def plain(self, value) -> str:
        return _scrubbed(self.scrub, value)

    def t(self, value) -> str:
        return H.esc(self.plain(value))

    def rich(self, value) -> str:
        return H.rich(self.plain(value))

    def id(self, value) -> str:
        return H.code(self.plain(value))

    def emoji(self, status: str) -> str:
        return H.custom_emoji(EMOJI.get(status, EMOJI["info"]), self.custom.get(status))

    def head(self, status: str, title_html: str) -> str:
        return f"{self.emoji(status)} {H.bold(title_html)}"

    def url(self, value) -> str | None:
        u = H.safe_url(value)
        return u if u and self.plain(u) == u else None

    def board(self, gid) -> str:
        if not self.board_url or not gid:
            return ""
        return H.link(self.board_url + "#goal-" + str(gid), "Board")

    def ticket(self, ticket) -> str:
        t = str(ticket or "").strip()
        if not t:
            return ""
        if self.url(t):
            return H.link(t, H.esc(H.url_label(t)))
        if self.ticket_url and re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", t):
            return H.link(self.ticket_url.replace("{id}", t), self.t(t))
        return self.id(t)

    def goal_ref(self, goal) -> str:
        if not goal:
            return ""
        return f"{self.id(goal['id'])} {self.t(short(goal.get('title')))}".strip()

    def links_line(self, goal=None, pr_url=None, extra=()) -> str:
        """PR · ticket · other goal links · Board, on one line."""
        bits, seen = [], set()
        links = dict((goal or {}).get("links") or {})
        pr = self.url(pr_url or links.get("pr"))
        if pr:
            bits.append(H.link(pr, H.esc(H.url_label(pr))))
            seen.add(pr)
        if links.get("ticket"):
            bits.append(self.ticket(links["ticket"]))
        for k, v in sorted(links.items()):
            u = self.url(v) if k not in ("pr", "ticket") else None
            if u and u not in seen and len(bits) < 4:
                bits.append(H.link(u, self.t(label(k.replace("_", " ").capitalize()))))
                seen.add(u)
        for lbl, u in extra:
            u = self.url(u)
            if u and u not in seen:
                bits.append(H.link(u, self.t(label(lbl))))
                seen.add(u)
        if goal and goal.get("id"):
            bits.append(self.board(goal["id"]))
        return " · ".join(b for b in bits if b)

    def detail(self, value, *, always_fold=False) -> str:
        """Long plain detail: rich text, folded when long (or always)."""
        text = self.plain(value).strip()
        if not text:
            return ""
        body = H.rich(text)
        return H.fold(body) if always_fold or units(text) > FOLD_OVER or text.count("\n") > 8 else body


def _join(*blocks) -> str:
    return "\n".join(b for b in blocks if b)


@dataclass
class View:
    kind: str
    text: str                                        # HTML, every value escaped (Fmt)
    buttons: list = field(default_factory=list)     # [{"label", "option", "style"?}], by index
    links: list = field(default_factory=list)       # [{"label", "url"}]
    footer: str = ""                                 # plain
    quiet: bool = False
    copy: list = field(default_factory=list)        # [{"label", "text"}]: copy_text buttons


@dataclass
class Outgoing:
    parts: list                                      # HTML; parts[0] is the tracked message
    rows: list                                       # inline keyboard rows, for the last part
    buttons: list                                    # the scrubbed action buttons, stored in tg_sent
    html: bool = True

    def digest(self) -> str:
        """What an edit compares: the first part and its keyboard."""
        raw = json.dumps([self.parts[0] if self.parts else "", self.rows], sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()


def callback(row_id, index: int) -> str:
    data = f"t:{row_id}:{index}"
    if len(data.encode()) > CALLBACK_MAX:
        raise ValueError("callback_data over 64 bytes")
    return data


def parse_callback(data) -> tuple | None:
    """`t:<row>:<index>` -> (row, index), or None."""
    parts = str(data or "").split(":")
    if len(parts) != 3 or parts[0] != "t" or not parts[1].isdigit() or not parts[2].isdigit():
        return None
    return int(parts[1]), int(parts[2])


def _rows(buttons: list, row_id, links: list, copy: list) -> list:
    rows = []
    if buttons:
        normal, quick = [], []
        for i, b in enumerate(buttons):
            d = {"text": b["label"], "data": callback(row_id, i)}
            if b.get("style") in STYLES:
                d["style"] = b["style"]
            if str(b.get("option") or "").startswith("key:"):
                quick.append(d)
            else:
                normal.append(d)
        if normal:
            if len(normal) <= 3 and all(units(b["text"]) <= 14 for b in normal):
                rows.append(normal)
            else:
                rows += [[b] for b in normal]
        if quick:
            rows.append(quick)
    extra = [{"text": c["label"], "copy": c["text"]} for c in copy[:1]]
    extra += [{"text": ln["label"], "url": ln["url"]} for ln in links[:3]]
    if extra:
        rows.append(extra[:3])
    return rows


def finish(view: View, row_id, scrub=None, *, show_buttons: bool = True) -> Outgoing:
    """The parts and keyboard the bot sends for `view`. The scrub runs over every text node before
    the split, so a secret cannot hide across a part boundary and a mask cannot break a tag."""
    scrub = scrub or default_scrub
    text = H.scrub_html(str(view.text or ""), lambda s: _scrubbed(scrub, s)).strip()
    if not H.visible(text).strip():
        text = "(empty)"
    chunks = H.split(text, PART_CHARS - 24)
    if len(chunks) > 1:
        parts = [f"<i>Full text {i + 1}/{len(chunks)}</i>\n\n{c}" for i, c in enumerate(chunks)]
    else:
        parts = chunks
    footer = short(_scrubbed(scrub, view.footer), FOOTER_MAX) if view.footer else ""
    if footer:
        parts[0] = f"{parts[0]}\n\n{H.ital(H.esc(footer))}"
    buttons = []
    for b in view.buttons:
        d = {"label": label(_scrubbed(scrub, b["label"])), "option": str(b["option"])}
        if b.get("style") in STYLES:
            d["style"] = b["style"]
        buttons.append(d)
    links = [{"label": label(_scrubbed(scrub, ln["label"])), "url": ln["url"]} for ln in view.links
             if H.safe_url(ln.get("url")) and ln["url"].startswith("https://")
             and _scrubbed(scrub, ln["url"]) == ln["url"]]
    copy = [{"label": label(_scrubbed(scrub, c["label"])), "text": clip(_scrubbed(scrub, c["text"]), COPY_MAX)}
            for c in view.copy if str(c.get("text") or "").strip()]
    rows = _rows(buttons if show_buttons else [], row_id, links, copy if show_buttons else [])
    return Outgoing(parts, rows, buttons)


def plain(text: str, scrub=None) -> list:
    """A command reply or any untracked line: plain text as rich HTML parts, no buttons."""
    fmt = Fmt(scrub)
    return finish(View("text", fmt.rich(text)), 0, scrub).parts


# --- renderers -------------------------------------------------------------------------------

def _fmt(fmt) -> Fmt:
    return fmt if isinstance(fmt, Fmt) else Fmt()


_SENTENCE_END = re.compile(r"[.!?](?:\s|$)")


def _question_goal_ref(f: Fmt, goal: dict | None) -> str:
    if not goal:
        return ""
    title = str(goal.get("title") or "").strip()
    facts = goal.get("facts") or {}
    ticket = facts.get("ticket") if isinstance(facts, dict) else None
    t_title = str(ticket.get("title") or "").strip() if isinstance(ticket, dict) else ""
    if t_title and t_title.lower() not in title.lower():
        title = f"{title} — {t_title}" if title else t_title
    return f"{f.id(goal['id'])} {f.t(short(title))}".strip()


def _split_question_body(text: str) -> tuple[str, str]:
    """Split a long question body into (lead, rest). Short bodies return (text, '')."""
    if not text or (units(text) <= QUESTION_LEAD_MAX and text.count("\n") <= 5):
        return text, ""
    parts = re.split(r"\n\s*\n", text, maxsplit=1)
    if len(parts) == 2:
        first, rest = parts[0].strip(), parts[1].strip()
        if first and rest and units(first) <= QUESTION_LEAD_PARA and first.count("\n") <= 5:
            return first, rest
    end = _fit(text, QUESTION_LEAD_CUT)
    chunk = text[:end]
    if chunk.count("\n") >= 3:
        pos = -1
        for _ in range(3):
            pos = chunk.find("\n", pos + 1)
        if pos > 0:
            lead = text[:pos].rstrip()
            rest = text[pos:].lstrip("\n").strip()
            if lead and rest:
                return lead, rest
    nl = chunk.rfind("\n", end // 2)
    if nl > 0:
        lead = text[:nl].rstrip()
        rest = text[nl:].lstrip("\n").strip()
        if lead and rest:
            return lead, rest
    sent_cut = -1
    for m in _SENTENCE_END.finditer(chunk):
        if m.start() + 1 >= end // 2:
            sent_cut = m.start() + 1
    if sent_cut > 0:
        lead = text[:sent_cut].rstrip()
        rest = text[sent_cut:].lstrip()
        if lead and rest:
            return lead, rest
    sp = chunk.rfind(" ", end // 2)
    cut = sp if sp > 0 else max(1, end)
    lead = text[:cut].rstrip()
    rest = text[cut:].lstrip()
    if not rest:
        return text, ""
    return lead + "…", rest


ACCEPT_ALL = "accept:all"        # the button that answers each question of an ask with its recommended option


def render_question(q: dict, goal: dict | None = None, fmt: Fmt | None = None) -> View:
    f = _fmt(fmt)
    open_ = q.get("state") == "open"
    head = f.head("question" if open_ else "answered", f"Question {f.id(q['id'])}")
    blocks = [head, _question_goal_ref(f, goal)]
    parent_title = str(q.get("parent_title") or "").strip()
    if parent_title:
        blocks.append(f"{H.ital('Part of:')} {f.t(short(parent_title, 100))}")
    elif goal:
        inputs = goal.get("inputs") or {}
        task_slug = str(inputs.get("mc") or "").strip() if isinstance(inputs, dict) else ""
        if task_slug:
            blocks.append(f"{H.ital('Task:')} {f.t(short(task_slug, 100))}")
    if q.get("agent_title"):
        blocks.append(f"Asked by {f.t(q['agent_title'])}")
    body_plain = f.plain(q.get("text")).strip()
    lead, rest = _split_question_body(body_plain)
    blocks += ["", f.rich(lead)]
    if rest:
        blocks.append(f.detail(rest, always_fold=True))
    tried_raw = (q.get("tried") or "").strip()
    if tried_raw and not _ASK_TRIED_NOISE.match(tried_raw):
        tried = f.detail(tried_raw, always_fold=True)
        if tried:
            blocks += ["", f"{H.ital('Tried:')}\n{tried}"]
    opts = q.get("options") or []
    if opts:
        blocks.append("")
        for o in opts:
            line = f"{H.bold(f.t(o.get('id')) + '.')} {f.t(o.get('label', o.get('id')))}"
            if o.get("effect"):
                line += f" — {f.rich(o['effect'])}"
            if o.get("recommended"):
                line += " " + H.ital("(recommended)")
            pros = str(o.get("pros") or "").strip()
            cons = str(o.get("cons") or "").strip()
            if pros:
                line += f"\n   + {f.t(pros)}"
            if cons:
                line += f"\n   - {f.t(cons)}"
            blocks.append(line)
    several = q.get("questions") or []
    form = f"{f.board_url}#goal-{goal['id']}" if f.board_url and goal and goal.get("id") else ""
    if several and open_:
        n = asks.count(several)
        blocks += ["", f"{H.bold(n)}. " + (H.link(form, "Answer them on the board") if form else
                                           "Answer them on the board, on this goal's page.")]
    elif q.get("answers"):
        blocks.append("")
        for p in several:
            a = q["answers"].get(p["id"]) or {}
            blocks.append(f"{f.t(short(p['text'], 200))} {H.bold(f.t(short(a.get('text'), 200)))}")
    if open_:
        notes = []
        if q.get("job") and "blocked" not in (q.get("tags") or []):
            notes.append(H.ital("Tapping an option only replies to the paused session; external writes still ask separately."))
        if q.get("allow_text", True) and not several:
            notes.append(H.ital("Reply to this message to answer in your own words."))
        if notes:
            blocks += ["", "\n".join(notes)]
    if goal:
        links = f.links_line(goal)
        if links:
            blocks += ["", links]
    buttons = []
    if open_:
        for o in opts:
            b = {"label": f"{o.get('id')}: {o.get('label', o.get('id'))}", "option": o.get("id")}
            if o.get("recommended"):
                b["style"] = "primary"
            buttons.append(b)
        if asks.recommended(several):
            buttons.append({"label": "Accept all recommended", "option": ACCEPT_ALL, "style": "primary"})
        if "blocked" in (q.get("tags") or []):
            existing = {b.get("option") for b in buttons}
            for lbl, opt, st in (("Send y", "key:y", "primary"), ("Enter", "key:enter", None),
                                 ("Esc", "key:esc", None), ("Ctrl+C", "key:ctrl-c", "danger")):
                if opt not in existing:
                    btn = {"label": lbl, "option": opt}
                    if st:
                        btn["style"] = st
                    buttons.append(btn)
    footer = ""
    if not open_:
        if q.get("state") == "withdrawn":
            footer = "Withdrawn."
        else:
            by = q.get("answered_by") or "?"
            if several:
                footer = f"Answered ({by})."
            elif q.get("option"):
                lbl = next((o.get("label") for o in opts if o.get("id") == q["option"]), q.get("answer"))
                footer = f"Chosen: {q['option']}. {short(lbl, 80)} ({by})"
            else:
                footer = f"Answered ({by}): {short(q.get('answer'), 100)}"
    links = [{"label": "Open the form", "url": form}] if several and open_ and form else []
    return View("question", _join(*blocks[:2]) + "\n" + "\n".join(blocks[2:]), buttons, footer=footer, links=links)


_EFFECT_DONE = {"pending": "Approved; sending.", "declined": "Skipped.", "failed": "Failed."}


def render_approval(effect: dict, describe: dict | None, goal: dict | None = None,
                    fmt: Fmt | None = None, *, self_fix: dict | None = None) -> View:
    f = _fmt(fmt)
    d = describe or {}
    state = effect.get("state")
    status = "approval" if state == "waiting_tap" else ("failed" if state == "failed" else "done")
    lines = [f.head(status, f"Approve {f.id(effect.get('kind'))} {f.id(effect['id'])}"), f.goal_ref(goal)]
    if d.get("broken"):
        lines += ["", f"{H.bold('Roci cannot read this action, so it cannot be sent:')} {f.t(d['broken'])}"]
        fx = self_fix if isinstance(self_fix, dict) else None
        fx_id = str(fx.get("id") or "") if fx else ""
        fx_ref = (H.link(f.board_url + "#goal-" + fx_id, f.t(fx_id)) if f.board_url else f.id(fx_id)) if fx_id else ""
        if fx and fx.get("status") == "running" and fx_ref:
            lines.append(H.ital(f"Auto-fix {fx_ref} is fixing this automatically — no tap needed yet."))
        elif fx and fx.get("status") == "queued":
            lines.append(H.ital("Auto-fix is queued for this card — no tap needed yet."))
        elif fx and fx.get("status") == "ended" and fx_ref:
            lines.append(H.ital(f"Auto-fix {fx_ref} ended without clearing this error. Skip it or report a fix."))
        else:
            lines.append(H.ital("Waiting for auto-fix, or tap Skip."))
    solution = solution_brief(f.plain(d.get("solution")))
    brief_only = bool(solution and goal and f.board(goal.get("id")))
    if d.get("why"):
        lines += ["", f.rich(short(d["why"], 600) if brief_only else d["why"])]
    if d.get("target"):
        target = short(d["target"], 240) if brief_only else d["target"]
        lines.append(f"{H.bold('To:')} {f.rich(target)}")
    if solution:
        lines += ["", f"{H.bold('Solution:')} {H.esc(solution)}"]
    elif d.get("preview"):
        lines += ["", f.t(d["preview"])]
    text = _join(*lines)
    draft = "" if brief_only else f.plain(d.get("draft")).strip()
    if draft:
        body = H.esc(draft)
        long_ = units(draft) > FOLD_OVER or draft.count("\n") > 8
        text += "\n" + (H.fold(body) if long_ else f"<blockquote>{body}</blockquote>")
    if goal:
        links = f.links_line(goal)
        if links:
            text += "\n" + links
    buttons = [{"label": "Send", "option": "send", "style": "success"}, {"label": "Skip", "option": "skip"}] \
        if state == "waiting_tap" else []
    if d.get("broken") and buttons:
        buttons = buttons[1:]
    footer = ""
    if state == "sent":
        result = effect.get("result") or {}
        footer = "Sent (dry run)." if result.get("dry_run") else "Sent."
        receipt = result.get("result")
        if isinstance(receipt, dict) and (url := f.url(receipt.get("permalink"))):
            text += "\n" + H.link(url, "Open posted message")
    elif state in _EFFECT_DONE:
        footer = _EFFECT_DONE[state]
    return View("approval", text, buttons, footer=footer)


_GOAL_WORD = {"done": ("done", "Done"), "dropped": ("stopped", "Stopped"), "parked": ("parked", "Parked")}
_ANNOUNCE_HEAD = re.compile(r"^([^:\n]{2,40}):\s+(.+)$", re.S)


def _goal_status(goal: dict) -> tuple:
    state = goal.get("state")
    pr_state = str(((goal.get("facts") or {}).get("pr") or {}).get("state") or "").lower()
    if state == "done" and pr_state == "merged":
        return "merged", "Merged"
    if state in _GOAL_WORD:
        return _GOAL_WORD[state]
    if goal.get("step") == "review" or (pr_state == "open" and goal.get("step") != "build"):
        return "review", "In review"
    return "started", "Started"


def render_started(goal: dict, announce: str | None = None, fmt: Fmt | None = None) -> View:
    """The goal card: "<emoji> Started G-n", the title, where it is now, and its links, with Stop.
    Status changes edit this one message (started -> in review -> merged / done / stopped). A
    workflow's own `announce` text replaces "Started" (a goal that adopts work already done must
    not read as a new build): its head before the first colon becomes the title word, the rest the
    body; Stop stays. Once the goal is done or dropped the plain card comes back."""
    f = _fmt(fmt)
    state = goal.get("state")
    status, word = _goal_status(goal)
    body = ""
    if announce and state not in ("done", "dropped"):
        a = clip(announce.strip(), 1500)
        m = _ANNOUNCE_HEAD.match(a)
        head_word, rest = (m.group(1).strip(), m.group(2).strip()) if m else ("Noted", a)
        if state in _GOAL_WORD:
            status, word = _GOAL_WORD[state]
        else:
            status, word = "adopted", head_word
        body = f.rich(rest)
    lines = [f.head(status, f"{f.t(word)} {f.id(goal['id'])}"), f.t(short(goal.get("title"), 300))]
    if body:
        lines += ["", body]
    if state not in ("done", "dropped", "parked") and goal.get("step") and not announce:
        lines.append(H.ital(f"Now: {f.t(goal['step'])}"))
    links = f.links_line(goal)
    if links:
        lines += ["", links] if body else [links]
    buttons = [] if state in ("done", "dropped") else [{"label": "Stop", "option": "stop", "style": "danger"}]
    return View("started", "\n".join(lines), buttons, quiet=True)


def pr_output(result: dict | None) -> dict | None:
    """The PR a job delivered: its output named `PR` (what the build adapters write), or None.
    A result that only links pull requests (the daily brief's list, a review of someone's PR) is
    not a delivery, so it gets no "PR ready" message."""
    for o in (result or {}).get("outputs") or []:
        if str(o.get("name") or "").strip().lower() == "pr" and str(o.get("url") or ""):
            return o
    return None


def render_pr_ready(job: dict, goal: dict | None = None, fmt: Fmt | None = None) -> View:
    f = _fmt(fmt)
    r = job.get("result") or {}
    pr = pr_output(r) or {}
    gid = (goal or {}).get("id") or job.get("goal")
    lines = [f.head("pr_ready", "PR ready" + (f" {f.id(gid)}" if gid else ""))]
    if goal:
        lines.append(f.t(short(goal.get("title"), 300)))
    summary = f.detail(r.get("summary"))
    if summary:
        lines += ["", summary]
    links = f.links_line(goal or ({"id": gid} if gid else None), pr_url=pr.get("url"))
    if links:
        lines += ["", links]
    return View("pr_ready", "\n".join(lines), links=[{"label": "Open PR", "url": pr.get("url", "")}])


_ASK_TAIL = re.compile(r"\s*\bYou:\s[^\n]*$")
_EFFECT_WORD = {"sent": "Sent", "declined": "Skipped", "failed": "Failed"}


def _after_lines(f: Fmt, effects: list, children: list) -> list:
    """What happened after the job's result: one line per child goal (status, ticket, PR), or,
    with no child, one line per answered approval. Receipts with links also appear alongside children."""
    lines = []
    for c in children:
        status, word = _goal_status(c)
        links = c.get("links") or {}
        bits = [f"{f.emoji(status)} {H.bold(f.t(word))} {f.id(c['id'])}"]
        bits.append(f.ticket(links["ticket"]) if links.get("ticket") else f.t(short(c.get("title"), 80)))
        pr = f.url(links.get("pr"))
        if pr:
            bits.append(H.link(pr, H.esc(H.url_label(pr))))
        lines.append(" · ".join(b for b in bits if b))
    for e in effects:
        receipt = (e.get("result") or {}).get("result")
        url = f.url(receipt.get("permalink")) if isinstance(receipt, dict) else None
        if not children or url:
            word = _EFFECT_WORD[e["state"]]
            line = (f"{f.emoji('failed' if e['state'] == 'failed' else 'done')} "
                    f"{H.bold(word)} {f.id(e.get('kind'))}")
            lines.append(line + (f" · {H.link(url, 'Open posted message')}" if url else ""))
    return lines


def render_result(goal: dict, job: dict | None = None, fmt: Fmt | None = None,
                  effects: list | None = None, children: list | None = None) -> View:
    """The goal's last message. The job's result is a picture of the moment the job ended; a goal
    that went on (an approval the owner answered, child goals) must not repeat that moment's ask.
    So once an approval of the goal is answered, the "approval" needs and the summary's closing
    "You: …" ask are dropped, and the lines that follow say what happened next."""
    f = _fmt(fmt)
    r = (job or {}).get("result") or {}
    # only approvals he answered; an auto effect (a Linear move, a message he already got) is no news
    answered = [e for e in effects or [] if e.get("state") in _EFFECT_WORD and e.get("policy") != "auto"]
    children = children or []
    failed = str(r.get("verdict") or "").lower() == "failed"
    title = str(goal.get("title") or "")
    ticket = ((goal.get("facts") or {}).get("ticket") or {}) if isinstance((goal.get("facts") or {}).get("ticket"), dict) else {}
    if ticket.get("title") and title.strip() == str(ticket.get("ticket") or "").strip():
        title = str(ticket["title"])                  # a bare ticket id says nothing; its title does
    lines = [f.head("failed" if failed else "result", f"{'Failed' if failed else 'Result'} {f.id(goal['id'])}"),
             f.t(short(title, 300))]
    # a workflow that says itself how far the goal is (the fact `progress`) says more than its last job
    said = (goal.get("facts") or {}).get("progress")
    text = said if isinstance(said, str) and said and not failed else str(r.get("summary") or "")
    if answered:
        text = _ASK_TAIL.sub("", text)
    summary = f.detail(text)
    if summary:
        lines += ["", summary]
    after = _after_lines(f, answered, children)
    if after:
        lines += ["", H.bold("Then:")] + after
    needs = [n for n in r.get("needs_you") or []
             if not (answered and str(n.get("tag") or "").lower() == "approval")]
    if needs:
        lines.append("")
        for n in needs:
            lines.append(f"\U0001F449 {H.bold('Needs you')} ({f.t(n.get('tag'))}): {f.rich(n.get('text'))}")
    links = f.links_line(goal, pr_url=(pr_output(r) or {}).get("url"))
    if links:
        lines += ["", links]
    shown = {(goal.get("links") or {}).get("pr"), (pr_output(r) or {}).get("url")}
    out_links = [{"label": o.get("name") or "Open", "url": o.get("url")} for o in r.get("outputs") or []
                 if o.get("url") and o.get("url") not in shown]           # the PR is on the link line
    return View("result", "\n".join(lines), links=out_links)


_LOGIN = re.compile(r"^(?P<who>[^\n:]{1,40}?) is logged out on (?P<m>[^\s:]{1,40}):")
_TICK = re.compile(r"`([^`\n]{1,200})`")


def render_login(text: str, resolved: str = "", fmt: Fmt | None = None) -> View | None:
    """Login needed: "<who> is logged out on <machine>: …`<command>`…". None when the text is not
    that shape. The command is on its own line in `<code>` and on a Copy button."""
    f = _fmt(fmt)
    m = _LOGIN.match(str(text or ""))
    if not m:
        return None
    who, mach = m.group("who"), m.group("m")
    cmd = next(iter(_TICK.findall(text)), "")
    if resolved:
        lines = [f.head("resolved", f"Logged in again: {f.t(who)} on {f.id(mach)}"),
                 H.ital("Its jobs go on.")]
        return View("problem", "\n".join(lines), footer=resolved)
    rest = text[m.end():].strip()
    lines = [f.head("login", f"Login needed: {f.t(who)} on {f.id(mach)}"), f.rich(rest[:1].upper() + rest[1:])]
    if cmd:
        lines += ["", f"Run on {f.id(mach)}:", f.id(cmd)]
    return View("problem", "\n".join(lines), copy=[{"label": "Copy command", "text": cmd}] if cmd else [])


def render_problem(text: str, resolved: str = "", fmt: Fmt | None = None) -> View:
    login = render_login(text, resolved, fmt)
    if login is not None:
        return login
    f = _fmt(fmt)
    status, word = ("resolved", "Resolved") if resolved else ("problem", "Problem")
    return View("problem", _join(f.head(status, word), f.detail(text)), footer=resolved)


def render_goal_problem(goal: dict, reason: str, fmt: Fmt | None = None) -> View:
    f = _fmt(fmt)
    parked = goal.get("state") == "parked"
    resolved = "" if parked else f"Now {goal.get('state')}."
    lines = [f.head("problem" if parked else "resolved", f"Parked {f.id(goal['id'])}"),
             f.t(short(goal.get("title"))), f.detail(reason)]
    links = f.links_line(goal)
    if links:
        lines.append(links)
    buttons = [
        {"label": "Retry", "option": "retry", "style": "primary"},
        {"label": "Resume", "option": "resume", "style": "success"},
        {"label": "Stop", "option": "stop", "style": "danger"},
    ] if parked else []
    return View("problem", _join(*lines), buttons, footer=resolved)


_SEND_TITLE = {"brief": ("brief", "Daily brief"), "problem": ("problem", "Problem"),
               "result": ("result", "Result"), "notify": ("notify", ""), "reply": ("reply", ""),
               "progress": ("progress", "")}


def render_send(payload: dict, fmt: Fmt | None = None) -> View:
    """A `telegram.send` payload as a card. `text` is plain (urls, ids and `ticks` are formatted).
    Optional: `title` (the bold line; default by kind), `status` (an EMOJI name), `body` (shown in
    place of `text` under the title), `items` (a numbered list), `detail` (folded), `links`
    ([{label, url}] link buttons), `footer`. A notify uses its first line as the title when the
    text has more than one line; a reply has no title (the emoji, then the answer)."""
    f = _fmt(fmt)
    p = payload or {}
    kind = str(p.get("kind") or "brief")
    status, title = _SEND_TITLE.get(kind, ("info", ""))
    status = str(p.get("status") or status)
    if status not in EMOJI:
        status = "info"
    title = str(p.get("title") or title)
    # A card that names its title shows `body` (or nothing beyond its list) in place of `text`,
    # which then stays the whole message in plain words (the board, describe, the fallback).
    if "body" in p:
        text = f.plain(p.get("body")).strip()
    elif p.get("title") and p.get("items"):
        text = ""
    else:
        text = f.plain(p.get("text")).strip()
    if not title and kind == "notify" and "\n" in text and units(text.split("\n", 1)[0]) <= 80:
        title, text = text.split("\n", 1)
        text = text.strip()
    blocks = [f.head(status, f.rich(title)) if title else f"{f.emoji(status)} {f.rich(text)}"]
    items = [x for x in (p.get("items") or []) if str(x).strip()]
    if items:
        blocks.append("\n".join(f"{H.bold(str(n) + '.')} {f.rich(x)}" for n, x in enumerate(items, 1)))
    if title and text:
        blocks.append(f.rich(text))
    if p.get("detail"):
        blocks.append(f.detail(p["detail"], always_fold=True))
    if p.get("goal") and f.board_url:
        blocks.append(f.board(p["goal"]))
    links = [{"label": str(ln.get("label") or "Open"), "url": ln.get("url")} for ln in p.get("links") or []
             if isinstance(ln, dict)]
    buttons = []
    gid = p.get("goal")
    if kind == "problem" and isinstance(gid, str) and re.fullmatch(r"G-[1-9][0-9]*", gid):
        buttons = [
            {"label": "Retry", "option": f"goal:{gid}:retry", "style": "primary"},
            {"label": "Resume", "option": f"goal:{gid}:resume", "style": "success"},
            {"label": "Stop", "option": f"goal:{gid}:stop", "style": "danger"},
        ]
    quiet = p["quiet"] if isinstance(p.get("quiet"), bool) else (kind in QUIET_KINDS)
    return View(kind, "\n".join(b for b in blocks if b), buttons=buttons, links=links,
                quiet=quiet, footer=str(p.get("footer") or ""))


def render_brief(text: str, kind: str = "brief", fmt: Fmt | None = None) -> View:
    return render_send({"text": text, "kind": kind or "brief"}, fmt)


HELP = ("Commands:\n"
        "/now — what waits on you and what runs\n"
        "/goals — active goals\n"
        "/pause [scope] — pause all, a pack, a goal, a worker or a machine\n"
        "/resume [scope] — resume it\n"
        "/stop <goal> — stop a goal\n"
        "/edit <goal> <words> — update a queued goal's message before it starts\n"
        "/screen <goal|job> — tail a live terminal screen\n"
        "/retry <goal|job> — retry a failed, lost, or waiting job\n"
        "/cancel <job> — cancel one job without dropping its goal\n"
        "/quotas — current quota windows and cooldowns\n"
        "/machines — online machines and free worker slots\n"
        "/rules — standing rules (/rules delete <n> removes one)\n"
        "/help — this list\n\n"
        "Reply to any Roci message to talk to its job. Anything else goes to the front door.")

HELP_BOARD = "\n\nThe menu button opens the board; it loads only on a device on the tailnet."

# The command menu (setMyCommands): exactly the commands on_command handles.
COMMAND_MENU = [
    ("now", "What waits on you and what runs"),
    ("goals", "Active goals"),
    ("pause", "Pause all, or a pack, goal, worker or machine"),
    ("resume", "Resume all, or one scope"),
    ("stop", "Stop a goal: /stop G-n"),
    ("edit", "Update a queued goal's message: /edit G-n <words>"),
    ("screen", "Tail a live terminal screen: /screen G-n|J-n"),
    ("retry", "Retry a failed/lost/waiting job: /retry G-n|J-n"),
    ("cancel", "Cancel one job: /cancel J-n"),
    ("quotas", "Current quota windows and cooldowns"),
    ("machines", "Online machines and free worker slots"),
    ("rules", "Standing rules; /rules delete n removes one"),
    ("help", "Commands and how replies work"),
]
