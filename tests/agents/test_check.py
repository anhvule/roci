"""The action checker on plain state: every allowed action and every refusal (pure)."""

import unittest

from roci.agents.check import ALLOWED, FIELDS, MAX_ACTIONS, State, check, check_one


def job(jid, state="running", goal="G-1", worker="w"):
    return {"id": jid, "state": state, "goal": goal, "worker": worker}


def q(qid, goal="G-1", tags=(), state="open", asked_of="you", allow_text=True):
    return {"id": qid, "goal": goal, "tags": list(tags), "state": state, "asked_of": asked_of,
            "allow_text": allow_text}


GOALS = {"G-1": {"id": "G-1", "state": "open"}, "G-2": {"id": "G-2", "state": "parked"}}


def fd_state():
    return State(agent="frontdoor", intake_kinds={"task"}, goals=GOALS,
                 jobs={"J-1": job("J-1"), "J-2": job("J-2", "done"), "J-3": job("J-3", goal="G-2")},
                 questions={"Q-1": q("Q-1"), "Q-2": q("Q-2", allow_text=False),
                            "Q-3": q("Q-3", asked_of="manager")})


def mg_state():
    return State(agent="manager", goal="G-1", goals=GOALS, steps=["build", "review"], manager_may=["build"],
                 jobs={"J-1": job("J-1", "failed"), "J-2": job("J-2", "running"), "J-9": job("J-9", "failed", "G-2")},
                 questions={"Q-1": q("Q-1", asked_of="manager"), "Q-2": q("Q-2", tags=["product"]),
                            "Q-3": q("Q-3", tags=["approval"]), "Q-4": q("Q-4", state="answered")})


def one(agent, action, state):
    return check_one(agent, action, state)


