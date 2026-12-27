"""The owner is told once about each message a talk job could not confirm (`unsure_inputs` in its
result), and about nothing else."""

import unittest
from unittest import mock

from roci.engine import talk as talk_apply

from .test_talk_core import Base

WORDS = "Pat (via Roci): check CI"


class ToldUnsureTest(Base):
    def setUp(self):
        super().setUp()
        self.gid = self.goal(ticket="APP-1")
        self.jid = self.talk_job(self.gid)
        self.start(self.jid, "idle")

    def queued(self, text=WORDS, job=None):
        seq = self.ev("session.input.queued", {"job": job or self.jid, "text": text, "from": "pat"},
                      job=job or self.jid).seq
        self.ev("session.input.sent", {"job": job or self.jid, "input_seq": seq, "turn": 0}, job=job or self.jid)
        return seq

    def end(self, unsure, job=None):
        self.ev("job.result", {"verdict": "partial", "summary": "x", "unsure_inputs": unsure}, job=job or self.jid)
        self.step()
        self.step()

    def told(self):
        return [e["payload"]["text"] for e in self.store.list_effects(goal=self.gid, kind="telegram.send")]

    def test_each_message_once_with_its_words(self):
        self.end([self.queued(), self.queued("Pat (via Roci): " + "y" * 400)])
        first, second = self.told()
        self.assertEqual(first, f"{self.gid}: a message may not have reached the agent. Roci could not confirm it "
                                "and did not type it again. Look at the session, and send it again if it is "
                                f"missing. It was: {WORDS}")
        self.assertTrue(second.endswith("y…"))
        self.assertLess(len(second), 600)
        [row] = [e for e in self.store.list_effects(goal=self.gid) if e["payload"]["text"] == first]
        self.assertEqual((row["payload"]["kind"], row["policy"]), ("problem", "auto"))

    def test_a_result_of_an_older_runner_tells_nothing(self):
        self.queued()
        self.ev("job.result", {"verdict": "ok", "summary": "talk turn delivered"}, job=self.jid)
        self.step()
        self.assertEqual(self.told(), [])

    def test_only_a_talk_jobs_own_messages_count(self):
        [build] = [j for j in self.store.list_jobs(goal=self.gid) if j["mode"] != "talk"]
        self.start(build["id"])
        other = self.queued("for the build", job=build["id"])
        self.end([other, 99999, "x", True, None])
        self.assertEqual(self.told(), [])
        self.ev("job.result", {"verdict": "ok", "summary": "x", "unsure_inputs": [other]}, job=build["id"])
        self.step()
        self.assertEqual([t for t in self.told() if "may not have reached" in t], [], "a run job names nothing")

    def test_a_field_that_is_no_list_is_ignored(self):
        self.end("all of them")
        self.assertEqual(self.told(), [])

    def test_a_failure_does_not_stop_the_step(self):
        seq = self.queued()
        self.core.strict = False
        with mock.patch.object(talk_apply, "tell_unsure", side_effect=RuntimeError("boom")), \
                self.assertLogs("roci.engine.core", "ERROR"):
            self.end([seq])
        self.assertIn("boom", self.store.kv_get("core:error:unsure"))
        self.assertEqual(self.store.get_job(self.jid)["state"], "done")


if __name__ == "__main__":
    unittest.main()
