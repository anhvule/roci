"""Plain-text views for the CLI. Pure: API dicts in, text out."""

from __future__ import annotations

import json

from .. import asks

TITLE_W = 60


def _short(text, n=TITLE_W) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _time(ts) -> str:
    return (ts or "")[:16].replace("T", " ")


def _opts(q) -> str:
    opts = q.get("options") or []
    return ", ".join(f"{o.get('id')}={o.get('label', o.get('id'))}" for o in opts)


def _parts(q) -> list:
    """The questions of an ask that carries several, one line each, with the answer or the ways to give one."""
    rows, open_, answers = [], q.get("state") == "open", q.get("answers") or {}
    for p in q.get("questions") or []:
        ways = [f"{o['id']}={o.get('label', o['id'])}" + (" (recommended)" if o.get("recommended") else "")
                for o in p.get("options") or []]
        if p.get("allow_text"):
            ways.append("or words" if ways else "words")
        got = (answers.get(p["id"]) or {}).get("text")
        end = f"  [{', '.join(ways)}]" if open_ else f"  -> {_short(got)}" if got else ""
        rows.append([p["id"], _short(p.get("text")) + end])
    out = ["  " + line for line in _table(rows)]
    if rows and open_ and q.get("asked_of") == "you":
        how = " ".join(f"{p['id']}=…" if p.get("options") else f"--text {p['id']}=\"…\"" for p in q["questions"])
        out.append(f"    answer: roci answer {q['id']} {how}")
    return out


def _table(rows, header=None) -> list:
    if not rows:
        return []
    rows = [header] + rows if header else rows
    widths = [max(len(str(r[i])) for r in rows) for i in range(len(rows[0]) - 1)]
    out = []
    for r in rows:
        cells = [str(c).ljust(w) for c, w in zip(r, widths)] + [str(r[-1])]
        out.append("  " + "  ".join(cells).rstrip())
    return out


def worker_agent(j: dict) -> str:
    """`ios-north · codex`: a job's worker and the agent it runs on (the API fills `agent`)."""
    w, a = j.get("worker") or "", j.get("agent") or ""
    return f"{w} · {a}" if w and a else w


def format_workers(workers) -> str:
    """`roci workers`: each worker, its agents (the default first, marked *), cap, live."""
    if not workers:
        return "No workers."
    rows = []
    for w in sorted(workers, key=lambda x: x.get("name") or ""):
        agents = list(w.get("agents") or [])
        shown = ", ".join([f"{agents[0]}*"] + agents[1:]) if agents else "(program)"
        rows.append([w.get("name") or "", shown, str(w.get("cap") or ""), "yes" if w.get("live") else "no",
                     ", ".join(w.get("aliases") or [])])
    return "\n".join(_table(rows, ["WORKER", "AGENTS (* default)", "CAP", "LIVE", "ALIASES"]) +
                     ["  (* = the agent a goal runs on unless it asks for another: roci set G-n agent=…)"])


def format_machines(machines) -> str:
    """`roci machines`: each machine's live status, priority, workers, agents and free/cap slots."""
    if not machines:
        return "No machines."
    lines = []
    for m in machines:
        name = m.get("machine") or "?"
        tag = "home" if m.get("home") else "runner"
        st = "paused" if m.get("paused") else ("online" if m.get("online") else "offline")
        seen = _time(m.get("last_seen")) or "never"
        lines.append(f"{name} ({tag}, {st}, pri={m.get('priority', 0)}, seen {seen})")
        workers = m.get("workers") or {}
        if not workers:
            lines.append("  (no capabilities reported yet)")
            continue
        rows = []
        for wn in sorted(workers):
            w = workers[wn] or {}
            ag = ", ".join(w.get("agents") or []) or "(program)"
            slots = f"{w.get('free', 0)}/{w.get('cap', 0)} free"
            blk = w.get("blocked") or {}
            note = "; ".join(f"{k}: {v}" for k, v in sorted(blk.items())) if isinstance(blk, dict) else ""
            rows.append([wn, ag, slots, note])
        lines.extend(_table(rows, ["WORKER", "AGENTS", "SLOTS", "BLOCKED"]))
        qm = m.get("quotas") or {}
        if qm:
            qparts = []
            for ag in sorted(qm):
                qi = qm[ag] or {}
                rem = f"{qi['remaining_pct']:.0f}%" if isinstance(qi.get("remaining_pct"), (int, float)) else "?"
                extra = f" cd={qi['cooldown_in']}" if qi.get("cooldown_in") else (
                    f" rst={qi['resets_in']}" if qi.get("resets_in") else "")
                qparts.append(f"{ag}:{qi.get('status', '?')}({rem}{extra})")
            lines.append("  quotas: " + ", ".join(qparts))
    return "\n".join(lines)


