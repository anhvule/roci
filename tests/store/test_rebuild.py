"""`rebuild()` gives the same projection rows as the live fold, for random event sequences."""

import random
import unittest

from roci import ids

from ._util import T0, ev, new_store

JOB_EVENTS = ["job.leased", "job.started", "job.progress", "job.waiting", "job.resumed", "job.result",
              "job.lost", "job.retry", "job.cancelled", "job.cleaned"]


def random_events(rng: random.Random, n: int, known: dict):
    """Mostly valid, sometimes invalid events over the ids in `known` (the caller fills it in
    from what the store accepted). Yields `(what it creates or None, event)`."""
    goals, jobs, qs, effects = known["goal"], known["job"], known["q"], known["effect"]
    timers, sessions, inbox = known["timer"], known["session"], known["inbox"]
    ts = T0
    out = []

    def pick(xs, missing):
        return rng.choice(xs) if xs and rng.random() > 0.05 else missing

    for i in range(n):
        ts = ids.add_seconds(ts, rng.randint(1, 120))
        r = rng.random()
        if r < 0.08 or not goals:
            parent = pick(goals, None) if rng.random() < 0.3 else None
            out.append(("goal", ev("goal.created", {"kind": "k", "pack": "p", "workflow": "wf", "title": f"g{i}",
                                                     "parent": parent, "inputs": {"n": i},
                                                     "links": {"ticket": f"T-{rng.randint(1, 4)}"},
                                                     "space": rng.choice(["@own", "roci-p"]), "step": "a"},
                                   ts=ts)))
        elif r < 0.16:
            out.append(("job", ev("job.created", {"step": rng.choice("ab"), "worker": "w"},
                                  goal=pick(goals, "G-999"), ts=ts)))
        elif r < 0.55 and jobs:
            t = rng.choice(JOB_EVENTS)
            body = {"job.leased": {"runner": rng.choice(["r1", "r2"]), "until": ts},
                    "job.started": {"session": "S-1"}, "job.progress": {"text": "p"},
                    "job.waiting": {"on": "you"},
                    "job.result": {"verdict": rng.choice(["ok", "partial", "failed", "bad"]), "summary": "s",
                                   "outputs": [{"name": "PR", "url": f"u{rng.randint(1, 3)}"}]},
                    "job.lost": {"reason": "lease"}, "job.retry": {}, "job.cancelled": {"reason": "x"}}.get(t, {})
            out.append((None, ev(t, body, job=pick(jobs, "J-999"), ts=ts)))
        elif r < 0.62:
            opts = [{"id": "A", "label": "a"}, {"id": "B", "label": "b"}]
            out.append(("q", ev("question.asked", {"text": "?", "options": opts}, goal=pick(goals, None),
                                job=pick(jobs, None) if rng.random() < 0.5 else None, ts=ts)))
        elif r < 0.70 and qs:
            q = pick(qs, "Q-999")
            c = rng.random()
            if c < 0.4:
                out.append((None, ev("question.routed", {"to": rng.choice(["you", "manager"])}, question=q, ts=ts)))
            elif c < 0.7:
                out.append((None, ev("you.tapped", {"ref": q, "option": rng.choice("ABZ"), "via": "telegram"}, ts=ts)))
            else:
                out.append((None, ev("question.answered", {"answer": "x", "by": "a", "source": "s"},
                                     question=q, ts=ts)))
        elif r < 0.75:
            out.append(("effect", ev("effect.requested", {"kind": "k", "policy": rng.choice(["auto", "tap"])},
                                     goal=pick(goals, None), ts=ts)))
        elif r < 0.82 and effects:
            e = pick(effects, "E-999")
            t = rng.choice(["effect.approved", "effect.declined", "effect.sent", "effect.failed", "you.tapped"])
            body = {"effect": e, "via": rng.choice(["telegram", "cli"]), "attempt": rng.randint(1, 3),
                    "retryable": rng.random() < 0.5}
            if t == "you.tapped":
                body = {"ref": e, "option": rng.choice(["send", "skip"]), "via": rng.choice(["board", "cli"])}
            out.append((None, ev(t, body, ts=ts)))
        elif r < 0.85:
            out.append(("timer", ev("timer.set", {"due": ts, "kind": "k", "ref": "r"}, goal=pick(goals, None), ts=ts)))
        elif r < 0.87 and timers:
            out.append((None, ev("timer.fired", {"timer": pick(timers, "T-999")}, ts=ts)))
        elif r < 0.89 and jobs:
            out.append(("session", ev("session.started", {"job": rng.choice(jobs), "status": "working"}, ts=ts)))
        elif r < 0.91 and sessions:
            s = pick(sessions, "S-999")
            t = rng.choice(["session.status", "session.reattached", "session.resumed", "session.closed"])
            out.append((None, ev(t, {"session": s, "status": "idle", "turn": rng.randint(0, 5),
                                     "how": rng.choice(["in_place", "fresh", "bad"]), "terminal_address": "a"},
                                 ts=ts)))
        elif r < 0.93 and jobs:
            out.append(("inbox", ev("session.input.queued", {"job": rng.choice(jobs), "text": "hi", "from": "k"},
                                    ts=ts)))
        elif r < 0.94 and inbox:
            out.append((None, ev("session.input.sent", {"input_seq": rng.choice(inbox)}, ts=ts)))
        elif r < 0.97 and goals:
            g = pick(goals, "G-999")
            if rng.random() < 0.5:
                out.append((None, ev("goal.state", {"state": rng.choice(["open", "parked", "done", "dropped",
                                                                          "waiting_you"])}, goal=g, ts=ts)))
            else:
                out.append((None, ev("goal.step", {"to": rng.choice("abc")}, goal=g, ts=ts)))
        else:
            c = rng.random()
            if c < 0.2:
                out.append((None, ev("linear.ticket.changed", {"ticket": f"T-{rng.randint(1, 4)}", "state": "x"}, ts=ts)))
            elif c < 0.4:
                out.append((None, ev("jira.issue.changed", {"ticket": f"T-{rng.randint(1, 4)}", "state": "y"}, ts=ts)))
            elif c < 0.7:
                out.append((None, ev("github.pr.merged", {"repo": "o/r", "number": 1, "url": f"u{rng.randint(1, 3)}"},
                                     ts=ts)))
            else:
                out.append((None, ev(rng.choice(["core.paused", "core.resumed"]), {"scope": rng.choice(["all", "p"])},
                                     ts=ts)))
        yield out.pop()


