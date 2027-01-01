"""What a goal at Autopilot does with one event. Pure: the commands to Autopilot and its status are in `adapters/`."""
import re
import shlex

from roci.model import (GOAL_ACTIVE, Advance, Ask, CancelJob, RequestEffect, SetFact, SetGoalState,
                        WithdrawQuestion)

PACK = "autopilot"
FOLLOWS = ("autopilot-ticket", "autopilot-investigate", "autopilot-fix")      # the goal kinds whose ticket is at Autopilot
HOMES_BUILD = "harness-build"           # a workflow of a home, from before this pack was built in: its goals at Autopilot are followed too
PR = re.compile(r"https://[A-Za-z0-9.-]+/[A-Za-z0-9._~/-]+")
OWNER_VIA = ("telegram", "board")       # where a tap is the owner's own; `cli` may be an agent
FINAL_TRY = 4                           # the core tries an effect that often
OVER = ("failed", "lost", "refused", "gone", "delivered", "adopted", "cleaning", "cleaned")
PORT = "forward-port"                   # the `id` of the question about a Forward-port: it takes a choice, and words only beside one
PLACE = re.compile(r"[^\s/|`:~][^|`:\n]*:[1-9][0-9]*")     # what a row of `reality` may name: a line of a file, or a ticket to come first
PREREQUISITE = re.compile(r"MISSING [—–-] prerequisite: [A-Za-z][A-Za-z0-9]*-[0-9]+")
ISSUE = re.compile(r"[A-Za-z][A-Za-z0-9]*-[0-9]+")
BUTTONS = 6                             # the core takes no card with more
LOOK = {"label": "I ran it, look again", "effect": "Roci reads Autopilot's status at once. The tap itself changes nothing there."}


def run_waits(detail):
    """Whether a blocked ticket's run waits for the owner. Else its PR or its window is the trouble."""
    return "needs you: " in str(detail or "")


def follows(goal):
    """Whether this goal waits for what becomes of its ticket at Autopilot."""
    return goal["kind"] in FOLLOWS or (goal["kind"] == HOMES_BUILD and goal.get("step") in ("asking", "following"))


def ticket_of(goal):
    """The ticket id. Whatever else an intake put there is only ever shown, never run. A goal for a bug is made
    without one: it holds it as a fact, once there is one."""
    found = (goal.get("facts") or {}).get("ticket")
    return clean((goal.get("inputs") or {}).get("ticket") or (found if isinstance(found, str) else ""), 40).upper()


def plain(text):
    """Words on one line, and otherwise as they were written."""
    return " ".join("".join(c if c.isprintable() else " " for c in str(text or "")).split())


def clean(text, limit=600):
    """Words from outside, as plain text on one line: no markup, no link, no command to tap.

    The core turns `ticks`, **stars** and URLs in a message into markup. Telegram makes a link of
    `evil.com` by itself, and of `/word` a button that sends that command to Roci. An invisible
    character (a word joiner) breaks those."""
    t = plain(text).replace("`", "'").replace("**", "*")
    t = re.sub(r"\w+://", "", t)
    t = re.sub(r"(?<=\w)\.(?=\w)", ".\u2060", t)
    t = re.sub(r"(?<![\w/])/(?=\w)", "/\u2060", t)
    t = re.sub(r"@(?=\w)", "@\u2060", t)
    return t if len(t) <= limit else t[:limit - 1].rstrip() + "…"


# --- the step `run` ---------------------------------------------------------------------------

def hand_over(view, job, now):
    """Move a goal on from the placeholder. First the step, then the job: a cancelled job of the current
    step counts as a failed one."""
    to, why = ("following", "Autopilot picked it up") if (view.goal.get("inputs") or {}).get("picked_up") else ("asking", "Autopilot builds it")
    return [Advance(key=view.key("goto"), goal=view.id, to=to, reason=why), CancelJob(job=job["id"], reason=why)]


def was_asked_for(goal, starts):
    """Whether the owner asked for this ticket, or Autopilot picked it up by itself. `starts`: the goal's effects
    `autopilot.start`. They tell it for a goal that an older pack made, too."""
    if goal["workflow"] != "autopilot-ticket":
        return goal["workflow"] == HOMES_BUILD
    if goal.get("step") == "run":
        return not (goal.get("inputs") or {}).get("picked_up")
    return goal.get("step") == "asking" or bool(starts)


def _picked_up(view):
    return view.goal["workflow"] == "autopilot-ticket" and not was_asked_for(
        {**view.goal, "step": view.step}, [e for e in view.effects if e["kind"] == "autopilot.start"])


# --- the steps `asking` and `following` -------------------------------------------------------

def follow(view, ev, now):
    """One event of a goal that Autopilot works for."""
    if ev.type == "goal.state":
        return _reopened(view) if ev.body.get("state") == "open" else []
    if ev.type == "autopilot.ticket":
        return _ticket(view, ev) if ev is _latest(view) else []
    if ev.type in ("effect.sent", "effect.failed"):
        return _effect(view, ev)
    return _answered(view, ev)


