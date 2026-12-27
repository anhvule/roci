"""Sleeping sessions (`roci.sleep`), pure: the worker table, which session may sleep, the
asleep marker, and what the talk plan, keep and rehome do with an asleep session."""

import os
import unittest

from roci import sleep, talk
from roci.packs import load_packs

from tests.runtime._util import tmpdir, write_pack

NOW = "2026-11-28T12:00:00Z"
OLD = "2026-11-28T11:40:00Z"        # 20 minutes before NOW
NEW = "2026-11-28T11:55:00Z"        # 5 minutes before NOW
CLAUDE_ID = "0726e9b9-da90-4433-b276-899770f5976e"

PACK = """
name = "sp"
version = "1"
space = "shared"
intake = [{ kind = "ticket", workflow = "flow", describe = "Build one ticket" }]
"""
FLOW = """
name = "flow"
handles = ["ticket"]
start = "build"

[step.build]
type = "job"
worker = "north"
on.ok = "end.done"
on.partial = "end.done"
on.failed = "end.done"
on.lost = "end.done"
"""
NORTH = """
name = "north"
backend = "fake"
host = "claude"
cwd = "~/projects/app"
live = true
kickoff = "/north {ticket} --unattended"
resume = "/north {ticket}"

[sleep]
after_min = 10
wake = "fresh"
while_waiting = ["parent", "you"]
"""
CHAT = """
name = "chat"
backend = "fake"
host = "claude"
live = true
kickoff = "/chat {slug}"
resume = "/chat {slug}"

[sleep]
after_min = 10
"""
BYID = """
name = "byid"
backend = "fake"
host = "claude"
live = true
kickoff = "/b {ticket}"
resume = "/b {ticket}"

[sleep]
after_min = 30
wake = "resume"
"""
PLAIN = 'name = "plain"\nbackend = "fake"\nhost = "claude"\nlive = true\nkickoff = "x"\nresume = "/p {ticket}"\n'


def goal(state="open", **inputs):
    return {"id": "G-1", "state": state, "space": "roci-builds", "step": "review", "workflow": "flow",
            "pack": "sp", "inputs": inputs or {"ticket": "X-1"}}


def job(jid="J-1", state="done", worker="north", mode="run", on=None):
    return {"id": jid, "goal": "G-1", "state": state, "worker": worker, "mode": mode, "kind": mode,
            "waiting_on": {"on": on} if on else None}


def session(sid="S-1", jid="J-1", status="done", closed=None, asleep=False, agent_session=CLAUDE_ID):
    return {"id": sid, "job": jid, "status": status, "agent_host": "claude", "backend": "hc",
            "agent_session": agent_session, "closed": closed, "asleep": asleep, "cwd": "/w/app",
            "terminal_name": "g1-north-j1", "last_seen": OLD}


class SleepCase(unittest.TestCase):
    def setUp(self):
        root = write_pack(tmpdir(self) + "/sp", {"pack.toml": PACK, "workflows/flow.toml": FLOW,
                                                 "workers/north.toml": NORTH, "workers/chat.toml": CHAT,
                                                 "workers/byid.toml": BYID, "workers/plain.toml": PLAIN})
        self.reg = load_packs([root])

    def cfg_of(self, name):
        w = self.reg.worker(name)
        return sleep.config(w) if w else None

    def due(self, g=None, jobs=None, sessions=None, *, questions=(), inbox=(), last=OLD):
        return sleep.due(g or goal(), jobs if jobs is not None else [job()],
                         sessions if sessions is not None else [session()], questions=questions, inbox=inbox,
                         cfg_of=self.cfg_of, activity=lambda j, s: last, now=NOW)


