"""End to end on the fake backend (T10, PLAN § 7.7): hand over a ticket, build job, a question that
travels answerer, manager and the owner (and a repeat that lookup answers), the answer typed back,
a result with a PR, the PR merged, cleanup, goal done. Then a terminal lost mid-job, and a daemon
(and runner) restart mid-job with nothing run twice."""

import os
import unittest

from roci.runner.runner import Runner

from ._world import DEV_PACK, World

PR_REPO = "example-org/app"


def pr_url(n):
    return f"https://github.com/{PR_REPO}/pull/{n}"


@unittest.skipUnless(os.path.isdir(DEV_PACK), "the dev pack is not next to this core")
class BuildTicketE2E(unittest.TestCase):
    def setUp(self):
        self.w = World(self)

    # --- shared tail: result with a PR, merged, cleanup, done -------------------------------

    def finish(self, goal, job, n=41):
        w = self.w
        w.session_cli(job, "result", "--ok", "--summary", "Built it; draft PR open.",
                      "--output", f"PR={pr_url(n)}")
        w.until(lambda: (w.store.get_goal(goal) or {}).get("step") == "review", "the review step")
        self.assertEqual(w.store.get_goal(goal)["links"].get("pr"), pr_url(n))
        w.until(lambda: w._row(job, "pr_ready"), "the pr_ready message")
        w.pr_merged(pr_url(n), PR_REPO, n)
        clean = w.started(goal, "cleanup")
        self.assertEqual(clean["mode"], "cleanup")
        self.assertEqual(clean["worker"], w.build_worker)
        w.session_cli(clean["id"], "result", "--ok", "--summary", "Run folder cleaned up.")
        g = w.until(lambda: (lambda g: g if g["state"] == "done" else None)(w.store.get_goal(goal)),
                    "the goal to be done")
        self.assertEqual(g["step"], "end.done")
        w.until(lambda: all(j["state"] == "cleaned" for j in w.store.list_jobs(goal=goal)), "every job cleaned")
        self.assertIsNone(w.terminal(job))
        self.assertIsNone(w.terminal(clean["id"]))
        status = [e for e in w.store.list_effects(goal=goal) if e["kind"] == "linear.status"]
        self.assertEqual(sorted(e["payload"]["arg"] for e in status), ["done", "review", "started"])
        sent = {ev.body.get("effect"): ev.body for ev in w.store.events(type="effect.sent")}
        for e in status:
            self.assertEqual(e["state"], "sent")
            self.assertIs(sent[e["id"]]["dry_run"], True, "linear.status is not live: a dry run")
        w.until(lambda: w._row(goal, "result"), "the result message")
        return g

    # --- 1. the whole path -------------------------------------------------------------

    def test_hand_over_to_done_with_a_question_to_the_owner(self):
        w = self.w
        goal = w.hand_over(w.ticket)
        self.assertEqual(w.store.get_goal(goal)["inputs"]["ticket"], w.ticket)
        job = w.started(goal, "build", w.build_worker)
        term = w.terminal(job["id"])
        self.assertIn(w.ticket, term.first_message)
        self.assertEqual(term.labels["roci.worker"], w.build_worker)
        w.until(lambda: w._row(goal, "started"), "the Started message")

        text = "Which retry count should the client use?"
        q1 = w.ask(job["id"], text, "A:3", "B:5")

        # hop 3: the answerer worker gets its own child goal and job; it cannot answer
        ans = w.until(lambda: next((g for g in w.store.list_goals(parent=goal) if g["kind"] == "answer"), None),
                      "the answer goal")
        ajob = w.started(ans["id"], "answer", w.answerer)
        self.assertIn(q1, w.terminal(ajob["id"]).first_message)
        w.session_cli(ajob["id"], "result", "--failed", "--summary", "not covered: checked the task docs")

        # hop 4: the manager (fake claude) notes it cannot answer; hop 5: the owner
        w.until(lambda: (w.store.get_question(q1) or {}).get("asked_of") == "you", "the question to reach the owner")
        self.assertEqual(len(w.claude.calls), 1)
        self.assertIn(q1, w.claude.calls[0])
        routed = [e.body["to"] for e in w.store.events(type="question.routed") if e.question == q1]
        self.assertEqual(routed, [f"worker:{w.answerer}", "manager", "you"])
        self.assertTrue(w.store.events(type="manager.decided"))

        w.tap(q1, "A")
        w.until(lambda: "Pat chose A: 3" in term.sent, "the owner's answer typed into the session")
        q = w.store.get_question(q1)
        self.assertEqual((q["state"], q["answered_by"], q["option"]), ("answered", "you", "A"))

        # the same question again: lookup answers it from the owner's answer
        q2 = w.ask(job["id"], text + "  ", "A:3", "B:5")
        w.until(lambda: f"Answer (lookup, source {q1}): 3" in term.sent, "the lookup answer typed")
        self.assertEqual(w.store.get_question(q2)["answered_by"], "lookup")
        self.assertEqual(len(w.claude.calls), 1, "lookup needs no manager turn")

        self.finish(goal, job["id"])
        self.assertEqual(w.starts(job["id"]), 1)

    # --- 2. a terminal lost mid-job ------------------------------------------------------

    def test_lost_terminal_is_recovered(self):
        w = self.w
        goal = w.hand_over(w.ticket)
        job = w.started(goal, "build", w.build_worker)
        name = w.terminal(job["id"]).name
        w.backend.lose(name)
        resumed = w.until(lambda: [e for e in w.store.events(type="session.resumed") if e.job == job["id"]],
                          "the session to be resumed")
        claude = w.runner.registry.worker(w.build_worker).host == "claude"
        self.assertEqual(resumed[0].body["how"], "new_terminal" if claude else "fresh", w.logs)
        term = w.terminal(job["id"])
        self.assertIsNotNone(term)
        self.assertEqual(term.name, name)
        if claude:
            self.assertIn("--resume", term.argv)
        self.assertEqual(w.store.get_job(job["id"])["attempt"], 1, "a resume keeps the attempt")
        self.assertFalse(w.store.events(type="job.lost"))
        self.finish(goal, job["id"])

    # --- 3. the daemon and the runner restart mid-job ------------------------------------

    def test_restart_mid_job_runs_nothing_twice(self):
        w = self.w
        goal = w.hand_over(w.ticket)
        job = w.started(goal, "build", w.build_worker)
        w.stop_daemon()
        w.start_daemon()
        w.runner = Runner(w.runner.client, w.runner.registry, {"fake": w.backend}, machine="test",
                          config=w.cfg, api_url=w.url, state_dir=w.state, log=w.logs.append)
        w.runner.start()
        for _ in range(5):
            w.runner.tick()
        self.assertEqual(len(w.store.events(type="core.started")), 2)
        self.assertEqual(w.starts(job["id"]), 1)
        self.assertEqual(len(w.store.list_jobs(goal=goal, step="build")), 1)
        self.assertEqual(len([e for e in w.store.events(type="session.started") if e.job == job["id"]]), 1)
        self.assertEqual(w.store.get_job(job["id"])["state"], "running")
        self.finish(goal, job["id"])
        self.assertEqual(w.starts(job["id"]), 1)
        self.assertEqual(len([e for e in w.store.events(type="job.created") if e.goal == goal]), 2)
        self.assertEqual(len(w.store.list_effects(goal=goal, kind="linear.status")), 3)


if __name__ == "__main__":
    unittest.main()