def nobody_follows(event, store, describe_effect):
    """May the row `unfollowed` make a goal? Not when an open one has the ticket."""
    return not any(ticket_of(g) == event.body.get("ticket") and follows(g) for g in store.list_goals(state=list(GOAL_ACTIVE)))


def _latest(view):
    """The newest state in this batch. Older ones are out of date, as after a pause."""
    seen = [e for e in view.events if e.type == "autopilot.ticket" or
            (e.type == "goal.state" and e.body.get("state") == "open")]
    return max(seen, key=lambda e: e.seq) if seen else None


def _tell(view, ev, title, text="", *, status="info", quiet=False, pr=None, key="tell"):
    links = [{"label": "Pull request", "url": pr}] if pr and PR.fullmatch(str(pr)) else []
    return RequestEffect(key=view.key(f"{key}:{ev.seq}"), goal=view.id, kind="telegram.send", payload={
        "kind": "notify", "goal": view.id, "status": status, "quiet": quiet,
        "title": title, "text": text, "links": links})


def _park(view, reason):
    """The core sends the reason with its own buttons, so there is no message of ours."""
    return [*_withdraw(view, "the ticket is parked"),
            SetGoalState(goal=view.id, state="parked", reason=reason)]


def _withdraw(view, why):
    return [WithdrawQuestion(question=q["id"], reason=why) for q in view.questions if q["state"] == "open"]


def _last_taps(view, ev):
    """The goal stops here, and with it every word about an answer that is on its way. So send what was
    tapped beside this event, and say so once. The mark keeps it from answering anything else."""
    sends = [c for e in view.events if e.type in ("you.tapped", "question.answered") and not e.body.get("_rejected")
             for c in _answered(view, e) if isinstance(c, RequestEffect) and c.kind == "autopilot.answer"]
    if not sends and not any(e["kind"] == "autopilot.answer" and e["state"] == "pending" for e in view.effects):
        return []
    ticket = ticket_of(view.goal)
    return [*sends, _tell(view, ev, f"Your tap on {ticket} was sent", "This goal ended at the same moment, so it cannot tell "
                          "you whether Autopilot took it. If the question is still open, its card comes again.",
                          quiet=True, key="tap")]


def _reopened(view):
    """The owner tapped Retry or Resume on a parked goal. The new round makes the trigger tell the
    ticket's state again. A goal that never asked Autopilot does not ask now either."""
    out = [SetFact(goal=view.id, name="round", value=int(view.facts.get("round") or 0) + 1)]
    to = _resumes_at(view)
    if to:
        out.append(Advance(key=view.key("goto"), goal=view.id, to=to, reason="the owner resumed it"))
    return out


def _resumes_at(view):
    """The step a resumed goal goes to, or None when it stays where it is."""
    if view.goal["workflow"] == "autopilot-fix":
        if view.step != "asking":
            return None
        return "following" if view.facts.get("late") else "asking"      # an answer that was too late is not given again
    return None if _picked_up(view) else "asking"       # Autopilot says "has it already" when it has