class FrontDoorCheckTest(unittest.TestCase):
    def test_new_goal(self):
        a = one("frontdoor", {"type": "new_goal", "kind": "task", "title": "  Fix  the\nlogin ", "inputs": {"t": 1},
                              "links": {"ticket": "T-1"}}, fd_state())
        self.assertEqual(a, {"type": "new_goal", "kind": "task", "title": "Fix the login", "inputs": {"t": 1},
                             "links": {"ticket": "T-1"}, "reason": ""})

    def test_new_goal_unknown_kind(self):
        a = one("frontdoor", {"type": "new_goal", "kind": "deploy", "title": "x"}, fd_state())
        self.assertEqual(a["type"], "note")
        self.assertIn("no loaded pack offers goal kind 'deploy'", a["text"])

    def test_new_goal_bad_inputs_and_no_title(self):
        self.assertEqual(one("frontdoor", {"type": "new_goal", "kind": "task", "title": ""}, fd_state())["type"], "note")
        a = one("frontdoor", {"type": "new_goal", "kind": "task", "title": "x", "inputs": [1]}, fd_state())
        self.assertIn("inputs must be an object", a["text"])

    def test_set_inputs(self):
        st = fd_state()
        st.jobs = {"J-2": job("J-2", "done")}
        b = one("frontdoor", {"type": "set_inputs", "goal": "G-1", "set": {"agent": "claude"}}, st)
        self.assertEqual(b["set"], {"agent": "claude"})                 # `agent` is the word now; `ai` kept
        a = one("frontdoor", {"type": "set_inputs", "goal": "G-1", "set": {"ai": "codex", "stacked": None}}, st)
        self.assertEqual(a, {"type": "set_inputs", "goal": "G-1", "set": {"stacked": None, "agent": "codex"}, "reason": ""})

    def test_set_inputs_refusals(self):
        free = fd_state()
        free.jobs = {}
        for action, why, st in (({"goal": "G-1", "set": {"ai": "codex"}}, "J-1 is running on", fd_state()),
                                ({"goal": "G-1", "set": {"stacked": True}}, "J-1 (w) is running", fd_state()),
                                ({"goal": "G-2", "set": {"ai": "codex"}}, "not an open goal", fd_state()),
                                ({"goal": "G-1", "set": {}}, "non-empty", free),
                                ({"goal": "G-1", "set": {"allowed_paths": "src/**"}}, "cannot be changed", free),
                                ({"goal": "G-1", "set": {"mc": "x"}}, "cannot be changed", free),
                                ({"goal": "G-1", "set": {"ai": "other"}}, "agent must be", free)):
            a = one("frontdoor", {"type": "set_inputs", **action}, st)
            self.assertEqual(a["type"], "note", action)
            self.assertIn(why, a["text"])

    def test_send_to_job(self):
        self.assertEqual(one("frontdoor", {"type": "send_to_job", "job": "J-1"}, fd_state())["type"], "send_to_job")

    def test_send_to_dead_or_unknown_job(self):
        for jid, why in (("J-2", "J-2 is done"), ("J-3", "its goal G-2 is parked"), ("J-7", "not a live job")):
            a = one("frontdoor", {"type": "send_to_job", "job": jid}, fd_state())
            self.assertEqual(a["type"], "note")
            self.assertIn(why, a["text"])

    def test_ready_job_of_a_non_live_worker(self):
        s = fd_state()
        s.live_workers = {"w"}
        s.jobs["J-4"] = job("J-4", "ready", worker="idle")
        s.jobs["J-5"] = job("J-5", "ready")
        a = one("frontdoor", {"type": "send_to_job", "job": "J-4"}, s)
        self.assertEqual(a["type"], "note")
        self.assertIn("J-4 waits for worker idle, which is not live", a["text"])
        self.assertEqual(one("frontdoor", {"type": "send_to_job", "job": "J-5"}, s)["type"], "send_to_job")
        s.jobs["J-4"]["state"] = "running"
        self.assertEqual(one("frontdoor", {"type": "send_to_job", "job": "J-4"}, s)["type"], "send_to_job",
                         "a running job is a target whatever its worker")

    def test_answer_question(self):
        self.assertEqual(one("frontdoor", {"type": "answer_question", "question": "Q-1"}, fd_state())["type"],
                         "answer_question")
        self.assertIn("takes an option", one("frontdoor", {"type": "answer_question", "question": "Q-2"},
                                             fd_state())["text"])
        self.assertIn("not waiting on the owner", one("frontdoor", {"type": "answer_question", "question": "Q-3"},
                                                      fd_state())["text"])
        self.assertEqual(one("frontdoor", {"type": "answer_question", "question": "Q-9"}, fd_state())["type"], "note")

    def test_answer_question_with_an_option(self):
        s = fd_state()
        s.questions["Q-2"]["options"] = [{"id": "start", "label": "Start"}, {"id": "skip", "label": "Skip"}]
        a = one("frontdoor", {"type": "answer_question", "question": "Q-2", "option": "skip"}, s)
        self.assertEqual((a["type"], a["option"]), ("answer_question", "skip"))
        self.assertIn("not one of its options",
                      one("frontdoor", {"type": "answer_question", "question": "Q-2", "option": "merge"}, s)["text"])

    def test_reply_is_scrubbed_and_cut(self):
        a = one("frontdoor", {"type": "reply", "text": "token ghp_" + "A1b2" * 10 + " " + "x" * 3000}, fd_state())
        self.assertNotIn("ghp_A1b2", a["text"])
        self.assertLessEqual(len(a["text"]), 1500)
        self.assertEqual(one("frontdoor", {"type": "reply", "text": "  "}, fd_state())["type"], "note")

    def test_none_and_unknown(self):
        self.assertEqual(one("frontdoor", {"type": "none", "reason": "chat"}, fd_state()),
                         {"type": "none", "reason": "chat"})
        self.assertEqual(one("frontdoor", {"type": "park_goal"}, fd_state())["type"], "note")
        self.assertEqual(one("frontdoor", {"kind": "task"}, fd_state())["type"], "note")

    def test_frontdoor_action_cap(self):
        four = [{"type": "new_goal", "kind": "task", "title": f"PR {n}"} for n in (881, 882, 884, 885)]
        out = check("frontdoor", {"actions": four}, fd_state())
        self.assertEqual([a["type"] for a in out], ["new_goal"] * 4)
        limit = MAX_ACTIONS["frontdoor"]
        self.assertEqual(limit, 20)
        over = check("frontdoor", {"actions": [{"type": "none"}] * (limit + 1)}, fd_state())
        self.assertEqual([a["type"] for a in over], ["none"] * limit + ["note"])
        self.assertIn(f"at most {limit}", over[limit]["text"])

    def test_frontdoor_set_inputs_auto_merge_live_and_guarded(self):
        s = fd_state()
        s.goals["G-1"]["workflow"] = "build-one"
        s.auto_merge_workflows = {"build-one"}
        s.auto_merge_workers = {"app-builder"}
        s.goal_workers = {"G-1": "app-builder"}
        # Live toggle works even while a non-talk job of G-1 is running
        a = one("frontdoor", {"type": "set_inputs", "goal": "G-1", "set": {"auto_merge": True}}, s)
        self.assertEqual(a["type"], "set_inputs")
        self.assertEqual(a["set"], {"auto_merge": True})
        # Unsupported worker refuses enabling, allows disabling
        s.goal_workers["G-1"] = "pkg-builder"
        bad = one("frontdoor", {"type": "set_inputs", "goal": "G-1", "set": {"auto_merge": True}}, s)
        self.assertEqual(bad["type"], "note")
        self.assertIn("does not support auto-merge", bad["text"])
        off = one("frontdoor", {"type": "set_inputs", "goal": "G-1", "set": {"auto_merge": False}}, s)
        self.assertEqual(off["type"], "set_inputs")
        self.assertEqual(off["set"], {"auto_merge": False})

    def test_no_actions(self):
        for out in (None, {}, {"actions": []}, {"actions": "x"}):
            self.assertEqual(check("frontdoor", out, fd_state())[0]["type"], "note")