def _ref_name(ref: dict) -> str:
    worker, role = ref.get("worker") or "*", ref.get("role") or "build"
    return f"any {role}" if worker == "*" else f"{worker} {role}"


def format_quotas(data: dict) -> str:
    """`roci quotas`: per-(account, agent) quota state, cooldowns, rolling usage and cost estimates."""
    lines = [f"Quotas at {_time(data.get('time'))} UTC"]
    accounts = data.get("accounts") or []
    if not accounts:
        lines.append("  (no quota data yet)")
    else:
        rows = []
        for a in accounts:
            rem = f"{a['effective_remaining_pct']:.0f}%" if isinstance(a.get("effective_remaining_pct"), (int, float)) else "?"
            cd = f"cooldown {a['cooldown_in']}" if a.get("cooldown_in") else (
                f"resets {a['resets_in']}" if a.get("resets_in") else "—")
            rw = a.get("rolling_window") or {}
            win = f"{rw.get('jobs', 0)} jobs · {rw.get('turns', 0)}t · ${rw.get('cost_usd', 0):.2f} ({rw.get('window_hours', 24)}h)"
            rows.append([a.get("agent") or "", a.get("account") or "", a.get("status") or "unknown",
                         rem, a.get("source") or "", cd, win])
        lines.extend(_table(rows, ["AGENT", "ACCOUNT", "STATUS", "REM", "SOURCE", "RESET / COOLDOWN", "ROLLING WINDOW"]))
        wrows = []
        for a in accounts:
            for w in a.get("windows") or []:
                pv = w.get("pace_verdict") or {}
                if w.get("expired"):
                    left, note = "—", "reset since the last reading"
                else:
                    left = f"{w['remaining_pct']:.0f}%" if isinstance(w.get("remaining_pct"), (int, float)) else "?"
                    if pv.get("runs_out"):
                        note = ("runs out before reset" + (f" ({w['status']})" if w.get("status") in ("warn", "critical")
                                                           else ", far off"))
                    elif pv:
                        note = "lasts to reset"
                    else:
                        note = {"under": "under pace", "over": "burning fast", "on": "on pace"}.get(w.get("pace") or "", "")
                    if w.get("stale"):
                        note = (note + ", " if note else "") + "stale"
                jobs = f"≈{w['jobs_left']:.0f}" if isinstance(w.get("jobs_left"), (int, float)) else "—"
                rate = f"{pv['rate_pct_h']:.1f}%/h" if isinstance(pv.get("rate_pct_h"), (int, float)) else "—"
                wrows.append([a.get("agent") or "", w.get("label") or "", left, jobs, rate,
                              pv.get("runs_out_in") or "—", w.get("resets_in") or "—",
                              _time(w.get("probed_at")) or "—", note])
        if wrows:
            lines.append("")
            refs = sorted({f"{a['agent']}: {_ref_name(a['ref_job'])}" for a in accounts if a.get("ref_job")})
            lines.append("Windows" + (f"  (jobs left counted in {'; '.join(refs)})" if refs else
                                      "  (jobs left: not learned yet)"))
            lines.extend(_table(wrows, ["AGENT", "WINDOW", "LEFT", "JOBS LEFT", "BURN", "RUNS OUT IN",
                                        "RESETS IN", "PROBED", "NOTE"]))
    alerts = data.get("alerts") or []
    if alerts:
        lines.append("")
        lines.append(f"Alerts ({len(alerts)})")
        for al in alerts:
            rem = f"{al['remaining_pct']:.0f}%" if isinstance(al.get("remaining_pct"), (int, float)) else "?"
            when = al.get("cooldown_in") or al.get("resets_in") or "unknown"
            lines.append(f"  [{al.get('status')}] {al.get('agent')} ({al.get('account')}): rem={rem}, reset/cd={when}")
    ests = data.get("estimates") or []
    if ests:
        lines.append("")
        lines.append("Historical cost estimates")
        erows = []
        for e in ests:
            epct = f"{e['est_pct']:.1f}%" if isinstance(e.get("est_pct"), (int, float)) else "—"
            erows.append([e.get("worker") or "", e.get("role") or "", e.get("agent") or "",
                          str(e.get("samples") or 0), f"${e.get('median_cost_usd', 0):.2f}",
                          epct, f"{int(e.get('median_duration_s') or 0)}s"])
        lines.extend(_table(erows, ["WORKER", "ROLE", "AGENT", "N", "MED $", "EST %", "MED DUR"]))
    return "\n".join(lines)