def _ticket(view, ev):
    b, ticket = ev.body, ticket_of(view.goal)
    state, detail, pr = b.get("state"), clean(b.get("happened") or b.get("detail")), b.get("pr")
    if state == "duplicate":
        said = [] if _picked_up(view) else [
            _tell(view, ev, f"{ticket} is followed already", f"{b.get('other')} follows it, so this one ends.")]
        return [*said, *_last_taps(view, ev), Advance(key=view.key("goto"), goal=view.id, to="end.done",
                               reason=f"{b.get('other')} follows {ticket}")]
    if view.step != "following":
        return []
    question = _question(b)
    out = [SetFact(goal=view.id, name="mark", value=question.get("mark"))]
    loop = [] if state in OVER else _loop(view, ev)
    out += loop
    if state not in OVER:
        out += _verifying(view, ev)
    if state == "blocked" and (question or b.get("command")):
        asked = _asked_already(view, b, question["mark"]) if question else \
            [q for q in view.questions if _looks_for(q) == _wait_of(b) and q["state"] == "open"]
        out += [WithdrawQuestion(question=q["id"], reason="Autopilot asks something else now")
                for q in view.questions if q["state"] == "open" and q not in asked]
        return out if asked else [*out, *_ask(view, ev, b)]
    if state in OVER:
        out += _last_taps(view, ev)
    if state in ("failed", "lost"):
        what = "failed" if state == "failed" else "was lost: its run is gone"
        return out + _park(view, f"{ticket} {what}. {detail or 'Autopilot gives no reason.'} "
                                 f"To try again, first run `autopilot reset {ticket}` in your terminal.")
    if state == "refused":
        why = clean("; ".join(b.get("reasons") or [])) or "it gives no reason"
        return out + _park(view, f"Autopilot will not build {ticket}: {why}.")
    if state == "gone":
        return out + _park(view, f"Autopilot no longer has {ticket}, as after `autopilot reset {ticket}`. "
                                 "Nothing works on it now.")
    out += _withdraw(view, "it was answered, or Autopilot no longer asks it")
    if state == "unclear" or (state == "blocked" and b.get("verifying")):
        return out                      # answered, or blocked with no button: the trigger tells later which
    if state == "blocked":
        if not run_waits(b.get("detail")):
            return [*out, _tell(view, ev, f"{ticket} needs you", f"{detail or 'Autopilot gives no reason.'}\n\nNo button can "
                                "answer this. `autopilot status` in your terminal shows where it stands.",
                                status="question", pr=pr)]
        return [*out, _tell(view, ev, f"{ticket} is still blocked",
                            f"{detail}\n\nIt has stood like this for some minutes, with no button to answer it.\n"
                            "- If you answered it already, nothing has gone on since. See with `autopilot status`, in your "
                            "terminal, whether `autopilot run` is looping.\n"
                            f"- If you did not, run `harness owner-token {ticket} clear` and then `harness wait {ticket} "
                            "clear` in the ticket's repo. Its window shows what it asks now, and which command takes a "
                            "decision in your own words.", status="question", pr=pr)]
    if state == "delivered":
        text = "\n".join(x for x in (f"Verdict: {clean(b['verdict'])}" if b.get("verdict") else "", detail) if x)
        text = text or ("Its PR waits for you." if pr else "Autopilot names no PR.")
        return [*out, _tell(view, ev, f"{ticket} is delivered", text, status="done", pr=pr),
                Advance(key=view.key("goto"), goal=view.id, to="end.done", reason=f"{ticket} is delivered")]
    if state in ("adopted", "cleaning", "cleaned"):
        return [*out, _tell(view, ev, f"Autopilot is finished with {ticket}", detail or f"Its status is {state}.",
                            quiet=True, pr=pr),
                Advance(key=view.key("goto"), goal=view.id, to="end.done", reason=f"{ticket} is {state}")]
    if state == "requested":
        waits, before = b.get("waits_for") or "", view.facts.get("waits")
        out.append(SetFact(goal=view.id, name="waits", value=waits))
        if waits and before is not None and waits != before and not loop:      # else that message has said it
            out.append(_tell(view, ev, f"{ticket} still waits", f"Autopilot says: {clean(waits)}.", quiet=True))
        return out
    # Anything else is work, also a status that is newer than this pack.
    if _picked_up(view) and not view.effects:
        out.append(_tell(view, ev, f"Autopilot works on {ticket}", clean(b.get("title")) or "It has no title.", quiet=True))
    return out


def _loop(view, ev):
    """A request that no `autopilot run` takes up is told once, aloud, with the command that starts one. The fact holds that
    until a loop runs or the request is taken up, which is a quiet line. The message comes before its fact: when Roci dies
    between the two, the message is there and is not sent twice."""
    b, ticket, idle = ev.body, ticket_of(view.goal), bool(ev.body.get("no_loop"))
    if idle == bool(view.facts.get("no_loop")):
        return []
    says = f"Autopilot says: {clean(b['waits_for'])}." if b.get("waits_for") else ""
    fact = SetFact(goal=view.id, name="no_loop", value=idle or None)
    if idle:
        return [_tell(view, ev, f"{ticket} waits, and no Autopilot loop runs",
                      f"Autopilot has the request for {ticket}, but no `autopilot run` is looping, so nothing takes it up."
                      f"{' It also waits for something else. ' + says if says else ''}\n\nTo start one, run this in a terminal "
                      f"tab of its own, and leave it open:\n`{_run(view)}`", status="question", key="loop"), fact]
    text = "Autopilot has taken it up." if b.get("state") != "requested" else \
        f"An `autopilot run` loops now, but something else holds it back. {says}" if says else "An `autopilot run` loops now and takes it up."
    return [_tell(view, ev, f"{ticket} waits for no loop any more", text, quiet=True, key="loop"), fact]


def _run(view):
    """With its path, because nothing installs the word `autopilot`."""
    path = _config(view).get("autopilot")
    return f"python3 {shlex.quote(str(path))} run" if path else "autopilot run"


def _verifying(view, ev):
    """One quiet line for each Verification. The fact holds when it began, for as long as it runs."""
    since, told = ev.body.get("verifying"), view.facts.get("verifying")
    if since == told:
        return []
    out = [SetFact(goal=view.id, name="verifying", value=since)]
    if since:
        out.append(_tell(view, ev, f"{ticket_of(view.goal)} is being verified", "Autopilot's Verifier checks its claim that it is "
                         "done. That may take a while, and you hear what comes of it.", quiet=True, key="verifying"))
    return out


def _question(b):
    """What the status of a ticket asks: one that a tap answers, or a `blocking_question`, which takes a choice or words."""
    return b.get("question") or b.get("blocking_question") or {}


def _taps(b):
    """What one tap can do for a ticket, each with its own mark. At a token cap these may be two; the first is the `question`."""
    return (b.get("questions") or [b["question"]])[:BUTTONS] if b.get("question") else []


