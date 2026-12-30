"""§ 12 routing of the owner's messages: replies reach jobs and questions with no agent turn."""

import json
import unittest

from roci.agents.intake import Facts, decide, resolve_reply_to, run_command, trace_reply

from ._util import SAMPLE, World


class DecideTest(unittest.TestCase):
    """The pure routing table."""

    def test_order(self):
        q = {"id": "Q-1", "state": "open", "asked_of": "you", "allow_text": True}
        job = {"id": "J-1", "state": "running", "goal": "G-1"}
        goal = {"id": "G-1", "state": "open"}
        self.assertEqual(decide({"text": "x"}, Facts(ref="Q-1", question=q, job=job, goal=goal)).kind, "answer")
        self.assertEqual(decide({"text": "x"}, Facts(ref="Q-1", question={**q, "allow_text": False}, job=job,
                                                     goal=goal)).job, "J-1")
        self.assertEqual(decide({"text": "/now"}, Facts(ref="J-1", job=job, goal=goal)).kind, "send")
        self.assertEqual(decide({"text": "/now"}, Facts()).kind, "command")
        self.assertEqual(decide({"text": "hello"}, Facts()).kind, "frontdoor")

    def test_words_do_not_answer_an_ask_with_several_questions(self):
        q = {"id": "Q-1", "state": "open", "asked_of": "you", "allow_text": False,
             "questions": [{"id": "a", "text": "A?"}, {"id": "b", "text": "B?"}]}
        r = decide({"text": "v2"}, Facts(ref="Q-1", question=q, goal={"id": "G-1", "state": "open"}))
        self.assertEqual(r.kind, "refuse")
        self.assertIn("Q-1 has 2 questions", r.reason)
        self.assertIn("board", r.reason)

    def test_job_states(self):
        goal = {"id": "G-1", "state": "open"}
        r = decide({"text": "x"}, Facts(ref="J-1", job={"id": "J-1", "state": "lost"}, goal=goal))
        self.assertEqual((r.kind, r.replied_to["job"], r.replied_to["job_state"]), ("frontdoor", "J-1", "lost"))
        r = decide({"text": "x"}, Facts(ref="J-1", job={"id": "J-1", "state": "failed",
                                                        "result": {"summary": "tests red"}}, goal=goal))
        self.assertEqual((r.kind, r.replied_to["result"]["text"]), ("frontdoor", "tests red"))
        self.assertEqual(r.replied_to["result"]["untrusted_data"], "worker result")
        # no active job takes it: the goal's talk plan decides
        r = decide({"text": "x"}, Facts(ref="J-1", job={"id": "J-1", "state": "done"}, goal=goal))
        self.assertEqual((r.kind, r.goal, r.text), ("goal_message", "G-1", "x"))
        r = decide({"text": "x"}, Facts(ref="J-1", job={"id": "J-1", "state": "running"},
                                        goal={"id": "G-1", "state": "parked"}))
        self.assertEqual((r.kind, r.goal), ("goal_message", "G-1"))
        r = decide({"text": "/now"}, Facts(ref="J-1", job={"id": "J-1", "state": "done"}, goal=goal))
        self.assertEqual((r.kind, r.reason), ("refuse", "J-1 is done"))

    def test_only_goal_and_job_refs_of_a_live_goal_become_talk(self):
        goal = {"id": "G-1", "state": "open"}
        done = {"id": "J-1", "state": "done", "goal": "G-1"}
        for ref in ("Q-3", "E-2"):          # a question or effect message: the old routes
            r = decide({"text": "x"}, Facts(ref=ref, question={"id": "Q-3", "state": "answered"} if ref[0] == "Q"
                                            else None, job=done, goal=goal))
            self.assertEqual((r.kind, r.reason), ("refuse", "Q-3 is already answered") if ref == "Q-3"
                             else ("refuse", "J-1 is done"), ref)
        r = decide({"text": "x"}, Facts(ref="E-2", goal=goal))
        self.assertEqual(r.kind, "frontdoor")
        final = {"id": "G-1", "state": "done"}
        r = decide({"text": "x"}, Facts(ref="J-1", job=done, goal=final))
        self.assertEqual((r.kind, r.reason), ("refuse", "J-1 is done"))
        r = decide({"text": "x"}, Facts(ref="G-1", goal=final))
        self.assertEqual((r.kind, r.replied_to["goal"]), ("frontdoor", "G-1"))

    def test_a_workflow_that_takes_words_gets_every_reply_about_its_goal(self):
        """`[said]` of the workflow: no job, no session and no agent takes them, whatever state the goal is in."""
        job = {"id": "J-1", "state": "running", "goal": "G-1"}
        fixed = {"id": "Q-1", "state": "open", "asked_of": "you", "allow_text": False}
        for state in ("open", "parked", "done", "dropped"):
            goal = {"id": "G-1", "state": state}
            for ref, q in (("G-1", None), ("J-1", None), ("E-1", None), ("Q-1", fixed)):
                with self.subTest(state=state, ref=ref):
                    r = decide({"text": "x"}, Facts(ref=ref, question=q, job=job, goal=goal, goal_hears=True))
                    self.assertEqual((r.kind, r.goal, r.text), ("goal_message", "G-1", "x"))
        goal = {"id": "G-1", "state": "open"}
        self.assertEqual(decide({"text": "x"}, Facts(ref="Q-1", question={**fixed, "allow_text": True}, goal=goal,
                                                     goal_hears=True)).kind, "answer")
        self.assertEqual(decide({"text": "x"}, Facts(ref="Q-1", question={**fixed, "state": "answered"}, goal=goal,
                                                     goal_hears=True)).kind, "refuse")
        self.assertEqual(decide({"text": "/now"}, Facts(ref="G-1", goal=goal, goal_hears=True)).kind, "command")

    def test_ready_job_of_a_non_live_worker_is_no_target(self):
        goal = {"id": "G-1", "state": "open"}
        job = {"id": "J-1", "state": "ready", "worker": "idle", "goal": "G-1"}
        r = decide({"text": "x"}, Facts(ref="J-1", job=job, goal=goal, live_workers={"w"}))
        self.assertEqual((r.kind, r.replied_to["not_a_target"]),
                         ("frontdoor", "J-1 waits for worker idle, which is not live"))
        r = decide({"text": "/now"}, Facts(ref="J-1", job=job, goal=goal, live_workers={"w"}))
        self.assertEqual((r.kind, r.reason), ("refuse", "J-1 waits for worker idle, which is not live"))
        self.assertEqual(decide({"text": "x"}, Facts(ref="J-1", job={**job, "worker": "w"}, goal=goal,
                                                     live_workers={"w"})).kind, "send")
        self.assertEqual(decide({"text": "x"}, Facts(ref="J-1", job={**job, "state": "running"}, goal=goal,
                                                     live_workers={"w"})).kind, "send")

    def test_no_job(self):
        goal = {"id": "G-1", "state": "open", "step": "wait"}
        self.assertEqual(decide({"text": "x"}, Facts(ref="G-1", goal=goal, goal_takes_said=True)).kind, "workflow")
        r = decide({"text": "x"}, Facts(ref="G-1", goal=goal))
        self.assertEqual((r.kind, r.goal, r.text), ("goal_message", "G-1", "x"))
        r = decide({"text": "x"}, Facts(ref="E-4"))         # nothing behind the ref: the front door
        self.assertEqual((r.kind, r.replied_to), ("frontdoor", {"ref": "E-4"}))

    def test_talk_patterns(self):
        cases = {
            "tell G-9 to rebase on main": ("goal_message", "G-9", "rebase on main"),
            "Tell g-9 to look\nat line 4": ("goal_message", "G-9", "look\nat line 4"),
            "ask G-9 what is left?": ("goal_message", "G-9", "what is left?"),
            "ask G-9: what is left?": ("goal_message", "G-9", "what is left?"),
            "G-9: push it": ("goal_message", "G-9", "push it"),
            "open G-9": ("goal_open", "G-9", None),
            "Open g-12.": ("goal_open", "G-12", None),
        }
        for text, want in cases.items():
            r = decide({"text": text}, Facts())
            self.assertEqual((r.kind, r.goal, r.text), want, text)
        for text in ("tell me about G-9", "G-9", "open the G-9 PR", "G-0: x", "ask G-9", "what about G-9: x?"):
            self.assertEqual(decide({"text": text}, Facts()).kind, "frontdoor", text)
        # a reply keeps § 12's order: the pattern is read only with no reply_to
        q = {"id": "Q-1", "state": "open", "asked_of": "you", "allow_text": True}
        self.assertEqual(decide({"text": "G-9: x"}, Facts(ref="Q-1", question=q)).kind, "answer")

    def test_commands(self):
        r = run_command("/pause", "telegram", owner_actor="pat", key="k")
        self.assertEqual((r.events, r.reply, r.show), ([], None, None))
        r = run_command("/pause G-3", "cli", owner_actor="pat", key="k")
        [e] = r.events
        self.assertEqual((e.type, e.body["scope"], e.actor, r.reply), ("core.paused", "G-3", "pat", "Paused G-3."))
        [e] = run_command("/stop g-3", "board", owner_actor="pat", key="k").events
        self.assertEqual((e.type, e.goal, e.body["state"]), ("goal.state", "G-3", "dropped"))
        r = run_command("/stop", "cli", owner_actor="pat", key="k")
        self.assertEqual((r.events, r.reply), ([], "Usage: /stop G-<n>"))
        r = run_command("/now", "cli", owner_actor="pat", key="k")
        self.assertEqual((r.events, r.show), ([], "now"))
        self.assertEqual(run_command("/goals", "board", owner_actor="pat", key="k").show, "goals")
        self.assertIn("/now", run_command("/help", "cli", owner_actor="pat", key="k").reply)
        for via in ("cli", "telegram"):
            r = run_command("/frobnicate", via, owner_actor="pat", key="k")
            self.assertEqual(r.events, [])
            self.assertTrue(r.reply.startswith("Unknown command /frobnicate."))


