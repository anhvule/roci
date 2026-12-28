"""The runner side of sleeping sessions (`roci.sleep`): it closes a terminal the core marked asleep
(or cancels when the agent turned busy), wakes a done goal through a talk job typed the resume
command, and wakes an asleep waiting job in a new terminal once words are queued for it."""

import os
import shutil

from roci.packs import load_packs
from roci.runner.runner import Runner
from roci.runner.session_ids import SessionIds

from ._util import PACK, RunnerCase

NAPPER = """
name = "napper"
backend = "fake"
host = "claude"
cap = 2
kickoff = "Build ticket {ticket}."
resume = "Continue ticket {ticket}."
live = true

[sleep]
after_min = 10
wake = "fresh"
while_waiting = ["parent"]
"""
WORDS = "Owner (via Roci): check CI please"


class SleepRunnerCase(RunnerCase):
    def setUp(self):
        super().setUp()
        pack = os.path.join(self.tmp, "pack")
        shutil.copytree(PACK, pack)
        with open(os.path.join(pack, "workers", "napper.toml"), "w") as f:
            f.write(NAPPER)
        self.registry = load_packs([pack])
        n = iter(range(1, 10_000))
        self.runner = Runner(self.client, self.registry, {"fake": self.backend}, machine=self.machine,
                             state_dir=self.tmp, clock=self.clock,
                             new_uuid=lambda: f"00000000-0000-4000-8000-{next(n):012d}",
                             log=self.logs.append, workdir_exists=lambda p: True,
                             spawn=lambda fn: fn(), sleep=self._nap, mono=lambda: self._mono,
                             session_ids=SessionIds(codex_db=self.codex_db, agy_db=self.agy_db))

    def slept(self, j, s):
        return self.record("session.slept", {"session": s["id"], "job": j, "wake": "fresh", "after_min": 10},
                           job=j, key=f"{s['id']}:slept:{len(self.store.events(type='session.woke'))}")

    def queue(self, j, text=WORDS, sender="owner"):
        return self.record("session.input.queued", {"job": j, "text": text, "from": sender}, job=j,
                           key=f"q:{j}:{text}")


class DoneSleepTest(SleepRunnerCase):
    def test_closes_an_asleep_done_session_at_rest(self):
        g, j, s = self.started(worker="napper")
        self.record("job.result", {"verdict": "ok", "summary": "delivered"}, job=j, key=f"{j}:result:1")
        self.backend.set_status(s["terminal_name"], "done", turn=3)
        self.tick(5)
        self.slept(j, s)
        self.tick(20)
        row = self.store.get_session(s["id"])
        self.assertIsNotNone(row["closed"], self.logs)
        self.assertEqual(self.store.events(type="session.closed")[-1].body["reason"], "sleep")
        self.assertIsNone(self.term(s), "the terminal is gone")

    def test_a_busy_agent_cancels_the_sleep(self):
        g, j, s = self.started(worker="napper")
        self.record("job.result", {"verdict": "ok", "summary": "delivered"}, job=j, key=f"{j}:result:1")
        self.backend.set_status(s["terminal_name"], "working", turn=4)
        self.slept(j, s)
        self.tick(20)
        self.assertIsNone(self.store.get_session(s["id"])["closed"])
        woke = self.store.events(type="session.woke")
        self.assertEqual(len(woke), 1)
        self.assertIn("busy", woke[0].body["reason"])
        self.assertIsNotNone(self.term(s))

    def test_a_wake_talk_job_types_the_resume_command_first(self):
        g = self.goal()
        body = {"step": "talk", "kind": "talk", "mode": "talk", "worker": "napper", "agent": "claude",
                "inputs": {"ticket": "X-1", "resume": None, "reason": "message", "wake": "Continue ticket X-1."},
                "attempt": 1}
        j = self.record("job.created", body, goal=g).job
        self.queue(j)
        self.runner.start()
        s = self.store.session_for_job(j)
        t = self.term(s)
        self.assertEqual(t.first_message, "Continue ticket X-1.")
        self.assertIn("Woke the sleeping session", self.store.get_job(j)["progress"])
        self.backend.set_status(t.name, "working", turn=1)
        self.tick(2)
        self.assertEqual(t.sent, [], "his words wait for the reload turn")
        self.backend.set_status(t.name, "done", turn=1)
        self.tick(2)
        self.assertEqual(t.sent, [WORDS])