def _asked_already(view, b, mark):
    """The cards of this very question, so that it gets no second one: the open one, else those that were answered. An open one counts
    only with the buttons Autopilot takes now, because the raise of a token cap can come and go while the wait stays."""
    def marks(ticket):
        return [t["mark"] for t in _taps(ticket)]
    cards = [q for q in view.questions if _mark(view, q) == mark and q["state"] != "withdrawn"]
    still = [q for q in cards if q["state"] == "open"]
    return [q for q in still if marks(_card(view, q)["about"]) == marks(b)] if still else cards


def _ask(view, ev, b, note=""):
    """The card of a wait. With a question of Autopilot its buttons answer that. Without one only the command can, and the
    button has the status read again."""
    ticket, asks, command = ticket_of(view.goal), b.get("blocking_question"), b.get("command")
    detail = clean(asks.get("text"), 1500) if asks else ""
    detail = detail or clean(b.get("happened") or b.get("detail")) or f"{ticket} needs you, and Autopilot gives no reason."
    text = note + (detail if detail.startswith(ticket) else f"{ticket} needs you: {detail}")
    if PR.fullmatch(str(b.get("pr") or "")):
        text += f"\n{b['pr']}"
    if command:
        where = f", in the repo {clean(b['repo'], 80)}" if b.get("repo") else ""
        text += f"\n\nThis takes a command in your terminal{where}:\n{_shown(command)}"
    about = {**{k: b.get(k) for k in ("detail", "pr", "question")},
             **{k: b[k] for k in ("happened", "command", "repo", "blocking_question", "questions", "words") if b.get(k)}}
    key, out = view.key(f"ask:{ev.seq}"), []
    # The mark and what the card is about are stored with this very question, and an answer finds them there and nowhere else.
    if asks:
        options, more = _choices(asks, b.get("words"))
        text, card = text + more, {"mark": asks["mark"], "about": about}
        if options:
            options[0].update(card)
        else:                           # no option to hold them, so a fact does, under the key of this card. It comes before the card.
            out.append(SetFact(goal=view.id, name="card", value={"key": key, **card}))
    else:
        buttons = [{"label": clean(t["label"], 60), "mark": t["mark"], **({"effect": clean(t["means"])} if t.get("means") else {})}
                   for t in _taps(b)] or [LOOK]
        options = [{"id": str(n), **button} for n, button in enumerate(buttons, 1)]
        options[0]["about"] = about
    return [*out, Ask(key=key, goal=view.id, question={
        "text": text, "tags": ["product"], "blocking": True, "allow_text": bool(asks), "options": options})]


def _choices(asks, words):
    """`(the options, what the card says of them)`. The id of an option is the number Autopilot knows the choice by."""
    options, rest = [], []
    for n, c in enumerate(asks.get("choices") or [], 1):
        if n > BUTTONS:
            rest.append(f"- {clean(c['text'], 300)}")
            continue
        follows = f"Your own earlier answer, from {clean(c['owner_said'])}" if c.get("owner_said") else clean(c.get("means"))
        options.append({"id": str(n), "label": clean(c["text"], 300), **({"effect": follows} if follows else {})})
    more = "\n\nThere is no button for these. To take one, reply with its words:\n" + "\n".join(rest) if rest else ""
    if asks["id"] == PORT:
        more += f'\n\nYour words go with the button you tap: "{clean(words, 300)}"' if words else \
            "\n\nTo say why, reply to this card first. Your words then go with the button you tap."
    return options, more


def _shown(command):
    """The owner pastes it, so it is shown to the letter or not at all. 300 is what the core still shows as code."""
    if not command.isprintable() or "`" in command or len(command) > 300:
        return "It cannot be shown here as it is. `autopilot status --json` in your terminal has it."
    return f"`{command}`" + ("\nPut your own words in the place of `<why>`." if "<why>" in command else "")


def _card(view, question):
    """The `mark` and the `about` of a card, as `_ask` stored them."""
    first, card = (question.get("options") or [{}])[0] or {}, view.facts.get("card") or {}
    return first if first or card.get("key") != question.get("key") else card


def _mark(view, question):
    return _card(view, question).get("mark")


def _wait_of(b):
    return b.get("happened"), b.get("command")


def _looks_for(question):
    """What the card of a command is about, or None for any other question."""
    about = ((question.get("options") or [{}])[0] or {}).get("about") or {}
    return _wait_of(about) if about.get("command") and not _question(about) else None