class ConfigTest(SleepCase):
    def test_table_parsed_with_defaults_and_you_never_listed(self):
        self.assertEqual(self.cfg_of("north"), {"after_min": 10.0, "wake": "fresh", "while_waiting": ["parent"]})
        self.assertEqual(self.cfg_of("chat"), {"after_min": 10.0, "wake": "fresh", "while_waiting": []})
        self.assertEqual(self.cfg_of("byid")["wake"], "resume")
        self.assertIsNone(self.cfg_of("plain"))
        self.assertIsNone(sleep.config({"sleep": {"after_min": 0}}))
        self.assertIsNone(sleep.config({"sleep": {"after_min": True}}))
        self.assertEqual(sleep.config({"sleep": {"after_min": 5, "wake": "odd"}})["wake"], "fresh")


class DueTest(SleepCase):
    def test_done_job_at_rest_long_enough_sleeps(self):
        self.assertEqual(self.due(), {"session": "S-1", "job": "J-1", "wake": "fresh", "after_min": 10.0})

    def test_recent_activity_keeps_it_awake(self):
        self.assertIsNone(self.due(last=NEW))

    def test_open_question_or_unsent_words_keep_it_awake(self):
        self.assertIsNone(self.due(questions=[{"id": "Q-1", "state": "open"}]))
        self.assertIsNotNone(self.due(questions=[{"id": "Q-1", "state": "answered"}]))
        self.assertIsNone(self.due(inbox=[{"seq": 4, "job": "J-1", "sent": 0}]))

    def test_goal_not_open_keeps_it_awake(self):
        for state in ("waiting_you", "parked", "done"):
            self.assertIsNone(self.due(goal(state=state)), state)

    def test_busy_closed_or_asleep_session_is_skipped(self):
        self.assertIsNone(self.due(sessions=[session(status="working")]))
        self.assertIsNone(self.due(sessions=[session(closed=OLD)]))
        self.assertIsNone(self.due(sessions=[session(asleep=True)]))

    def test_waiting_job_sleeps_only_on_listed_waits(self):
        self.assertIsNotNone(self.due(jobs=[job(state="waiting", on="parent")]))
        self.assertIsNone(self.due(jobs=[job(state="waiting", on="you")]), "his answer is not rest")
        self.assertIsNone(self.due(jobs=[job(state="waiting", on="question")]))
        self.assertIsNone(self.due(jobs=[job(state="running")]))

    def test_another_active_job_keeps_it_awake(self):
        self.assertIsNone(self.due(jobs=[job(), job("J-2", state="running", mode="cleanup")]))

    def test_worker_without_table_never_sleeps(self):
        self.assertIsNone(self.due(jobs=[job(worker="plain")]))

    def test_newest_session_counts(self):
        sessions = [session(), session("S-2", "J-2", status="working")]
        self.assertIsNone(self.due(jobs=[job(), job("J-2", mode="talk")], sessions=sessions))

    def test_asleep_ids_fold_slept_and_woke(self):
        evs = [{"type": sleep.SLEPT, "body": {"session": "S-1"}}, {"type": sleep.SLEPT, "body": {"session": "S-2"}},
               {"type": sleep.WOKE, "body": {"session": "S-1"}},
               {"type": sleep.SLEPT, "body": {"session": "S-3", "_rejected": "x"}}]
        self.assertEqual(sleep.asleep_ids(evs), {"S-2"})

    def test_last_activity_ignores_a_reread_status(self):
        evs = [{"type": "job.result", "ts": "2026-11-28T11:00:00Z", "body": {}},
               {"type": "session.status", "ts": "2026-11-28T11:01:00Z", "body": {"session": "S-1", "status": "done", "turn": 4}},
               {"type": "session.status", "ts": "2026-11-28T11:30:00Z", "body": {"session": "S-1", "status": "done", "turn": 4}}]
        self.assertEqual(sleep.last_activity(evs, "S-1"), "2026-11-28T11:00:00Z", "the first reading sets the turn")
        evs.append({"type": "session.status", "ts": "2026-11-28T11:40:00Z", "body": {"session": "S-1", "status": "done", "turn": 5}})
        self.assertEqual(sleep.last_activity(evs, "S-1"), "2026-11-28T11:40:00Z")


