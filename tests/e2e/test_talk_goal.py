"""End to end on the fake backend, "prompt any goal" with delivery: a delivered build whose terminal is
gone gets a keep talk job (the core's keep pass) that the runner starts as a promptless resume by id
in the goal's own space; the owner's `roci msg G-n` and a Telegram reply wait on that talk job and are
typed only once the agent is at rest; the talk job then ends `done` and its session stays watched. A
kept shell with his words waiting is closed, the core rehomes them to a new talk job, and they are
delivered there. The goal's workflow step never moves."""

import unittest

from roci import ids
from roci.model import Event
from roci.runner.runner import KEPT_SHELL_S

from ._world import World

PR = "https://github.com/example-org/app/pull/7"


class TalkGoalE2E(unittest.TestCase):
    def setUp(self):
        self.w = World(self)

    def talks(self, goal):
        return [j for j in self.w.store.list_jobs(goal=goal) if j["mode"] == "talk"]

    def delivered_and_gone(self):
        w = self.w
        goal = w.hand_over(w.ticket)
        job = w.started(goal, "build", w.build_worker)["id"]
        w.session_cli(job, "result", "--ok", "--summary", "Built it; draft PR open.", "--output", f"PR={PR}")
        w.until(lambda: (w.store.get_goal(goal) or {}).get("step") == "review", "the review step")
        session = w.store.list_sessions(job=job)[-1]
        w.backend.lose(w.terminal(job).name)
        return goal, job, session

    def test_message_to_a_goal_whose_terminal_is_gone_is_delivered_at_rest(self):
        w = self.w
        goal, job, session = self.delivered_and_gone()
        step = w.store.get_goal(goal)["step"]

        # the keep pass: one talk job, started by the runner with no first message, in the goal's space
        keep = w.until(lambda: next((j for j in self.talks(goal) if w.terminal(j["id"])), None),
                       "the keep talk job's terminal")
        self.assertEqual(keep["inputs"]["reason"], "keep")
        t = w.terminal(keep["id"])
        self.assertEqual(t.first_message, "", "nothing typed at the start")
        self.assertEqual(t.labels["herdr.space"], "roci-builds")
        if session.get("agent_session"):
            self.assertEqual(t.argv[-2:], ["--resume", session["agent_session"]])
        self.assertEqual(t.sent, [])

        # his words while it boots: queued on the active talk job, not typed
        rc, out, err = w.cli({}, "msg", goal, "check CI please")
        self.assertEqual(rc, 0, err)
        self.assertEqual(len(self.talks(goal)), 1, out)
        w.store.record(Event("you.said", {"text": "and rebase", "via": "telegram", "reply_to": job},
                             source="telegram", actor="pat"))
        w.daemon.loop.wake()
        w.until(lambda: len(w.store.inbox(keep["id"])) == 2, "the reply queued on the talk job")
        for _ in range(3):
            w.runner.tick()
        self.assertEqual(t.sent, [], "half-booted: nothing typed")

        # at rest: typed one at a time, each at rest
        w.backend.set_status(t.name, "idle", turn=0)
        w.until(lambda: t.sent == ["Pat (via Roci): check CI please"], "his first words typed")
        w.backend.set_status(t.name, "done", turn=1)
        w.until(lambda: t.sent == ["Pat (via Roci): check CI please", "Pat (via Roci): and rebase"],
                "his second words typed")
        w.backend.set_status(t.name, "done", turn=2)
        w.until(lambda: w.store.get_job(keep["id"])["state"] == "done", "the talk job done")
        self.assertEqual(w.store.get_job(keep["id"])["result"]["summary"], "talk turn delivered")
        self.assertIsNotNone(w.terminal(keep["id"]), "its session stays open")
        self.assertEqual(len(w.claude.calls), 0, "no agent turn")

        # later words go into that open session at rest
        rc, out, err = w.cli({}, "msg", goal, "thanks")
        self.assertEqual(rc, 0, err)
        w.backend.set_status(t.name, "idle", turn=2)
        w.until(lambda: t.sent[-1:] == ["Pat (via Roci): thanks"], "words typed into the done talk session")
        self.assertEqual(len(self.talks(goal)), 1)
        self.assertEqual(w.store.get_goal(goal)["step"], step, "the workflow never moved")

    def test_a_kept_shell_is_closed_and_his_words_rehomed_and_delivered(self):
        w = self.w
        goal, job, session = self.delivered_and_gone()
        step = w.store.get_goal(goal)["step"]
        keep = w.until(lambda: next((j for j in self.talks(goal) if w.terminal(j["id"])), None),
                       "the keep talk job's terminal")
        t = w.terminal(keep["id"])
        w.backend.set_status(t.name, "idle", turn=0)
        w.runner.resume_wait_s = 0          # the keep job ends at rest after the start grace
        w.until(lambda: w.store.get_job(keep["id"])["state"] == "done", "the keep job done")

        # the agent exits (kept shell) while his words wait
        w.backend.kill_agent(t.name)
        rc, out, err = w.cli({}, "msg", goal, "status?")
        self.assertEqual(rc, 0, err)
        kept = w.store.list_sessions(job=keep["id"])[-1]["id"]
        w.until(lambda: kept in w.runner._kept_seen, "the first reading of the kept shell")
        self.assertIsNotNone(w.terminal(keep["id"]), "one reading does not close it")
        # the second reading comes KEPT_SHELL_S later on the runner's clock: as long as `until` waits
        clock = w.runner.clock
        w.runner.clock = lambda: ids.add_seconds(clock(), KEPT_SHELL_S)
        w.until(lambda: any(s.get("closed") for s in w.store.list_sessions(job=keep["id"])),
                "the kept shell closed")
        self.assertIsNone(w.terminal(keep["id"]), "the kept shell is stopped")
        nxt = w.until(lambda: next((j for j in self.talks(goal) if j["id"] != keep["id"]
                                    and w.terminal(j["id"])), None), "the rehomed talk job's terminal")
        t2 = w.terminal(nxt["id"])
        self.assertEqual(t2.first_message, "")
        w.backend.set_status(t2.name, "idle", turn=0)
        w.until(lambda: t2.sent == ["Pat (via Roci): status?"], "his words typed in the new session")
        self.assertEqual(w.store.get_goal(goal)["step"], step)

    def test_stop_drops_the_goal_and_removes_its_talk_terminals(self):
        w = self.w
        goal, job, session = self.delivered_and_gone()
        keep = w.until(lambda: next((j for j in self.talks(goal) if w.terminal(j["id"])), None),
                       "the keep talk job's terminal")
        w.backend.set_status(w.terminal(keep["id"]).name, "idle", turn=0)
        from roci.cli.client import Client
        Client(w.url).post(f"/v1/goals/{goal}/stop", {"via": "cli"})
        w.daemon.loop.wake()
        w.until(lambda: w.store.get_goal(goal)["state"] == "dropped", "the goal dropped")
        w.until(lambda: w.terminal(keep["id"]) is None, "the keep terminal removed")
        self.assertEqual(w.store.get_job(keep["id"])["state"], "cleaned")
        self.assertTrue(all(s.get("closed") for s in w.store.list_sessions(job=keep["id"])))
        self.assertEqual(len(self.talks(goal)), 1, "no new keep job for a dropped goal")


if __name__ == "__main__":
    unittest.main()