def _answered(view, ev):
    """The owner answered a question of this goal. Only a tap counts, because words may have been read wrongly. A blocking
    question also takes the words themselves."""
    ref = ev.body.get("ref") if ev.type == "you.tapped" else ev.question
    q = next((q for q in view.questions if q["id"] == ref), None)
    if q is not None and _looks_for(q):     # it answers nothing, so it does not matter who asks for the look
        return [RequestEffect(key=f"{q['id']}:look", goal=view.id, kind="autopilot.look", payload={"ticket": ticket_of(view.goal)})]
    if q is None or not _mark(view, q):
        return []
    about, option, mark = _card(view, q)["about"], ev.body.get("option"), _mark(view, q)
    asks, answer = about.get("blocking_question"), None
    if ev.type == "you.tapped":
        if ev.body.get("via") in OWNER_VIA and option in [o["id"] for o in q["options"]]:
            answer = {"choice": int(option), **({"words": about["words"]} if about.get("words") else {})} if asks else {}
            mark = next(o for o in q["options"] if o["id"] == option).get("mark") or mark       # at a token cap each button has its own
    elif asks and ev.body.get("source") in OWNER_VIA and not option:       # an option beside words is a guess at them
        words = plain(ev.body.get("answer"))
        if words and asks["id"] == PORT:
            return _again(view, ev, q, "", words=words)
        answer = {"words": words} if words else None
    if answer is None:
        return _again(view, ev, q, "That does not count as your answer. Tap a button in Telegram or on the board, or reply to this "
                      "card there. " if asks else f"Only a tap on {'a' if about.get('questions') else 'the'} button in Telegram or on the "
                      "board answers this. ")
    return [RequestEffect(key=f"{q['id']}:answer", goal=view.id, kind="autopilot.answer",
                          payload={"ticket": ticket_of(view.goal), "mark": mark, "question": q["id"], **answer})]


def _again(view, ev, q, note, **more):
    """The same question on a new card, when it is still the one Autopilot asks."""
    newest = _latest(view)
    now = (_question(newest.body).get("mark") if newest is not None and newest.type == "autopilot.ticket"
           else view.facts.get("mark"))
    return _ask(view, ev, {**_card(view, q)["about"], **more}, note) if now == _mark(view, q) else []


def _looked(view, ev):
    """What the look after "I ran it, look again" found. The new round makes the trigger tell the ticket's state again, so
    the card is not lost when there was no look, and one that was out of date goes away."""
    out = [SetFact(goal=view.id, name="round", value=int(view.facts.get("round") or 0) + 1)]
    b = (_came(ev, "autopilot.look") or {}).get("ticket") or {}
    if b.get("state") != "blocked" or _question(b) or not b.get("command") or _latest(view) is not None or \
            any(q["state"] == "open" for q in view.questions):
        return out
    return [*out, *_ask(view, ev, b, "Still so when Roci looked just now. If the command worked, this card closes by itself at "
                                     "Autopilot's next pass.\n")]


def _came(ev, kind):
    """What a command to Autopilot came to: `{outcome, said}`, or None while the core tries it again. With `ours` the words
    are the pack's own, and not from outside."""
    if ev.type == "effect.failed":
        if ev.body.get("retryable") and (ev.body.get("attempt") or 1) < FINAL_TRY:
            return None
        return {"outcome": "broken", "said": ev.body.get("error")}
    if ev.body.get("dry_run"):
        return {"outcome": "broken", "said": not_live(kind), "ours": True}
    return ev.body.get("result") or {}


def _said(got, ticket):
    if got.get("ours"):
        return got["said"]              # the owner copies from them: no invisible character in them
    return clean(got.get("said")).removeprefix(f"{ticket}: ") or "it gives no reason"


def not_live(kind):
    return f"{kind} is not switched on: add it to `live` under [effects] in the instance config and restart Roci"


def _effect(view, ev):
    e = next((e for e in view.effects if e["id"] == ev.body.get("effect")), None)
    if e is not None and e["kind"] == "autopilot.look":
        return _looked(view, ev)
    if e is None or e["kind"] not in ("autopilot.start", "autopilot.answer"):
        return []
    ticket = ticket_of(view.goal)
    got = _came(ev, e["kind"])
    if got is None:
        return []
    outcome, said = got.get("outcome"), _said(got, ticket)
    if e["kind"] == "autopilot.start":
        if view.step != "asking" or e["key"] != view.key("enter:autopilot.start"):
            return []
        if outcome == "ok":
            waits = "asked for, and it waits: " in said
            return [_tell(view, ev, f"{ticket} waits at Autopilot" if waits else f"Autopilot has {ticket}", said,
                          status="info" if waits else "started", quiet=True),
                    Advance(key=view.key("goto"), goal=view.id, to="following", reason="Autopilot has it")]
        if outcome == "refused":
            return _park(view, f"Autopilot will not build {ticket}: {said}")
        return _park(view, f"{ticket} was not asked for, because Autopilot could not be used: {said}")
    newest = _latest(view)
    if newest is not None and newest.type == "goal.state":
        return []                       # from before the owner resumed the goal: `_last_taps` spoke of it
    if outcome == "ok":                 # the card says "answered" at the tap, before Autopilot has heard of it
        return [_tell(view, ev, f"Your answer to {ticket} went through", "It goes on at Autopilot's next pass, when "
                      "`autopilot run` is looping.", status="answered", quiet=True)]
    if outcome == "late":
        return [_tell(view, ev, f"Too late for {ticket}", "Your tap changed nothing now: the question was closed, or "
                      f"your answer had gone through before. Autopilot says: {said}", status="problem")]
    q = next((q for q in view.questions if q["id"] == e["payload"].get("question")), None)
    again = _again(view, ev, q, "") if q else []
    if again and _card(view, q)["about"].get("questions"):      # the raise may be gone by now: the new round has the trigger tell what is left
        again.append(SetFact(goal=view.id, name="round", value=int(view.facts.get("round") or 0) + 1))
    return [_tell(view, ev, f"Your answer to {ticket} was not taken", f"Autopilot says: {said}", status="problem"),
            *again]


