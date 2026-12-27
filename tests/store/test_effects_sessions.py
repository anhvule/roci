import unittest

from ._util import T0, ev, make_goal, make_job, new_store


class EffectFold(unittest.TestCase):
    def setUp(self):
        self.s = new_store(self)
        self.g = make_goal(self.s)

    def req(self, policy, key=None):
        return self.s.record(ev("effect.requested", {"kind": "linear.comment", "payload": {"t": 1},
                                                     "policy": policy}, goal=self.g, key=key)).body["effect"]

    def test_auto_is_pending_tap_waits(self):
        a = self.req("auto", key="G-1:x:enter:k:1")
        t = self.req("tap")
        self.assertEqual(self.s.get_effect(a)["state"], "pending")
        self.assertEqual(self.s.effect_by_key("G-1:x:enter:k:1")["id"], a)
        self.assertEqual(self.s.get_effect(t)["state"], "waiting_tap")

    def test_approval_only_via_telegram_or_board(self):
        e = self.req("tap")
        r = self.s.record(ev("effect.approved", {"effect": e, "via": "cli"}))
        self.assertIn("only via", r.rejected)
        r = self.s.record(ev("you.tapped", {"ref": e, "option": "send", "via": "cli"}))
        self.assertIn("only via", r.rejected)
        self.assertEqual(self.s.get_effect(e)["state"], "waiting_tap")
        self.s.append(ev("effect.approved", {"effect": e, "via": "board"}))
        self.assertEqual(self.s.get_effect(e)["state"], "pending")

    def test_declined(self):
        e = self.req("tap")
        self.s.append(ev("effect.declined", {"effect": e, "via": "telegram"}))
        self.assertEqual(self.s.get_effect(e)["state"], "declined")

    def test_sent_with_dry_run(self):
        e = self.req("auto")
        self.s.append(ev("effect.sent", {"effect": e, "result": {"ok": 1}, "dry_run": True}))
        eff = self.s.get_effect(e)
        self.assertEqual((eff["state"], eff["result"]), ("sent", {"result": {"ok": 1}, "dry_run": True}))
        self.assertIn("not pending", self.s.record(ev("effect.sent", {"effect": e})).rejected)

    def test_failed_retries_three_times(self):
        e = self.req("auto")
        for attempt in (1, 2, 3):
            self.s.append(ev("effect.failed", {"effect": e, "error": "x", "attempt": attempt, "retryable": True}))
            self.assertEqual(self.s.get_effect(e)["state"], "pending")
        self.s.append(ev("effect.failed", {"effect": e, "error": "x", "attempt": 4, "retryable": True}))
        self.assertEqual(self.s.get_effect(e)["state"], "failed")

    def test_not_retryable_fails_at_once(self):
        e = self.req("auto")
        self.s.append(ev("effect.failed", {"effect": e, "error": "x", "attempt": 1, "retryable": False}))
        self.assertEqual(self.s.get_effect(e)["state"], "failed")

    def test_bad_policy_rejected(self):
        r = self.s.record(ev("effect.requested", {"kind": "k", "policy": "sometimes"}, goal=self.g))
        self.assertIn("bad policy", r.rejected)


class SessionInboxTimerFold(unittest.TestCase):
    def setUp(self):
        self.s = new_store(self)
        self.g = make_goal(self.s)
        self.j = make_job(self.s, self.g)

    def test_session_lifecycle(self):
        sid = self.s.record(ev("session.started", {
            "job": self.j, "attempt": 1, "machine": "m", "backend": "fake", "terminal_name": "g1-x-j1",
            "terminal_address": "a1", "labels": {"roci": "1"}, "agent_session": "u1", "status": "working"})).body["session"]
        s = self.s.get_session(sid)
        self.assertEqual((s["job"], s["labels"], s["status"]), (self.j, {"roci": "1"}, "working"))
        e = self.s.record(ev("session.status", {"session": sid, "status": "idle", "turn": 3}))
        self.assertEqual(e.job, self.j)
        self.assertEqual(e.goal, self.g)
        self.s.append(ev("session.reattached", {"session": sid, "terminal_address": "a2"}))
        self.s.append(ev("session.resumed", {"session": sid, "how": "new_terminal", "terminal_address": "a3"}))
        s = self.s.get_session(sid)
        self.assertEqual((s["status"], s["turn"], s["terminal_address"]), ("idle", 3, "a3"))
        self.assertEqual(self.s.session_for_job(self.j)["id"], sid)
        self.s.append(ev("session.closed", {"session": sid, "reason": "done"}))
        self.assertIsNotNone(self.s.get_session(sid)["closed"])
        self.assertIsNone(self.s.session_for_job(self.j))
        self.assertIn("closed", self.s.record(ev("session.status", {"session": sid, "status": "idle"})).rejected)

    def test_bad_resume_how_rejected(self):
        sid = self.s.record(ev("session.started", {"job": self.j})).body["session"]
        self.assertIn("how", self.s.record(ev("session.resumed", {"session": sid, "how": "magic"})).rejected)

    def test_inbox_queue_and_send_once(self):
        a = self.s.append(ev("session.input.queued", {"job": self.j, "text": "one", "from": "you"}))
        self.s.append(ev("session.input.queued", {"job": self.j, "text": "two", "from": "you"}))
        self.assertEqual([i["text"] for i in self.s.inbox(self.j)], ["one", "two"])
        self.s.append(ev("session.input.sent", {"job": self.j, "input_seq": a, "turn": 2}))
        self.assertEqual([i["text"] for i in self.s.inbox(self.j)], ["two"])
        self.assertIn("already sent", self.s.record(ev("session.input.sent", {"job": self.j, "input_seq": a})).rejected)

    def test_timer_set_and_fire_once(self):
        t = self.s.record(ev("timer.set", {"due": T0, "kind": "wait.after", "ref": "r"}, goal=self.g)).body["timer"]
        self.assertEqual(self.s.list_timers(goal=self.g, fired=False)[0]["id"], t)
        f = self.s.record(ev("timer.fired", {"timer": t}))
        self.assertEqual(f.goal, self.g)
        self.assertTrue(self.s.list_timers(goal=self.g)[0]["fired"])
        self.assertIn("already fired", self.s.record(ev("timer.fired", {"timer": t})).rejected)