def format_routing_audit(data: dict) -> str:
    """`roci routing-audit`: structured routing decisions and post-run actuals."""
    records = data.get("records") or []
    summary = data.get("summary") or {}
    lines = [f"Routing audit ({summary.get('total', len(records))} records, blocked={summary.get('blocked', 0)})"]
    by_ag = summary.get("by_agent") or {}
    if by_ag:
        lines.append("  by agent: " + ", ".join(f"{k}={v}" for k, v in sorted(by_ag.items())))
    if not records:
        lines.append("  (no routing decisions recorded yet)")
        return "\n".join(lines)
    rows = []
    for r in records:
        sel = f"{r['selected_machine']}/{r['selected_agent']}" if r.get("selected_agent") else "BLOCKED"
        est = f"${r['est_cost_usd']:.2f}" if isinstance(r.get("est_cost_usd"), (int, float)) else "—"
        act = f"${r['actual_cost_usd']:.2f}" if isinstance(r.get("actual_cost_usd"), (int, float)) else "—"
        dur = f"{int(r['actual_duration_s'])}s" if isinstance(r.get("actual_duration_s"), (int, float)) else "—"
        rows.append([_time(r.get("ts")), r.get("job") or "—", f"{r.get('worker')}/{r.get('role')}",
                     sel, est, act, dur, r.get("outcome") or "—", _short(r.get("reason") or "", 44)])
    lines.extend(_table(rows, ["TIME", "JOB", "WORKER/ROLE", "SELECTED", "EST $", "ACT $", "DUR", "OUTCOME", "REASON"]))
    return "\n".join(lines)


def format_delegate_result(res: dict) -> str:
    """Plain-text summary printed when `roci delegate` finishes."""
    lines = [
        f"Delegated {res.get('job')} ({res.get('role')} via {res.get('worker')} on "
        f"{res.get('machine')}/{res.get('agent')}): {res.get('verdict')} ({res.get('state')})"
    ]
    if res.get("summary"):
        lines.append(f"  summary: {res['summary']}")
    for o in res.get("outputs") or []:
        if isinstance(o, dict):
            val = o.get("url") or o.get("file") or ""
            lines.append(f"  output {o.get('name', 'file')}: {val}")
    return "\n".join(lines)


def format_goals(goals) -> str:
    if not goals:
        return "No goals."
    rows = [[g["id"], g.get("state") or "", g.get("step") or "", g.get("kind") or "", _short(g.get("title"))]
            for g in goals]
    return "\n".join(_table(rows, ["ID", "STATE", "STEP", "KIND", "TITLE"]))


def format_now(now: dict) -> str:
    lines = [f"Roci at {_time(now.get('time'))} UTC"]
    if now.get("paused"):
        lines[0] += "  (paused: " + ", ".join(now["paused"]) + ")"
    qs, effs = now.get("questions") or [], now.get("effects") or []
    lines.append("")
    if qs or effs:
        lines.append(f"Waiting on you ({len(qs) + len(effs)})")
        for q in qs:
            line = f"  {q['id']}  {q.get('goal') or ''}  {_short(q.get('text'))}"
            if q.get("options"):
                line += f"  [{_opts(q)}]"
            if q.get("questions"):
                line += f"  [{asks.count(q['questions'])}]"
            lines.append(line)
        for e in effs:
            d = e.get("describe") or {}
            target = d.get("target") or ""
            lines.append(f"  {e['id']}  {e.get('goal') or ''}  {e.get('kind')}"
                         + (f" -> {_short(target, 40)}" if target else "") + "  [approve on Telegram or the board]")
    else:
        lines.append("Nothing waits on you.")
    goals = now.get("goals") or []
    lines.append("")
    lines.append(f"Active goals ({len(goals)})")
    lines += _table([[g["id"], g.get("state") or "", g.get("step") or "", _short(g.get("title"))]
                     for g in goals]) or ["  none"]
    jobs = now.get("jobs") or []
    lines.append("")
    lines.append(f"Jobs in flight ({len(jobs)})")
    lines += _table([[j["id"], j.get("state") or "", worker_agent(j), j.get("goal") or "",
                      _short(j.get("progress") or "", 50)] for j in jobs]) or ["  none"]
    parked = now.get("parked") or []
    if parked:
        lines.append("")
        lines.append(f"Parked ({len(parked)})")
        lines += _table([[g["id"], g.get("step") or "", _short(g.get("title"))] for g in parked])
    return "\n".join(lines)