def _config(view):
    pack = view.registry.pack(PACK) if view.registry is not None else None
    return getattr(pack, "config", None) or {}


# --- a bug: Autopilot investigates it (`autopilot-investigate`) -------------------------------

def one_line(text, limit):
    """Words from outside as one line of a ticket or of the evidence. It always stands behind words of ours, so it can
    begin no heading, no table, no note and no fence."""
    t = plain(text).replace("`", "'")
    return t if len(t) <= limit else t[:limit - 1].rstrip() + "…"


def told(inputs):
    """What the bug pack says of the bug, each on one line."""
    return {k: one_line(inputs.get(k), 1500 if k == "observation" else 120)
            for k in ("release", "tag", "good_release", "good_tag", "observation", "investigation")}


def _entry(view):
    """`(what the config says of tickets for this repo, "")`, or `(None, why it cannot be used)`."""
    repo = one_line(view.inputs.get("repo"), 80)
    if not repo:
        return None, "The goal names no repo (inputs.repo), so there is no Jira project for its ticket."
    table = f"[pack.{PACK}.investigate.{repo}]"
    every = _config(view).get("investigate")
    entry = every.get(repo) if isinstance(every, dict) else None
    if not isinstance(entry, dict):
        return None, f"Roci does not know how to make a ticket for {repo}: add {table} to the instance config and restart Roci."
    wrong = _wrong(entry)
    if wrong:
        return None, f"{table} in the instance config cannot be used: {wrong} Put it right and restart Roci."
    return {"type": "", "labels": [], "autopilot_repo": repo, **entry}, ""


def _wrong(entry):
    if not re.fullmatch(r"[A-Z][A-Z0-9]+", str(entry.get("project") or "")):
        return "`project` must be the key of a Jira project, such as APP."
    if not isinstance(entry.get("type", ""), str):
        return "`type` must be the name of an issue type."
    labels = entry.get("labels", [])
    if not isinstance(labels, list) or not all(isinstance(x, str) and x and not re.search(r"\s", x) for x in labels):
        return "`labels` must be a list of words without spaces."
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", str(entry.get("autopilot_repo", "x"))):
        return "`autopilot_repo` must be the name of a repo in Autopilot's config."
    reality = entry.get("reality")
    if not isinstance(reality, dict) or not reality:
        return "`reality` must be a table with at least one `\"<what>\" = \"<path>:<line>\"`: Autopilot starts no ticket without it."
    for what, where in reality.items():
        ok = isinstance(where, str) and (PREREQUISITE.fullmatch(where) or
                                         (PLACE.fullmatch(where) and ".." not in where.rpartition(":")[0].split("/")))
        if not ok or not what.strip() or one_line(what, 200) != what or "|" in what:
            return f"`reality` has {one_line(what, 80)!r}, which must be a `<path>:<line>` in the repo or `MISSING — prerequisite: ABC-1`."
    return ""


def _ticket_text(view, entry):
    """The issue. Short: the diagnosis goes to Autopilot as evidence and never to Jira. The two parts at the end are for
    Autopilot's start checks, which read the first `## Repo reality` and the last `## Owner's notes`. `- kind: investigate`
    keeps its loop from starting the ticket as an ordinary build before we ask for the investigation."""
    t = told(view.inputs)
    good = f"{t['good_release'] or t['good_tag']}, `{t['good_tag'] or t['good_release']}`" if t["good_release"] or t["good_tag"] else "none is known"
    rows = "\n".join(f"| {what} | {where} |" for what, where in entry["reality"].items())
    return f"""Made by Roci for its bug investigation {t['investigation'] or view.id}, to be investigated by Autopilot.

- Release with the bug: {t['release'] or 'not named'}, `{t['tag'] or 'no tag'}`
- Last good release: {good}

## Goal

Reproduce this bug and find its cause: {_title(view)}

## What counts as reproduced

Seen: {t['observation'] or 'the investigation names nothing. The evidence says what happens.'}

## Repo reality

| Assumes | Where |
| --- | --- |
{rows}

## Owner's notes

- agent: ready
- kind: investigate
- repo: {entry['autopilot_repo']}
"""


def _title(view):
    return one_line(view.goal.get("title"), 200) or "A bug"


def _newest(view, kind):
    """`(so many requests of this kind, the newest of them or None)`."""
    found = sorted((e for e in view.effects if e["kind"] == kind), key=lambda e: int(e["id"].split("-")[1]))
    return len(found), found[-1] if found else None


