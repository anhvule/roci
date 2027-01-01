"""The three commands of Autopilot this pack uses: `status --json`, `start` and `answer`.

Nothing here opens a file of Autopilot. Every command is a list, so no shell reads a word of it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys

from roci import ids
from roci.model import GOAL_FINAL
from roci.runtime.effects import EffectError

TICKET = re.compile(r"[A-Za-z][A-Za-z0-9]*-[0-9]+")
VERSION = 1
# With one of these set, Autopilot takes Roci for an agent session and refuses every answer.
AGENT_ENVS = ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID")
STATUS_S, COMMAND_S = 30, 45     # the core sends its messages from the same thread as a command
BUGS = ("autopilot-investigate", "autopilot-fix")       # the goal kinds for a bug
OLD_PACK = "harness"             # the name of this pack while it was a home's own. Its goals, its pause and its cursor go on
MISSES = 2                       # polls in a row before a ticket is gone, or Autopilot is out of order
WORKS = 4                        # good polls in a row before it is in order again
SETTLE_S = 600                   # two of Autopilot's intervals: an answered ticket has gone on by then
QUIET_S = 24 * 3600              # after a longer pause, what happened meanwhile is old
GATE = ("gate", "gate_mark", "result")     # what the status adds for an investigation
SAYS = ("happened", "command", "repo", "verifying", "means")     # and what it says to the owner, since Autopilot 0.7.109
ASKS = ("blocking_question",)    # and a question that takes more than a tap
TAPS = ("questions",)            # and a second thing a tap can do at a token cap, since Autopilot 0.7.116
PORT = "forward-port"            # the `id` of the one such question that takes no words without a choice
NEWS = ("claimed", "dispatched", "running", "blocked", "delivered", "failed", "lost")


class Unusable(Exception):
    """Autopilot cannot be used as it is. `why` is for the owner, and `said` is what came from outside."""

    def __init__(self, why, said=""):
        super().__init__(why + said)
        self.why, self.said = why, said


class NotThere(Unusable):
    """The config does not say where Autopilot is. All of it is the pack's own words."""


def missing(config):
    """What to set, and where, when the config names no file. Else an empty text."""
    path = config.get("autopilot")
    if path and isinstance(path, str) and os.path.isfile(path):
        return ""
    return (f"there is no Autopilot at `{path}`" if path else "Roci does not know where Autopilot is") + \
        ": set `autopilot = \"/path/to/autopilot.py\"` under [pack.autopilot] in the instance config, with the full path of the file"


def check(config, packs=()):
    """For `roci doctor` (`[doctor] check` in pack.toml). `packs`: the names of the loaded ones."""
    jira = "" if "jira" in packs or not config.get("investigate") else \
        ("the investigator for bugs needs the pack `jira` beside this one: add `../core/packs/jira` to `paths` under [packs] in the "
         "instance config, or take out the tables `investigate` of this pack")
    return [x for x in [missing(config), jira] if x]


def call(ctx, *args, timeout=COMMAND_S):
    why = missing(ctx.pack_config)
    if why:
        raise NotThere(why)
    try:
        return ctx.run([sys.executable, ctx.pack_config["autopilot"], *args], timeout=timeout)
    except subprocess.TimeoutExpired:
        raise TimeoutError(f"Autopilot did not finish within {timeout} seconds") from None


def last_words(r):
    return (r.stderr.strip() or r.stdout.strip())[-1500:]


OLD = "this Autopilot does not know the command, so its checkout is probably too old"


# --- commands -----------------------------------------------------------------------------------

def command(ctx, *args):
    try:
        r = call(ctx, *args)
    except NotThere as e:
        return {"outcome": "broken", "said": str(e), "ours": True}
    except (TimeoutError, OSError) as e:
        raise EffectError(str(e), retryable=True) from None    # both commands may run twice
    if r.code == 0:
        return {"outcome": "ok", "said": r.stdout.strip()[-1500:]}
    if r.code == 2:
        return {"outcome": "broken", "said": f"{OLD}: {last_words(r)[-300:]}"}
    if r.code == 3:
        return {"outcome": "late", "said": last_words(r)}
    # A Python error is a fault, and no refusal of the ticket.
    if r.code != 1 or "Traceback (most recent call last)" in r.stderr:
        return {"outcome": "broken", "said": f"it stopped with exit {r.code}: {last_words(r)[-300:]}"}
    return {"outcome": "refused", "said": last_words(r)}