class RoutingTest(unittest.TestCase):
    def setUp(self):
        self.w = World(self)
        self.gid = self.w.goal(topic="login")
        self.jid = self.w.store.list_jobs(goal=self.gid)[0]["id"]
        self.w.run_job(self.jid)

    def test_reply_to_a_job_message_reaches_the_job_with_no_agent_turn(self):
        self.w.say("use the v3 endpoint", reply_to=self.jid)
        self.w.once()
        self.assertEqual(self.w.claude.calls, [])
        self.assertEqual([i["text"] for i in self.w.store.inbox(self.jid)], ["Pat (via Roci): use the v3 endpoint"])
        self.assertEqual(self.w.store.inbox(self.jid)[0]["sender"], "pat")
        self.assertEqual(self.w.turns_of(), [])

    def test_text_is_unchanged(self):
        text = "  keep   *this*  exactly\nas typed <b>  "
        self.w.say(text, reply_to=self.gid)
        self.w.once()
        self.assertEqual(self.w.store.inbox(self.jid)[0]["text"], "Pat (via Roci): " + text)
        self.assertEqual(self.w.claude.calls, [])

    def test_reply_through_a_telegram_row(self):
        with self.w.store.tx() as c:
            c.execute("INSERT INTO tg_sent(id, ts, msg_id, ref, kind) VALUES(7, ?, 99, ?, 'result')",
                      (self.w.clock(), self.jid))
        self.assertEqual(resolve_reply_to(self.w.store, "tg:7"), self.jid)
        self.assertEqual(resolve_reply_to(self.w.store, 7), self.jid)
        self.assertIsNone(resolve_reply_to(self.w.store, "tg:8"))
        self.w.say("hi", reply_to="tg:7")
        self.w.once()
        self.assertEqual(len(self.w.store.inbox(self.jid)), 1)
        self.assertEqual(self.w.claude.calls, [])

    def test_reply_to_a_question_with_text_answers_it(self):
        q = self.w.ev("question.asked", {"text": "Which API?", "tags": ["product"], "allow_text": True},
                      job=self.jid).question
        self.w.ev("question.routed", {"to": "you"}, question=q)
        self.w.say("the new one", reply_to=q)
        self.w.once()
        row = self.w.store.get_question(q)
        self.assertEqual((row["state"], row["answer"], row["answered_by"], row["source"]),
                         ("answered", "the new one", "you", "telegram"))
        self.assertEqual(self.w.claude.calls, [])

    def test_late_reply_to_an_answered_question_is_not_delivered_to_its_job(self):
        q = self.w.ev("question.asked", {"text": "Which API?", "allow_text": True}, job=self.jid).question
        self.w.ev("question.answered", {"answer": "v2", "by": "you", "source": "cli"}, question=q, actor="pat")
        self.w.say("actually v3", reply_to=q)
        self.w.once()
        self.assertEqual(self.w.store.inbox(self.jid), [])
        self.assertEqual(self.w.claude.calls, [])

    def test_reply_to_a_lost_job_does_not_retry_it(self):
        self.w.ev("job.lost", {"reason": "lease"}, job=self.jid)
        self.w.claude.add({"actions": [{"type": "reply", "text": "It was lost; the manager decides."}]})
        self.w.say("why did it stop?", reply_to=self.jid)
        self.w.svc.run_once(self.w.clock())
        j = self.w.store.get_job(self.jid)
        self.assertEqual((j["state"], j["attempt"]), ("lost", 1))
        self.assertEqual(self.w.store.inbox(self.jid), [])
        self.assertEqual([e.type for e in self.w.store.events(type="job.retry")], [])
        [call] = self.w.claude.calls
        self.assertIn('"job_state": "lost"', call["input"])
        self.assertIn(self.jid, call["input"])

    def test_reply_to_a_ready_job_of_a_worker_that_is_not_live(self):
        gid = self.w.goal(kind="idle", title="idle one")
        [idle] = self.w.store.list_jobs(goal=gid)
        self.w.claude.add({"actions": [{"type": "none"}]})
        self.w.say("go on", reply_to=idle["id"])
        self.w.svc.run_once(self.w.clock())
        self.assertEqual(self.w.store.inbox(idle["id"]), [], "not a target")
        [call] = self.w.claude.calls
        self.assertIn('"not_a_target"', call["input"])
        [e] = self.w.store.list_effects(kind="telegram.send")
        self.assertEqual(e["payload"]["text"],
                         f"Nothing was sent: {idle['id']} waits for worker idle, which is not live.")

    def test_reply_to_a_finished_job_goes_through_the_goal_plan(self):
        self.w.ev("job.result", {"verdict": "ok", "summary": "done"}, job=self.jid)
        self.w.say("one more thing", reply_to=self.jid)
        self.w.once()
        self.assertEqual(self.w.store.inbox(self.jid), [])
        [talk] = [j for j in self.w.store.list_jobs(goal=self.gid) if j["mode"] == "talk"]
        self.assertEqual(self.w.store.inbox(talk["id"])[0]["text"], "Pat (via Roci): one more thing")
        [e] = self.w.store.list_effects(kind="telegram.send")
        self.assertTrue(e["payload"]["text"].startswith(f"{self.gid} has no live session and no session id;"),
                        e["payload"]["text"])
        self.assertEqual(self.w.claude.calls, [])

    def test_reply_to_a_finished_goal_keeps_the_old_routes(self):
        self.w.ev("job.result", {"verdict": "ok", "summary": "done"}, job=self.jid)
        self.w.ev("goal.state", {"state": "done", "reason": "t"}, goal=self.gid)
        self.w.say("one more thing", reply_to=self.jid)
        self.w.once()
        [e] = self.w.store.list_effects(kind="telegram.send")
        self.assertEqual(e["payload"]["text"], f"Nothing was sent: {self.jid} is done.")
        self.assertEqual([j for j in self.w.store.list_jobs(goal=self.gid) if j["mode"] == "talk"], [])

    def test_patterns_reach_a_goal_with_no_agent(self):
        self.w.say(f"tell {self.gid} to rebase first")
        self.w.say(f"ask {self.gid.lower()} what is left?")
        self.w.say(f"{self.gid}: and push")
        self.w.once()
        self.assertEqual([i["text"] for i in self.w.store.inbox(self.jid)],
                         ["Pat (via Roci): rebase first", "Pat (via Roci): what is left?", "Pat (via Roci): and push"])
        self.assertEqual(self.w.claude.calls, [])
        texts = [e["payload"]["text"] for e in self.w.store.list_effects(kind="telegram.send")]
        self.assertEqual(len(texts), 3)
        self.assertTrue(all(t.startswith(f"{self.gid}: ") for t in texts), texts)

    def test_open_pattern_and_unknown_goal(self):
        self.w.say(f"open {self.gid}")
        self.w.say("tell G-99 to stop")
        self.w.once()
        texts = [e["payload"]["text"] for e in self.w.store.list_effects(kind="telegram.send")]
        self.assertTrue(texts[0].startswith(f"{self.gid}"), texts)
        self.assertEqual(texts[1], "Nothing was sent: there is no goal G-99.")
        self.assertEqual(self.w.store.inbox(self.jid), [])
        self.assertEqual(self.w.claude.calls, [])

    def test_commands_from_the_cli_reply(self):
        self.w.say("/now", via="cli")
        self.w.say("/frobnicate", via="cli")
        self.w.say("/pause G-1", via="board")
        self.w.svc.run_once(self.w.clock())
        texts = [e["payload"]["text"] for e in self.w.store.list_effects(kind="telegram.send")]
        self.assertEqual(len(texts), 3)
        self.assertIn(self.gid, texts[0])
        self.assertTrue(texts[1].startswith("Unknown command /frobnicate."))
        self.assertEqual(texts[2], "Paused G-1.")
        self.assertTrue(self.w.store.paused("G-1"))
        self.assertEqual(self.w.claude.calls, [])

    def _roci_reply(self, eid, said_seq, goal=None):
        with self.w.store.tx() as c:
            c.execute("INSERT INTO effects(id, key, goal, kind, payload, state) VALUES(?, ?, ?, 'telegram.send', ?, 'sent')",
                      (eid, "k:" + eid, goal, json.dumps({"kind": "reply", "text": "x", "reply_to": said_seq})))

    def test_reply_to_a_roci_answer_traces_back_to_the_card(self):
        first = self.w.say("is this risky?", reply_to=self.jid)
        self._roci_reply("E-901", first.seq)
        second = self.w.say("so?", reply_to="E-901")
        self._roci_reply("E-902", second.seq)
        self.assertEqual(trace_reply(self.w.store, "E-902"), self.jid)
        self.w.once()
        self.w.say("approve it", reply_to="E-902")
        self.w.once()
        self.assertEqual(self.w.store.inbox(self.jid)[-1]["text"], "Pat (via Roci): approve it")

    def test_trace_stops_at_a_reply_that_answered_free_text(self):
        free = self.w.say("what is going on?")
        self._roci_reply("E-903", free.seq)
        self.assertEqual(trace_reply(self.w.store, "E-903"), "E-903")
        self._roci_reply("E-904", free.seq, goal=self.gid)
        self.assertEqual(trace_reply(self.w.store, "E-904"), "E-904")

    def test_reply_to_a_roci_answer_carries_its_text_and_his_link(self):
        free = self.w.say("check https://slack.example/p1")
        with self.w.store.tx() as c:
            c.execute("INSERT INTO effects(id, key, goal, kind, payload, state) VALUES(?, ?, ?, 'telegram.send', ?, 'sent')",
                      ("E-905", "k:E-905", None, json.dumps({"kind": "reply", "text": "It's TICKET-7.",
                                                             "reply_to": free.seq})))
        self.w.once()
        self.w.claude.calls.clear(); self.w.claude.prompts.clear()
        self.w.say("trigger mc for that", reply_to="E-905")
        self.w.claude.add({"actions": [{"type": "reply", "text": "ok"}]})
        self.w.once()
        self.assertIn("It's TICKET-7.", self.w.claude.prompts[-1])
        self.assertIn("https://slack.example/p1", self.w.claude.prompts[-1])

    def test_a_quote_of_an_untracked_message_reaches_the_front_door(self):
        self.w.say("look into this", quote="crash in SwapView", replied_text="crash in SwapView line 40")
        self.w.claude.add({"actions": [{"type": "reply", "text": "ok"}]})
        self.w.once()
        self.assertIn("crash in SwapView line 40", self.w.claude.prompts[-1])

    def test_each_message_is_routed_once(self):
        self.w.say("a", reply_to=self.jid)
        self.w.once()
        self.w.once()
        self.assertEqual(len(self.w.store.inbox(self.jid)), 1)

    def test_free_text_goes_to_the_front_door(self):
        self.w.say("what is going on?")
        self.w.claude.add({"actions": [{"type": "reply", "text": "One goal is building."}]})
        self.w.once()
        self.assertEqual(len(self.w.claude.calls), 1)
        self.assertIn("what is going on?", self.w.claude.prompts[0])