def _counts(view, ev, last):
    """Whether this event is the newest one that says something of the request `last`: the goal came to the step, was
    resumed, or something became of it. Older ones of the same batch are out of date."""
    def says(e):
        return e.type == "timer.set" or (e.type == "goal.state" and e.body.get("state") == "open") or \
            (last is not None and last["id"] == (e.body.get("ref") if e.type == "you.tapped" else e.body.get("effect")))
    return says(ev) and not any(says(e) and e.seq > ev.seq for e in view.events)


def _no_jira(view, kind):
    return view.registry is None or view.registry.effect_def(kind) is None


ADD_JIRA = "the Jira pack is not loaded. Add `../core/packs/jira` to `paths` under [packs] in the instance config and restart Roci."


def create_ticket(view, ev, now):
    """The step `ticket`: one issue in Jira, after the owner's tap. A second one is asked for only when the owner resumes
    a goal whose first one Jira refused."""
    n, last = _newest(view, "jira.create")
    if not _counts(view, ev, last):
        return []
    state, got = (last["state"], last.get("result") or {}) if last else ("", {})
    done = ((got.get("result") or {}).get("created") or [{}])[0]        # also of one that failed after Jira had made it
    if ISSUE.fullmatch(str(done.get("ticket") or "")):
        ticket = done["ticket"].upper()
        return [SetFact(goal=view.id, name="ticket", value=ticket), SetFact(goal=view.id, name="ticket_url", value=done.get("url")),
                Advance(key=view.key("goto"), goal=view.id, to="assigning", reason=f"{ticket} is there")]
    if state in ("pending", "waiting_tap"):
        return []
    if state == "declined":
        return [Advance(key=view.key("goto"), goal=view.id, to="end.dropped",
                        reason="You declined the ticket for Autopilot, so nothing investigates this bug.")]
    if state and ev.type != "goal.state":
        if state == "failed":
            return _park(view, f"Jira did not make the ticket: {clean(got.get('error')) or 'it gives no reason'}. Look first whether "
                               "it is there. A resume asks you for a new one.")
        return _park(view, "No ticket was made: " + (not_live("jira.create") if got.get("dry_run") else "Jira named no issue."))
    entry, why = _entry(view)
    if why:
        return _park(view, why)
    if _no_jira(view, "jira.create"):
        return _park(view, f"No ticket can be made: {ADD_JIRA}")
    issue = {"ref": "1", "project": entry["project"], "title": _title(view), "description": _ticket_text(view, entry),
             "format": "markdown", "labels": entry["labels"], **({"type": entry["type"]} if entry["type"] else {})}
    return [RequestEffect(key=view.key(f"create:{n + 1}"), goal=view.id, kind="jira.create", payload={"tickets": [issue]})]


def assign_ticket(view, ev, now):
    """The step `assigning`: the new ticket goes to the account of the Jira token, because Autopilot starts only the owner's
    own. Without a second tap: the owner has just allowed this very ticket. A resume does only this again."""
    n, last = _newest(view, "jira.update")
    if not _counts(view, ev, last):
        return []
    ticket, state, got = ticket_of(view.goal), last["state"] if last else "", (last or {}).get("result") or {}
    if state == "sent" and not got.get("dry_run"):
        return [SetFact(goal=view.id, name="assigned", value=True),
                Advance(key=view.key("goto"), goal=view.id, to="asking", reason=f"{ticket} is yours")]
    if state in ("pending", "waiting_tap"):
        return []
    if state and ev.type != "goal.state":
        if state == "sent":
            return _park(view, f"{ticket} is there, but it was not assigned to you: {not_live('jira.update')}, then resume this goal.")
        why = "you declined it" if state == "declined" else clean(got.get("error")).removesuffix(".") or "Jira gives no reason"
        return _park(view, f"{ticket} is there, but it was not assigned to you: {why}. Assign it to yourself in Jira, or put right what "
                           "is wrong, and resume this goal: Roci then assigns it once more, and asks Autopilot when that worked.")
    if _no_jira(view, "jira.update"):
        return _park(view, f"{ticket} is there, but it cannot be assigned to you: {ADD_JIRA} Then resume this goal.")
    return [RequestEffect(key=view.key(f"assign:{n + 1}"), goal=view.id, kind="jira.update", policy="auto",
                          payload={"ticket": ticket, "assignee": "me"})]


def investigate(view, ev, now):
    """The steps `asking` and `following` of an investigation. What it has of its own is the Diagnosis gate."""
    if ev.type == "autopilot.ticket":
        return _to_gate(view, ev) if view.step == "following" and ev is _latest(view) else []
    if view.step == "asking" and ev.type.startswith("effect."):
        return _asked(view, ev, "autopilot.investigate", "investigates", "investigate")
    return follow(view, ev, now)