class AutopilotStart:
    def send(self, payload, ctx):
        goal = ctx.state.get_goal(payload["goal"]) or {}
        ticket = str((goal.get("inputs") or {}).get("ticket") or "").strip().upper()
        if not TICKET.fullmatch(ticket):
            return {"outcome": "refused", "said": f"{ticket or 'nothing'} is no ticket id, as in ABC-12"}
        return command(ctx, "start", ticket)

    def describe(self, payload, ctx):
        return {"target": "Autopilot", "draft": f"Ask for the ticket of {payload.get('goal')}"}


class AutopilotAnswer:
    def send(self, payload, ctx):
        which = ["--choice", str(payload["choice"])] if payload.get("choice") else []
        words = [f"--words={payload['words']}"] if payload.get("words") else []     # one argument, so words that begin with `-` are no option
        return command(ctx, "answer", payload["ticket"], "--question", payload["mark"], "--via", "roci", *which, *words)

    def describe(self, payload, ctx):
        return {"target": "Autopilot", "draft": f"Your answer to {payload.get('ticket')}"}


class AutopilotLook:
    """One look at the status, for the button "I ran it, look again". The trigger tells every change as before: this only
    spares the owner the wait for its next poll."""

    def send(self, payload, ctx):
        try:
            return {"outcome": "ok", "ticket": read_status(ctx).get(payload["ticket"]) or {}}
        except Unusable as e:
            return {"outcome": "broken", "said": str(e)}

    def describe(self, payload, ctx):
        return {"target": "Autopilot", "draft": f"Look where {payload.get('ticket')} stands"}


# --- the status ---------------------------------------------------------------------------------

def read_status(ctx):
    """`{ticket: state}`. Raises Unusable when it is not what this pack knows."""
    try:
        r = call(ctx, "status", "--json", timeout=STATUS_S)
    except (TimeoutError, OSError) as e:
        raise Unusable(str(e)) from None
    if r.code == 2:
        raise Unusable(f"{OLD}. It must know `autopilot status --json`")
    if r.code:
        raise Unusable(f"`autopilot status --json` stopped with exit {r.code}: ", last_words(r)[-300:])
    try:
        data = json.loads(r.stdout)
    except ValueError:
        raise Unusable("`autopilot status --json` printed no JSON, so its checkout is probably too old") from None
    version = data.get("version") if isinstance(data, dict) else None
    if type(version) is not int or version != VERSION:
        raise Unusable(f"this pack knows only version {VERSION} of its status, so the pack `autopilot` needs an update. "
                       "It has version ", str(version)[:20])
    try:
        return parse(data)
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise Unusable("its status is not in the form this pack knows: ", f"{type(e).__name__}: {str(e)[:100]}") from None


def parse(data):
    out = {}

    def add(row, **fields):
        if not TICKET.fullmatch(row["id"]):
            raise ValueError(f"ticket id {row['id'][:40]!r}")
        out[row["id"].upper()] = {k: v for k, v in fields.items() if v}

    def text(value):
        if value is not None and not isinstance(value, str):
            raise TypeError("a text field holds something else")
        return value

    def tap(q):
        """What one tap can do: a `question`, or an entry of `questions`."""
        found = {"mark": q["mark"], "label": q["label"], **({"means": q["means"]} if q.get("means") else {})}
        if not all(isinstance(v, str) and v.strip() for v in found.values()):
            raise ValueError("a question without mark or label")
        return found

    def asks(q):
        """A `blocking_question`. Its choices keep their order, because an answer names one by its number."""
        if q is None:
            return None
        found = {"mark": q["mark"], "id": q["id"], **({"text": q["text"]} if q.get("text") else {})}
        choices = [{"text": c["text"], **{k: c[k] for k in ("owner_said", "means") if c.get(k)}} for c in q.get("choices") or []]
        if not all(isinstance(v, str) and v.strip() for part in (found, *choices) for v in part.values()):
            raise ValueError("a blocking question without mark, id or the text of a choice")
        if found["id"] == PORT and not choices:
            raise ValueError("a Forward-port without its choices")
        return {**found, **({"choices": choices} if choices else {})}

    for row in data["refusals"]:
        add(row, state="refused", reasons=[str(x) for x in row["reasons"]])
    for row in data.get("requests", []):
        add(row, state="requested", waits_for=text(row.get("waits_for")), no_loop=row.get("waits_for_loop") is True)
    for row in data["tickets"]:
        q = tap(row["question"]) if row.get("question") is not None else None
        taps = [tap(x) for x in row.get("questions") or []] if q else []
        if not isinstance(row["status"], str):
            raise TypeError("a status that is no text")
        add(row, state=row["status"], question=q, questions=taps if len(taps) > 1 else None,      # one alone is the `question`
            blocking_question=asks(row.get("blocking_question")),
            verifying=text((row.get("verifying") or {}).get("since")),
            repo=text(row.get("repo")) if row.get("command") else None,      # only to say where the command runs
            **{k: text(row.get(k)) for k in ("title", "detail", "pr", "verdict", "happened", "command", *GATE)})
    return out


