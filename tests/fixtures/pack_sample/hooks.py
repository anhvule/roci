"""Hooks of the sample pack. Pure: no I/O, no clock, no globals."""


def split_items(view):
    """One child per part; the last part waits for all the others."""
    parts = list(view.inputs.get("parts") or [])
    items = []
    for i, p in enumerate(parts):
        last = i == len(parts) - 1 and len(parts) > 1
        items.append({"id": p, "kind": "sample-part", "title": f"Part {p}",
                      "inputs": {"part": p}, "links": {},
                      "blocked_by": parts[:-1] if last else []})
    return items
