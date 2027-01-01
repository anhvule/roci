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


def _asked_for(view):
    return was_asked_for({**view.goal, "step": view.step}, [e for e in view.effects if e["kind"] == "autopilot.start"])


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
    if _asked_for(view):                # Autopilot says "has it already" when it has
        out.append(Advance(key=view.key("goto"), goal=view.id, to="asking", reason="the owner resumed it"))
    return out


def _ticket(view, ev):
    b, ticket = ev.body, ticket_of(view.goal)
    state, detail, pr = b.get("state"), clean(b.get("happened") or b.get("detail")), b.get("pr")
    if state == "duplicate":
        said = [] if not _asked_for(view) else [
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
        asked = [q for q in view.questions if (_mark(view, q) == question["mark"] and q["state"] != "withdrawn" if question else
                                               _looks_for(q) == _wait_of(b) and q["state"] == "open")]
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
    if not _asked_for(view) and not view.effects:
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


def _ask(view, ev, b, note=""):
    """The card of a wait. With a question of Autopilot its buttons answer that. Without one only the command can, and the
    button has the status read again."""
    ticket, q, asks, command = ticket_of(view.goal), b.get("question"), b.get("blocking_question"), b.get("command")
    detail = clean(asks.get("text"), 1500) if asks else ""
    detail = detail or clean(b.get("happened") or b.get("detail")) or f"{ticket} needs you, and Autopilot gives no reason."
    text = note + (detail if detail.startswith(ticket) else f"{ticket} needs you: {detail}")
    if PR.fullmatch(str(b.get("pr") or "")):
        text += f"\n{b['pr']}"
    if command:
        where = f", in the repo {clean(b['repo'], 80)}" if b.get("repo") else ""
        text += f"\n\nThis takes a command in your terminal{where}:\n{_shown(command)}"
    about = {**{k: b.get(k) for k in ("detail", "pr", "question")},
             **{k: b[k] for k in ("happened", "command", "repo", "blocking_question", "words") if b.get(k)}}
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
        button = {"label": clean(q["label"], 60), "mark": q["mark"], **({"effect": clean(q["means"])} if q.get("means") else {})} if q else LOOK
        options = [{"id": "1", **button, "about": about}]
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
    about, option = _card(view, q)["about"], ev.body.get("option")
    asks, answer = about.get("blocking_question"), None
    if ev.type == "you.tapped":
        if ev.body.get("via") in OWNER_VIA and option in [o["id"] for o in q["options"]]:
            answer = {"choice": int(option), **({"words": about["words"]} if about.get("words") else {})} if asks else {}
    elif asks and ev.body.get("source") in OWNER_VIA and not option:       # an option beside words is a guess at them
        words = plain(ev.body.get("answer"))
        if words and asks["id"] == PORT:
            return _again(view, ev, q, "", words=words)
        answer = {"words": words} if words else None
    if answer is None:
        return _again(view, ev, q, "That does not count as your answer. Tap a button in Telegram or on the board, or reply to this "
                      "card there. " if asks else "Only a tap on the button in Telegram or on the board answers this. ")
    return [RequestEffect(key=f"{q['id']}:answer", goal=view.id, kind="autopilot.answer",
                          payload={"ticket": ticket_of(view.goal), "mark": _mark(view, q), "question": q["id"], **answer})]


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
    return [_tell(view, ev, f"Your answer to {ticket} was not taken", f"Autopilot says: {said}", status="problem"),
            *again]


def _config(view):
    pack = view.registry.pack(PACK) if view.registry is not None else None
    return getattr(pack, "config", None) or {}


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