class FactsAndHealth(unittest.TestCase):
    def setUp(self):
        self.s = new_store(self)

    def test_linear_and_github_update_linked_goals(self):
        g1 = make_goal(self.s, links={"ticket": "ABC-1"})
        g2 = make_goal(self.s, links={"pr": "https://example.test/o/r/pull/3"})
        make_goal(self.s, links={"ticket": "ABC-2"})
        e = self.s.record(ev("linear.ticket.changed", {"ticket": "ABC-1", "state": "In Progress"}))
        self.assertEqual(e.body["_goals"], [g1])
        self.assertEqual(self.s.touched_goals(e), [g1])
        self.assertEqual(self.s.get_goal(g1)["facts"]["ticket"]["state"], "In Progress")
        self.s.append(ev("github.pr.changed", {"repo": "o/r", "number": 3, "url": "https://example.test/o/r/pull/3",
                                              "checks": "green", "state": "open"}))
        self.s.append(ev("github.pr.merged", {"repo": "o/r", "number": 3, "url": "https://example.test/o/r/pull/3"}))
        f = self.s.get_goal(g2)["facts"]["pr"]
        self.assertEqual((f["checks"], f["state"]), ("green", "merged"))
        self.assertEqual([x.type for x in self.s.goal_events(g2)],
                         ["goal.created", "github.pr.changed", "github.pr.merged"])

    def test_jira_updates_goals_linked_by_key_or_url(self):
        url = "https://acme.atlassian.net/browse/ABC-7"
        by_key = make_goal(self.s, links={"ticket": "ABC-7"})
        by_url = make_goal(self.s, links={"issue": url})
        other = make_goal(self.s, links={"ticket": "ABC-8"})
        e = self.s.record(ev("jira.issue.changed", {"ticket": "ABC-7", "url": url, "state": "In Review",
                                                    "was": "In Progress", "state_type": "started",
                                                    "blocked_by": ["ABC-2"]}))
        self.assertEqual(e.body["_goals"], [by_key, by_url])
        self.assertEqual(self.s.get_goal(by_key)["facts"]["ticket"]["state"], "In Review")
        self.assertEqual(self.s.get_goal(by_key)["facts"]["ticket"]["blocked_by"], ["ABC-2"])
        self.assertEqual(self.s.get_goal(by_url)["facts"]["issue"]["state_type"], "started")
        self.assertEqual(self.s.get_goal(other)["facts"], {})
        # facts merge key by key, as Linear's do
        self.s.append(ev("jira.issue.changed", {"ticket": "ABC-7", "state": "Done", "state_type": "completed"}))
        f = self.s.get_goal(by_key)["facts"]["ticket"]
        self.assertEqual((f["state"], f["was"], f["blocked_by"]), ("Done", "In Progress", ["ABC-2"]))

    def test_jira_event_with_no_key_touches_nothing(self):
        make_goal(self.s, links={"ticket": "ABC-7"})
        e = self.s.record(ev("jira.issue.changed", {"state": "Done"}))
        self.assertFalse(e.body.get("_goals"))

    def test_child_change_touches_parent(self):
        p = make_goal(self.s)
        c = make_goal(self.s, parent=p)
        e = self.s.record(ev("goal.state", {"state": "done"}, goal=c))
        self.assertEqual(self.s.touched_goals(e), [c, p])

    def test_goal_events_include_child_events_listing_the_parent(self):
        p = make_goal(self.s)
        c = make_goal(self.s, parent=p)
        self.s.append(ev("goal.state", {"state": "done"}, goal=c))
        got = [(x.type, x.goal) for x in self.s.goal_events(p)]
        self.assertEqual(got, [("goal.created", p), ("goal.created", c), ("goal.state", c)])
        self.assertEqual([x.type for x in self.s.goal_events(c)], ["goal.created", "goal.state"])

    def test_tick_touches_active_goals(self):
        a = make_goal(self.s)
        b = make_goal(self.s)
        self.s.append(ev("goal.state", {"state": "done"}, goal=b))
        tick = self.s.record(ev("tick", {}, ts="2026-01-01T00:05:00Z"))
        self.assertEqual(self.s.touched_goals(tick), [a])

    def test_pause_and_health(self):
        self.s.append(ev("core.paused", {"scope": "dev"}))
        self.assertTrue(self.s.paused("dev"))
        self.assertFalse(self.s.paused("core"))
        self.s.append(ev("core.paused", {}))
        self.assertTrue(self.s.paused())
        self.s.append(ev("core.resumed", {}))
        self.s.append(ev("core.resumed", {"scope": "dev"}))
        self.assertFalse(self.s.paused("dev"))
        self.s.append(ev("runner.online", {"machine": "m5"}))
        self.assertEqual(self.s.kv_get("fold:runner:m5"), T0)


if __name__ == "__main__":
    unittest.main()