def _asked(view, ev, kind, does, do):
    """What became of the command that this visit of the step `asking` gave."""
    e = next((e for e in view.effects if e["id"] == ev.body.get("effect")), None)
    if e is None or e["key"] != view.key(f"enter:{kind}"):
        return []
    got = _came(ev, kind)
    if got is None:
        return []
    ticket = str(got.get("ticket") or ticket_of(view.goal))
    outcome, said = got.get("outcome"), _said(got, ticket).removesuffix(".")
    if outcome == "ok":
        waits = ", and it waits: " in said
        return [SetFact(goal=view.id, name="ticket", value=ticket), SetFact(goal=view.id, name="asked", value=True),
                _tell(view, ev, f"{ticket} waits at Autopilot" if waits else f"Autopilot {does} {ticket}", said,
                      status="info" if waits else "started", quiet=True),
                Advance(key=view.key("goto"), goal=view.id, to="following", reason="Autopilot has it")]
    if outcome == "refused":
        hint = ""
        if "[not-assigned-to-owner]" in said:
            hint = " Roci gave it to the account of its Jira token, which is not the `owner` in Autopilot's config." \
                if view.facts.get("assigned") else ""
            hint += " Assign it to yourself in Jira and resume this goal at once: from then on Autopilot may also take the ticket " \
                "by itself, as an ordinary build."
        return _park(view, f"Autopilot will not {do} {ticket}: {said}.{hint}")
    if outcome == "late":
        return [SetFact(goal=view.id, name="ticket", value=ticket), SetFact(goal=view.id, name="late", value=True),
                *_park(view, f"{said[:1].upper()}{said[1:]}. {ticket} had an answer before this one, and Autopilot did not take "
                             "this. See what it does with `autopilot status`. A resume only follows it.")]
    if outcome == "none":               # there is nothing to ask Autopilot for
        return _park(view, f"{said}.")
    return _park(view, f"{f'{ticket}: ' if ticket else ''}Autopilot was not asked: {said}.")


def _to_gate(view, ev):
    b, ticket = ev.body, ticket_of(view.goal)
    state, result = b.get("state"), b.get("result")
    if result and ((b.get("gate") == "waiting" and b.get("gate_mark")) or state == "delivered"):
        return [*(SetFact(goal=view.id, name=k, value=b.get(k)) for k in ("gate_mark", "result")), *_last_taps(view, ev),
                *_withdraw(view, "Autopilot has its result"),
                Advance(key=view.key("goto"), goal=view.id, to="report", reason=f"Autopilot has a result for {ticket}")]
    if state in ("delivered", "adopted", "cleaning", "cleaned", "duplicate"):
        return [*_last_taps(view, ev), *_park(view, f"The investigation of {ticket} gave no result: its status is {state}. "
                                                    f"{clean(b.get('detail'))}".strip())]
    return _ticket(view, ev)


def result_inputs(view):
    return {"result": view.facts.get("result")}


def reported(view, job, now):
    """The step `report`. A result that was not read parks the goal at `following`, where a resume finds it again."""
    said = clean((job.get("result") or {}).get("summary")) or f"its job {job['id']} did not finish"
    # `cleaned`: the session may be cleaned up before the core looks
    if job["state"] in ("done", "cleaned") and (job.get("result") or {}).get("verdict") == "ok":
        return []
    why = f"The result of {ticket_of(view.goal)} was not taken: {said}"
    return [Advance(key=view.key("goto"), goal=view.id, to="following", reason="the result was not taken"),
            SetGoalState(goal=view.id, state="parked", reason=why, key=view.key("park"))]


# --- "Fix it" (`autopilot-fix`) ---------------------------------------------------------------

def fix(view, ev, now):
    """The steps `asking` and `following` of a fix: the owner's go at the gate, and then as any build."""
    if view.step == "asking" and ev.type.startswith("effect."):
        return _asked(view, ev, "autopilot.gate", "fixes", "fix")
    return follow(view, ev, now)


# --- an investigation that ended without a fix (`autopilot-stop`) ---------------------------------

def stopped(view, ev, now):
    """What became of the stop at the gate. One that did not work is told once, and nothing tries again."""
    e = next((e for e in view.effects if e["id"] == ev.body.get("effect")), None)
    got = _came(ev, "autopilot.gate") if e and e["kind"] == "autopilot.gate" else None
    if got is None:
        return []
    ticket, outcome = ticket_of(view.goal), got.get("outcome")
    end = Advance(key=view.key("goto"), goal=view.id, to="end.done", reason=f"{ticket}: {outcome}")
    if outcome == "ok":
        return [SetFact(goal=view.id, name="stopped", value=True), end]
    if outcome in ("late", "kept"):
        return [end]
    said = _said(got, ticket).removesuffix(".")
    return [_tell(view, ev, f"{ticket} still waits at Autopilot", "Its bug investigation ended without a fix, but Autopilot did not take "
                  f"the stop: {said}\n\nTo stop it yourself, run `harness owner-token {ticket} stop \"no fix\"` and then "
                  f"`harness owner {ticket} stop` in the ticket's repo.", status="problem"),
            Advance(key=view.key("goto"), goal=view.id, to="end.dropped", reason=f"{ticket} was not stopped")]
