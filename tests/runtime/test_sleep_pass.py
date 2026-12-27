"""The sleep pass with the core (runtime/sleep.py): an idle done session of an open goal is marked
asleep, the keep pass leaves it closed, and the next words wake it through a fresh talk job typed
the worker's resume command (a workflow's own `<resume> — …` prefix dropped)."""

import unittest

from roci.engine import talk as T
from roci.engine.core import Core, apply, goal_created_event
from roci.model import Event, MessageGoal
from roci.packs import load_packs
from roci.runtime.sleep import SleepPass

from ._util import CORE_PACK, Clock, store as new_store, tmpdir, write_pack

PACK = """
name = "nap"
version = "1"
space = "shared"
"""
WORKER = """
name = "north"
backend = "fake"
host = "claude"
live = true
kickoff = "/north {ticket} --unattended"
resume = "/north {ticket}"

[sleep]
after_min = 10
"""
FLOW = """
name = "work"
handles = ["work"]
start = "build"

[step.build]
type = "job"
worker = "north"
inputs = { ticket = "{goal.inputs.ticket}" }
on.ok = "review"
on.partial = "review"
on.failed = "end.done"
on.lost = "end.done"

[step.review]
type = "wait"
for = ["github.pr.merged"]
on."github.pr.merged" = "end.done"
"""


def at(m):
    return f"2026-11-28T10:{m:02d}:00Z"


