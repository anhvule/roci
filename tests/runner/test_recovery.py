"""Every row of the recovery table (CONTRACTS § 11): the pure decision, then each row driven
through the runner on the fake backend."""

import unittest

from roci.backends.base import BackendError, SessionSpec
from roci.backends.hc import HcBackend
from roci.runner import recovery
from roci.runner.client import ClientError
from roci.runner.recovery import Memory, Observation, decide

from ..backends._fakehc import FakeHc
from ._util import RunnerCase

NOW = "2026-11-22T10:00:00Z"
RUNNING = {"id": "J-1", "state": "running"}
SESSION = {"id": "S-1", "terminal_address": "t1"}
LATE = "2026-11-22T10:20:00Z"     # NOW + IDLE_GRACE_S
LATER = "2026-11-22T10:30:00Z"


def d(obs, mem=None, job=RUNNING, now=NOW, **kw):
    kw.setdefault("resumable", True)
    return decide(job, SESSION, obs, mem or Memory(), now, **kw)


class DecideTest(unittest.TestCase):
    def kinds(self, actions):
        return [a.kind for a in actions]

    def test_a_just_started_agent_gets_grace_before_any_resume(self):
        later = "2026-11-22T10:00:59Z"
        acts, m = d(Observation(True, True, False, "working", 0, "t1"), Memory(start_since=NOW), now=later)
        self.assertEqual(acts, [], "alive, no agent yet: still starting, not a kept shell")
        acts, m = d(Observation(True, True, True, "working", 0, "t1"), m, now=later)
        self.assertIsNone(m.start_since, "the agent showed itself: grace over")
        acts, m = d(Observation(True, True, False, "idle", 0, "t1"), Memory(start_since=NOW),
                    now="2026-11-22T10:01:01Z")
        self.assertEqual(self.kinds(acts), ["in_place"], "no agent after the grace: a kept shell")
        acts, m = d(Observation(False), Memory(start_since=NOW), now=later)
        self.assertEqual(self.kinds(acts), ["new_terminal"], "a lost terminal needs no grace")

    def test_a_plain_program_running_is_never_resumed(self):
        acts, _ = d(Observation(True, True, False, "working", 0, "t1"), agentless=True, resumable=False)
        self.assertEqual(acts, [])
        acts, _ = d(Observation(False), agentless=True, resumable=False)
        self.assertEqual(self.kinds(acts), ["new_terminal"])

    def test_working_same_address_does_nothing(self):
        acts, _ = d(Observation(True, True, True, "working", 3, "t1"))
        self.assertEqual(acts, [])

    def test_working_new_address_reattaches(self):
        acts, _ = d(Observation(True, True, True, "working", 3, "t9"))
        self.assertEqual(self.kinds(acts), ["reattach"])
        self.assertEqual(acts[0].address, "t9")

    def test_idle_nudge_once_then_manager(self):
        acts, m = d(Observation(True, True, True, "idle", 1, "t1"))
        self.assertEqual(self.kinds(acts), ["nudge"])
        acts, m = d(Observation(True, True, True, "idle", 1, "t1"), m)
        self.assertEqual(acts, [], "same turn: no second nudge")
        acts, m = d(Observation(True, True, True, "idle", 2, "t1"), m)
        self.assertEqual(acts, [], "at rest again: maybe waiting on its own background work")
        acts, m = d(Observation(True, True, True, "idle", 2, "t1"), m, now=LATE)
        self.assertEqual(self.kinds(acts), ["manager"])
        acts, m = d(Observation(True, True, True, "idle", 3, "t1"), m, now=LATER)
        self.assertEqual(acts, [], "the manager is asked once")

    def test_idle_grace_restarts_when_the_agent_moves(self):
        acts, m = d(Observation(True, True, True, "idle", 1, "t1"))
        acts, m = d(Observation(True, True, True, "idle", 2, "t1"), m)
        acts, m = d(Observation(True, True, True, "working", 2, "t1"), m, now="2026-11-22T10:15:00Z")
        acts, m = d(Observation(True, True, True, "done", 3, "t1"), m, now="2026-11-22T10:19:00Z")
        acts, m = d(Observation(True, True, True, "done", 3, "t1"), m, now=LATE)
        self.assertEqual(acts, [], "the background build woke it: the grace counts from its new rest")
        acts, m = d(Observation(True, True, True, "done", 3, "t1"), m, now="2026-11-22T10:39:00Z")
        self.assertEqual(self.kinds(acts), ["manager"])

    def test_working_again_after_the_manager_withdraws_and_frees_the_nudge(self):
        acts, m = d(Observation(True, True, True, "idle", 1, "t1"))
        acts, m = d(Observation(True, True, True, "idle", 2, "t1"), m)
        acts, m = d(Observation(True, True, True, "idle", 2, "t1"), m, now=LATE)
        self.assertEqual(self.kinds(acts), ["manager"])
        acts, m = d(Observation(True, True, True, "working", 2, "t1"), m, now=LATER)
        self.assertEqual(self.kinds(acts), ["withdraw_idle"])
        acts, m = d(Observation(True, True, True, "working", 3, "t1"), m, now=LATER)
        self.assertEqual(acts, [], "withdrawn once")
        acts, m = d(Observation(True, True, True, "idle", 4, "t1"), m, now=LATER)
        self.assertEqual(self.kinds(acts), ["nudge"], "a later stop starts over with the nudge")

    def test_idle_without_new_turn_or_with_pending_input_or_waiting(self):
        self.assertEqual(d(Observation(True, True, True, "idle", 0, "t1"))[0], [])
        self.assertEqual(d(Observation(True, True, True, "idle", 2, "t1"), pending_input=True)[0], [])
        self.assertEqual(d(Observation(True, True, True, "idle", 2, "t1"),
                           job={"id": "J-1", "state": "waiting"})[0], [])
        self.assertEqual(d(Observation(True, True, True, "idle", 2, "t1"), Memory(input_turn=2))[0], [])

    def test_error_waits_two_minutes_two_tries_then_manager(self):
        obs = Observation(True, True, True, "error", 1, "t1")
        acts, m = d(obs, now="2026-11-22T10:00:00Z")
        self.assertEqual(acts, [])
        acts, m = d(obs, m, now="2026-11-22T10:01:59Z")
        self.assertEqual(acts, [])
        acts, m = d(obs, m, now="2026-11-22T10:02:00Z")
        self.assertEqual(self.kinds(acts), ["continue"])
        acts, m = d(obs, m, now="2026-11-22T10:03:00Z")
        self.assertEqual(acts, [])
        acts, m = d(obs, m, now="2026-11-22T10:04:00Z")
        self.assertEqual(self.kinds(acts), ["continue"])
        acts, m = d(obs, m, now="2026-11-22T10:06:00Z")
        self.assertEqual(self.kinds(acts), ["manager"])

    def test_a_working_blip_or_a_resume_does_not_reset_error_tries(self):
        err = Observation(True, True, True, "error", 1, "t1")
        work = Observation(True, True, True, "working", 1, "t1")
        acts, m = d(err, now="2026-11-22T10:00:00Z")
        acts, m = d(err, m, now="2026-11-22T10:02:00Z")
        self.assertEqual(self.kinds(acts), ["continue"])
        acts, m = d(work, m, now="2026-11-22T10:02:10Z")
        acts, m = d(err, m, now="2026-11-22T10:02:20Z")
        acts, m = d(err, m, now="2026-11-22T10:04:20Z")
        self.assertEqual(self.kinds(acts), ["continue"])
        m = recovery.after_resume(m, new_terminal=False, fresh=False, turn=1,
                                  now="2026-11-22T10:04:30Z")
        acts, m = d(work, m, now="2026-11-22T10:04:40Z")
        acts, m = d(err, m, now="2026-11-22T10:05:00Z")
        acts, m = d(err, m, now="2026-11-22T10:07:00Z")
        self.assertEqual(self.kinds(acts), ["manager"], "two continue tries per attempt")

    def test_nudge_counts_turns_since_the_last_typed_input(self):
        acts, m = d(Observation(True, True, True, "idle", 5, "t1"), Memory(start_turn=0, input_turn=4))
        self.assertEqual(self.kinds(acts), ["nudge"], "the reply to input typed at rest turn 4 ended")
        acts, _ = d(Observation(True, True, True, "idle", 4, "t1"), Memory(start_turn=0, input_turn=4))
        self.assertEqual(acts, [])

    def test_blocked_asks_once_per_episode_even_within_one_turn(self):
        acts, m = d(Observation(True, True, True, "blocked", 4, "t1"))
        self.assertEqual(self.kinds(acts), ["ask_blocked"])
        self.assertEqual(acts[0].seq, 1)
        acts, m = d(Observation(True, True, True, "blocked", 4, "t1"), m)
        self.assertEqual(acts, [])
        acts, m = d(Observation(True, True, True, "working", 4, "t1"), m)
        acts, m = d(Observation(True, True, True, "blocked", 4, "t1"), m)
        self.assertEqual(self.kinds(acts), ["ask_blocked"], "a second block in the same turn")
        self.assertEqual(acts[0].seq, 2)

    def test_done_with_an_agent_is_at_rest_kept_shell_is_not(self):
        acts, m = d(Observation(True, True, True, "done", 1, "t1"))
        self.assertEqual(self.kinds(acts), ["nudge"])
        acts, _ = d(Observation(True, True, False, "done", 1, "t1"))
        self.assertEqual(self.kinds(acts), ["in_place"])
        self.assertTrue(recovery.at_rest("done", True))
        self.assertFalse(recovery.at_rest("done", False))
        self.assertFalse(recovery.at_rest("working", True))

    def test_kept_shell_resumes_in_place(self):
        acts, _ = d(Observation(True, True, False, "done", 2, "t1"))
        self.assertEqual(self.kinds(acts), ["in_place"])
        self.assertFalse(acts[0].fresh)

    def test_no_terminal_new_terminal(self):
        acts, _ = d(Observation(False))
        self.assertEqual(self.kinds(acts), ["new_terminal"])
        self.assertFalse(acts[0].fresh)
        acts, _ = d(Observation(True, False, False, "done"))
        self.assertEqual(self.kinds(acts), ["new_terminal"])

    def test_cannot_resume_goes_fresh(self):
        self.assertTrue(d(Observation(False), resumable=False)[0][0].fresh)
        m = recovery.after_resume(Memory(), new_terminal=True, fresh=False, now=NOW)
        acts, m = d(Observation(True, True, False, "done"), m, now="2026-11-22T10:01:00Z")
        self.assertTrue(m.resume_failed)
        self.assertEqual(self.kinds(acts), ["in_place"])
        self.assertTrue(acts[0].fresh)

    def test_a_resume_gets_time_to_report(self):
        m = recovery.after_resume(Memory(), new_terminal=False, fresh=False, turn=4, now=NOW)
        no_status = Observation(True, True, False, "done", 4, "t1")
        for t in ("2026-11-22T10:00:00Z", "2026-11-22T10:00:01Z", "2026-11-22T10:00:59Z"):
            acts, m = d(no_status, m, now=t)
            self.assertEqual(acts, [], t)
            self.assertTrue(m.resume_pending)
        acts, m = d(Observation(True, True, True, "working", 4, "t1"), m, now="2026-11-22T10:00:59Z")
        self.assertEqual(acts, [])
        self.assertFalse(m.resume_pending or m.resume_failed)

    def test_a_fresh_resume_also_gets_time(self):
        m = recovery.after_resume(Memory(), new_terminal=False, fresh=True, now=NOW)
        acts, m = d(Observation(True, True, False, "done"), m, now="2026-11-22T10:00:10Z")
        self.assertEqual(acts, [])
        acts, m = d(Observation(True, True, False, "done"), m, now="2026-11-22T10:01:00Z")
        self.assertEqual(self.kinds(acts), ["in_place"])
        self.assertTrue(acts[0].fresh)

    def test_terminal_gone_during_the_wait_fails_at_once(self):
        m = recovery.after_resume(Memory(), new_terminal=True, fresh=False, now=NOW)
        acts, m = d(Observation(False), m, now="2026-11-22T10:00:05Z")
        self.assertTrue(m.resume_failed)
        self.assertEqual(self.kinds(acts), ["new_terminal"])
        self.assertTrue(acts[0].fresh)

    def test_workdir_gone_is_lost(self):
        acts, _ = d(Observation(True, True, True, "working", workdir_ok=False))
        self.assertEqual(self.kinds(acts), ["lost"])
        self.assertEqual(acts[0].reason, "workdir")

    def test_three_resumes_then_manager(self):
        acts, _ = d(Observation(False), Memory(resumes=3))
        self.assertEqual(self.kinds(acts), ["manager"])

    def test_only_jobs_that_should_have_a_session(self):
        for state in ("ready", "leased", "done", "failed", "lost", "cancelled", "cleaned"):
            self.assertEqual(d(Observation(False), job={"id": "J-1", "state": state})[0], [])


