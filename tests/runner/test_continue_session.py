"""A worker with `continue_session = true`: a later job of the same goal resumes the earlier job's
agent session (closing its terminal first) with the new kickoff, instead of a new session."""

from ._util import RunnerCase


class ContinueSessionTest(RunnerCase):
    def finish(self, j):
        self.record("job.result", {"verdict": "ok", "summary": "done"}, job=j)

    def test_second_job_resumes_the_first_session_and_closes_its_terminal(self):
        g, j1, s1 = self.started(worker="keeper")
        rid = s1["agent_session"]
        self.assertTrue(rid)
        self.finish(j1)
        self.backend.set_status(s1["terminal_name"], "done", turn=1)
        self.tick(5)
        j2 = self.job(g, worker="keeper")
        self.runner.start()
        s2 = self.store.session_for_job(j2)
        self.assertIsNotNone(s2, self.logs)
        t2 = self.backend.find(s2["terminal_name"])
        self.assertEqual(t2.argv[-2:], ["--resume", rid])
        self.assertNotIn("--session-id", t2.argv)
        self.assertTrue(t2.first_message.startswith("Work on X-1."))
        self.assertEqual(s2["agent_session"], rid)
        self.assertIsNone(self.store.session_for_job(j1), "the earlier terminal is closed")
        self.assertIn("job.progress", self.types(j2))

    def test_waits_while_the_earlier_session_works(self):
        g, j1, s1 = self.started(worker="keeper")
        self.finish(j1)
        self.backend.set_status(s1["terminal_name"], "working", turn=1)
        self.tick(5)
        j2 = self.job(g, worker="keeper")
        self.runner.start()
        self.assertIsNone(self.store.session_for_job(j2), "waits for the earlier turn to end")
        self.backend.set_status(s1["terminal_name"], "done", turn=2)
        self.tick(30)
        self.tick(30)
        s2 = self.store.session_for_job(j2)
        self.assertIsNotNone(s2, self.logs)
        self.assertEqual(s2["agent_session"], s1["agent_session"])

    def test_other_goals_and_plain_workers_start_fresh(self):
        g, j1, s1 = self.started(worker="keeper")
        self.finish(j1)
        other = self.goal(title="Other")
        j2 = self.job(other, worker="keeper")
        self.runner.start()
        self.assertNotEqual(self.store.session_for_job(j2)["agent_session"], s1["agent_session"])
        g3, j3, s3 = self.started(worker="agent")
        self.finish(j3)
        j4 = self.job(g3, worker="agent")
        self.runner.start()
        self.assertNotEqual(self.store.session_for_job(j4)["agent_session"], s3["agent_session"])
