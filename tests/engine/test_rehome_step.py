"""The rehome pass and words for one step (`only_at`): when the goal is not at that step they are withdrawn
where they wait, and no talk job starts for them. Words with no step, or for the goal's step, go on as before."""

import unittest

from . import test_talk_core as talk_core

WITHDRAWN, QUEUED = "session.input.withdrawn", "session.input.queued"
WORDS = "$app-north APP-1 — Roci: restack"


class StepCase(talk_core.Base):
    delivered = talk_core.RehomeTest.delivered      # a goal at `review`: its build job is done, its session open
    talk_jobs = talk_core.RehomeTest.talk_jobs
    told = talk_core.RehomeTest.told

    def queue(self, jid, only_at=None, text=WORDS, sender="roci", **more):
        body = {"job": jid, "text": text, "from": sender, **({"only_at": only_at} if only_at else {}), **more}
        return self.ev(QUEUED, body, job=jid).seq

    def sleeps(self, jid, s):
        self.ev("session.slept", {"session": s, "job": jid, "wake": "fresh", "after_min": 10}, job=jid)
        self.ev("session.closed", {"session": s, "reason": "sleep"}, job=jid)

    def withdrawals(self, seq):
        return [e.body["reason"] for e in self.store.events(type=WITHDRAWN)
                if e.body["input_seq"] == seq and not e.rejected]

    def assert_withdrawn(self, gid, seq):
        for _ in range(3):
            self.step()
        self.assertEqual(self.withdrawals(seq), ["the goal left build (now review)"])
        self.assertNotIn(seq, [i["seq"] for i in self.store.inbox(unsent_only=True)])
        self.assertEqual(self.told(gid), [], "workflow input is not the owner's: he is told nothing")


class AnotherStepTest(StepCase):
    def test_words_for_another_step_start_no_talk_job(self):
        gid, jid, s = self.delivered()
        seq = self.queue(jid, "build")
        self.sleeps(jid, s)
        self.assert_withdrawn(gid, seq)
        self.assertEqual(self.talk_jobs(gid), [])
        self.assertEqual(len(self.store.events(type=QUEUED)), 1, "queued nowhere else")

    def test_a_copy_that_was_queued_again(self):
        """After typing that certainly failed: the copy keeps `only_at` and `order`."""
        gid, jid, s = self.delivered()
        first = self.queue(jid, "build")
        self.ev("session.input.sent", {"job": jid, "input_seq": first, "session": s, "turn": 1}, job=jid)
        seq = self.ev(QUEUED, {"job": jid, "text": WORDS, "from": "roci", "only_at": "build", "order": first},
                      job=jid, key=f"inbox:{first}:again").seq
        self.sleeps(jid, s)
        self.assert_withdrawn(gid, seq)
        self.assertEqual(self.talk_jobs(gid), [])

    def test_words_under_the_owners_name_on_a_gone_session(self):
        """A pack may send for him (`SendInput.sender`): such words move from any closed or gone session."""
        gid, jid, s = self.delivered()
        seq = self.queue(jid, "build", sender="pat")
        self.ev("session.status", {"session": s, "status": "gone", "turn": 3})
        self.assert_withdrawn(gid, seq)
        self.assertEqual(self.talk_jobs(gid), [])

    def test_the_words_beside_them_move_alone(self):
        gid, jid, s = self.delivered()
        seq = self.queue(jid, "build")
        self.queue(jid, text="Pat (via Roci): one more", sender="pat")
        self.queue(jid, "review", text="look at the review")
        self.sleeps(jid, s)
        self.step()
        self.assertEqual(len(self.talk_jobs(gid)), 1, "in the same step")
        self.assert_withdrawn(gid, seq)
        [talk] = self.talk_jobs(gid)
        self.assertEqual([i["text"] for i in self.store.inbox(talk["id"])],
                         ["Pat (via Roci): one more", "look at the review"])

    def test_they_are_not_queued_on_a_newer_live_session(self):
        gid, jid, s = self.delivered()
        seq = self.queue(jid, "build")
        talk = self.talk_job(gid)
        self.start(talk, "idle", talk_core.CODEX_ID)
        self.sleeps(jid, s)
        self.assert_withdrawn(gid, seq)
        self.assertEqual(self.store.inbox(talk), [])

    def test_a_plan_that_refuses_is_not_told(self):
        """They would not be typed in any case, so he does not hear that they could not be."""
        gid = self.goal("adopted", ticket="APP-1", worker="idle-north")
        talk = self.talk_job(gid, worker="idle-north")
        s = self.start(talk, "idle", None, host="claude")
        self.ev("job.result", {"verdict": "ok", "summary": "talk turn delivered"}, job=talk)
        seq = self.queue(talk, "build")
        self.sleeps(talk, s)
        self.assert_withdrawn(gid, seq)


class AsBeforeTest(StepCase):
    def test_words_for_the_goals_step_move_and_keep_it(self):
        gid, jid, s = self.delivered()
        seq = self.queue(jid, "review")
        self.sleeps(jid, s)
        self.step()
        self.step()
        [talk] = self.talk_jobs(gid)
        [item] = self.store.inbox(talk["id"])
        body = self.store.get_event(item["seq"]).body
        self.assertEqual((body["only_at"], body["rehomed_from"]), ("review", seq))
        self.assertIn("routed to the goal's current session", self.withdrawals(seq)[0])

    def test_words_for_no_step_move(self):
        gid, jid, s = self.delivered()
        self.queue(jid)
        self.sleeps(jid, s)
        self.step()
        [talk] = self.talk_jobs(gid)
        self.assertEqual(len(self.store.inbox(talk["id"])), 1)

    def test_words_that_could_not_move_anyway_are_told(self):
        """They moved once already: that reason stands, also when the goal has left their step."""
        gid, jid, s = self.delivered()
        seq = self.queue(jid, "build", rehomed_from=1)
        self.sleeps(jid, s)
        self.step()
        self.step()
        self.assertEqual(self.withdrawals(seq), ["not delivered: it was already moved once from a closed session"])
        self.assertEqual((len(self.told(gid)), self.talk_jobs(gid)), (1, []))

    def test_an_open_session_is_left_to_the_runner(self):
        gid, jid, _ = self.delivered()
        seq = self.queue(jid, "build")
        self.step()
        self.assertEqual((self.withdrawals(seq), len(self.store.inbox(jid))), ([], 1))


if __name__ == "__main__":
    unittest.main()