class RunnerRecoveryTest(RunnerCase):
    def manager_turns(self):
        return [c for c in self.store.commands(type="AgentTurn")]

    def test_reattach_when_address_changed(self):
        g, j, s = self.started()
        self.backend.move(s["terminal_name"], "t99")
        self.tick(5)
        self.assertIn("session.reattached", self.types(j))
        self.assertEqual(self.store.get_session(s["id"])["terminal_address"], "t99")

    def test_idle_without_result_resume_text_once_then_manager(self):
        g, j, s = self.started()
        self.backend.set_status(s["terminal_name"], "idle", turn=1)
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["Continue ticket X-1."])
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["Continue ticket X-1."], "never twice for one turn")
        self.backend.set_status(s["terminal_name"], "idle", turn=2)
        self.tick(5)
        self.assertEqual(self.manager_turns(), [], "may be waiting on a background build")
        self.tick(recovery.IDLE_GRACE_S)
        self.assertEqual(len(self.term(s).sent), 1)
        turns = self.manager_turns()
        self.assertEqual(len(turns), 1)
        self.assertEqual(turns[0]["body"]["agent"], "manager")
        self.assertEqual(turns[0]["goal"], g)

    def test_stuck_question_withdrawn_when_the_agent_works_again(self):
        def missing(**kw):
            raise ClientError("POST /v1/runner/manager: 404 no route", 404)
        self.client.request_manager = missing
        g, j, s = self.started()
        self.backend.set_status(s["terminal_name"], "idle", turn=1)
        self.tick(5)
        self.backend.set_status(s["terminal_name"], "idle", turn=2)
        self.tick(5)
        self.tick(recovery.IDLE_GRACE_S)
        q = self.store.list_questions(job=j)[0]
        self.assertEqual(q["state"], "open")
        self.assertEqual(self.store.get_job(j)["state"], "waiting")
        self.backend.set_status(s["terminal_name"], "working", turn=2)   # its background build finished
        self.tick(5)
        self.assertEqual(self.store.get_question(q["id"])["state"], "withdrawn")
        self.assertEqual(self.store.get_job(j)["state"], "running")

    def test_error_continue_twice_then_manager(self):
        g, j, s = self.started()
        self.backend.set_status(s["terminal_name"], "error", turn=1)
        self.tick(5)
        self.tick(60)
        self.assertEqual(self.term(s).sent, [])
        self.tick(60)
        self.assertEqual(self.term(s).sent, ["continue"])
        self.backend.set_status(s["terminal_name"], "error", turn=2)
        self.tick(121)
        self.assertEqual(self.term(s).sent, ["continue", "continue"])
        self.backend.set_status(s["terminal_name"], "error", turn=3)
        self.tick(121)
        self.assertEqual(len(self.term(s).sent), 2)
        self.assertEqual(len(self.manager_turns()), 1)

    def test_blocked_asks_the_owner_with_the_screen_never_forces(self):
        g, j, s = self.started()
        self.backend.set_status(s["terminal_name"], "blocked", turn=1,
                                screen="Allow Bash(rm -rf build)? tok-J-1 1. Yes 2. No")
        self.tick(5)
        qs = self.store.list_questions(job=j)
        self.assertEqual(len(qs), 1)
        q = qs[0]
        self.assertIn("Allow Bash", q["text"])
        self.assertNotIn("tok-J-1", q["text"], "the job token is scrubbed from the screen")
        self.assertIn("approval", q["tags"])
        self.assertEqual(q["asked_of"], "you")
        self.assertEqual(self.store.get_job(j)["state"], "waiting")
        self.assertFalse([c for c in self.backend.calls if c[0] == "send"])
        self.tick(5)
        self.assertEqual(len(self.store.list_questions(job=j)), 1)
        self.record("you.tapped", {"ref": q["id"], "option": "done", "via": "telegram"})
        self.backend.set_status(s["terminal_name"], "working", turn=2)
        self.tick(5)
        self.assertEqual(self.store.get_job(j)["state"], "running")
        self.assertEqual(self.term(s).sent, [], "a blocked-session answer is not typed")

    def test_saved_working_session_routes_unreported_codex_trust_prompt(self):
        _, j, s = self.started()
        self.assertEqual((s["status"], s["turn"]), ("working", 0))
        hc = FakeHc(self.tmp)
        self.runner.backends[s["backend"]] = HcBackend(self.machine, hc_bin=hc.path, log=self.logs.append)
        raw = {"address": s["terminal_address"], "labels": s["labels"], "state": "live",
               "turn": 0, "foreground": {"name": "codex"}, "status": None}
        hc.rule(["get"], raw, once=True)
        hc.rule(["get"], raw, once=True)
        hc.rule(["read"], out="Trust this folder?\n  > 1. Trust and continue\n    2. Open restricted")
        self.runner.mem.clear()
        self.runner.tend(j)
        questions = self.store.list_questions(job=j)
        self.assertEqual(len(questions), 1, self.logs)
        q = questions[0]
        self.assertEqual(q["asked_of"], "you")
        self.assertIn("Trust this folder?", q["text"])
        self.assertEqual(self.store.get_job(j)["state"], "waiting")

        self.runner.mem.clear()
        self.runner.tend(j)
        self.assertEqual(len(self.store.list_questions(job=j)), 1)

        self.record("you.tapped", {"ref": q["id"], "option": "done", "via": "telegram"})
        hc.rule(["get"], {**raw, "status": {"app": "codex", "state": "working"}}, once=True)
        self.runner.tend(j)
        self.assertEqual(self.store.get_job(j)["state"], "running")
        self.assertEqual(self.store.session_for_job(j)["status"], "working")
        self.assertTrue(all(c[0] in ("get", "read") for c in hc.calls()))

    def test_second_block_in_the_same_turn_asks_again(self):
        g, j, s = self.started()
        self.backend.set_status(s["terminal_name"], "blocked", turn=1, screen="Allow A?")
        self.tick(5)
        q1 = self.store.list_questions(job=j)[0]
        self.record("you.tapped", {"ref": q1["id"], "option": "done", "via": "telegram"})
        self.backend.set_status(s["terminal_name"], "working", turn=1)
        self.tick(5)
        self.backend.set_status(s["terminal_name"], "blocked", turn=1, screen="Allow B?")
        self.tick(5)
        qs = self.store.list_questions(job=j)
        self.assertEqual(len(qs), 2, self.logs)
        self.assertIn("Allow B", qs[-1]["text"])
        self.assertEqual(self.store.get_job(j)["state"], "waiting")

    def test_restart_while_blocked_does_not_ask_twice(self):
        g, j, s = self.started()
        self.backend.set_status(s["terminal_name"], "blocked", turn=1, screen="Allow A?")
        self.tick(5)
        self.runner.mem.clear()
        self.tick(5)
        self.assertEqual(len(self.store.list_questions(job=j)), 1)

    def test_nudge_on_done_and_a_failed_nudge_is_not_counted(self):
        g, j, s = self.started()
        info = self.backend.info

        def racing_info(ref):
            got = info(ref)
            self.term(s).status = "working"
            return got
        self.backend.set_status(s["terminal_name"], "done", turn=1)
        self.backend.info = racing_info
        self.tick(5)
        self.backend.info = info
        self.assertEqual(self.term(s).sent, [], "turned busy before the send: nothing typed")
        self.backend.set_status(s["terminal_name"], "done", turn=2)
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["Continue ticket X-1."], "the nudge comes once it can")
        self.assertEqual(self.manager_turns(), [])

    def test_kept_shell_resumes_in_place(self):
        g, j, s = self.started()
        self.backend.kill_agent(s["terminal_name"])
        self.tick(5)
        call = [c for c in self.backend.calls if c[0] == "send_line"][-1]
        self.assertEqual(call[2], ["claude", "--model", "test-model", "--resume", s["agent_session"],
                                   "Continue ticket X-1."])
        self.assertEqual(self.term(s).env["ROCI_TOKEN"], "tok-J-1")
        ev = self.store.events(job=j, type="session.resumed")[-1]
        self.assertEqual(ev.body["how"], "in_place")
        self.assertEqual(self.store.get_job(j)["attempt"], 1, "a resume keeps the attempt")

    def test_no_terminal_new_terminal_same_labels(self):
        g, j, s = self.started()
        old = self.term(s)
        self.backend.lose(s["terminal_name"])
        self.tick(5)
        new = self.backend.find(s["terminal_name"])
        self.assertIsNotNone(new)
        self.assertNotEqual(new.address, old.address)
        ev = self.store.events(job=j, type="session.resumed")[-1]
        self.assertEqual(new.labels, {**old.labels, "roci.resumed": ev.key,
                                      "roci.agent_session": s["agent_session"]})
        self.assertEqual(new.space, old.space)
        self.assertTrue(new.keep)
        self.assertEqual(new.argv, ["claude", "--model", "test-model", "--resume", s["agent_session"]])
        self.assertEqual(new.first_message, "Continue ticket X-1.")
        ev = self.store.events(job=j, type="session.resumed")[-1]
        self.assertEqual(ev.body["how"], "new_terminal")
        row = self.store.get_session(s["id"])
        self.assertEqual(row["terminal_address"], new.address)
        self.assertEqual(self.store.get_job(j)["attempt"], 1)

    def test_session_that_cannot_be_resumed_goes_fresh(self):
        g, j, s = self.started()
        self.backend.resume_fails = True
        self.backend.lose(s["terminal_name"])
        self.tick(5)
        self.tick(5)
        self.assertEqual(len(self.store.events(job=j, type="session.resumed")), 1, "still waiting")
        self.tick(61)
        hows = [e.body["how"] for e in self.store.events(job=j, type="session.resumed")]
        self.assertEqual(hows, ["new_terminal", "fresh"])
        call = [c for c in self.backend.calls if c[0] == "send_line"][-1]
        self.assertIn("--session-id", call[2])
        self.assertNotIn("--resume", call[2])
        new_id = self.store.get_session(s["id"])["agent_session"]
        self.assertNotEqual(new_id, s["agent_session"])
        self.assertEqual(call[2][-1], "Continue ticket X-1.")

    def test_a_slow_agent_after_resume_is_not_resumed_again(self):
        g, j, s = self.started()
        self.backend.late_agent = True
        self.backend.kill_agent(s["terminal_name"])
        self.tick(5)
        for sec in (0, 1, 1, 20, 30):
            self.tick(sec)
        self.assertEqual(len([c for c in self.backend.calls if c[0] == "send_line"]), 1)
        self.assertEqual(self.term(s).sent, [], "nothing typed into the resumed agent")
        self.backend.report(s["terminal_name"], "working")
        self.tick(5)
        self.tick(120)
        self.assertEqual(len(self.store.events(job=j, type="session.resumed")), 1)

    def test_an_agent_that_never_reports_is_resumed_fresh(self):
        g, j, s = self.started()
        self.backend.late_agent = True
        self.backend.kill_agent(s["terminal_name"])
        self.tick(5)
        self.tick(30)
        self.tick(31)
        hows = [e.body["how"] for e in self.store.events(job=j, type="session.resumed")]
        self.assertEqual(hows, ["in_place", "fresh"])

    def test_codex_lost_restarts_fresh(self):
        g, j, s = self.started(worker="codexy")
        self.backend.lose(s["terminal_name"])
        self.tick(5)
        new = self.backend.find(s["terminal_name"])
        self.assertEqual(new.argv, ["codex", "--no-daemon", "-m", "test"])
        self.assertEqual(new.first_message, "Continue X-1.")
        self.assertEqual(self.store.events(job=j, type="session.resumed")[-1].body["how"], "fresh")

    def test_workdir_gone_job_lost(self):
        g, j, s = self.started()
        self.gone_dirs.add(s["run_dir"])
        self.tick(5)
        job = self.store.get_job(j)
        self.assertEqual(job["state"], "lost")
        self.assertEqual(self.store.events(job=j, type="job.lost")[-1].body["reason"], "workdir")

    def test_three_resumes_per_attempt_then_manager(self):
        g, j, s = self.started()
        for _ in range(3):
            self.backend.lose(s["terminal_name"])
            self.tick(5)
        self.assertEqual(len(self.store.events(job=j, type="session.resumed")), 3)
        self.backend.lose(s["terminal_name"])
        self.tick(5)
        self.assertEqual(len(self.store.events(job=j, type="session.resumed")), 3)
        self.assertEqual(len(self.manager_turns()), 1)

    def test_resume_count_survives_a_runner_restart(self):
        g, j, s = self.started()
        for _ in range(3):
            self.backend.lose(s["terminal_name"])
            self.tick(5)
        self.runner.mem.clear()
        self.backend.lose(s["terminal_name"])
        self.tick(5)
        self.assertEqual(len(self.store.events(job=j, type="session.resumed")), 3)

    def test_runner_restart_while_the_agent_is_at_rest_nudges(self):
        g, j, s = self.started()
        self.backend.set_status(s["terminal_name"], "working", turn=4)
        self.tick(5)
        self.runner.mem.clear()                                       # the runner restarts
        self.backend.set_status(s["terminal_name"], "done", turn=4)
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["Continue ticket X-1."], "the current turn counts as new")
        self.tick(5)
        self.assertEqual(len(self.term(s).sent), 1)
        self.backend.set_status(s["terminal_name"], "done", turn=5)
        self.tick(5)
        self.tick(recovery.IDLE_GRACE_S)
        self.assertEqual(len(self.term(s).sent), 1)
        self.assertEqual(len(self.manager_turns()), 1)

    def test_answer_typed_then_agent_stops_nudged_once_then_manager(self):
        g, j, s = self.started()
        q = self.record("question.asked", {"text": "Which API?", "options": [
            {"id": "A", "label": "v1"}]}, job=j, actor="worker:agent").question
        self.record("question.routed", {"to": "you"}, question=q)
        self.backend.set_status(s["terminal_name"], "idle", turn=1)   # waits for the answer
        self.tick(5)
        self.assertEqual(self.term(s).sent, [])
        self.record("you.tapped", {"ref": q, "option": "A", "via": "telegram"})
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["Owner chose A: v1"])
        self.backend.set_status(s["terminal_name"], "idle", turn=2)   # replied and stopped
        self.tick(5)
        self.assertEqual(self.term(s).sent, ["Owner chose A: v1", "Continue ticket X-1."])
        self.assertEqual(self.manager_turns(), [])
        self.backend.set_status(s["terminal_name"], "idle", turn=3)   # stopped again
        self.tick(5)
        self.tick(recovery.IDLE_GRACE_S)
        self.assertEqual(len(self.term(s).sent), 2)
        self.assertEqual(len(self.manager_turns()), 1)

    def test_block_count_goes_on_after_a_restart(self):
        g, j, s = self.started()
        self.backend.set_status(s["terminal_name"], "blocked", turn=1, screen="Allow A?")
        self.tick(5)
        q1 = self.store.list_questions(job=j)[0]
        self.record("you.tapped", {"ref": q1["id"], "option": "done", "via": "telegram"})
        self.backend.set_status(s["terminal_name"], "working", turn=1)
        self.tick(5)
        self.runner.mem.clear()
        self.backend.set_status(s["terminal_name"], "blocked", turn=1, screen="Allow B?")
        self.tick(5)
        qs = self.store.list_questions(job=j)
        self.assertEqual(len(qs), 2, self.logs)
        keys = [e.key for e in self.store.events(job=j, type="question.asked")]
        self.assertEqual(keys, [f"{j}:a1:blocked:1", f"{j}:a1:blocked:2"])

    def test_same_block_across_a_restart_is_not_asked_again(self):
        g, j, s = self.started()
        self.backend.set_status(s["terminal_name"], "blocked", turn=1, screen="Allow A?")
        self.tick(5)
        self.runner.mem.clear()
        self.tick(5)
        self.tick(5)
        self.assertEqual(len(self.store.list_questions(job=j)), 1, self.logs)

    def test_error_tries_go_on_after_a_restart(self):
        g, j, s = self.started()
        self.backend.set_status(s["terminal_name"], "error", turn=1)
        self.tick(5)
        self.tick(121)
        self.backend.set_status(s["terminal_name"], "error", turn=2)
        self.tick(121)
        self.assertEqual(self.term(s).sent, ["continue", "continue"])
        self.runner.mem.clear()
        self.backend.set_status(s["terminal_name"], "error", turn=3)
        self.tick(5)
        self.tick(121)
        self.tick(121)
        self.assertEqual(len(self.term(s).sent), 2, "two tries per attempt, not per runner")
        self.assertEqual(len(self.manager_turns()), 1)

    def test_reused_address_finds_the_terminal_by_name(self):
        g, j, s = self.started()
        self.backend.move(s["terminal_name"], "t9")             # hc renumbered: ours is t9 now,
        self.backend.start(SessionSpec(name="g9-other-j9", cwd=self.tmp, argv=["x"],
                                       first_message="", labels={"roci.job": "J-9"},
                                       space=None, tab=None, keep=True))
        self.backend.move("g9-other-j9", s["terminal_address"])  # and another job got our old one
        self.tick(5)
        self.assertEqual(self.store.events(job=j, type="session.resumed"), [])
        self.assertEqual(self.store.get_session(s["id"])["terminal_address"], "t9")
        self.record("job.cancelled", {"reason": "stop"}, job=j)
        self.tick(5)
        self.assertIsNotNone(self.backend.find("g9-other-j9"), "closing never reaches the other job")

    def test_failed_resume_start_counts_and_is_logged(self):
        g, j, s = self.started()
        self.backend.lose(s["terminal_name"])
        self.backend.fail_next_start = BackendError("boom")
        self.tick(5)
        self.assertTrue(any("resume" in m and "boom" in m for m in self.logs))
        self.tick(5)
        hows = [e.body["how"] for e in self.store.events(job=j, type="session.resumed")]
        self.assertEqual(hows, ["fresh"])



class StartGraceRunnerTest(RunnerCase):
    def test_no_resume_into_a_just_started_session(self):
        g = self.goal()
        j = self.job(g, worker="plain")                  # host none: never reports an agent
        self.runner.start()
        s = self.store.session_for_job(j)
        t = self.term(s)
        t.agent = False
        for _ in range(3):
            self.tick(1)
        self.tick(120)
        self.assertEqual(self.store.events(job=j, type="session.resumed"), [])
        self.backend.late_agent = True                   # a claude agent slow to show itself
        g2, j2, s2 = self.started()
        self.tick(1)
        self.tick(30)
        self.assertEqual(self.store.events(job=j2, type="session.resumed"), [], "within the grace")
        self.term(s2).agent, self.term(s2).status = True, "working"
        self.tick(1)
        self.assertEqual(self.store.events(job=j2, type="session.resumed"), [])

if __name__ == "__main__":
    unittest.main()