def format_goal(d: dict) -> str:
    g = d["goal"]
    lines = [f"{g['id']}  {g.get('title')}",
             f"  kind {g.get('kind')} · workflow {g.get('workflow')} · pack {g.get('pack')}",
             f"  state {g.get('state')} at step {g.get('step')}",
             f"  created {_time(g.get('created'))} · updated {_time(g.get('updated'))}"]
    if g.get("parent"):
        lines.append(f"  parent {g['parent']}")
    if g.get("space"):
        lines.append(f"  space {g['space']}")
    for name in ("inputs", "links", "facts"):
        if g.get(name):
            lines.append(f"  {name}: {json.dumps(g[name], sort_keys=True)}")
    jobs = d.get("jobs") or []
    if jobs:
        lines.append("Jobs")
        rows = []
        for j in jobs:
            r = j.get("result") or {}
            note = r.get("summary") if r else (j.get("progress") or "")
            rows.append([j["id"], j.get("step") or "", worker_agent(j), j.get("state") or "",
                         f"a{j.get('attempt') or 1}", _short(note, 50)])
        lines += _table(rows)
    qs = d.get("questions") or []
    if qs:
        lines.append("Questions")
        for q in qs:
            state = q.get("state")
            if state == "answered" and q.get("answers"):
                ans = f" ({q.get('answered_by')})"
            elif state == "answered":
                ans = f" -> {q.get('option') or _short(q.get('answer'), 40)} ({q.get('answered_by')})"
            elif state == "open":
                ans = f" (asked of {q.get('asked_of') or 'nobody yet'})"
            else:
                ans = ""
            lines.append(f"  {q['id']}  {q.get('state')}  {_short(q.get('text'))}{ans}")
            lines += _parts(q)
    effs = d.get("effects") or []
    if effs:
        lines.append("Effects")
        lines += _table([[e["id"], e.get("kind") or "", e.get("state") or "", e.get("policy") or ""]
                         for e in effs])
    kids = d.get("children") or []
    if kids:
        lines.append("Child goals")
        lines += _table([[c["id"], c.get("state") or "", c.get("step") or "", _short(c.get("title"))]
                         for c in kids])
    return "\n".join(lines)


# --- why ---------------------------------------------------------------------------

_NOISE = {"tick", "session.status", "agent.turn"}


def _who(e: dict) -> str:
    actor, source = e.get("actor") or "", e.get("source") or ""
    if actor and actor != "core":
        return f"{actor} via {source}" if source and source != actor else actor
    return source or "core"