class WaitingSleepTest(SleepRunnerCase):
    def asleep_waiting(self):
        g, j, s = self.started(worker="napper")
        self.backend.set_status(s["terminal_name"], "done", turn=2)
        self.record("job.waiting", {"on": "parent"}, job=j)
        self.tick(5)
        self.slept(j, s)
        self.tick(20)
        self.assertIsNotNone(self.store.get_session(s["id"])["closed"], self.logs)
        self.tick(60)
        self.assertIsNone(self.term(s), "an asleep waiting job is not recovered on its own")
        self.assertEqual(self.store.get_job(j)["state"], "waiting")
        return g, j, s

    def test_words_that_start_with_the_resume_command_go_in_first(self):
        """The first thing the agent gets, typed at rest: no command before them."""
        g, j, s = self.asleep_waiting()
        q = self.queue(j, "Continue ticket X-1. — Roci: stacked parent is ready.", sender="roci")
        self.tick(2)
        row = self.store.get_session(s["id"])
        self.assertIsNone(row["closed"], "the same row opens again")
        t = self.term(row)
        self.assertIsNotNone(t, self.logs)
        self.assertEqual((t.first_message, t.sent), ("", []))
        self.backend.set_status(t.name, "idle")
        self.tick(2)
        self.assertEqual(t.sent, ["Continue ticket X-1. — Roci: stacked parent is ready."])
        self.assertIn("--session-id", t.argv, "a fresh agent, not the old conversation")
        self.assertEqual(self.store.inbox(j), [], "marked sent: never typed twice")
        self.assertEqual(self.store.events(type="session.woke")[-1].body.get("reopen"), True)
        self.assertEqual(q.seq, self.store.events(type="session.input.sent")[-1].body["input_seq"])

    def test_other_words_follow_the_resume_command_at_rest(self):
        g, j, s = self.asleep_waiting()
        self.queue(j, WORDS)
        self.tick(2)
        row = self.store.get_session(s["id"])
        t = self.term(row)
        self.assertEqual(t.first_message, "Continue ticket X-1.")
        self.assertEqual(t.sent, [])
        self.backend.set_status(t.name, "done", turn=1)
        self.tick(5)
        self.assertEqual(t.sent, [WORDS])

    def test_it_sleeps_again_after_a_wake(self):
        g, j, s = self.asleep_waiting()
        self.queue(j, WORDS)
        self.tick(2)
        row = self.store.get_session(s["id"])
        self.backend.set_status(row["terminal_name"], "done", turn=1)
        self.tick(5)
        self.assertEqual(self.term(row).sent, [WORDS])
        self.backend.set_status(row["terminal_name"], "done", turn=2)
        self.tick(5)
        self.slept(j, row)
        self.tick(20)
        self.assertIsNotNone(self.store.get_session(s["id"])["closed"], self.logs)
        self.assertEqual([e.body["reason"] for e in self.store.events(type="session.closed")], ["sleep", "sleep"])


