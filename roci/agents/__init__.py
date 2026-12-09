"""Agents and message routing (CONTRACTS § 12, § 13).

- `turn` — one headless `claude -p` turn with the `[agents]` limits; `agent.turn` with its cost.
- `check` — the action checker: the allowed list per agent, every field checked against state.
- `frontdoor`, `manager`, `triage`, `brief` — context builders and action -> command mapping.
- `intake` — the § 12 routing of `you.said`.
- `service` — the daemon service that runs all of it (`create_service(daemon)`).
"""

from __future__ import annotations


def create_service(daemon):
    from .service import create_service as _create
    return _create(daemon)