class RebuildTest(unittest.TestCase):
    def run_seed(self, seed):
        rng = random.Random(seed)
        s = new_store(self)
        known = {k: [] for k in ("goal", "job", "q", "effect", "timer", "session", "inbox")}
        rejected = 0
        for created, e in random_events(rng, 400, known):
            stored = s.record(e)
            rejected += bool(stored.rejected)
            if stored.rejected or created is None:
                continue
            known[created].append({
                "goal": stored.goal, "job": stored.job, "q": stored.question, "inbox": stored.seq,
                "effect": stored.body.get("effect"), "timer": stored.body.get("timer"),
                "session": stored.body.get("session")}[created])
        live = s.dump_projections()
        live_events = [(e.seq, e.body.get("_rejected")) for e in s.events()]
        self.assertEqual(s.rebuild(), 400)
        self.assertEqual(s.dump_projections(), live)
        self.assertEqual([(e.seq, e.body.get("_rejected")) for e in s.events()], live_events)
        return rejected, live

    def test_random_sequences(self):
        for seed in range(12):
            with self.subTest(seed=seed):
                rejected, live = self.run_seed(seed)
                self.assertGreater(rejected, 0)
                self.assertGreater(len(live["jobs"]), 0)

    def test_rebuild_twice_is_stable(self):
        s = new_store(self)
        s.append(ev("goal.created", {"kind": "k", "workflow": "wf", "step": "a"}))
        s.rebuild()
        first = s.dump_projections()
        s.rebuild()
        self.assertEqual(s.dump_projections(), first)
        self.assertEqual(s.get_goal("G-1")["state"], "open")


if __name__ == "__main__":
    unittest.main()