class InboxAndContextRotationTest(SleepRunnerCase):
    def test_input_queued_while_running_is_delivered_after_job_finishes(self):
        g, j, s = self.started(worker="napper")
        self.backend.set_status(s["terminal_name"], "working", turn=0)
        self.tick(2)
        # Input arrives while job is still running & working: _tend_finished_inputs sees it and skips it.
        self.queue(j, WORDS)
        self.tick(2)
        self.assertEqual(self.term(s).sent, [])
        # Job finishes, then session goes at rest: runner must re-check finished inbox and type WORDS.
        self.record("job.result", {"verdict": "ok", "summary": "delivered"}, job=j, key=f"{j}:result:1")
        self.tick(2)
        self.backend.set_status(s["terminal_name"], "done", turn=1)
        self.tick(2)
        self.assertEqual(self.term(s).sent, [WORDS])
        self.assertEqual(self.store.inbox(j), [])

    def test_used_since_result_reads_all_pages_past_200_events(self):
        g, j, s = self.started(worker="napper")
        # Pad the goal past 200 events before result/sent so unpaginated queries truncate.
        for i in range(210):
            self.record("job.progress", {"text": f"step {i}"}, goal=g, job=j, key=f"pad:{i}")
        self.record("job.result", {"verdict": "ok", "summary": "delivered"}, job=j, key=f"{j}:result:1")
        self.backend.set_status(s["terminal_name"], "done", turn=1)
        self.tick(2)
        self.queue(j, "Roci: first workflow note", sender="worker:feature-dev-coordinate")
        self.tick(2)
        self.backend.set_status(s["terminal_name"], "done", turn=2)
        self.tick(2)
        self.queue(j, "Roci: second workflow note", sender="worker:feature-dev-coordinate")
        self.tick(2)
        # Wrap client.events to simulate HTTP 200-event default cap when all_pages=False.
        orig_events = self.client.events

        def capped_events(*, goal=None, type=None, after=None, all_pages=False):
            rows = orig_events(goal=goal, type=type, after=after, all_pages=all_pages)
            return rows if all_pages else rows[:200]

        self.client.events = capped_events
        self.backend.set_status(s["terminal_name"], "done", turn=3)
        self.queue(j, "Roci: third workflow note", sender="worker:feature-dev-coordinate")
        self.tick(2)
        self.assertIn("Roci: third workflow note", self.term(s).sent)
        self.assertEqual(self.store.inbox(j), [])

    def test_context_limit_rotates_and_sleeps_fresh(self):
        import json as _json
        from roci.runner.context import read_context_tokens

        # Verify JSONL reader for Claude and Codex formats.
        cdir = os.path.join(self.tmp, "claude_proj", "-tmp-repo")
        os.makedirs(cdir, exist_ok=True)
        with open(os.path.join(cdir, "sid-1.jsonl"), "w") as f:
            f.write(_json.dumps({"message": {"role": "assistant", "usage": {
                "input_tokens": 1000, "cache_read_input_tokens": 145000, "cache_creation_input_tokens": 2000}}}) + "\n")
        self.assertEqual(read_context_tokens("claude", "sid-1", "/tmp/repo", claude_dir=os.path.join(self.tmp, "claude_proj")), 148000)

        xdir = os.path.join(self.tmp, "codex_sess", "2026", "11", "29")
        os.makedirs(xdir, exist_ok=True)
        with open(os.path.join(xdir, "rollout-sid-2.jsonl"), "w") as f:
            f.write(_json.dumps({"payload": {"type": "token_count", "info": {
                "last_token_usage": {"input_tokens": 152000}}}}) + "\n")
        self.assertEqual(read_context_tokens("codex", "sid-2", codex_dir=os.path.join(self.tmp, "codex_sess")), 152000)

        # Configure worker with max_context_tokens = 140000 and test both busy-rotation and idle-sleep.
        pack = os.path.join(self.tmp, "pack_ctx")
        shutil.copytree(PACK, pack)
        with open(os.path.join(pack, "workers", "rotator.toml"), "w") as f:
            f.write(NAPPER.replace('name = "napper"', 'name = "rotator"') + "max_context_tokens = 140000\n")
        self.registry = load_packs([pack])
        ctx_tokens = {"val": 150000}
        n = iter(range(100, 10_000))
        self.runner = Runner(self.client, self.registry, {"fake": self.backend}, machine=self.machine,
                             state_dir=self.tmp, clock=self.clock,
                             new_uuid=lambda: f"00000000-0000-4000-8000-{next(n):012d}",
                             log=self.logs.append, workdir_exists=lambda p: True,
                             spawn=lambda fn: fn(), sleep=self._nap, mono=lambda: self._mono,
                             session_ids=SessionIds(codex_db=self.codex_db, agy_db=self.agy_db),
                             context_reader=lambda host, sid, cwd: ctx_tokens["val"])

        # Case 1: waiting on `you` -> NEVER rotates.
        g, j, s = self.started(worker="rotator")
        self.record("job.waiting", {"on": "you"}, job=j)
        self.backend.set_status(s["terminal_name"], "done", turn=2)
        self.tick(5)
        self.assertEqual(self.store.events(type="session.resumed"), [])
        self.assertIsNone(self.store.get_session(s["id"])["closed"])

        # Case 2: waiting on `parent` with pending words -> rotates immediately to fresh session!
        self.record("job.resumed", {}, job=j)
        self.record("job.waiting", {"on": "parent"}, job=j)
        old_sid = self.store.get_session(s["id"])["agent_session"]
        self.queue(j, WORDS)
        self.tick(5)
        row = self.store.get_session(s["id"])
        self.assertNotEqual(row["agent_session"], old_sid, "rotated to a fresh agent session id")
        self.assertEqual(self.store.events(type="session.resumed")[-1].body.get("reason"), "context_limit")
        self.assertEqual(self.runner.mem[(j, 1)].resumes, 0, "planned rotation does not burn crash max_resumes")
        # Once the rotated fresh session finishes its reload turn (under limit), pending WORDS go in!
        ctx_tokens["val"] = 30000
        self.backend.set_status(row["terminal_name"], "done", turn=1)
        self.tick(5)
        self.assertEqual(self.term(row).sent, [WORDS])

        # Case 3: waiting quietly on `parent` with NO pending words and over limit -> closes to sleep!
        ctx_tokens["val"] = 160000
        self.backend.set_status(row["terminal_name"], "done", turn=2)
        self.tick(5)
        self.assertIsNotNone(self.store.get_session(s["id"])["closed"], self.logs)
        self.assertEqual(self.store.events(type="session.closed")[-1].body["reason"], "context_limit")