class WorkflowWaitTest(unittest.TestCase):
    def test_a_goal_waiting_for_words_takes_them_without_a_turn(self):
        w = World(self, extra_packs=(SAMPLE,))
        gid = w.goal(kind="sample", count=2)
        w.say("go ahead", reply_to=gid)
        w.once()
        self.assertEqual(w.claude.calls, [])
        self.assertEqual(w.store.get_goal(gid)["step"], "confirm")

    def test_a_goal_waiting_for_words_takes_them_before_a_talk_job(self):
        w = World(self, extra_packs=(SAMPLE,))
        gid = w.goal(kind="sample", count=2)
        talk = w.ev("job.created", {"step": "talk", "kind": "talk", "mode": "talk", "worker": "sample-worker",
                                    "inputs": {"resume": None, "reason": "message"}}, goal=gid).job
        w.say("go ahead", reply_to=gid)
        w.once()
        self.assertEqual(w.store.inbox(talk), [])
        self.assertEqual(w.store.get_goal(gid)["step"], "confirm")


class CommandRouteTest(unittest.TestCase):
    def test_cli_pause(self):
        w = World(self)
        w.say("/pause all", via="cli")
        w.once()
        self.assertTrue(w.store.paused())
        self.assertEqual(w.claude.calls, [])

    def test_telegram_commands_are_left_to_telegram(self):
        w = World(self)
        w.say("/pause", via="telegram")
        w.once()
        self.assertFalse(w.store.paused())
        self.assertEqual(w.claude.calls, [])


if __name__ == "__main__":
    unittest.main()
