"""Scrub screen text and program output before it goes into an event body (§ 18 rule 2).

A thin wrapper over the one shared scrubber, `roci.scrub`. Pure: no I/O.
"""

from __future__ import annotations

from .. import scrub as _shared

MASK = _shared.MASK


def scrub(text: str, known=()) -> str:
    """`text` with known secrets and token-like strings replaced by `[secret]`."""
    return _shared.scrub(text, known)
