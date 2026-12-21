"""Telegram HTML (`parse_mode = "HTML"`, CONTRACTS § 14). Pure: no I/O.

The one escaping helper is `esc` (`& < >`; `attr` also escapes `"` for attribute values). Every
dynamic string is scrubbed as a plain value and then passes `esc` exactly once; markup is made only
by the helpers here, so it is always well formed and uses only tags Telegram knows. Links are
http/https only, with the URL escaped.

Rule: never put a dynamic value into markup except through `render.Fmt` (`t`, `rich`, `id`,
`detail`), which scrubs the whole plain value before escaping it. The final `scrub_html` sees one
text node at a time, so a secret split across two text nodes (a value cut by a tag) would escape it.

Work on finished markup:
    scrub_html(h, fn)   `fn` over every text node (unescaped, then escaped again): a mask can never
                        cut a tag or an entity in half, and tags stay as they are
    visible(h)          the text Telegram shows (tags gone, entities parsed): limits count this
    to_plain(h)         the same with link targets kept ("label (url)"): the plain-text fallback
    split(h, budget)    parts of at most `budget` visible UTF-16 units, cut at a newline (between
                        blocks) when there is one; tags open at a cut are closed there and opened
                        again in the next part, so every part is valid HTML on its own
    check(h)            None when `h` is well formed with known tags, else the reason
"""

from __future__ import annotations

import re

TAGS = {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "tg-spoiler", "a", "tg-emoji",
        "code", "pre", "blockquote", "span"}
_TAG = re.compile(r"<(/?)([a-z][a-z-]*)((?:\s[^<>]*)?)>")
_ENT = re.compile(r"&(amp|lt|gt|quot);")
_ENT_MAP = {"amp": "&", "lt": "<", "gt": ">", "quot": '"'}
_HREF = re.compile(r'href="([^"]*)"')
_URL_OK = re.compile(r"https?://[^\s<>\"'\x00-\x1f\x7f]+")


def units(text) -> int:
    """Length as Telegram counts it: UTF-16 code units (an emoji outside the BMP is 2)."""
    return len(str(text or "").encode("utf-16-le")) // 2


def fit(t: str, n: int) -> int:
    """The largest index i with units(t[:i]) <= n; never splits a surrogate pair."""
    if len(t) * 2 <= n:
        return len(t)
    used = 0
    for i, ch in enumerate(t):
        used += 2 if ord(ch) > 0xFFFF else 1
        if used > n:
            return i
    return len(t)


# --- making markup -----------------------------------------------------------------------------

