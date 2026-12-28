"""A rehearsal instance plays a job from start to done (`.scratch/live-testing/spec.md`, part 1,
checks 2 to 5): the stub agent asks, is answered, gets words and a key, and reports, through the
real core, runner and CLI. The owner's side goes through the HTTP routes the board and the CLI use.

Each test ends with `whole_record`: everything that reached the stub agent's terminal, so words or
a key that went in twice show there, whatever the event log says.

The last class holds what the rehearsal showed to be broken: tests that are expected to fail.
"""

import unittest

from ._home import Home, RehearsalCase

ASK = ["ask", "--text", "Ship it?", "--option", "yes:Yes", "--option", "no:No"]
WAIT = ["wait"]
RESULT = ["result", "--ok", "--summary", "The rehearsal is over."]
RESULT_SAID = "roci result: "


class JobCase(RehearsalCase):
    def once(self, goal, *types):
        """Each of these events is stored exactly once for the goal, and none was refused."""
        events = self.home.events(goal=goal)
        self.assertEqual({t: sum(e["type"] == t for e in events) for t in types}, dict.fromkeys(types, 1))
        self.assertEqual([e for e in events if e["body"].get("_rejected")], [])

    def none(self, goal, *types):
        self.assertEqual([e for e in self.home.events(goal=goal) if e["type"] in types], [])

    def of(self, goal, type, where=None, **kw):
        """Wait for the goal's first event of `type` that the core did not refuse."""
        return self.home.wait_event(type, lambda e: e["goal"] == goal and not e["body"].get("_rejected")
                                    and (where is None or where(e)), **kw)

    def routed_to_the_owner(self, goal, question):
        """The core's own agent looks at the question first; the fake one leaves it with the owner."""
        self.of(goal, "question.routed", lambda e: e["question"] == question and e["body"]["to"] == "you")

    def answer(self, question, option):
        self.home.client.post(f"/v1/questions/{question}/answer", {"option": option, "via": "board"})

    def did(self, goal, job) -> list:
        """The stub agent's whole record without what `roci result` printed."""
        return [RESULT_SAID if x.startswith(RESULT_SAID) else x for x in self.home.whole_record(goal, job)]

    def ready(self, job) -> str:
        return f"ready job={job} url={self.home.url} token=set"

    def asked(self, question) -> str:
        return f"roci ask: asked {question}; the answer will be typed into this session"