def print_of(state):
    """The same for the same state. The title is no change worth a message."""
    if not state:
        return ""
    told = {k: v for k, v in state.items() if k != "title"}
    return hashlib.sha256(json.dumps(told, sort_keys=True).encode()).hexdigest()[:12]


def without(state, keys):
    """The state as a pack that does not read these keys has it."""
    return {k: without(v, keys) if k == "question" else v for k, v in state.items() if k not in keys}


# --- the investigations of this pack --------------------------------------------------------------

def at_gate(state):
    """The mark of the Diagnosis gate that waits for an answer, or an empty text."""
    return (state or {}).get("gate_mark") or "" if (state or {}).get("gate") == "waiting" else ""


def investigations(store):
    """`{ticket: goal}`: what a goal of ours had Autopilot investigate, also when that goal is over. A ticket that Autopilot
    refused is not there: a run of it is the owner's own."""
    out = {}
    for g in store.list_goals(kind="autopilot-investigate"):
        facts = g.get("facts") or {}
        if isinstance(facts.get("ticket"), str) and facts.get("asked"):
            out[facts["ticket"]] = g
    return out


def abandoned(store, parent):
    """The bug investigation is over, and nobody was asked to fix it. One that is parked is not over."""
    g = store.get_goal(parent) if parent else None
    return bool(g) and g["state"] in GOAL_FINAL and not store.list_goals(parent=parent, kind="autopilot-fix")


# --- the trigger --------------------------------------------------------------------------------

