"""The core's side of words that may not have reached the session of a `done` job: the owner is told once
on `session.input.unconfirmed`, only about his own words, and nothing else changes."""

import unittest

from .test_talk_core import Base

WORDS = "Pat (via Roci): check CI"


class ToldUnconfirmedTest(Base):
    def setUp(self):
        super().setUp()
        self.gid = self.goal(ticket="APP-1")
        [self.build] = [j["id"] for j in self.store.list_jobs(goal=self.gid)]
        self.talk = self.talk_job(self.gid)
        for jid in (self.build, self.talk):
            self.start(jid, "idle")
            self.ev("job.result", {"verdict": "ok", "summary": "x"}, job=jid)
        self.step()

    def untyped(self, jid, text=WORDS, sender="pat", **body):
        seq = self.ev("session.input.queued", {"job": jid, "text": text, "from": sender}, job=jid).seq
        self.ev("session.input.sent", {"job": jid, "input_seq": seq, "turn": 1}, job=jid)
        for type_ in ("session.input.unsure", "session.input.unconfirmed"):
            self.ev(type_, {"job": jid, "input_seq": seq, **body}, job=jid)
        self.step()
        self.step()
        return seq

    def told(self):
        return [e["payload"]["text"] for e in self.store.list_effects(goal=self.gid, kind="telegram.send")
                if "may not have reached" in e["payload"]["text"]]

    def test_run_and_talk_jobs_alike_once_with_the_words(self):
        for jid in (self.build, self.talk):
            with self.subTest(jid):
                n = len(self.told())
                self.untyped(jid)
                self.assertEqual(self.told()[n:], [
                    f"{self.gid}: a message may not have reached the agent. Roci could not confirm it and did not "
                    f"type it again. Look at the session, and send it again if it is missing. It was: {WORDS}"])

    def test_the_owners_other_name_counts_too(self):
        self.untyped(self.build, sender="you")
        self.assertEqual(len(self.told()), 1)

    def test_what_he_did_not_write_is_not_told(self):
        for sender in ("roci", "workflow", "answer:Q-1", None):
            self.untyped(self.build, sender=sender)
        self.assertEqual(self.told(), [])

    def test_the_failure_alone_tells_nothing_yet(self):
        seq = self.ev("session.input.queued", {"job": self.build, "text": WORDS, "from": "pat"}, job=self.build).seq
        self.ev("session.input.unsure", {"job": self.build, "input_seq": seq}, job=self.build)
        self.step()
        self.assertEqual(self.told(), [])

    def test_a_message_a_talk_result_already_named_is_not_told_again(self):
        jid = self.talk_job(self.gid)
        self.start(jid, "idle")
        seq = self.ev("session.input.queued", {"job": jid, "text": WORDS, "from": "pat"}, job=jid).seq
        self.ev("job.result", {"verdict": "partial", "summary": "x", "unsure_inputs": [seq]}, job=jid)
        self.step()
        self.ev("session.input.unconfirmed", {"job": jid, "input_seq": seq}, job=jid)
        self.step()
        self.assertEqual(len(self.told()), 1)

    def test_an_event_that_names_no_message_of_its_job_is_ignored(self):
        other = self.ev("session.input.queued", {"job": self.talk, "text": WORDS, "from": "pat"}, job=self.talk).seq
        for seq in (other, 99999, True, "x", None):
            self.ev("session.input.unconfirmed", {"job": self.build, "input_seq": seq}, job=self.build)
        self.step()
        self.assertEqual(self.told(), [])

    def test_the_jobs_stay_as_they_were_also_after_a_rebuild(self):
        before = [self.store.get_job(j) for j in (self.build, self.talk)]
        self.untyped(self.build)
        self.untyped(self.talk)
        self.assertEqual([self.store.get_job(j) for j in (self.build, self.talk)], before)
        self.store.rebuild()
        self.assertEqual([self.store.get_job(j) for j in (self.build, self.talk)], before)


if __name__ == "__main__":
    unittest.main()
