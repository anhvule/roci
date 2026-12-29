"""The runner side of "prompt any goal": talk jobs (resume by id or a fresh agent, never a harness
command typed), delivery of the owner's words at rest, the end of a talk job, recovery of a lost
talk terminal, done sessions kept watched, and the Codex session id lookup."""

import os
import sqlite3
import unittest

from roci import ids
from roci.runner.client import ClientError
from roci.runner.runner import Runner
from roci.runner.session_ids import SessionIds, codex_matches, pick, since_ms

from ._util import CLAUDE_ID, T0, WORDS
from ._words import TalkCase

CODEX_ID = "01a1ecec-a2be-7313-b740-e793ae38cc3a"


def ms(ts):
    return int(ids.parse_ts(ts).timestamp() * 1000)


def make_threads(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE IF NOT EXISTS threads(id TEXT, source TEXT, cwd TEXT, created_at_ms INTEGER,"
                 " first_user_message TEXT, archived INTEGER, rollout_path TEXT)")
    for r in rows:
        conn.execute("INSERT INTO threads VALUES(?,?,?,?,?,?,?)",
                     (r["id"], r.get("source", "cli"), r["cwd"], r.get("created_at_ms", ms(T0)),
                      r.get("first", ""), r.get("archived", 0), "sessions/x.jsonl"))
    conn.commit()
    conn.close()


class TalkStartTest(TalkCase):
    def test_claude_resume_by_id_sends_no_first_message_then_types_at_rest_and_ends(self):
        g = self.goal(space="roci-rtest")
        cwd = os.path.join(self.tmp, "repo")
        os.makedirs(cwd)
        j = self.talk(g, resume={"agent": "claude", "id": CLAUDE_ID, "cwd": cwd})
        self.runner.start()
        t = self.t(j)
        self.assertEqual(t.argv[-2:], ["--resume", CLAUDE_ID])
        self.assertNotIn("--session-id", t.argv)
        self.assertEqual((t.first_message, t.cwd), ("", cwd))
        self.assertEqual(t.labels["herdr.space"], "roci-rtest", "the goal's work-type space")
        self.assertEqual(t.labels["herdr.tab"], f"{g} X-1 claude")
        self.assertEqual(self.session(j)["agent_session"], CLAUDE_ID)
        self.tick(2)
        self.assertEqual(t.sent, [], "half-booted (working): nothing typed")
        self.backend.set_status(t.name, "idle", turn=0)
        self.tick(2)
        self.assertEqual(t.sent, [WORDS])
        self.assertEqual(self.store.events(type="session.input.sent")[-1].body["session"], self.session(j)["id"])
        self.assertEqual(self.store.get_job(j)["state"], "running")
        self.tick(2)                                    # working on his words
        self.backend.set_status(t.name, "done", turn=1)
        self.tick(2)
        job = self.store.get_job(j)
        self.assertEqual(job["state"], "done")
        self.assertEqual(job["result"]["summary"], "talk turn delivered")
        self.assertNotIn(j, self.runner.held)
        self.assertIsNotNone(self.t(j), "the session stays open")
        self.assertNotIn("job.progress", self.types(j), "never nudged, no note")

        # later words to the done talk job: typed there at rest, even after he used it himself
        self.backend.set_status(t.name, "idle", turn=6)
        self.tick(2)
        self.queue(j, "Owner (via Roci): and rebase")
        self.tick(2)
        self.assertEqual(t.sent, [WORDS, "Owner (via Roci): and rebase"])

    def test_codex_resume_by_id_keeps_its_id(self):
        g = self.goal()
        make_threads(self.codex_db, [{"id": "other-thread-0001", "cwd": self.tmp}])
        j = self.talk(g, worker="codexy", agent="codex", resume={"agent": "codex", "id": CODEX_ID, "cwd": self.tmp})
        self.runner.start()
        t = self.t(j)
        self.assertEqual(t.argv[:2], ["codex", "--no-daemon"])
        self.assertEqual(t.argv[-2:], ["resume", CODEX_ID])
        self.assertEqual(t.first_message, "")
        self.backend.set_status(t.name, "idle", turn=1)
        self.tick(2)
        self.assertEqual(t.sent, [WORDS])
        self.tick(2)
        self.backend.set_status(t.name, "idle", turn=2)
        self.tick(2)
        self.assertEqual(self.store.get_job(j)["state"], "done")
        self.assertEqual(self.session(j)["agent_session"], CODEX_ID)
        self.assertEqual(self.store.events(type="session.agent_session"), [])

    def test_fresh_types_no_harness_command_only_his_words(self):
        g = self.goal()
        j = self.talk(g, resume=None)
        self.runner.start()
        t = self.t(j)
        self.assertEqual(t.first_message, "")
        self.assertIn("--session-id", t.argv, "Claude gets a new session id")
        self.assertEqual(self.store.get_job(j)["progress"],
                         "Fresh Claude session (no session id found). To reload the run, type: "
                         "Continue ticket X-1.")
        self.backend.set_status(t.name, "idle", turn=0)
        self.tick(2)
        self.assertEqual(t.sent, [WORDS], "his words only, never the resume command")
        self.backend.set_status(t.name, "done", turn=1)
        self.tick(2)
        self.assertEqual(self.store.get_job(j)["state"], "done")

    def test_open_with_no_words_ends_after_the_start_grace_and_a_gone_session_is_only_recorded(self):
        g = self.goal()
        j = self.talk(g, resume={"agent": "claude", "id": CLAUDE_ID, "cwd": self.tmp}, reason="keep", text=None)
        self.runner.start()
        t = self.t(j)
        self.backend.set_status(t.name, "idle", turn=0)
        self.tick(10)
        self.assertEqual(self.store.get_job(j)["state"], "running", "inside the start grace")
        self.tick(60)
        self.assertEqual(self.store.get_job(j)["state"], "done")
        self.assertEqual(t.sent, [])
        starts = len([c for c in self.backend.calls if c[0] == "start"])
        self.backend.lose(t.name)
        self.tick(5)
        self.tick(5)
        self.assertEqual(self.session(j)["status"], "gone")
        self.assertEqual(len([c for c in self.backend.calls if c[0] == "start"]), starts, "no loop")

    def test_talk_jobs_never_count_against_a_cap(self):
        g = self.goal()
        run = self.job(g, worker="codexy")
        g2 = self.goal()
        j = self.talk(g2, worker="codexy", agent="codex", resume={"agent": "codex", "id": CODEX_ID})
        self.runner.start()
        self.assertEqual(self.store.get_job(run)["state"], "running")
        self.assertEqual(self.store.get_job(j)["state"], "running")
        self.assertEqual(self.runner._capacity()["codexy"], 0)
        g3 = self.goal()
        later = self.job(g3, worker="codexy")
        self.tick(5)
        self.assertEqual(self.store.get_job(later)["state"], "ready", "the run job holds the only place")

    def test_never_typed_into_a_busy_or_unlabeled_terminal(self):
        g = self.goal()
        j = self.talk(g, resume={"agent": "claude", "id": CLAUDE_ID})
        self.runner.start()
        t = self.t(j)
        for st in ("working", "blocked", "error"):
            self.backend.set_status(t.name, st, turn=0)
            self.tick(2)
        self.assertEqual(t.sent, [])
        t.labels.pop("roci.job")
        self.backend.set_status(t.name, "idle", turn=0)
        self.tick(2)
        self.assertEqual(t.sent, [], "no roci.job label: never typed")
        self.assertNotEqual(self.store.get_job(j)["state"], "done")
        self.assertIn("question.asked", self.types(j), "blocked asks as ever")


class TalkRecoveryTest(TalkCase):
    def _killed_with_words_waiting(self):
        g = self.goal()
        j = self.talk(g, resume={"agent": "claude", "id": CLAUDE_ID, "cwd": self.tmp})
        self.runner.start()
        t = self.t(j)
        self.tick(5)                    # still booting: his words wait
        self.backend.lose(t.name)
        return g, j

    def _resumed_then_delivered(self, runner, j):
        t = self.t(j)
        self.assertIsNotNone(t, self.logs)
        self.assertEqual(t.argv[-2:], ["--resume", CLAUDE_ID])
        self.assertEqual(t.first_message, "", "a resume by id carries no first message")
        self.assertEqual(self.store.events(type="session.resumed")[-1].body["how"], "new_terminal")
        self.backend.set_status(t.name, "idle", turn=0)
        self.clock.advance(2)
        runner.tick()
        self.assertEqual(t.sent, [WORDS])
        self.backend.set_status(t.name, "done", turn=1)
        self.clock.advance(2)
        runner.tick()
        self.assertEqual(self.store.get_job(j)["state"], "done")

    def test_a_terminal_killed_mid_talk_is_resumed_by_id_then_his_words_go_in(self):
        g, j = self._killed_with_words_waiting()
        self.tick(5)
        self._resumed_then_delivered(self.runner, j)

    def test_runner_restart_between_the_kill_and_the_delivery(self):
        g, j = self._killed_with_words_waiting()
        r2 = Runner(self.client, self.registry, {"fake": self.backend}, machine="m1", state_dir=self.tmp,
                    clock=self.clock, log=self.logs.append, session_ids=SessionIds(codex_db=self.codex_db))
        self.clock.advance(30)
        r2.start()
        self._resumed_then_delivered(r2, j)

    def test_a_resume_that_fails_ends_the_talk_job_lost(self):
        g, j = self._killed_with_words_waiting()
        self.backend.resume_fails = True
        self.tick(5)
        self.tick(61)
        self.tick(5)
        job = self.store.get_job(j)
        self.assertEqual(job["state"], "lost", self.logs)
        self.assertNotIn("question.asked", self.types(j), "no manager, no question")


class DoneSessionInputTest(TalkCase):
    def finish(self, j):
        self.record("job.result", {"verdict": "ok", "summary": "delivered"}, job=j, key=f"{j}:result:1")

    def test_his_words_reach_a_done_run_job_even_after_he_used_the_session(self):
        g, j, s = self.started()
        self.finish(j)
        self.backend.set_status(s["terminal_name"], "idle", turn=1)
        self.tick(5)
        self.backend.set_status(s["terminal_name"], "idle", turn=4)    # he typed there himself
        self.queue(j)
        self.tick(5)
        self.assertEqual(self.term(s).sent, [WORDS])

    def test_a_kept_shell_with_his_words_waiting_is_closed_for_rehome(self):
        g, j, s = self.started()
        self.finish(j)
        self.backend.set_status(s["terminal_name"], "done", turn=1)
        self.tick(5)
        self.backend.kill_agent(s["terminal_name"])
        self.queue(j)
        self.tick(5)
        self.assertIsNone(self.store.get_session(s["id"])["closed"], "one reading is not enough")
        self.tick(10)
        self.assertIsNone(self.store.get_session(s["id"])["closed"], "10 s apart is not enough")
        self.tick(6)
        row = self.store.get_session(s["id"])
        self.assertIsNotNone(row["closed"])
        closed = self.store.events(type="session.closed")[-1]
        self.assertEqual(closed.body["reason"], "agent exited")
        self.assertIsNone(self.term(s), "the kept shell (our labels) is stopped")
        self.assertEqual(len(self.store.inbox(job=j)), 1, "left for the core's rehome")

    def test_workflow_input_to_a_kept_shell_is_left_alone(self):
        g, j, s = self.started()
        self.finish(j)
        self.tick(5)
        self.backend.kill_agent(s["terminal_name"])
        self.queue(j, "restack yourself", sender="roci")
        self.tick(5)
        self.assertIsNone(self.store.get_session(s["id"])["closed"])


class CodexLookupTest(TalkCase):
    def test_a_codex_run_start_finds_its_id_by_first_message(self):
        g = self.goal()
        j = self.job(g, worker="codexy")
        work = os.path.join(self.tmp, "results", j)
        make_threads(self.codex_db, [
            {"id": "aaaaaaaa-0000-0000-0000-000000000001", "cwd": work, "first": "something else"},
            {"id": "aaaaaaaa-0000-0000-0000-000000000002", "cwd": work, "created_at_ms": ms(T0) - 60_000,
             "first": "x"}])
        self.runner.start()
        s = self.session(j)
        self.assertIsNone(s["agent_session"])
        first = self.t(j).first_message
        make_threads(self.codex_db, [{"id": "aaaaaaaa-0000-0000-0000-000000000003", "cwd": work, "first": first}])
        self.tick(2)
        self.assertEqual(self.session(j)["agent_session"], "aaaaaaaa-0000-0000-0000-000000000003")
        # a lost Codex terminal now resumes by id
        self.backend.lose(self.t(j).name)
        self.tick(2)
        self.assertEqual(self.t(j).argv[-2:], ["resume", "aaaaaaaa-0000-0000-0000-000000000003"])

    def typed_in(self, j):
        """A fresh promptless Codex is idle at turn 1 untouched (the base); then he types (turn 2)."""
        self.backend.set_status(self.t(j).name, "idle", turn=1)
        self.tick(2)
        self.backend.set_status(self.t(j).name, "idle", turn=2)

    def fresh_codex(self, cwd=None):
        g = self.goal()
        if cwd:
            self.registry.worker("codexy").cwd = cwd
        j = self.talk(g, worker="codexy", agent="codex", resume=None, text=None, reason="keep")
        return g, j

    def test_a_promptless_codex_session_is_looked_up_only_after_its_turn_moved_with_no_time_limit(self):
        g, j = self.fresh_codex()
        self.runner.start()
        s = self.session(j)
        self.assertIn(s["id"], self.runner._lookups)
        make_threads(self.codex_db, [{"id": "bbbbbbbb-0000-0000-0000-000000000001", "cwd": s["cwd"],
                                      "created_at_ms": ms(T0) + 600_000, "first": "his words"}])
        self.backend.set_status(self.t(j).name, "idle", turn=0)
        self.tick(61)
        self.assertIsNone(self.session(j)["agent_session"], "nobody typed yet: not asked")
        self.tick(400)
        self.assertIn(s["id"], self.runner._lookups, "no 5-minute limit for a promptless session")
        self.backend.set_status(self.t(j).name, "idle", turn=1)   # he typed in Herdr
        self.tick(30)
        self.tick(31)
        self.assertEqual(self.session(j)["agent_session"], "bbbbbbbb-0000-0000-0000-000000000001")
        self.assertNotIn(s["id"], self.runner._lookups)

    def test_a_promptless_lookup_is_asked_at_most_once_a_minute(self):
        g, j = self.fresh_codex()
        self.runner.start()
        calls = []
        real = self.runner.session_ids.matches
        self.runner.session_ids.matches = lambda *a, **kw: calls.append(1) or real(*a, **kw)
        self.backend.set_status(self.t(j).name, "idle", turn=1)
        self.tick(2)
        self.tick(61)
        self.assertEqual(calls, [], "idle at turn 1 untouched: the base, not use")
        self.backend.set_status(self.t(j).name, "idle", turn=2)
        self.tick(61)
        for _ in range(5):
            self.tick(5)
        self.assertEqual(len(calls), 1)
        self.tick(40)
        self.assertEqual(len(calls), 2)

    def test_two_rows_or_two_promptless_sessions_in_one_folder_pick_nothing(self):
        shared = os.path.join(self.tmp, "shared")
        os.makedirs(shared)
        g, j = self.fresh_codex(cwd=shared)
        self.runner.start()
        make_threads(self.codex_db, [{"id": "dddddddd-0000-0000-0000-000000000001", "cwd": shared, "first": "a"},
                                     {"id": "dddddddd-0000-0000-0000-000000000002", "cwd": shared, "first": "b"}])
        self.typed_in(j)
        self.tick(61)
        self.assertIsNone(self.session(j)["agent_session"], "two rows: no pick")
        g2, j2 = self.fresh_codex(cwd=shared)
        self.tick(1)
        self.assertIsNotNone(self.session(j2))
        os.remove(self.codex_db)
        make_threads(self.codex_db, [{"id": "dddddddd-0000-0000-0000-000000000003", "cwd": shared, "first": "a"}])
        self.typed_in(j2)
        self.tick(61)
        self.assertIsNone(self.session(j)["agent_session"], "two promptless lookups in one folder")
        self.assertIsNone(self.session(j2)["agent_session"])

    def test_a_row_with_another_pending_lookups_first_message_is_not_taken(self):
        shared = os.path.join(self.tmp, "shared")
        os.makedirs(shared)
        g, j = self.fresh_codex(cwd=shared)
        self.runner.start()
        sid = self.session(j)["id"]
        self.runner._lookups["S-99"] = {"job": j, "goal": g, "agent": self.registry.agent("codex"),
                                        "cwd": "/elsewhere", "first": "Build X-9 with codex.",
                                        "since": T0, "start_turn": 0, "next": None}
        make_threads(self.codex_db, [{"id": "eeeeeeee-0000-0000-0000-000000000001", "cwd": shared,
                                      "first": "Build X-9 with codex."}])
        self.typed_in(j)
        self.tick(61)
        self.assertIsNone(self.session(j)["agent_session"], "that row is the other lookup's")
        del self.runner._lookups["S-99"]
        self.runner._lookups[sid]["next"] = None
        self.runner._tend_lookup(sid)
        self.assertEqual(self.session(j)["agent_session"], "eeeeeeee-0000-0000-0000-000000000001")

    def test_an_id_held_by_another_session_is_not_taken(self):
        g, j = self.fresh_codex()
        self.runner.start()
        s = self.session(j)
        other = self.goal()
        o = self.talk(other, worker="codexy", agent="codex", resume={"agent": "codex", "id": "cccccccc-0000-0000"},
                      text=None)
        self.tick(1)
        make_threads(self.codex_db, [{"id": "cccccccc-0000-0000", "cwd": s["cwd"]}])
        self.typed_in(j)
        self.tick(61)
        self.assertIsNone(self.session(j)["agent_session"])
        self.assertEqual(self.session(o)["agent_session"], "cccccccc-0000-0000")

    def test_a_restart_looks_promptless_sessions_up_again(self):
        g, j = self.fresh_codex()
        self.runner.start()
        s = self.session(j)
        r2 = Runner(self.client, self.registry, {"fake": self.backend}, machine="m1", state_dir=self.tmp,
                    clock=self.clock, log=self.logs.append, session_ids=SessionIds(codex_db=self.codex_db))
        self.clock.advance(5)
        r2.start()
        self.assertIn(s["id"], r2._lookups)
        self.assertEqual(r2._lookups[s["id"]]["since"], T0)

    def restarted(self):
        """The runner stops and a new one takes its place, not started yet."""
        self.runner = Runner(self.client, self.registry, {"fake": self.backend}, machine="m1", state_dir=self.tmp,
                             clock=self.clock, log=self.logs.append, session_ids=SessionIds(codex_db=self.codex_db))
        self.clock.advance(5)

    def no_answer(self, name, when, error=None):
        """`client.<name>` fails for the calls `when(*a, **kw)` picks; returns what ends that."""
        real = getattr(self.client, name)

        def call(*a, **kw):
            if when(*a, **kw):
                raise error or ClientError("timed out")
            return real(*a, **kw)

        setattr(self.client, name, call)
        return lambda: setattr(self.client, name, real)

    def test_a_session_the_core_did_not_answer_for_at_the_restart_is_looked_up_later(self):
        for name in ("sessions", "events"):
            for error in (ClientError("timed out"), ClientError("502 bad gateway", 502), ValueError("not json")):
                with self.case(name=name, error=str(error)):
                    g, j = self.fresh_codex()
                    self.runner.start()
                    s = self.session(j)
                    self.finish_talk(j)
                    self.restarted()
                    seeding = self.in_seeding()
                    mend = self.no_answer(name, lambda *a, **kw: seeding and (name == "sessions" or
                                                                               kw.get("type") == "session.started"), error)
                    self.runner.start()
                    self.tick(5)
                    self.assertNotIn(s["id"], self.runner._lookups)
                    mend()
                    self.tick(5)
                    self.assertEqual(self.runner._lookups[s["id"]]["since"], T0, self.logs)
                    make_threads(self.codex_db, [{"id": CODEX_ID, "cwd": s["cwd"], "first": "his words"}])
                    self.typed_in(j)
                    self.tick(61)
                    self.assertEqual(self.session(j)["agent_session"], CODEX_ID, self.logs)

    def in_seeding(self):
        """A list that is not empty while the runner reads which sessions to look up."""
        real, inside = self.runner._seed_lookups, []

        def seed():
            inside.append(1)
            try:
                real()
            finally:
                inside.pop()

        self.runner._seed_lookups = seed
        return inside

    def finish_talk(self, j):
        """The talk job is done and its session open, with no id."""
        self.backend.set_status(self.t(j).name, "idle", turn=1)
        self.tick(2)
        self.tick(61)
        self.assertEqual(self.store.get_job(j)["state"], "done", self.logs)
        self.assertIsNone(self.session(j)["agent_session"])

    def test_while_one_job_cannot_be_read_the_others_are_not_read_again(self):
        jobs = [self.fresh_codex()[1] for _ in range(3)]
        self.runner.start()
        self.tick(5)
        self.restarted()
        seeding, bad, asked = self.in_seeding(), jobs[1], []
        mend = self.no_answer("sessions", lambda jid: bool(seeding) and (asked.append(jid) or jid == bad))
        self.runner.start()
        del asked[:]
        for _ in range(3):
            self.tick(5)
        self.assertEqual(asked, [bad] * 3, self.logs)
        self.assertEqual(len([line for line in self.logs if "timed out" in line]), 1, self.logs)
        mend()
        self.tick(5)
        self.assertEqual({lk["job"] for lk in self.runner._lookups.values()}, set(jobs), self.logs)
        self.no_answer("sessions", lambda jid: bool(seeding) and asked.append(jid))
        del asked[:]
        self.tick(5)
        self.assertEqual(asked, [], "not read again once all were")


class TalkReviewFixesTest(TalkCase):
    def by_id(self, g=None, text=WORDS):
        g = g or self.goal()
        return g, self.talk(g, resume={"agent": "claude", "id": CLAUDE_ID, "cwd": self.tmp}, text=text)

    def test_an_agent_in_error_is_left_alone(self):
        g, j = self.by_id()
        self.runner.start()
        t = self.t(j)
        self.backend.set_status(t.name, "error", turn=0)
        self.tick(10)
        self.assertEqual(self.store.get_job(j)["state"], "running", "transient error within grace")
        self.tick(65)
        self.assertEqual(t.sent, [], "no continue, no Roci text")
        self.assertNotIn("question.asked", self.types(j))
        self.assertEqual(self.store.get_job(j)["state"], "lost")
        self.assertNotIn(j, self.runner.held)
        self.assertIn("error", self.store.get_job(j)["progress"])

    def test_a_failed_or_lost_run_jobs_session_is_watched_until_gone(self):
        g, j, s = self.started()
        self.record("job.lost", {"reason": "test"}, job=j)
        self.tick(5)
        self.assertNotIn(j, self.runner.held)
        self.backend.lose(s["terminal_name"])
        self.tick(5)
        self.assertEqual(self.store.get_session(s["id"])["status"], "gone")
        # a lost talk job's session on an open goal is watched until gone too
        gt, jt = self.by_id()
        self.runner.start()
        [st] = self.store.list_sessions(job=jt)
        self.record("job.lost", {"reason": "test"}, job=jt)
        self.tick(5)
        self.assertNotIn(jt, self.runner.held)
        self.backend.lose(st["terminal_name"])
        self.tick(5)
        self.assertEqual(self.store.get_session(st["id"])["status"], "gone")
        # a finished goal's lost job is not watched
        g2, j2, s2 = self.started()
        self.record("job.lost", {"reason": "test"}, job=j2)
        self.record("goal.state", {"state": "dropped", "reason": "t"}, goal=g2)
        self.tick(5)
        self.backend.lose(s2["terminal_name"])
        self.tick(5)
        self.assertNotEqual(self.store.get_session(s2["id"])["status"], "gone")

    def test_resuming_talk_closes_superseded_lost_terminal(self):
        gt, jt = self.by_id()
        self.runner.start()
        [st] = self.store.list_sessions(job=jt)
        self.assertIn(st["terminal_name"], [t.name for t in self.backend.terminals.values()])
        self.record("job.lost", {"reason": "lease"}, job=jt)
        self.tick(5)
        # a replacement talk job resuming the same session closes the lingering lost terminal first
        jt2 = self.record("job.created", {
            "step": "talk", "kind": "talk", "mode": "talk", "worker": "agent",
            "inputs": {"topic": "login", "reason": "message",
                       "resume": {"agent": "claude", "id": st["agent_session"], "cwd": st["cwd"],
                                  "from_session": st["id"], "from_job": jt}}},
            goal=gt).job
        self.tick(5)
        self.assertEqual(self.store.get_job(jt2)["state"], "running")
        names = [t.name for t in self.backend.terminals.values()]
        self.assertNotIn(st["terminal_name"], names, "lost terminal closed before resuming the session")
        self.assertIsNotNone(self.store.get_session(st["id"])["closed"])

    def test_a_talk_start_that_fails_is_tried_on_the_next_two_ticks(self):
        from roci.backends.base import BackendError
        g, j = self.by_id()
        self.backend.fail_next_start = BackendError("hc busy", "timeout")
        self.runner.start()
        self.assertEqual(self.store.get_job(j)["state"], "leased")
        self.tick(2)
        self.assertEqual(self.store.get_job(j)["state"], "running", "the second try started it")
        g2, j2 = self.by_id()
        for _ in range(3):
            self.backend.fail_next_start = BackendError("hc busy", "timeout")
            self.tick(2)
        self.assertEqual(self.store.get_job(j2)["state"], "lost")

    def test_a_talk_resume_that_fails_is_tried_again_before_lost(self):
        from roci.backends.base import BackendError
        g, j = self.by_id()
        self.runner.start()
        self.backend.lose(self.t(j).name)
        self.backend.fail_next_start = BackendError("hc busy", "timeout")
        self.tick(2)
        self.assertEqual(self.store.get_job(j)["state"], "running")
        self.tick(2)
        self.assertIsNotNone(self.t(j), "resumed on the next tick")

    def test_after_a_restart_a_talk_job_at_rest_ends_once_the_grace_passed(self):
        g, j = self.by_id()
        self.runner.start()
        t = self.t(j)
        self.backend.set_status(t.name, "idle", turn=0)
        self.tick(2)
        self.assertEqual(t.sent, [WORDS])
        r2 = Runner(self.client, self.registry, {"fake": self.backend}, machine="m1", state_dir=self.tmp,
                    clock=self.clock, log=self.logs.append, session_ids=SessionIds(codex_db=self.codex_db))
        self.backend.set_status(t.name, "done", turn=1)
        self.clock.advance(2)
        r2.start()
        self.assertEqual(self.store.get_job(j)["state"], "running", "inside the grace after the restart")
        self.clock.advance(61)
        r2.tick()
        self.assertEqual(self.store.get_job(j)["state"], "done")

    def test_an_agent_that_never_reports_a_status_ends_lost_after_10_minutes(self):
        from dataclasses import replace
        g, j = self.by_id()
        real = self.backend.info
        self.backend.info = lambda ref: (replace(real(ref), raw={"turn": 0, "argv": ["claude"]})
                                         if real(ref).labels.get("roci.job") == j else real(ref))
        self.runner.start()
        self.tick(300)
        self.assertEqual(self.store.get_job(j)["state"], "running")
        self.tick(301)
        self.assertEqual(self.store.get_job(j)["state"], "lost")
        self.assertIn("reported no status", self.store.get_job(j)["progress"])

    def test_working_reported_by_hc_counts_as_a_status(self):
        from dataclasses import replace
        g, j = self.by_id()
        real = self.backend.info
        self.backend.info = lambda ref: replace(real(ref), raw={"status": {"state": "working"}, "turn": 0})
        self.runner.start()
        self.tick(300)
        self.tick(400)
        self.assertEqual(self.store.get_job(j)["state"], "running", "working the whole time is a status")

    def test_at_most_two_talk_starts_per_tick_with_a_heartbeat_between(self):
        jobs = [self.by_id(text=None)[1] for _ in range(3)]
        beats = []
        real = self.client.heartbeat
        self.client.heartbeat = lambda **kw: beats.append(kw) or real(**kw)
        self.runner.start()
        self.assertEqual([self.t(j) is not None for j in jobs], [True, True, False])
        self.assertGreaterEqual(len(beats), 1)
        self.tick(1)
        self.assertIsNotNone(self.t(jobs[2]))


class SessionIdsTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = tempfile.mkdtemp(prefix="roci-codex-")
        self.db = os.path.join(self.dir, "state_5.sqlite")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))

    def m(self, first="go"):
        return codex_matches(self.db, cwd="/w", since=since_ms(T0), first_message=first)

    def test_cases(self):
        self.assertEqual(self.m(), [], "no file")
        make_threads(self.db, [
            {"id": "one", "cwd": "/w", "first": "go"},
            {"id": "archived", "cwd": "/w", "first": "go", "archived": 1},
            {"id": "sub", "cwd": "/w", "first": "go", "source": '{"subagent": 1}'},
            {"id": "old", "cwd": "/w", "first": "go", "created_at_ms": ms(T0) - 6000},
            {"id": "slack", "cwd": "/w", "first": "other", "created_at_ms": ms(T0) - 4000},
            {"id": "elsewhere", "cwd": "/x", "first": "go"}])
        self.assertEqual(self.m(), ["one"])
        self.assertEqual(self.m("nothing"), [])
        self.assertEqual(sorted(self.m("")), ["one", "slack"], "no first message: folder and time")
        self.assertEqual(pick(["one"], ()), "one")
        self.assertIsNone(pick([], ()))
        self.assertIsNone(pick(["a", "b"], ()))
        self.assertIsNone(pick(["a"], {"a"}))
        self.assertEqual(pick(["a", "b"], {"a"}), "b")

    def test_the_file_is_opened_read_only(self):
        make_threads(self.db, [{"id": "one", "cwd": "/w", "first": "go"}])
        before = os.path.getmtime(self.db)
        SessionIds(codex_db=self.db).find(type("A", (), {"name": "codex", "session": "lookup", "program": "codex"})(),
                                          cwd="/w", started=T0, first_message="go")
        self.assertEqual(os.path.getmtime(self.db), before)

    def test_fold_refuses_an_empty_id_or_a_closed_session(self):
        from roci.model import Event
        from roci.store import Store
        st = Store.open(":memory:")
        self.addCleanup(st.close)
        g = st.record(Event("goal.created", {"kind": "k", "title": "t", "inputs": {}, "links": {}},
                            source="test")).goal
        j = st.record(Event("job.created", {"step": "s", "worker": "w"}, source="test", goal=g)).job
        s = st.record(Event("session.started", {"job": j, "attempt": 1}, source="test", job=j)).body["session"]
        self.assertTrue(st.record(Event("session.agent_session", {"session": s, "agent_session": ""},
                                        source="test")).rejected)
        ok = st.record(Event("session.agent_session", {"session": s, "agent_session": "abc-123"}, source="test"))
        self.assertFalse(ok.rejected)
        self.assertEqual(st.get_session(s)["agent_session"], "abc-123")
        st.record(Event("session.closed", {"session": s, "reason": "x"}, source="test"))
        self.assertTrue(st.record(Event("session.agent_session", {"session": s, "agent_session": "zzz-999"},
                                        source="test")).rejected)


if __name__ == "__main__":
    unittest.main()