class SleepPassTest(unittest.TestCase):
    def setUp(self):
        root = write_pack(tmpdir(self) + "/nap", {"pack.toml": PACK, "workers/north.toml": WORKER,
                                                  "workflows/work.toml": FLOW})
        self.reg = load_packs([CORE_PACK, root])
        self.store = new_store(self)
        self.core = Core(self.store, self.reg)
        self.clock = Clock(at(0))
        self.sleep = SleepPass(self.store, self.reg, clock=self.clock)
        ev = goal_created_event(self.reg, "work", "X-1", inputs={"ticket": "X-1"}, ts=at(0))
        self.g = self.store.record(ev).goal
        self.core.step(at(0))
        [job] = self.store.list_jobs(goal=self.g)
        self.j = job["id"]
        self.ev("job.leased", {"runner": "r", "until": at(30)}, job=self.j)
        s = self.ev("session.started", {"job": self.j, "attempt": 1, "machine": "m", "backend": "fake",
                                        "terminal_name": "g1-north-j1", "agent_host": "claude",
                                        "agent_session": "0726e9b9-da90-4433-b276-899770f5976e",
                                        "status": "starting", "turn": 0, "cwd": "/w"}, job=self.j)
        self.sid = s.body["session"]
        self.ev("job.started", {"session": self.sid}, job=self.j)
        self.ev("job.result", {"verdict": "ok", "summary": "PR delivered"}, job=self.j)
        self.ev("session.status", {"session": self.sid, "status": "done", "turn": 3}, job=self.j)
        self.core.step(at(1))
        self.assertEqual(self.store.get_goal(self.g)["step"], "review")

    def ev(self, t, body, ts=None, **kw):
        return self.store.record(Event(t, body, source="test", ts=ts or at(1), **kw))

    def run_at(self, m):
        self.clock.now = at(m)
        return self.sleep.run(at(m), force=True)

    def test_sleeps_after_ten_quiet_minutes_once(self):
        self.assertEqual(self.run_at(9), 0)
        self.assertEqual(self.run_at(12), 1)
        [slept] = self.store.events(type="session.slept")
        self.assertEqual(slept.body, {"session": self.sid, "job": self.j, "wake": "fresh", "after_min": 10.0})
        self.assertEqual(self.run_at(14), 0, "once per wake")

    def test_an_open_question_keeps_it_awake(self):
        self.ev("question.asked", {"text": "Which base?", "options": [], "blocking": False}, goal=self.g, job=self.j)
        self.assertEqual(self.run_at(30), 0)

    def test_keep_leaves_it_closed_and_words_wake_it_fresh(self):
        self.run_at(12)
        self.ev("session.closed", {"session": self.sid, "reason": "sleep"}, ts=at(12), job=self.j)
        self.core.step(at(13))
        talks = [j for j in self.store.list_jobs(goal=self.g) if j.get("mode") == "talk"]
        self.assertEqual(talks, [], "no keep job for an asleep goal")
        p, job, q = T.message(self.store, self.reg, self.g, "Owner (via Roci): rebase", sender="owner",
                              key="m1", now=at(14))
        self.assertEqual((p.how, p.wake), ("fresh", True))
        tj = self.store.get_job(job)
        self.assertEqual(tj["inputs"]["wake"], "/north X-1")
        self.assertIsNone(tj["inputs"]["resume"])

    def older_talk_and_sleeping_build(self):
        talk_job = self.ev("job.created", {"worker": "north", "mode": "talk", "kind": "talk",
                                           "step": "talk", "inputs": {"reason": "keep"}}, goal=self.g).job
        for jid in (talk_job, self.j):
            session = self.ev("session.started", {"job": jid, "attempt": 1, "machine": "m", "backend": "fake",
                                                  "agent_host": "claude", "status": "done", "turn": 1},
                              job=jid).body["session"]
            if jid == talk_job:
                self.ev("job.leased", {"runner": "r", "until": at(30)}, job=jid)
                self.ev("job.started", {"session": session}, job=jid)
                self.ev("job.result", {"verdict": "ok", "summary": "talk turn delivered"}, job=jid)
            else:
                self.ev("session.slept", {"session": session, "job": jid, "wake": "fresh"}, job=jid)
                self.ev("session.closed", {"session": session, "reason": "sleep"}, job=jid)
        return talk_job

    def test_new_goal_message_wakes_build_instead_of_using_older_talk(self):
        old = self.older_talk_and_sleeping_build()
        cmd = MessageGoal(key="tell", goal=self.g, sender="worker:coordinator", text="Restack the delivered PR.")
        apply(self.store, [cmd], at(15), self.reg)
        queued = self.store.event_by_key("tell:queued")
        self.assertNotEqual(queued.job, old)
        self.assertEqual(self.store.get_job(queued.job)["inputs"]["wake"], "/north X-1")

    def test_saved_goal_message_moves_once_without_replaying_job_scoped_input(self):
        old = self.older_talk_and_sleeping_build()
        text = 'Restack the delivered PR and verify via {"proxy": true}.'
        sender = "worker:coordinator"
        self.store.insert_command("tell", "MessageGoal", self.g,
                                  {"goal": self.g, "text": text, "sender": sender}, "applied", at(15))
        original = self.ev("session.input.queued", {"job": old, "text": text, "from": sender},
                           key="tell:queued", ts=at(15), job=old)
        job_only = self.ev("session.input.queued", {"job": old, "text": "Job-scoped instruction", "from": sender},
                           key="job-only", ts=at(15), job=old)
        self.core.step(at(16))
        self.core.step(at(17))
        wake, = [j for j in self.store.list_jobs(goal=self.g) if j["mode"] == "talk" and j["id"] != old]
        self.assertEqual(wake["inputs"]["wake"], "/north X-1")
        self.assertEqual([i["seq"] for i in self.store.inbox(job=old)], [job_only.seq])
        item, = self.store.inbox(job=wake["id"])
        self.assertEqual((item["text"], item["sender"]), (text, sender))
        self.assertEqual(self.store.get_event(item["seq"]).body["rehomed_from"], original.seq)

    def test_workflow_words_on_the_asleep_job_move_to_a_wake_job_without_the_prefix(self):
        self.run_at(12)
        self.ev("session.closed", {"session": self.sid, "reason": "sleep"}, ts=at(12), job=self.j)
        self.core.step(at(13))
        self.ev("session.input.queued", {"job": self.j, "text": "/north X-1 — Roci: parent moved; restack.",
                                         "from": "roci", "only_at": "review"}, ts=at(15), job=self.j)
        self.core.step(at(16))
        [tj] = [j for j in self.store.list_jobs(goal=self.g) if j.get("mode") == "talk"]
        self.assertEqual(tj["inputs"]["wake"], "/north X-1")
        [item] = self.store.inbox(job=tj["id"])
        self.assertEqual((item["text"], item["sender"]), ("Roci: parent moved; restack.", "roci"))
        q = [e for e in self.store.events(type="session.input.queued") if e.job == tj["id"]][0]
        self.assertEqual(q.body.get("only_at"), "review")
        self.assertEqual(self.store.inbox(job=self.j), [], "withdrawn from the asleep job")


if __name__ == "__main__":
    unittest.main()
