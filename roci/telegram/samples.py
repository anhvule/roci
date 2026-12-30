"""One sample message per template, to see them on a phone (CONTRACTS § 14).

    python3 -m roci.telegram.samples --config instance/roci.toml           # print to the console
    python3 -m roci.telegram.samples --config instance/roci.toml --send    # send through the live bot

Run from `roci/core` (or with `roci/core` on PYTHONPATH). `samples(fmt)` is pure: made-up rows,
every title marked "SAMPLE — not a real goal", ids that name nothing real. Sending writes no store
row, so no sync ever edits a sample, and a tap on one is answered "no longer in use" (its buttons
point at tg_sent row 0, which never exists). The token is read the way the service reads it
(`make_bot`: the Keychain item in `[telegram] keychain`, then ROCI_TELEGRAM_TOKEN); it is never
printed. Samples go to the main chat, never into a topic.
"""

from __future__ import annotations

import argparse
import sys

from . import html as H
from . import render as R

SAMPLE = "SAMPLE — not a real goal"
PR = "https://github.com/example/app/pull/42"


def _goal(state="open", step="build", **kw) -> dict:
    g = {"id": "G-0", "title": f"{SAMPLE} · Ship the sign-in screen", "state": state, "step": step,
         "links": {"pr": PR, "ticket": "ABC-1"}, "facts": {}}
    g.update(kw)
    return g


def samples(fmt: R.Fmt | None = None) -> list:
    """[(name, View)] — one per template."""
    f = fmt or R.Fmt()
    goal = _goal()
    out = []
    out.append(("question", R.render_question({
        "id": "Q-0", "state": "open", "allow_text": True,
        "text": "Two designs fit the spec. Which one should the build follow?",
        "tried": "Read the spec and both design frames.",
        "options": [{"id": "A", "label": "Bottom sheet", "recommended": True},
                    {"id": "B", "label": "Full screen", "effect": "adds one more screen to test"}]}, goal, f)))
    out.append(("questions", R.render_question({
        "id": "Q-0", "state": "open", "allow_text": False, "text": "Before the plan is written, please settle these.",
        "questions": [{"id": "layout", "text": "Which design?", "options": [
                          {"id": "A", "label": "Bottom sheet", "recommended": True}, {"id": "B", "label": "Full screen"}]},
                      {"id": "flag", "text": "Behind a flag?", "allow_text": True, "options": [
                          {"id": "yes", "label": "Yes", "recommended": True}]}]}, goal, f)))
    out.append(("approval", R.render_approval(
        {"id": "E-0", "kind": "slack.reply", "state": "waiting_tap"},
        {"target": "#team-channel, thread from 09:12",
         "draft": "Thanks, the fix is in review now (ABC-1). I'll post here once it ships.\n\n" + SAMPLE},
        goal, f)))
    out.append(("started", R.render_started(goal, None, f)))
    out.append(("in review", R.render_started(_goal(step="review", facts={"pr": {"state": "open"}}), None, f)))
    out.append(("merged", R.render_started(_goal(state="done", step="cleanup", facts={"pr": {"state": "merged"}}),
                                           None, f)))
    out.append(("adopted", R.render_started(goal, f"Adopted, not started: Roci started nothing. It only waits "
                                                  f"for your merge of {PR} (ABC-1). Stop only takes it off the "
                                                  f"board.", f)))
    out.append(("pr_ready", R.render_pr_ready(
        {"id": "J-0", "goal": "G-0", "result": {
            "summary": "Sign-in screen built behind its flag. Unit tests pass; `make check` is green.",
            "outputs": [{"name": "PR", "url": PR}]}}, goal, f)))
    out.append(("stack ready", R.render_send({
        "kind": "result", "status": "stack", "title": f"Stack ready for review, merge bottom-up ({SAMPLE})",
        "items": [f"ABC-1 {PR}", "ABC-2 https://github.com/example/app/pull/43"],
        "body": "Everything is green. Merging is yours.", "text": "(plain copy)"}, f)))
    out.append(("result", R.render_result(_goal(state="done", step="cleanup"), {"result": {
        "verdict": "ok", "summary": "Merged and cleaned up. The ticket moved to Done.",
        "needs_you": [{"tag": "device", "text": "Sign in once with a fresh install."}],
        "outputs": [{"name": "PR", "url": PR}]}}, f)))
    out.append(("problem", R.render_send({
        "kind": "problem", "title": f"Problem ({SAMPLE})",
        "text": "G-0: the new inputs route to no worker, so job J-0 was not moved and still runs on "
                "app-worker. Change the inputs again, or stop the goal."}, f)))
    out.append(("parked", R.render_goal_problem(_goal(state="parked"), "engine error: the session ended "
                                                                         "without a result", f)))
    login = R.render_problem("Codex is logged out on m5: its jobs wait (none is started or resumed). Run "
                             "`codex login` on m5; they go on by themselves after the login. Jobs of "
                             "other agents go on.", "", f)
    login.text = login.text.replace("</b>", f" ({H.esc(SAMPLE)})</b>", 1)
    out.append(("login needed", login))
    out.append(("brief", R.render_send({
        "kind": "brief", "title": f"Daily brief ({SAMPLE})",
        "text": "Nothing waits on you.\n- G-0 is in review: " + PR + "\n- Q-0 was answered by the answerer"}, f)))
    log = "\n".join(f"{i:02d}:00 step {i} ok" for i in range(1, 25))
    out.append(("chain report", R.render_send({
        "kind": "result", "status": "chain", "title": f"Auto-merge chain G-0 finished ({SAMPLE})",
        "body": "all 2 PRs merged.", "items": [f"ABC-1: merged · {PR}",
                                               "ABC-2: merged · https://github.com/example/app/pull/43"],
        "detail": "Try on device:\n- ABC-1: sign in once with a fresh install\n" + log, "text": "(plain copy)"}, f)))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m roci.telegram.samples", description=__doc__.split("\n")[0])
    ap.add_argument("--config", required=True, help="the instance config (instance/roci.toml)")
    ap.add_argument("--send", action="store_true", help="send through the live bot (default: print only)")
    ap.add_argument("--only", action="append", default=[], help="one sample name (repeatable)")
    a = ap.parse_args(argv)

    from ..config import load_config
    from ..runtime.ctx import Scrubber
    from ..secrets import secret
    from .bot import ConsoleBot, TelegramError
    from .service import make_bot

    config = load_config(a.config)
    scrub = Scrubber()

    def read_secret(name):
        value = secret(name)
        scrub.add(value)
        return value

    if a.send:
        bot = make_bot(config, secret_fn=read_secret, scrub=scrub)
        if getattr(bot, "console", False):
            print("no live bot: set [telegram] user_id and the Keychain token first", file=sys.stderr)
            return 2
    else:
        bot = ConsoleBot(out=sys.stdout, scrub=scrub)
    fmt = R.Fmt.from_config(config, scrub)
    failed = 0
    for name, view in samples(fmt):
        if a.only and name not in a.only:
            continue
        out = R.finish(view, 0, scrub)
        mid = None
        try:
            for i, part in enumerate(out.parts):
                m = bot.send(part, out.rows if i == 0 else None, quiet=view.quiet if i == 0 else True,
                             reply_to=mid, html=True)
                mid = mid or m
            if not a.send:
                print(f"=== {name} (html)\n{out.parts[0]}\n")
            else:
                print(f"sent {name}")
        except TelegramError as e:
            failed += 1
            print(f"failed {name}: {scrub(str(e))}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