class ManagerCheckTest(unittest.TestCase):
    def test_retry_job(self):
        self.assertEqual(one("manager", {"type": "retry_job", "job": "J-1"}, mg_state())["type"], "retry_job")
        self.assertIn("it is running", one("manager", {"type": "retry_job", "job": "J-2"}, mg_state())["text"])
        self.assertIn("not a job of G-1", one("manager", {"type": "retry_job", "job": "J-9"}, mg_state())["text"])

    def test_resume_job(self):
        self.assertEqual(one("manager", {"type": "resume_job", "job": "J-2"}, mg_state())["type"], "resume_job")
        self.assertIn("it is failed", one("manager", {"type": "resume_job", "job": "J-1"}, mg_state())["text"])

    def test_answer_question(self):
        a = one("manager", {"type": "answer_question", "question": "Q-1", "answer": "port 7624",
                            "source": "CONTRACTS 15"}, mg_state())
        self.assertEqual(a, {"type": "answer_question", "question": "Q-1", "answer": "port 7624",
                             "source": "CONTRACTS 15", "reason": ""})

    def test_answer_refusals(self):
        cases = [("Q-2", "CONTRACTS", "may not answer a product question"),
                 ("Q-3", "CONTRACTS", "only the owner answers an approval question"),
                 ("Q-1", "", "must cite a source"),
                 ("Q-4", "CONTRACTS", "already answered"),
                 ("Q-8", "CONTRACTS", "not a question of G-1")]
        for qid, source, why in cases:
            a = one("manager", {"type": "answer_question", "question": qid, "answer": "x", "source": source},
                    mg_state())
            self.assertEqual(a["type"], "note", qid)
            self.assertIn(why, a["text"])

    def test_ask_you(self):
        a = one("manager", {"type": "ask_you", "text": "Which?", "options": [{"id": "A", "label": "a", "write": "x"},
                                                                          {"id": "B", "label": "b"}]}, mg_state())
        self.assertEqual(a["options"], [{"id": "A", "label": "a"}, {"id": "B", "label": "b"}])
        many = [{"id": str(i), "label": str(i)} for i in range(7)]
        self.assertIn("at most 6 options", one("manager", {"type": "ask_you", "text": "?", "options": many},
                                               mg_state())["text"])
        self.assertEqual(one("manager", {"type": "ask_you", "text": ""}, mg_state())["type"], "note")
        self.assertEqual(one("manager", {"type": "ask_you", "text": "?", "options": "A"}, mg_state())["type"], "note")

    def test_reframe_question(self):
        opts = [{"id": "A", "label": "Use A", "recommended": True, "effect": "Faster rollout"},
                {"id": "B", "label": "Use B"}]
        a = one("manager", {"type": "reframe_question", "question": "Q-1", "text": "Short plain question?",
                            "options": opts, "reason": "clarify for owner"}, mg_state())
        self.assertEqual(a, {"type": "reframe_question", "question": "Q-1", "text": "Short plain question?",
                             "options": opts, "reason": "clarify for owner"})
        no_opts = one("manager", {"type": "reframe_question", "question": "Q-1", "text": "x" * 700,
                                  "reason": "trim"}, mg_state())
        self.assertEqual(no_opts["type"], "reframe_question")
        self.assertLessEqual(len(no_opts["text"]), 600)
        self.assertNotIn("options", no_opts)
        for act, why in (
            ({"question": "Q-9", "text": "Ok?"}, "not a question of G-1"),
            ({"question": "Q-4", "text": "Ok?"}, "already answered"),
            ({"question": "Q-1", "text": "  "}, "text is required"),
            ({"question": "Q-1", "text": "Ok?", "options": [{"id": str(i), "label": str(i)} for i in range(7)]},
             "at most 6 options"),
            ({"question": "Q-1", "text": "Ok?", "options": [
                {"id": "A", "label": "A", "recommended": True},
                {"id": "B", "label": "B", "recommended": True}]}, "at most one recommended"),
        ):
            res = one("manager", {"type": "reframe_question", **act}, mg_state())
            self.assertEqual(res["type"], "note", act)
            self.assertIn(why, res["text"])

    def test_start_step(self):
        self.assertEqual(one("manager", {"type": "start_step", "step": "build"}, mg_state())["type"], "start_step")
        self.assertIn("not in manager_may", one("manager", {"type": "start_step", "step": "review"}, mg_state())["text"])

    def test_park_goal(self):
        self.assertEqual(one("manager", {"type": "park_goal", "reason": "stuck"}, mg_state())["type"], "park_goal")
        s = mg_state()
        s.goal = "G-2"
        self.assertIn("G-2 is parked", one("manager", {"type": "park_goal"}, s)["text"])

    def test_note(self):
        self.assertEqual(one("manager", {"type": "note", "text": "hm"}, mg_state()), {"type": "note", "text": "hm"})

    def test_never(self):
        for t, why in (("drop_goal", "never drops a goal"), ("approve_effect", "never approves an effect"),
                       ("new_goal", "may not do that")):
            a = one("manager", {"type": t}, mg_state())
            self.assertEqual(a["type"], "note")
            self.assertIn(why, a["text"])

    def test_no_goal(self):
        s = mg_state()
        s.goal = None
        self.assertIn("no goal", one("manager", {"type": "park_goal"}, s)["text"])