class RunningJobTest(JobCase):
    """Checks 2 to 4, on one instance that the tests share: each has its own goal."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.home = Home(cls)
        cls.home.start()

    def test_a_goal_runs_to_done_with_one_question_that_is_answered(self):
        home = self.home
        with home.explained():
            goal = home.start_goal(ASK, WAIT, RESULT)
            asked = self.of(goal, "question.asked")
            job, question = asked["job"], asked["question"]
            self.routed_to_the_owner(goal, question)
            self.answer(question, "yes")
            self.of(goal, "goal.state", lambda e: e["body"]["state"] == "done")
            self.assertEqual(home.client.get(f"/v1/goals/{goal}")["goal"]["state"], "done")
            self.assertEqual(home.client.get(f"/v1/jobs/{job}")["job"]["state"], "done")

            home.runner_pass()
            self.once(goal, "goal.created", "job.created", "job.leased", "session.started", "job.started",
                      "question.asked", "you.tapped", "session.input.queued", "session.input.sent",
                      "session.input.typed", "job.result", "goal.state")
            words = self.of(goal, "session.input.queued")["body"]
            self.assertEqual(words["from"], f"answer:{question}")
            self.assertIn("Yes", words["text"])
            self.assertEqual(self.did(goal, job), [
                self.ready(job), self.asked(question), f"typed {words['text']}", RESULT_SAID])

    def test_words_to_a_done_job_are_typed_into_its_session_once(self):
        home = self.home
        with home.explained():
            goal = home.start_goal(RESULT, kind="rehearsal-open")
            job = self.of(goal, "job.result")["job"]
            terminal = home.job_terminal(job)

            texts = []
            for words in ("Look at the log too.", "And at the tests."):
                sent = home.client.post(f"/v1/goals/{goal}/message", {"text": words, "via": "board"})
                self.assertEqual((sent["plan"]["how"], sent["plan"]["job"], sent["job"]), ("live", job, None))
                self.of(goal, "session.input.typed", lambda e: e["body"]["input_seq"] == sent["seq"])
                texts.append(next(e for e in home.events("session.input.queued", goal=goal)
                                  if e["seq"] == sent["seq"])["body"]["text"])
                self.assertIn(words, texts[-1])

            home.runner_pass()
            self.once(goal, "job.created", "session.started", "job.result")
            for t in ("session.input.queued", "session.input.sent", "session.input.typed"):
                self.assertEqual(len(home.events(t, goal=goal)), 2, t)
            self.assertEqual(self.did(goal, job), [self.ready(job), RESULT_SAID, *(f"typed {t}" for t in texts)])
            self.assertEqual(home.job_terminal(job), terminal)
            self.assertEqual(home.client.get(f"/v1/jobs/{job}")["job"]["state"], "done")

    def test_a_key_for_a_dialog_is_pressed_once(self):
        home = self.home
        with home.explained():
            goal = home.start_goal(["dialog", "Overwrite the file? (y)"], RESULT, kind="rehearsal-open")
            # the runner saw that the agent is blocked and asked the owner, with the screen on the card
            card = self.of(goal, "question.asked")
            job = card["job"]
            self.assertIn("blocked", card["body"]["tags"])
            self.assertIn("stub: dialog Overwrite the file? (y)", card["body"]["text"])

            pressed = home.client.post(f"/v1/jobs/{job}/keys",
                                       {"keys": "y", "question": card["question"], "via": "board"})
            self.assertEqual((pressed["sent"], pressed["queued"], pressed.get("unsure")), ("y", False, None))
            home.wait_record(goal, "key enter")
            self.of(goal, "job.result")

            home.runner_pass()
            self.once(goal, "session.started", "question.asked", "job.result")
            # pressed at once by the core, so nothing is left for the runner to press or type
            self.none(goal, "session.keys.queued", "session.keys.missed", "session.input.queued")
            self.assertEqual(self.did(goal, job), [
                self.ready(job), "dialog Overwrite the file? (y)", "key y", "key enter", RESULT_SAID])


class RestartTest(JobCase):
    """Check 5, on an instance of its own."""

    def test_a_restart_while_a_job_waits_for_its_answer_runs_nothing_twice(self):
        home = self.home = Home(self)
        home.start()
        with home.explained():
            goal = home.start_goal(ASK, WAIT, RESULT)
            asked = self.of(goal, "question.asked")
            job, question = asked["job"], asked["question"]
            # the CLI has said so in the stub's terminal, and the runner has stored how that is
            home.wait_record(goal, self.asked(question))
            self.of(goal, "session.status")
            self.routed_to_the_owner(goal, question)
            before = home.terminals()
            name = home.job_terminal(job)
            last = home.events()[-1]["seq"]

            p = home.roci("restart")
            self.assertEqual(p.returncode, 0, p.stderr)
            home.wait_event("core.started", after=last)
            # the new runner's own event names it; the core stores one without when it hears a runner
            # again, and that can still be the old one
            home.wait_event("runner.online", lambda e: e["body"].get("runner"), after=last)
            after = home.terminals()
            for system in (home.core_terminal, home.runner_terminal):
                self.assertNotEqual(after[system]["pid"], before[system]["pid"], system)

            self.answer(question, "yes")
            self.of(goal, "goal.state", lambda e: e["body"]["state"] == "done")

            home.runner_pass()
            # not `job.leased`: the new runner leases the jobs it holds again, for a new token
            self.once(goal, "job.created", "session.started", "job.started", "question.asked", "you.tapped",
                      "session.input.queued", "session.input.sent", "session.input.typed",
                      "job.result", "goal.state")
            self.none(goal, "job.lost", "job.retry", "session.resumed", "session.closed")
            now = home.terminals()
            self.assertEqual([n for n, t in now.items() if t["labels"].get("roci.goal") == goal], [name])
            self.assertEqual(now[name], before[name])       # the same program in the same terminal
            words = self.of(goal, "session.input.queued")["body"]["text"]
            self.assertEqual(self.did(goal, job), [
                self.ready(job), self.asked(question), f"typed {words}", RESULT_SAID])


class TmuxDeliveryTest(RehearsalCase):
    """Two bugs of the tmux backend, each with a test that is expected to fail until it is fixed
    (then take the mark off). There the runner types waiting words only after the agent reported
    through the CLI once more; an answer goes in at once, but only when it is first in line.

    What leads up to them is done here, where a failure is not an expected one."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        home = cls.home = Home(cls)
        home.start()
        with home.explained():
            # words to a job that waits for an answer, and then the answer
            cls.asking = home.start_goal(ASK, WAIT, RESULT)
            question = home.wait_event("question.routed", lambda e: e["goal"] == cls.asking
                                       and e["body"]["to"] == "you")["question"]
            asking_job = home.wait_event("question.asked", lambda e: e["goal"] == cls.asking)["job"]
            home.client.post(f"/v1/jobs/{asking_job}/message", {"text": "Mind the log.", "via": "board"})
            home.client.post(f"/v1/questions/{question}/answer", {"option": "yes", "via": "board"})
            cls.answer = home.wait_event("session.input.queued", lambda e: e["goal"] == cls.asking
                                         and e["body"]["from"] == f"answer:{question}")["seq"]

            # words to a job that is done, on the open session its plan names
            cls.done = home.start_goal(RESULT, kind="rehearsal-open", worker="stub")
            home.wait_event("job.result", lambda e: e["goal"] == cls.done)
            sent = home.client.post(f"/v1/goals/{cls.done}/message", {"text": "And the tests.", "via": "board"})
            if sent["plan"]["how"] != "live":
                raise AssertionError(f"the words go elsewhere: {sent['plan']}")
            cls.words = sent["seq"]
            home.runner_pass()

    def typed(self, goal) -> list:
        return [e["body"]["input_seq"] for e in self.home.events("session.input.typed", goal=goal)]

    @unittest.expectedFailure
    def test_words_sent_before_the_answer_do_not_hold_it_back(self):
        # the agent waits for the answer and so reports nothing: the words before it wait for ever
        self.assertIn(self.answer, self.typed(self.asking))

    @unittest.expectedFailure
    def test_words_to_a_done_job_are_typed_or_the_owner_is_told(self):
        # its agent has nothing more to report, so they are never typed, and nobody is told
        told = [e for e in self.home.events("effect.requested", goal=self.done)
                if "And the tests." in str(e["body"])]
        self.assertTrue(told or self.words in self.typed(self.done))
