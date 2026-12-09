"""A workflow's announcement (workflow key `announce`, CONTRACTS § 7). Pure.

`announce` decides what the owner is told when a goal of this workflow starts:

- missing: the default Telegram "Started G-n: <title>" (Stop button) and the default goal card.
- `false`: no Started/Result message (the goal is itself one message, like the core `notify`).
- a text: shown in place of "Started" on Telegram (the Stop button stays) and on the board's goal
  card. `{goal.*}` and `{facts.*}` templates are filled from the goal row; a missing value reads
  "(unknown)" rather than failing, so the owner always gets the workflow's own words.
"""

from __future__ import annotations

from .templates import _L, _PART, _R, TemplateError, lookup

MISSING = "(unknown)"


def announce_of(wf) -> object:
    """None (default), False (none) or the template text."""
    if wf is None:
        return None
    a = getattr(wf, "announce", None)
    if a is False:
        return False
    return a if isinstance(a, str) and a.strip() else None


def announce_text(wf, goal: dict) -> str | None:
    """The rendered announcement of a goal row, or None when the workflow has no text."""
    a = announce_of(wf)
    if not isinstance(a, str):
        return None
    g = goal or {}
    ctx = {"goal": {**{k: g.get(k) for k in ("id", "kind", "pack", "workflow", "title", "words",
                                            "state", "step", "parent", "space")},
                    "inputs": g.get("inputs") or {}, "links": g.get("links") or {}},
           "facts": g.get("facts") or {}}
    s = a.replace("{{", _L).replace("}}", _R)

    def one(m):
        try:
            v = lookup(m.group(1), ctx)
        except TemplateError:
            return MISSING
        return v if isinstance(v, str) else str(v)
    return _PART.sub(one, s).replace(_L, "{").replace(_R, "}").strip()