def _what(e: dict) -> str:
    t, b = e["type"], e.get("body") or {}
    if t == "goal.created":
        return f"created: kind {b.get('kind')}, workflow {b.get('workflow')}, start {b.get('step')}"
    if t == "goal.step":
        r = f" ({b['reason']})" if b.get("reason") else ""
        return f"step {b.get('from')} -> {b.get('to')}{r}"
    if t == "goal.state":
        r = f" ({b['reason']})" if b.get("reason") else ""
        return f"state -> {b.get('state')}{r}"
    if t == "job.created":
        return (f"{e.get('job')} created at step {b.get('step')} for {worker_agent(b)} "
                f"(attempt {b.get('attempt')})")
    if t == "job.worker":
        return f"{e.get('job')} moved to {worker_agent(b)} (was {b.get('was')})"
    if t == "goal.machine":
        return f"placed on machine {b.get('machine')} (was {b.get('was')})"
    if t == "job.machine":
        return f"{e.get('job')} moved to machine {b.get('machine')} (was {b.get('was')})"
    if t == "job.leased":
        return f"{e.get('job')} leased by {b.get('runner')}"
    if t == "job.started":
        return f"{e.get('job')} started in {b.get('session')}"
    if t == "job.result":
        return f"{e.get('job')} result {b.get('verdict')}: {_short(b.get('summary'), 70)}"
    if t in ("job.lost", "job.cancelled"):
        return f"{e.get('job')} {t.split('.')[1]} ({b.get('reason')})"
    if t == "job.retry":
        return f"{e.get('job')} retried (attempt {b.get('attempt')})"
    if t == "job.progress":
        return f"{e.get('job')} progress: {_short(b.get('text'), 70)}"
    if t == "job.waiting":
        return f"{e.get('job')} waiting on {b.get('on')} {b.get('ref') or ''}".rstrip()
    if t == "question.asked":
        return f"{e.get('question')} asked: {_short(b.get('text'), 70)}"
    if t == "question.routed":
        return f"{e.get('question')} routed to {b.get('to')}"
    if t == "question.answered":
        return f"{e.get('question')} answered by {b.get('by')}: {_short(b.get('answer'), 60)}"
    if t == "you.tapped":
        return f"tapped {b.get('option')} on {b.get('ref')}"
    if t == "you.said":
        reply = f" (reply to {b['reply_to']})" if b.get("reply_to") else ""
        return f"said: {_short(b.get('text'), 60)}{reply}"
    if t == "effect.requested":
        return f"{b.get('effect')} {b.get('kind')} requested, policy {b.get('policy')}"
    if t.startswith("effect."):
        dry = " (dry run)" if b.get("dry_run") else ""
        return f"{b.get('effect')} {t.split('.')[1]}{dry}"
    if t in ("timer.set", "timer.fired"):
        return f"{b.get('timer')} {t.split('.')[1]} (due {_time(b.get('due'))})"
    if t == "manager.decided":
        return f"manager decided: {_short(b.get('reason'), 70)}"
    if t == "routing.decided":
        return f"{e.get('job')} routed to {b.get('machine')}/{b.get('agent')} ({_short(b.get('reason'), 60)})"
    if t == "job.delegated":
        return f"{e.get('job')} delegated {b.get('role')} -> {b.get('child_job')} ({b.get('worker')})"
    if t == "quota.rate_limited":
        return f"quota rate limit on {b.get('agent')} ({b.get('account')}) until {_time(b.get('cooldown_until'))}"
    if t == "quota.alert":
        return f"quota alert ({b.get('level')}): {_short(b.get('text'), 70)}"
    if t in ("core.paused", "core.resumed"):
        return f"{t.split('.')[1]} {b.get('scope') or 'all'}"
    return t


def why_events(events: list) -> list:
    """The events that changed state, in order: noise dropped, lease renewals folded away."""
    out, leased = [], set()
    for e in events:
        t = e["type"]
        if t in _NOISE:
            continue
        if t == "job.leased":
            k = (e.get("job"), (e.get("body") or {}).get("runner"))
            if k in leased:
                continue
            leased.add(k)
        if t == "job.retry":
            leased = {k for k in leased if k[0] != e.get("job")}
        out.append(e)
    return out


def format_why(subject: dict, events: list) -> str:
    """`subject` = a goal or job row (the `goal` / `job` of the API detail)."""
    if subject["id"].startswith("J-"):
        head = (f"{subject['id']} (goal {subject.get('goal')}, step {subject.get('step')}, worker "
                f"{worker_agent(subject)}) is {subject.get('state')}, attempt {subject.get('attempt') or 1}")
    else:
        head = f"{subject['id']} \"{_short(subject.get('title'))}\" is {subject.get('state')} at step {subject.get('step')}"
    lines = [head, "Because:"]
    chain = why_events(events)
    if not chain:
        lines.append("  (no events)")
    for e in chain:
        b = e.get("body") or {}
        line = f"  #{e['seq']:<5} {_time(e.get('ts'))}  {_what(e)}  [{_who(e)}]"
        if b.get("_rejected"):
            line += f"  REJECTED: {b['_rejected']}"
        lines.append(line)
    return "\n".join(lines)


def format_plan(resp: dict) -> str:
    """A goal message or open (`{plan, job, sent}`): the plan's own text, then the talk job it
    started and where the session is, when known."""
    p = resp.get("plan") or {}
    lines = [p.get("text") or "(no plan)"]
    if p.get("how") == "refuse":
        return lines[0]
    extra = []
    if resp.get("job"):
        extra.append(f"talk job {resp['job']}")
    if p.get("terminal"):
        extra.append(f"terminal {p['terminal']}")
    if p.get("space"):
        extra.append(f"space {p['space']}")
    if extra:
        lines.append("  " + " · ".join(extra))
    return "\n".join(lines)
