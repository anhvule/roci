"""`{…}` templates (CONTRACTS § 7): `{goal.inputs.ticket}`, `{result.build.summary}`, `{facts.pr.state}`,
`{answers.round.api.text}` (step, question id: an ask with several questions, `GoalView.answers`).

A string that is exactly one `{path}` renders to the value itself (any type); a string with
text around `{path}` parts renders each part with `str()`. `{{` and `}}` are literal braces.
A missing value raises `TemplateError`. Pure.
"""

from __future__ import annotations

import re

ROOTS = ("goal", "result", "facts", "answers")
_PATH = r"[A-Za-z_][A-Za-z0-9_.\-]*"
_FULL = re.compile(r"^\{(" + _PATH + r")\}$")
_PART = re.compile(r"\{(" + _PATH + r")\}")
_L, _R = "\x00", "\x01"


class TemplateError(Exception):
    pass


def lookup(path: str, ctx: dict):
    parts = path.split(".")
    if parts[0] not in ctx:
        raise TemplateError(f"{{{path}}}: unknown root {parts[0]!r}")
    cur = ctx[parts[0]]
    for i, p in enumerate(parts[1:], 1):
        if isinstance(cur, dict) and p in cur:
            cur = cur[p]
        elif isinstance(cur, list) and p.isdigit() and int(p) < len(cur):
            cur = cur[int(p)]
        else:
            raise TemplateError(f"{{{path}}}: missing value at {'.'.join(parts[:i + 1])!r}")
    if cur is None:
        raise TemplateError(f"{{{path}}}: missing value")
    return cur


def render(value, ctx: dict):
    """Render templates in a string, or recursively in a dict / list."""
    if isinstance(value, dict):
        return {k: render(v, ctx) for k, v in value.items()}
    if isinstance(value, list):
        return [render(v, ctx) for v in value]
    if not isinstance(value, str) or "{" not in value:
        return value
    s = value.replace("{{", _L).replace("}}", _R)
    m = _FULL.match(s)
    if m:
        return lookup(m.group(1), ctx)
    out = _PART.sub(lambda m: str(lookup(m.group(1), ctx)), s)
    return out.replace(_L, "{").replace(_R, "}")


def paths(value) -> list:
    """Every `{path}` used in a string, dict or list (for load-time checks)."""
    if isinstance(value, dict):
        return [p for v in value.values() for p in paths(v)]
    if isinstance(value, list):
        return [p for v in value for p in paths(v)]
    if not isinstance(value, str):
        return []
    s = value.replace("{{", _L).replace("}}", _R)
    return _PART.findall(s)