class AutopilotStatus:
    """Turns each change in Autopilot's status into one event.

    The cursor holds, for each ticket, the print of its last state and the number of changes so far.
    A key is made of both, so it is the same when a poll runs again after a crash, and a state that
    comes back later has another number.

    One state is held back. When the owner has answered, the question leaves the status at once, but
    the ticket stays blocked, in the same words, until Autopilot's next pass. A ticket that no button can
    answer looks the same. So a run that waits with no question is `unclear` until nothing has changed
    for SETTLE_S, and only then `blocked`. With a `command` there is no doubt, and it is told at once.

    The other case is a claim that was not verified. When the owner has run the Verifier again, the status keeps the words
    of the last pass until the next one, also when it passed. So the same words are `unclear` for SETTLE_S after it.
    """

    def poll(self, cursor, ctx):
        if ctx.state.paused("autopilot", OLD_PACK):
            return [], None                     # the cursor stays: nothing is lost, and nothing is asked
        if cursor is None:                      # the core keeps it by the pack's name, so the old one is there when a home swapped
            cursor = (ctx.state.cursor_get(f"trigger:{OLD_PACK}:autopilot") or {}).get("value")
        if cursor is None:
            # The core's `on_event` starts no goal from an event older than its own first round.
            return [], json.dumps({"tickets": None})
        cur = json.loads(cursor)
        events = []
        self._environment(cur, events)
        goals = self._goals(ctx)                # before the status, so a followed ticket was asked for before it
        try:
            now = read_status(ctx)
        except Unusable as e:
            self._broken(cur, events, e.why + ctx.pack.hooks.clean(e.said))
            return events, json.dumps(cur)
        self._works(cur, events)
        first = cur["tickets"] is None
        ours = investigations(ctx.state)
        self._stops(events, now, goals, ours, ctx)
        long = self._seconds(cur.get("at"), ctx.now) > QUIET_S
        cur["at"] = ctx.now
        cur["tickets"] = known = cur["tickets"] or {}
        if long:
            self._baseline(cur, events, {t: s for t, s in now.items() if not (t in ours and at_gate(s))}, goals, first)
        for ticket in sorted(set(known) | set(now) | set(goals)):
            self._ticket(ticket, known.setdefault(ticket, {"raw": "", "print": "", "n": 0, "goal": ""}), now.get(ticket),
                         goals.get(ticket, []), events, ctx, silent=long, ours=ours.get(ticket))
        return events, json.dumps(cur)

    @staticmethod
    def _seconds(then, now):
        return ids.seconds_between(now, then) if then else QUIET_S + 1

    @staticmethod
    def _goals(ctx):
        """The open goals of each ticket, the one that keeps it first: one for a bug, then one the owner asked for, then
        one of our own. Of two alike the older one."""
        out = {}
        for g in ctx.state.active_goals():
            if not ctx.pack.hooks.follows(g):
                continue
            ticket = str((g.get("inputs") or {}).get("ticket") or "").strip().upper()
            if g["kind"] in BUGS:               # made without a ticket, which is a fact once there is one
                fact = (g.get("facts") or {}).get("ticket")
                ticket = fact if isinstance(fact, str) else ""
            if TICKET.fullmatch(ticket):
                out.setdefault(ticket, []).append(g)
        for goals in out.values():
            goals.sort(key=lambda g: (g["kind"] not in BUGS, not AutopilotStatus._asked_for(g, ctx), int(g["id"].split("-")[1])))
        return out

    @staticmethod
    def _asked_for(goal, ctx):
        return ctx.pack.hooks.was_asked_for(goal, ctx.state.list_effects(goal=goal["id"], kind="autopilot.start"))

    # --- the end of a bug investigation without "Fix it"

    @staticmethod
    def _stops(events, now, goals, ours, ctx):
        """One event for each Diagnosis gate that waits for nobody any more. The key holds the mark, so it is one for each
        gate, and the event is there before the command: a crash between them loses nothing."""
        for ticket, state in now.items():
            mark, goal = at_gate(state), ours.get(ticket)
            if not mark or not goal or not abandoned(ctx.state, goal.get("parent")) or \
                    any(AutopilotStatus._asked_for(g, ctx) for g in goals.get(ticket, [])):
                continue
            key = f"autopilot:stop:{ticket}:{mark}"
            if ctx.state.event_by_key(key) is None:
                events.append({"type": "autopilot.abandoned", "key": key,
                               "body": {"ticket": ticket, "mark": mark, "investigation": goal["parent"]}})

    @staticmethod
    def _expected(ticket, state, ours, before, ctx):
        """No news of a ticket that no goal follows: our own investigation at its gate, what follows our own stop, and a
        state that only has new keys since this pack reads them."""
        if before and before in [print_of(without(state, TAPS + keys)) for keys in ((), GATE, ASKS, SAYS + ASKS, GATE + SAYS + ASKS)]:
            return True
        if not ours or state["state"] in ("failed", "lost"):
            return False
        return bool(at_gate(state)) or (state.get("gate") == "answered" and not state.get("pr") and any(
            (g.get("inputs") or {}).get("ticket") == ticket and (g.get("facts") or {}).get("stopped")
            for g in ctx.state.list_goals(kind="autopilot-stop")))

    # --- one ticket

    def _ticket(self, ticket, rec, state, goals, events, ctx, silent, ours=None):
        if state is None:
            rec["missed"] = rec.get("missed", 0) + 1
            if rec["missed"] < MISSES:
                return
        else:
            rec.pop("missed", None)
        raw = print_of(state)
        if raw != rec["raw"]:
            rec["raw"], rec["since"] = raw, ctx.now
            rec.pop("old", None)
        if silent:
            rec["old"] = True                   # not news later either, when only its age changes
        if state and state.get("verifying"):
            rec["checked"] = [ctx.now, state.get("happened")]
        elif state and state["state"] == "blocked" and not state.get("question") and not state.get("blocking_question"):
            waits, (at, said) = ctx.pack.hooks.run_waits(state.get("detail")), rec.get("checked") or (None, None)
            since = rec["since"] if waits and not state.get("command") else \
                at if not waits and state.get("command") and said == state.get("happened") else None
            if self._seconds(since, ctx.now) < SETTLE_S:
                state = {**state, "state": "unclear"}
        new = print_of(state)
        changed, before = new != rec["print"], rec["print"]
        if changed:
            rec["print"], rec["n"] = new, rec["n"] + 1
        # One key for one change, whoever is told. So when a poll runs again after a crash, and the goal
        # that was told has ended since, the core drops the event instead of making a second goal of it.
        key = f"autopilot:{ticket}:{rec['n']}:{new}"
        for g in goals[1:]:
            events.append({"type": "autopilot.ticket", "goal": g["id"], "key": f"autopilot:{ticket}:duplicate:{g['id']}",
                           "body": {"ticket": ticket, "state": "duplicate", "other": goals[0]["id"]}})
        if goals:
            g = goals[0]
            if g.get("step") != "following":
                return                          # it is told as soon as it follows
            # A resumed goal is told where its ticket stands, also when nothing changed.
            who = f"{g['id']}.{(g.get('facts') or {}).get('round') or 0}"
            if changed or rec["goal"] != who:
                rec["goal"] = who
                told = ctx.state.event_by_key(key)
                if told is not None and told.body.get("to") != who:
                    key += f":{who}"
                events.append({"type": "autopilot.ticket", "goal": g["id"], "key": key,
                               "body": {**(state or {"state": "gone"}), "ticket": ticket, "to": who}})
        elif changed and not rec.get("old") and state and state["state"] in NEWS and \
                not self._expected(ticket, state, ours, before, ctx):
            events.append({"type": "autopilot.unfollowed", "key": key,
                           "body": {"ticket": ticket, "title": f"{ticket} at Autopilot"}})

    # --- messages about Autopilot itself

    @staticmethod
    def _note(cur, events, title, text):
        cur["notes"] = cur.get("notes", 0) + 1
        events.append({"type": "autopilot.note", "key": f"autopilot:note:{cur['notes']}:{title}",
                       "body": {"title": title, "text": text}})

    def _baseline(self, cur, events, now, goals, first):
        """Old tickets get no message each. The blocked ones are named once."""
        waiting = sorted(t for t, s in now.items() if s["state"] == "blocked" and t not in goals)
        if waiting:
            names = ", ".join(waiting[:20]) + (f" and {len(waiting) - 20} more" if len(waiting) > 20 else "")
            self._note(cur, events, "Tickets at Autopilot are blocked",
                       f"{names}. {'They were there before Roci began to follow Autopilot' if first else 'Roci did not look for more than a day'}, "
                       "so they have no card here. Ask me to build one of them to get its card: nothing is started twice.")

    def _environment(self, cur, events):
        found = [n for n in AGENT_ENVS if os.environ.get(n, "").strip()]
        if found and not cur.get("env"):
            self._note(cur, events, "Taps for Autopilot will be refused",
                       f"Roci was started from an agent session ({', '.join(found)} is set), so Autopilot takes no answer "
                       "from it. NOTES.md of the pack `autopilot` says how to restart Roci without it. Until then, answer in your terminal.")
        cur["env"] = bool(found)

    def _broken(self, cur, events, why):
        cur["good"], cur["bad"] = 0, cur.get("bad", 0) + 1
        if cur["bad"] >= MISSES and not cur.get("told"):
            cur["told"] = True
            self._note(cur, events, "Roci cannot follow Autopilot",
                       f"{why}. Builds may go on, but you hear nothing of them here until this is put right.")

    def _works(self, cur, events):
        cur["bad"], cur["good"] = 0, min(cur.get("good", 0) + 1, WORKS)
        if cur.get("told") and cur["good"] >= WORKS:
            cur["told"] = False
            self._note(cur, events, "Roci follows Autopilot again", "What changed in between follows now.")

