"""Live check of two real agent turns. RUN BY HAND ONLY; not part of the test suite (no `test`
prefix). It costs two real headless Claude turns (each capped by `[agents] max_usd_per_turn`).

    python3 roci/core/tests/live/agent_turns.py [--config roci/instance/roci.toml]

1. Loads the instance config and its packs (the registry the daemon builds).
2. Opens a fresh store in a temp folder and points `state_dir` there, so the turn's cwd and its
   allowed reads are the temp folder. The live `~/.roci/roci.db` is never opened.
3. Records one owner `you.said` ("What is running right now?", via cli) and runs one front door
   turn the way `AgentService.frontdoor_turn` does (gather, TurnRunner, check, plan), but applies
   nothing: it prints the checked actions, the refusal notes, cost, latency and the commands the
   plan would produce. A `telegram.send` reply is printed, never sent.
4. Unless the first turn cost more than 2 USD, runs one brief turn (`brief.run`) over the same
   temp store and prints its text and cost.
5. Prints the total; exit 0 when both turns returned without error, else 1.
"""

import argparse
import dataclasses
import json
import os
import shutil
import sys
import tempfile

CORE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, CORE)

from roci import ids  # noqa: E402
from roci.agents import brief, frontdoor  # noqa: E402
from roci.agents.check import ALLOWED, check  # noqa: E402
from roci.agents.turn import (TurnRunner, build_prompt, load_core_prompt, pack_prompt_lines,  # noqa: E402
                              schema, system_prompt)
from roci.config import load_config  # noqa: E402
from roci.model import Event, RequestEffect  # noqa: E402
from roci.packs import load_packs  # noqa: E402
from roci.store import Store  # noqa: E402

DEFAULT_CONFIG = os.path.join(os.path.dirname(CORE), "instance", "roci.toml")
TEXT = "What is running right now?"
ABORT_USD = 2.0


def short(v, n=200) -> str:
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
    return s if len(s) <= n else s[: n - 1] + "…"


def latency(store, ref) -> int:
    return sum(int(e.body.get("latency_ms") or 0) for e in store.events(type="agent.turn")
               if e.body.get("ref") == ref)


def frontdoor_turn(store, registry, cfg, turns, now):
    said = store.record(Event("you.said", {"text": TEXT, "via": "cli"}, source="cli",
                              actor=cfg.owner_actor, ts=now))
    ref = f"said:{said.seq}"
    ctx, state = frontdoor.gather(store, registry, said)
    system = system_prompt(load_core_prompt("frontdoor"), cfg.owner_name, pack_prompt_lines(registry, "frontdoor"))
    res = turns.run("frontdoor", system, build_prompt(ctx, TEXT), schema(ALLOWED["frontdoor"]), ref=ref, now=now)
    print(f"front door: ok={res.ok} attempts={res.attempts} cost_usd={res.cost_usd:.4f} "
          f"latency_ms={latency(store, ref)}" + (f" limited={res.limited}" if res.limited else ""))
    if not res.ok:
        print(f"  error: {res.error}")
        return res
    print(f"  reason: {short(res.out.get('reason') or '', 400)}")
    actions = check("frontdoor", res.out, state)
    for a in actions:
        rest = {k: short(v, 120) for k, v in a.items() if k != "type"}
        print(f"  action {a['type']}: {rest}")
    for a in actions:
        if a["type"] == "note":
            print(f"  refusal note: {a['text']}")
    titles = {a["job"]: frontdoor.job_title(store, state.jobs[a["job"]])
              for a in actions if a["type"] == "send_to_job"}
    p = frontdoor.plan(actions, said, state, owner_actor=cfg.owner_actor, owner_name=cfg.owner_name,
                       titles=titles)
    for e in p.events:
        print(f"  would record {e.type} (question {e.question}): {short(e.body)}")
    for c in p.commands:
        if isinstance(c, RequestEffect) and c.kind == "telegram.send":
            print(f"  would send telegram reply ({c.key}):\n    {c.payload.get('text')}")
        else:
            fields = dataclasses.asdict(c) if dataclasses.is_dataclass(c) else vars(c)
            print(f"  would apply {type(c).__name__}: {short(fields, 300)}")
    for key, rec in p.confirms:
        print(f"  would keep confirm {key}: {short(rec)}")
    if not p.commands and not p.events:
        print("  (no commands)")
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.environ.get("ROCI_CONFIG") or DEFAULT_CONFIG)
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    registry = load_packs(cfg.pack_paths, import_adapters=True)
    print(f"config {cfg.path}; packs {', '.join(sorted(registry.packs))}; agents {cfg.agents}")
    tmp = tempfile.mkdtemp(prefix="roci-agent-turns-")
    cfg.state_dir = tmp                       # turn cwd + allowed reads; never the live state dir
    os.makedirs(cfg.results_dir, exist_ok=True)
    store = Store.open(cfg.db_path, cfg.owner_actor)
    total, ok = 0.0, False
    try:
        turns = TurnRunner(store, cfg)
        now = ids.utc_now()
        r1 = frontdoor_turn(store, registry, cfg, turns, now)
        total += r1.cost_usd
        if r1.cost_usd > ABORT_USD:
            print(f"ABORT: the front door turn cost {r1.cost_usd:.4f} USD (> {ABORT_USD}); no brief turn")
        else:
            text, r2 = brief.run(turns, store, registry, cfg.owner_name, ids.utc_now())
            total += r2.cost_usd
            print(f"brief: ok={r2.ok} attempts={r2.attempts} cost_usd={r2.cost_usd:.4f}")
            if r2.error:
                print(f"  error: {r2.error}")
            print("  text:\n    " + text.replace("\n", "\n    ") if text.strip() else "  text: (empty)")
            ok = r1.ok and r2.ok
    finally:
        store.close()
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"total cost_usd={total:.4f}")
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