class TriageAndBriefCheckTest(unittest.TestCase):
    def state(self):
        return State(agent="triage", goal="G-1", goals=GOALS, intake_kinds={"task"}, targets={"https://chat/1"})

    def test_triage(self):
        s = self.state()
        self.assertEqual(one("triage", {"type": "silence"}, s)["type"], "silence")
        self.assertEqual(one("triage", {"type": "draft_reply", "target": "https://chat/1", "text": "ok"}, s)["type"],
                         "draft_reply")
        self.assertIn("not a conversation", one("triage", {"type": "draft_reply", "target": "https://x", "text": "ok"},
                                                s)["text"])
        self.assertEqual(one("triage", {"type": "draft_reply", "target": "https://chat/1", "text": ""}, s)["type"],
                         "note")
        self.assertEqual(one("triage", {"type": "propose_goal", "kind": "task", "title": "t"}, s)["type"],
                         "propose_goal")
        self.assertEqual(one("triage", {"type": "propose_goal", "kind": "zzz", "title": "t"}, s)["type"], "note")
        self.assertEqual(one("triage", {"type": "new_goal", "kind": "task"}, s)["type"], "note")

    def test_brief(self):
        self.assertEqual(check("brief", {"actions": [{"type": "text", "text": " hi "}]}, State(agent="brief")),
                         [{"type": "text", "text": "hi"}])
        self.assertEqual(check("brief", {"actions": [{"type": "reply", "text": "x"}]}, State(agent="brief"))[0]["type"],
                         "note")

    def test_lists(self):
        self.assertEqual(set(ALLOWED), {"frontdoor", "manager", "reframer", "triage", "brief"})
        self.assertEqual(check("other", {"actions": []}, State(agent="other"))[0]["type"], "note")



class ReplyFormatTest(unittest.TestCase):
    """The reply format shows the model every field its actions carry (a real front door turn
    returned a bare `{"type": "new_goal"}` when only `type` was listed)."""

    USED = {
        "frontdoor": ("kind", "title", "inputs", "links", "job", "question", "goal", "set", "text", "reason"),
        "manager": ("job", "question", "answer", "source", "text", "options", "step", "reason"),
        "reframer": ("question", "text", "options", "reason"),
        "triage": ("reason", "target", "text", "kind", "title"),
        "brief": ("text",),
    }

    def test_every_agent_lists_its_fields(self):
        from roci.agents.turn import schema
        self.assertEqual(set(FIELDS), set(ALLOWED))
        for agent, names in self.USED.items():
            sch = schema(ALLOWED[agent], FIELDS[agent])
            self.assertGreaterEqual(sch["properties"]["actions"]["maxItems"], MAX_ACTIONS[agent], agent)
            props = sch["properties"]["actions"]["items"]["properties"]
            self.assertEqual(props["type"]["enum"], list(ALLOWED[agent]))
            for n in names:
                self.assertIn(n, props, f"{agent}.{n}")

    def test_service_passes_the_fields(self):
        import inspect

        from roci.agents import brief, reframer, service
        src = inspect.getsource(service) + inspect.getsource(brief) + inspect.getsource(reframer)
        for agent in ALLOWED:
            self.assertIn(f'schema(ALLOWED["{agent}"], FIELDS["{agent}"])', src)


if __name__ == "__main__":
    unittest.main()