def esc(s) -> str:
    """Text for between tags: `&`, `<`, `>` escaped. Call it once per value, after the scrub."""
    return str(s if s is not None else "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def attr(s) -> str:
    """Text for inside a double-quoted attribute value."""
    return esc(s).replace('"', "&quot;")


def unesc(s: str) -> str:
    """The inverse of `esc` / `attr` (only the four entities they make)."""
    return _ENT.sub(lambda m: _ENT_MAP[m.group(1)], s)


def safe_url(url) -> str | None:
    """`url` when it is a whole http(s) URL with no space, quote or control character, else None."""
    u = str(url or "")
    return u if u and _URL_OK.fullmatch(u) else None


def link(url, label_html: str) -> str:
    """`<a href>` around ready markup; the bare label when the URL is not http(s)."""
    u = safe_url(url)
    return f'<a href="{attr(u)}">{label_html}</a>' if u else label_html


def bold(inner_html: str) -> str:
    return f"<b>{inner_html}</b>" if inner_html else ""


def ital(inner_html: str) -> str:
    return f"<i>{inner_html}</i>" if inner_html else ""


def code(text) -> str:
    """`<code>` around a plain value (escaped here)."""
    t = str(text if text is not None else "")
    return f"<code>{esc(t)}</code>" if t else ""


def fold(inner_html: str) -> str:
    """Long detail, folded: `<blockquote expandable>` (blockquotes cannot nest)."""
    return f"<blockquote expandable>{inner_html}</blockquote>" if inner_html.strip() else ""


def custom_emoji(char: str, emoji_id=None) -> str:
    """`char`, or `<tg-emoji>` when a numeric custom emoji id is set (needs the bot owner's Premium;
    Telegram shows `char` otherwise)."""
    eid = str(emoji_id or "").strip()
    return f'<tg-emoji emoji-id="{attr(eid)}">{esc(char)}</tg-emoji>' if eid.isdigit() else esc(char)


# Plain text that came from a session, a hook or an agent: urls become links, ids and `ticks`
# become <code>, **x** becomes bold, "- " starts a bullet. Everything else is escaped.
_RICH = re.compile(
    r"(?P<url>https?://[^\s<>\"'`]+)"
    r"|`(?P<tick>[^`\n]{1,300})`"
    r"|\*\*(?P<bold>[^*\n]{1,300})\*\*"
    r"|(?P<id>(?<![A-Za-z0-9_/#-])(?:[A-Z][A-Z0-9]{0,9}-\d{1,7})(?![A-Za-z0-9_]))")
_TRAIL = ".,;:!?)]}'\""
_PR_NUM = re.compile(r"/pull/(\d+)(?:[/?#]|$)")
_ISSUE_ID = re.compile(r"/(?:issue|browse)/([A-Z][A-Z0-9]{0,9}-\d+)(?:[/?#]|$)")  # Linear /issue/, Jira /browse/


def url_label(url: str) -> str:
    """A short label for a URL: `PR #12` for a pull request, the id for an issue page, else the URL
    (host + … + last part when it is long)."""
    m = _PR_NUM.search(url)
    if m:
        return f"PR #{m.group(1)}"
    m = _ISSUE_ID.search(url)
    if m:
        return m.group(1)
    if units(url) <= 60:
        return url
    rest = url.split("://", 1)[-1]
    host, _, path = rest.partition("/")
    last = path.rstrip("/").rsplit("/", 1)[-1]
    return f"{host}/…/{last}"[:60] if last else host[:60]


def rich(text) -> str:
    """Plain text (already scrubbed) as markup. Never raises; the result is always well formed."""
    t = str(text if text is not None else "")
    out, pos = [], 0
    for m in _RICH.finditer(t):
        out.append(esc(t[pos:m.start()]))
        pos = m.end()
        if m.group("url"):
            url = m.group("url")
            tail = ""
            while url and url[-1] in _TRAIL:
                tail = url[-1] + tail
                url = url[:-1]
            out.append(link(url, esc(url_label(url))) if url else "")
            out.append(esc(tail))
        elif m.group("tick") is not None:
            out.append(code(m.group("tick")))
        elif m.group("bold") is not None:
            out.append(bold(esc(m.group("bold"))))
        else:
            out.append(code(m.group("id")))
    out.append(esc(t[pos:]))
    lines = "".join(out).split("\n")
    return "\n".join(("• " + ln[2:]) if ln.startswith(("- ", "* ")) else ln for ln in lines)


# --- reading markup ----------------------------------------------------------------------------

def tokens(h: str):
    """("tag", raw, name, closing) and ("text", raw) in order. Only for markup made here."""
    pos = 0
    for m in _TAG.finditer(h):
        if m.start() > pos:
            yield ("text", h[pos:m.start()])
        yield ("tag", m.group(0), m.group(2), m.group(1) == "/")
        pos = m.end()
    if pos < len(h):
        yield ("text", h[pos:])


def scrub_html(h: str, fn) -> str:
    """`fn` over each text node as plain text, escaped again; tags are left as they are, except a
    link whose href the scrub would change: it becomes its plain (scrubbed) label."""
    out, links = [], []
    for tok in tokens(h or ""):
        if tok[0] == "text":
            out.append(esc(fn(unesc(tok[1]))))
            continue
        _, raw, name, closing = tok
        if name == "a" and not closing:
            m = _HREF.search(raw)
            href = unesc(m.group(1)) if m else ""
            keep = bool(m) and fn(href) == href
            links.append(keep)
            if keep:
                out.append(raw)
        elif name == "a" and closing:
            if not links or links.pop():
                out.append(raw)
        else:
            out.append(raw)
    return "".join(out)


def visible(h: str) -> str:
    return "".join(unesc(tok[1]) for tok in tokens(h or "") if tok[0] == "text")


def to_plain(h: str) -> str:
    """What the owner reads, with each link's URL after its label: the plain-text fallback."""
    out, opened = [], []
    for tok in tokens(h or ""):
        if tok[0] == "text":
            out.append(unesc(tok[1]))
            continue
        _, raw, name, closing = tok
        if name == "a" and not closing:
            m = _HREF.search(raw)
            opened.append((len(out), unesc(m.group(1)) if m else ""))
        elif name == "a" and closing and opened:
            start, url = opened.pop()
            if url and url != "".join(out[start:]):
                out.append(f" ({url})")
    return "".join(out)


def check(h: str) -> str | None:
    """None when every tag is known and balanced; else what is wrong (the ConsoleBot uses it the
    way Telegram would refuse a message)."""
    stack = []
    for tok in tokens(h or ""):
        if tok[0] == "text":
            if "<" in tok[1] or ">" in tok[1] or re.search(r"&(?!(amp|lt|gt|quot);)", tok[1]):
                return "can't parse entities: unescaped character"
            continue
        _, raw, name, closing = tok
        if name not in TAGS:
            return f"can't parse entities: unsupported tag {name}"
        if closing:
            if not stack or stack[-1] != name:
                return f"can't parse entities: unexpected end tag {name}"
            stack.pop()
        else:
            if name == "blockquote" and "blockquote" in stack:
                return "can't parse entities: nested blockquote"
            stack.append(name)
    return f"can't parse entities: unclosed {stack[-1]}" if stack else None


# --- splitting ---------------------------------------------------------------------------------

_EMPTY = re.compile(r"<([a-z][a-z-]*)(?:\s[^<>]*)?></\1>")


def _close(stack) -> str:
    return "".join(f"</{name}>" for name, _ in reversed(stack))


def _tidy(part: str) -> str:
    while True:
        new = _EMPTY.sub("", part)
        if new == part:
            return part.strip("\n")
        part = new


def split(h: str, budget: int) -> list:
    """Parts of at most `budget` visible units each, every one valid on its own. A cut goes at the
    part's last newline (between blocks or lines) when the part is at least half full there, else
    at a space, else between two characters; never inside a tag or an entity."""
    if units(visible(h)) <= budget:
        return [h]
    parts = []
    buf, used, stack = [], 0, []
    mark = None                              # the last newline of this part: (buf index, used, stack)

    def emit(chunks, open_stack):
        part = _tidy("".join(chunks) + _close(open_stack))
        if visible(part).strip():
            parts.append(part)

    def cut_at_mark():
        nonlocal buf, used, mark
        idx, at_used, at_stack = mark
        emit(buf[:idx], at_stack)
        rest = buf[idx:]
        buf = ["".join(raw for _, raw in at_stack)] + rest
        used -= at_used
        mark = None

    for tok in tokens(h):
        if tok[0] == "tag":
            _, raw, name, closing = tok
            buf.append(raw)
            if closing:
                if stack and stack[-1][0] == name:
                    stack.pop()
            else:
                stack.append((name, raw))
            continue
        for piece in re.split(r"(\n)", unesc(tok[1])):
            if piece == "\n":
                if used + 1 > budget:
                    if mark is not None and mark[1] > 0:
                        cut_at_mark()
                    else:
                        emit(buf, stack)
                        buf, used = ["".join(raw for _, raw in stack)], 0
                buf.append("\n")
                used += 1
                mark = (len(buf), used, list(stack))
                continue
            plain = piece
            while plain:
                if used + units(plain) <= budget:
                    buf.append(esc(plain))
                    used += units(plain)
                    break
                if mark is not None and mark[1] >= budget // 2:
                    cut_at_mark()                # the part is at least half full: cut between lines
                    continue
                end = fit(plain, budget - used)
                if end == 0:                     # full (or a 2-unit emoji in 1 unit of room)
                    emit(buf, stack)
                    buf, used, mark = ["".join(raw for _, raw in stack)], 0, None
                    continue
                sp = plain.rfind(" ", 0, end + 1)
                cut = sp if sp > end // 2 else max(1, end)
                buf.append(esc(plain[:cut]))
                used += units(plain[:cut])
                emit(buf, stack)
                buf, used, mark = ["".join(raw for _, raw in stack)], 0, None
                plain = plain[cut:].lstrip(" ")
    emit(buf, stack)
    return parts or [h]