class PlanTest(SleepCase):
    def plan(self, g, jobs, sessions, reason="message"):
        return talk.plan(g, jobs, sessions, self.reg, "north", reason=reason)

    def test_asleep_done_job_wakes_fresh_with_the_resume_command(self):
        p = self.plan(goal(), [job()], [session(closed=OLD, asleep=True)])
        self.assertEqual((p.how, p.wake, p.command, p.resume), ("fresh", True, "/north X-1", None))
        self.assertIn("is asleep", p.text)
        self.assertEqual(talk.talk_inputs(p, goal())["wake"], "/north X-1")

    def test_closed_but_not_asleep_still_resumes_by_id(self):
        p = self.plan(goal(), [job()], [session(closed=OLD)])
        self.assertEqual((p.how, p.wake), ("resume", False))
        self.assertNotIn("wake", talk.talk_inputs(p, goal()))

    def test_wake_resume_worker_resumes_by_id(self):
        p = self.plan(goal(), [job(worker="byid")], [session(closed=OLD, asleep=True)])
        self.assertEqual((p.how, p.wake), ("resume", False))

    def test_fresh_command_that_cannot_render_falls_back_to_resume_by_id(self):
        p = talk.plan(goal(), [job(worker="chat")], [session(closed=OLD, asleep=True)], self.reg, "chat")
        self.assertEqual(p.how, "resume", "no {slug}: the old conversation is the memory")

    def test_asleep_active_job_queues_words_on_it(self):
        p = self.plan(goal(), [job(state="waiting", on="parent")], [session(closed=OLD, asleep=True)])
        self.assertEqual((p.how, p.job, p.wake, p.new_job), ("busy", "J-1", True, False))
        self.assertIn("asleep", p.text)

    def test_asleep_auto_routed_session_wakes_on_same_agent_host(self):
        multi = (
            'name = "multi"\nbackend = "fake"\nagents = ["codex", "claude"]\ncwd = "~/projects/app"\n'
            'live = true\nkickoff = "{prefix}north {ticket}"\nresume = "{prefix}north {ticket}"\n\n'
            '[sleep]\nafter_min = 10\nwake = "fresh"\nmax_context_tokens = 140000\n'
        )
        root = write_pack(tmpdir(self) + "/sp2", {"pack.toml": PACK, "workflows/flow.toml": FLOW,
                                                   "workers/north.toml": NORTH, "workers/multi.toml": multi})
        reg = load_packs([root])
        self.assertEqual(sleep.config(reg.worker("multi"))["max_context_tokens"], 140000)
        # Goal has no pinned agent; prior session ran on claude -> wake must stay claude with `/`, not codex `$`
        p = talk.plan(goal(), [job(worker="multi")], [session(closed=OLD, asleep=True)], reg, "multi")
        self.assertEqual((p.how, p.wake, p.agent, p.command), ("fresh", True, "claude", "/north X-1"))


class KeepRehomeTest(SleepCase):
    def test_keep_leaves_an_asleep_goal_alone(self):
        self.assertIsNone(talk.keep_source(goal(), [job()], [session(closed=OLD, asleep=True)]))
        self.assertEqual(talk.keep_source(goal(), [job()], [session(closed=OLD)]), "S-1")

    def test_rehome_moves_workflow_words_only_from_an_asleep_session(self):
        item = {"seq": 9, "job": "J-1", "text": "/north X-1 — Roci: restack", "sender": "roci", "sent": 0}
        moved = talk.rehome_items(goal(), [job()], [session(closed=OLD, asleep=True)], [item], {"owner"})
        self.assertEqual(moved, [(item, None)])
        self.assertEqual(talk.rehome_items(goal(), [job()], [session(closed=OLD)], [item], {"owner"}), [])


if __name__ == "__main__":
    unittest.main()
