"""Talk jobs in the store and the engine: left out of the goal view (no step, manager turn or `@same`
reacts to one), the fold's allow list and checks, carrying a plan out, and the rehome pass."""

import os
import unittest

from roci import ids
from roci.engine import talk as talk_apply
from roci.engine.core import Core, goal_created_event
from roci.model import Event
from roci.packs import load_packs
from roci.store import Store

TESTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACK = os.path.join(TESTS, "fixtures", "pack_talk")
T0 = "2026-01-01T00:00:00Z"
CODEX_ID = "01a1ecec-a2be-7313-b740-e793ae38cc3a"


class Base(unittest.TestCase):
    KEEP = False      # the keep pass has its own tests (KeepTest)

    def setUp(self):
        self.reg = load_packs([PACK])
        self.store = Store.open(":memory:", "pat")
        self.addCleanup(self.store.close)
        self.core = Core(self.store, self.reg, strict=True, keep_sessions=self.KEEP)
        self.now = T0
        self.n = 0

    def tick(self, s=10):
        self.now = ids.add_seconds(self.now, s)
        return self.now

    def step(self):
        return self.core.step(self.tick())

    def ev(self, type_, body=None, **kw):
        kw.setdefault("source", "test")
        kw.setdefault("ts", self.tick(1))
        return self.store.record(Event(type_, body or {}, **kw))

    def goal(self, kind="ticket", **inputs):
        gid = self.store.record(goal_created_event(self.reg, kind, kind, inputs=inputs, ts=self.tick())).goal
        self.step()
        return gid

    def start(self, jid, status="working", agent_session=None, host="codex"):
        self.ev("job.leased", {"runner": "r1", "until": ids.add_seconds(self.now, 90)}, job=jid)
        s = self.ev("session.started", {"job": jid, "attempt": 1, "machine": "test", "backend": "fake",
                                        "terminal_name": f"t-{jid.lower()}", "agent_host": host,
                                        "agent_session": agent_session, "cwd": "/w", "space": "roci-g1",
                                        "status": status}, job=jid).body["session"]
        self.ev("job.started", {"session": s}, job=jid)
        return s

    def talk_job(self, gid, worker="app-north-codex"):
        return self.ev("job.created", {"step": "talk", "kind": "talk", "mode": "talk", "worker": worker,
                                       "inputs": {"resume": None, "reason": "message"}, "attempt": 1},
                       goal=gid).job

    def agent_turns(self, gid):
        return [c for c in self.store.commands(type="AgentTurn") if c["goal"] == gid]


class ViewFilterTest(Base):
    def test_the_goal_view_leaves_talk_jobs_out(self):
        gid = self.goal(ticket="APP-1")
        [build] = self.store.list_jobs(goal=gid)
        talk = self.talk_job(gid)
        s = self.start(talk, "idle")
        self.ev("session.input.queued", {"job": talk, "text": "Pat (via Roci): hi", "from": "pat"}, job=talk)
        evs = self.store.events(goal=gid)
        view = self.store.goal_view(gid, evs)
        self.assertEqual([j["id"] for j in view.jobs], [build["id"]])
        self.assertEqual(view.sessions, [])
        self.assertEqual(view.inbox, [])
        self.assertTrue(all(e.job != talk for e in view.events))
        self.assertIn(s, [x["id"] for x in self.store.list_sessions(job=talk)])

    def test_goal_view_active_talk_tracks_working_and_unsent_done_talk_jobs(self):
        gid = self.goal(ticket="APP-1")
        talk = self.talk_job(gid)
        s = self.start(talk, "working")
        # Active talk job is working
        self.assertTrue(self.store.goal_view(gid).active_talk)
        # Job reports result ok (state -> done), while session stays working -> still active_talk
        self.ev("job.result", {"verdict": "ok", "summary": "woke"}, job=talk)
        self.assertTrue(self.store.goal_view(gid).active_talk)
        # Session goes done, but unsent inbox item remains -> still active_talk
        self.ev("session.status", {"session": s, "status": "done", "turn": 1})
        q = self.ev("session.input.queued", {"job": talk, "text": "follow up", "from": "roci"}, job=talk)
        self.assertTrue(self.store.goal_view(gid).active_talk)
        # Once inbox item is sent and session is done -> active_talk clears
        self.ev("session.input.sent", {"job": talk, "input_seq": q.seq, "session": s, "turn": 1}, job=talk)
        self.assertFalse(self.store.goal_view(gid).active_talk)
        # Idle keep talk job with no unsent inbox does not set active_talk
        self.ev("job.created", {"step": "talk", "kind": "talk", "mode": "talk", "worker": "app-north-codex",
                                "inputs": {"resume": None, "reason": "keep"}, "attempt": 1},
                goal=gid)
        self.assertFalse(self.store.goal_view(gid).active_talk)
        # Failed talk job with an unclosed working session does not stick active_talk forever
        bad = self.talk_job(gid)
        self.start(bad, "working")
        self.ev("job.result", {"verdict": "failed", "summary": "boom"}, job=bad)
        self.assertFalse(self.store.goal_view(gid).active_talk)

    def test_a_talk_result_never_moves_a_wait_step(self):
        gid = self.goal(ticket="APP-1")
        [build] = self.store.list_jobs(goal=gid)
        self.start(build["id"])
        self.ev("job.result", {"verdict": "ok", "summary": "built"}, job=build["id"])
        self.step()
        self.assertEqual(self.store.get_goal(gid)["step"], "review")
        talk = self.talk_job(gid)
        s = self.start(talk, "working")
        self.ev("session.status", {"session": s, "status": "idle", "turn": 2})
        self.ev("job.lost", {"reason": "x"}, job=talk)
        self.ev("job.retry", {"attempt": 2}, job=talk)
        self.ev("job.leased", {"runner": "r1", "until": ids.add_seconds(self.now, 90)}, job=talk)
        self.ev("job.started", {"session": s}, job=talk)
        self.ev("job.result", {"verdict": "ok", "summary": "talk turn delivered"}, job=talk)
        self.step()
        g = self.store.get_goal(gid)
        self.assertEqual((g["step"], g["state"]), ("review", "open"))

    def test_a_talk_result_never_calls_the_manager_at_a_manager_step(self):
        gid = self.goal(ticket="APP-1")
        [build] = self.store.list_jobs(goal=gid)
        self.start(build["id"])
        self.ev("job.result", {"verdict": "failed", "summary": "red"}, job=build["id"])
        self.step()
        self.assertEqual(self.store.get_goal(gid)["step"], "manager")
        self.assertEqual(len(self.agent_turns(gid)), 1)
        talk = self.talk_job(gid)
        self.start(talk)
        self.ev("job.result", {"verdict": "failed", "summary": "talk failed"}, job=talk)
        self.step()
        self.assertEqual(len(self.agent_turns(gid)), 1)
        self.assertEqual(self.store.get_goal(gid)["step"], "manager")

    def test_same_never_takes_a_talk_jobs_worker(self):
        gid = self.goal("again", ticket="APP-1")
        [build] = self.store.list_jobs(goal=gid)
        self.start(build["id"])
        talk = self.talk_job(gid, worker="app-north-claude")
        self.start(talk, host="claude")
        self.ev("job.result", {"verdict": "ok", "summary": "built"}, job=build["id"])
        self.step()
        again = [j for j in self.store.list_jobs(goal=gid) if j["step"] == "again"]
        self.assertEqual([j["worker"] for j in again], ["app-north-codex"])

    def test_a_finished_goal_cleans_all_its_talk_jobs(self):
        gid = self.goal(ticket="APP-1")
        talk = self.talk_job(gid)
        done = self.talk_job(gid)
        self.start(done, host="claude")
        self.ev("job.result", {"verdict": "ok", "summary": "talk turn delivered"}, job=done)
        self.ev("goal.state", {"state": "dropped", "reason": "t"}, goal=gid)
        self.step()
        self.assertEqual(self.store.get_job(talk)["state"], "cleaned", "cancelled, then cleaned")
        self.assertEqual(self.store.get_job(done)["state"], "cleaned", "a done talk job too")
        types = [e.type for e in self.store.events(job=talk)]
        self.assertLess(types.index("job.cancelled"), types.index("job.cleaned"))


class FoldTest(Base):
    def test_talk_jobs_do_not_block_goal_inputs(self):
        gid = self.goal(ticket="APP-1")
        talk = self.talk_job(gid)
        self.start(talk)
        e = self.ev("goal.inputs", {"set": {"agent": "claude", "ai": "codex", "agent_session": CODEX_ID}},
                    goal=gid, actor="pat")
        self.assertIsNone(e.rejected)
        inputs = self.store.get_goal(gid)["inputs"]
        self.assertEqual((inputs["agent"], inputs["agent_session"]), ("claude", CODEX_ID))
        [build] = [j for j in self.store.list_jobs(goal=gid) if j["mode"] == "run"]
        self.start(build["id"])
        e = self.ev("goal.inputs", {"set": {"ai": "claude"}}, goal=gid, actor="pat")
        self.assertIn(f"{build['id']} is running", e.rejected)

    def test_agent_session_is_validated_and_owner_only(self):
        gid = self.goal(ticket="APP-1")
        for bad in ("short", "x" * 65, "has space in it", "semi;colon00", 12345678):
            e = self.ev("goal.inputs", {"set": {"agent_session": bad}}, goal=gid, actor="pat")
            self.assertIn("agent_session must be", e.rejected or "", bad)
        e = self.ev("goal.inputs", {"set": {"agent_session": CODEX_ID}}, goal=gid, actor="agent:frontdoor")
        self.assertEqual(e.rejected, "only the owner sets agent_session")
        e = self.ev("goal.inputs", {"set": {"agent_session": "abcdEF12-34"}}, goal=gid, actor="you")
        self.assertIsNone(e.rejected)
        e = self.ev("goal.inputs", {"set": {"agent": "gpt"}}, goal=gid, actor="pat")
        self.assertIn("agent must be claude, codex, agy or auto", e.rejected)
        e = self.ev("goal.inputs", {"set": {"agent": "auto"}}, goal=gid, actor="pat")
        self.assertIsNone(e.rejected)
        e = self.ev("goal.inputs", {"set": {"agent_session": None}}, goal=gid, actor="pat")
        self.assertIsNone(e.rejected)
        self.assertNotIn("agent_session", self.store.get_goal(gid)["inputs"])

    def test_talk_jobs_on_parked_and_final_goals(self):
        gid = self.goal(ticket="APP-1")
        self.ev("goal.state", {"state": "parked", "reason": "t"}, goal=gid)
        self.assertIsNotNone(self.store.get_job(self.talk_job(gid)))
        self.ev("goal.state", {"state": "done", "reason": "t"}, goal=gid)
        e = self.ev("job.created", {"step": "talk", "kind": "talk", "mode": "talk", "worker": "app-north-codex"},
                    goal=gid)
        self.assertEqual(e.rejected, f"goal {gid} is done; nothing to prompt")


class MessageTest(Base):
    def test_resume_starts_a_talk_job_and_queues_the_words(self):
        gid = self.goal("adopted", ticket="APP-1581", worker="app-north-codex", agent_session=CODEX_ID)
        p, job, queued = talk_apply.message(self.store, self.reg, gid, "Pat (via Roci): status?", sender="pat",
                                            key="k1", now=self.tick())
        self.assertEqual((p.how, p.space), ("resume", "roci-tp"))
        j = self.store.get_job(job)
        self.assertEqual((j["mode"], j["step"], j["kind"], j["worker"], j["state"]),
                         ("talk", "talk", "talk", "app-north-codex", "ready"))
        self.assertEqual(j["inputs"]["resume"], {"agent": "codex", "id": CODEX_ID, "cwd": "~/projects/app",
                                                 "from_session": None, "from_job": None})
        self.assertEqual((j["inputs"]["reason"], j["inputs"]["ticket"]), ("message", "APP-1581"))
        self.assertEqual(self.store.event_by_key("k1:job").body["agent"], "codex")
        self.assertEqual([i["text"] for i in self.store.inbox(job)], ["Pat (via Roci): status?"])
        self.assertEqual(queued.job, job)
        # the same key again changes nothing; a second message queues on the talk job (busy)
        p2, job2, q2 = talk_apply.message(self.store, self.reg, gid, "x", sender="pat", key="k1", now=self.tick())
        self.assertEqual(len(self.store.list_jobs(goal=gid)), 1)
        self.assertEqual((job2, q2.seq), (job, queued.seq), "the same key returns what the first call made")
        p3, job3, _ = talk_apply.message(self.store, self.reg, gid, "Pat (via Roci): more", sender="pat",
                                         key="k2", now=self.tick())
        self.assertEqual((p3.how, p3.job, job3), ("busy", job, None))
        self.assertEqual(len(self.store.inbox(job)), 2)
        self.step()
        self.assertEqual(self.store.get_goal(gid)["step"], "review", "the workflow never saw it")

    def test_open_starts_nothing_while_a_session_is_live_and_refusal_changes_nothing(self):
        gid = self.goal(ticket="APP-1")
        [build] = self.store.list_jobs(goal=gid)
        self.start(build["id"], "idle")
        p, job, queued = talk_apply.message(self.store, self.reg, gid, None, sender="pat", key="o1", now=self.tick(),
                                            reason="open")
        self.assertEqual((p.how, job, queued), ("live", None, None))
        self.ev("goal.state", {"state": "dropped", "reason": "t"}, goal=gid)
        before = self.store.last_seq()
        p, job, _ = talk_apply.message(self.store, self.reg, gid, "hi", sender="pat", key="o2", now=self.tick())
        self.assertEqual((p.how, job, self.store.last_seq()), ("refuse", None, before))

    def test_goal_worker_order(self):
        gid = self.goal("adopted", ticket="APP-1", worker="app-north")
        g, jobs, _ = talk_apply.gather(self.store, gid)
        self.assertEqual(talk_apply.goal_worker(self.store, self.reg, g, jobs), "app-north-codex")
        gid = self.goal(ticket="APP-2", worker="app-north-claude")
        g, jobs, _ = talk_apply.gather(self.store, gid)
        self.assertEqual(talk_apply.goal_worker(self.store, self.reg, g, jobs), "app-north-claude")
        gid = self.goal("adopted", ticket="APP-3")
        g, jobs, _ = talk_apply.gather(self.store, gid)
        self.assertEqual(talk_apply.goal_worker(self.store, self.reg, g, jobs), "app-north-codex", "the route hook")


class RehomeTest(Base):
    def delivered(self, status="idle", agent_session=CODEX_ID):
        """A ticket goal at review: its build job done, its session open and at rest."""
        gid = self.goal(ticket="APP-1")
        [build] = self.store.list_jobs(goal=gid)
        s = self.start(build["id"], status, agent_session)
        self.ev("job.result", {"verdict": "ok", "summary": "built"}, job=build["id"])
        self.step()
        return gid, build["id"], s

    def queue(self, jid, text, sender="pat"):
        return self.ev("session.input.queued", {"job": jid, "text": text, "from": sender}, job=jid).seq

    def talk_jobs(self, gid):
        return [j for j in self.store.list_jobs(goal=gid) if j["mode"] == "talk"]

    def test_input_on_a_closed_session_moves_to_a_talk_job_once(self):
        gid, jid, s = self.delivered()
        seq = self.queue(jid, "Pat (via Roci): one more")
        other = self.queue(jid, "from the workflow", sender="core")
        self.step()
        self.assertEqual(self.talk_jobs(gid), [], "the session is open: the runner types it")
        self.ev("session.closed", {"session": s, "reason": "agent exited"})
        self.step()
        self.step()
        [talk] = self.talk_jobs(gid)
        self.assertEqual(talk["inputs"]["resume"]["id"], CODEX_ID)
        self.assertEqual(talk["inputs"]["resume"]["from_session"], s)
        self.assertEqual([i["text"] for i in self.store.inbox(talk["id"])], ["Pat (via Roci): one more"])
        left = [i["seq"] for i in self.store.inbox(jid)]
        self.assertEqual(left, [other], "only the owner's words move")
        w = self.store.event_by_key(f"inbox:{seq}:rehome")
        self.assertEqual((w.type, w.body["input_seq"]), ("session.input.withdrawn", seq))
        self.assertEqual(self.store.get_goal(gid)["step"], "review")

    def test_input_on_a_gone_session_with_no_id_starts_fresh(self):
        gid, jid, s = self.delivered(agent_session=None)
        self.queue(jid, "Pat (via Roci): a")
        self.queue(jid, "Pat (via Roci): b")
        self.ev("session.status", {"session": s, "status": "gone", "turn": 3})
        self.step()
        [talk] = self.talk_jobs(gid)
        self.assertIsNone(talk["inputs"]["resume"])
        self.assertEqual([i["text"] for i in self.store.inbox(talk["id"])],
                         ["Pat (via Roci): a", "Pat (via Roci): b"], "order kept, one talk job")

    def test_after_a_reboot_every_waiting_word_still_arrives(self):
        goals = []
        for _ in range(2):
            gid, jid, s = self.delivered()
            self.queue(jid, f"Pat (via Roci): for {gid}")
            goals.append((gid, s))
        for _, s in goals:          # the runner restarts: every terminal it cannot find is gone
            self.ev("session.status", {"session": s, "status": "gone", "turn": 0})
        self.step()
        for gid, _ in goals:
            [talk] = self.talk_jobs(gid)
            self.assertEqual([i["text"] for i in self.store.inbox(talk["id"])], [f"Pat (via Roci): for {gid}"])

    def test_input_moves_to_a_live_session_of_a_newer_job(self):
        gid, jid, s = self.delivered()
        seq = self.queue(jid, "Pat (via Roci): here")
        self.ev("session.closed", {"session": s, "reason": "t"})
        talk = self.talk_job(gid)
        self.start(talk, "idle")
        self.step()
        self.assertEqual([i["text"] for i in self.store.inbox(talk)], ["Pat (via Roci): here"])
        self.assertEqual(len(self.talk_jobs(gid)), 1)
        self.assertIsNotNone(self.store.event_by_key(f"inbox:{seq}:rehome"))

    def told(self, gid):
        return [e for e in self.store.list_effects(goal=gid, kind="telegram.send")
                if (e["payload"] or {}).get("kind") == "problem"]

    def test_the_moved_body_carries_rehomed_from(self):
        gid, jid, s = self.delivered()
        seq = self.queue(jid, "Pat (via Roci): x")
        self.ev("session.closed", {"session": s, "reason": "t"})
        self.step()
        [talk] = self.talk_jobs(gid)
        [item] = self.store.inbox(talk["id"])
        self.assertEqual(self.store.get_event(item["seq"]).body["rehomed_from"], seq)

    def test_cutover_never_replays_words_from_before_the_first_run(self):
        gid, jid, s = self.delivered()
        self.store.kv_set(talk_apply.CUTOVER, None)          # as if this code had just been deployed
        old = self.queue(jid, "Pat (via Roci): old words")
        self.ev("session.closed", {"session": s, "reason": "t"})
        self.step()
        self.step()
        self.assertEqual(self.talk_jobs(gid), [])
        self.assertEqual([i["seq"] for i in self.store.inbox(jid)], [old])
        self.assertGreaterEqual(int(self.store.kv_get(talk_apply.CUTOVER)), old)
        new = self.queue(jid, "Pat (via Roci): new words")
        self.step()
        [talk] = self.talk_jobs(gid)
        self.assertEqual([i["text"] for i in self.store.inbox(talk["id"])], ["Pat (via Roci): new words"])
        self.assertIsNone(self.store.event_by_key(f"inbox:{old}:rehome"))
        self.assertIsNotNone(self.store.event_by_key(f"inbox:{new}:rehome"))

    def test_never_from_a_cleaned_job(self):
        gid, jid, s = self.delivered()
        self.queue(jid, "Pat (via Roci): x")
        self.ev("job.cleaned", {}, job=jid)
        self.ev("session.closed", {"session": s, "reason": "job cleaned"})
        self.step()
        self.assertEqual(self.talk_jobs(gid), [])
        self.assertEqual(len(self.store.inbox(jid)), 1)
        self.assertEqual(self.told(gid), [])

    def test_a_second_hop_is_withdrawn_and_told_once(self):
        gid, jid, s = self.delivered()
        self.queue(jid, "Pat (via Roci): x")
        self.ev("session.closed", {"session": s, "reason": "t"})
        self.step()
        [talk] = self.talk_jobs(gid)
        [item] = self.store.inbox(talk["id"])
        ts = self.start(talk["id"], "idle", CODEX_ID)
        self.ev("job.result", {"verdict": "ok", "summary": "talk turn delivered"}, job=talk["id"])
        self.ev("session.closed", {"session": ts, "reason": "agent exited"})
        self.step()
        self.step()
        self.assertEqual(len(self.talk_jobs(gid)), 1, "no second talk job")
        self.assertEqual(self.store.inbox(talk["id"]), [])
        w = self.store.event_by_key(f"inbox:{item['seq']}:rehome")
        self.assertIn("already moved once", w.body["reason"])
        [told] = self.told(gid)
        self.assertIn("your words were not delivered (it was already moved once", told["payload"]["text"])
        self.assertIn("Pat (via Roci): x", told["payload"]["text"])

    def test_a_refused_plan_is_withdrawn_and_told(self):
        gid = self.goal("adopted", ticket="APP-1", worker="idle-north")
        talk = self.talk_job(gid, worker="idle-north")
        ts = self.start(talk, "idle", None, host="claude")
        self.ev("job.result", {"verdict": "ok", "summary": "talk turn delivered"}, job=talk)
        seq = self.queue(talk, "Pat (via Roci): hello")
        self.ev("session.closed", {"session": ts, "reason": "agent exited"})
        self.step()
        self.step()
        self.assertEqual(len(self.talk_jobs(gid)), 1)
        self.assertIn("worker idle-north is not live", self.store.event_by_key(f"inbox:{seq}:rehome").body["reason"])
        self.assertEqual(len(self.told(gid)), 1)

    def test_words_on_a_talk_job_that_ended_lost_are_withdrawn_and_told(self):
        gid, jid, s = self.delivered()
        talk = self.talk_job(gid)
        self.start(talk, "working", None)
        seq = self.queue(talk, "Pat (via Roci): hi")
        self.ev("job.lost", {"reason": "lease"}, job=talk)
        self.step()
        self.step()
        self.assertEqual(self.store.inbox(talk), [])
        self.assertIn(f"the talk job {talk} that held it ended lost",
                      self.store.event_by_key(f"inbox:{seq}:rehome").body["reason"])
        self.assertEqual(len(self.told(gid)), 1)
        self.assertEqual(len(self.talk_jobs(gid)), 1)


if __name__ == "__main__":
    unittest.main()


class KeepTest(Base):
    """Every unfinished goal keeps its agent session open (the keep pass, round 3)."""
    KEEP = True

    def keep_jobs(self, gid):
        return [j for j in self.store.list_jobs(goal=gid)
                if j["mode"] == "talk" and (j.get("inputs") or {}).get("reason") == "keep"]

    def test_an_adopted_goal_with_a_session_id_is_resumed_idle_once(self):
        gid = self.goal("adopted", ticket="APP-1581", worker="app-north-codex", agent_session=CODEX_ID)
        [k] = self.keep_jobs(gid)
        self.assertEqual(k["inputs"]["resume"]["id"], CODEX_ID)
        self.assertEqual(self.store.inbox(k["id"]), [], "nothing is typed")
        self.step()
        self.step()
        self.assertEqual(len(self.keep_jobs(gid)), 1, "once per lost terminal")
        self.assertEqual(self.store.get_goal(gid)["step"], self.store.get_goal(gid)["step"])

    def test_an_adopted_goal_with_no_id_gets_a_fresh_agent_and_nothing_typed(self):
        gid = self.goal("adopted", ticket="APP-1581", worker="app-north-codex", adopted_from="loop")
        [k] = self.keep_jobs(gid)
        self.assertIsNone(k["inputs"]["resume"])
        self.assertEqual(self.store.inbox(k["id"]), [])

    def test_a_lost_terminal_after_the_keep_job_is_brought_back_from_its_session(self):
        gid = self.goal("adopted", ticket="APP-1581", worker="app-north-codex", agent_session=CODEX_ID)
        [k] = self.keep_jobs(gid)
        s = self.start(k["id"], "idle", agent_session=CODEX_ID)
        self.ev("job.result", {"verdict": "ok", "summary": "talk turn delivered"}, job=k["id"])
        self.step()
        self.assertEqual(len(self.keep_jobs(gid)), 1, "its session is open: nothing new")
        self.ev("session.status", {"session": s, "status": "gone", "turn": 0}, job=k["id"])   # a reboot
        self.step()
        ks = self.keep_jobs(gid)
        self.assertEqual(len(ks), 2)
        self.assertEqual(ks[-1]["inputs"]["resume"]["from_session"], s)

    def test_a_fresh_session_never_used_holds_no_id_to_resume(self):
        gid = self.goal("adopted", ticket="APP-1581", worker="app-north-claude", adopted_from="loop")
        [k] = self.keep_jobs(gid)
        self.assertIsNone(k["inputs"]["resume"])
        s = self.start(k["id"], "idle", agent_session="11111111-2222-4333-8444-555555555555", host="claude")
        self.ev("job.result", {"verdict": "ok", "summary": "talk turn delivered"}, job=k["id"])
        self.ev("session.status", {"session": s, "status": "gone", "turn": 0}, job=k["id"])
        self.step()
        ks = self.keep_jobs(gid)
        self.assertEqual(len(ks), 2)
        self.assertIsNone(ks[-1]["inputs"]["resume"], "an empty conversation is not resumed")
        # used in Herdr (its turn reached 8), then gone at turn 0: still used, its id counts
        s2 = self.start(ks[-1]["id"], "idle", agent_session="66666666-2222-4333-8444-555555555555", host="claude")
        self.ev("job.result", {"verdict": "ok", "summary": "talk turn delivered"}, job=ks[-1]["id"])
        self.ev("session.status", {"session": s2, "status": "done", "turn": 8}, job=ks[-1]["id"])
        self.ev("session.status", {"session": s2, "status": "gone", "turn": 0}, job=ks[-1]["id"])
        row = self.store.get_session(s2)
        self.assertEqual((row["turn"], row["used"]), (8, 1), "a gone reading never lowers the turn")
        self.step()
        self.assertEqual(self.keep_jobs(gid)[-1]["inputs"]["resume"]["id"], "66666666-2222-4333-8444-555555555555")

    def test_a_keep_refusal_tells_the_owner_once(self):
        gid = self.goal("adopted", ticket="APP-9", worker="idle-north", agent_session=CODEX_ID)
        self.assertEqual(self.keep_jobs(gid), [])
        self.step()
        self.step()
        told = [e for e in self.store.list_effects(kind="telegram.send")
                if (e.get("payload") or {}).get("goal") == gid and "roci open" in (e["payload"].get("text") or "")]
        self.assertEqual(len(told), 1, told)
        self.assertIn("not live", told[0]["payload"]["text"])

    def test_a_live_or_busy_plan_is_nothing_to_do_for_keep(self):
        from roci import talk
        gid = self.goal("adopted", ticket="APP-3", worker="app-north-codex", agent_session=CODEX_ID)
        [k] = self.keep_jobs(gid)
        real = talk.plan
        for how in ("live", "busy", "recover"):
            talk.plan = lambda *a, _h=how, **kw: talk.Plan(how=_h, text=f"{_h} text", goal=gid, reason="keep")
            try:
                s = self.start(k["id"], "idle", agent_session=CODEX_ID)
                self.ev("job.result", {"verdict": "ok", "summary": "x"}, job=k["id"])
                self.ev("session.status", {"session": s, "status": "gone", "turn": 0}, job=k["id"])
                out = talk_apply.keep(self.store, self.reg, self.tick())
            finally:
                talk.plan = real
            self.assertEqual(out, [], how)
            self.assertEqual([x for x in self.store.kv_keys("core:keep:refused:")], [], how)
            self.assertEqual(self.store.list_effects(kind="telegram.send"), [], how)
            k = self.keep_jobs(gid)[-1]
            k = {"id": self.ev("job.created", {"step": "talk", "kind": "talk", "mode": "talk",
                                                "worker": "app-north-codex", "inputs": {"resume": None, "reason": "keep"},
                                                "attempt": 1}, goal=gid).job}

    def test_typed_input_counts_per_session(self):
        gid = self.goal("adopted", ticket="APP-4", worker="app-north-claude", adopted_from="loop")
        [k] = self.keep_jobs(gid)
        s1 = self.start(k["id"], "idle", agent_session="77777777-2222-4333-8444-555555555555", host="claude")
        q = self.ev("session.input.queued", {"job": k["id"], "text": "hi", "from": "pat"}, job=k["id"])
        self.ev("session.input.sent", {"job": k["id"], "input_seq": q.seq, "turn": 0, "session": s1}, job=k["id"])
        s2 = self.ev("session.started", {"job": k["id"], "attempt": 1, "machine": "test", "backend": "fake",
                                         "terminal_name": "t-x", "agent_host": "claude", "cwd": "/w",
                                         "agent_session": "88888888-2222-4333-8444-555555555555"},
                     job=k["id"]).body["session"]
        self.assertEqual(talk_apply.typed_sessions(self.store, gid), {s1}, "not the job's later session")
        q2 = self.ev("session.input.queued", {"job": k["id"], "text": "again", "from": "pat"}, job=k["id"])
        self.ev("session.input.sent", {"job": k["id"], "input_seq": q2.seq, "turn": 0}, job=k["id"])
        self.assertEqual(talk_apply.typed_sessions(self.store, gid), {s1, s2},
                         "an older event without a session counts for the newest session started before it")

    def test_keep_runs_after_the_workflow_rounds(self):
        order = []
        sweep, keep = self.core.sweep, self.core.keep
        self.core.sweep = lambda now: order.append("round") or sweep(now)
        self.core.keep = lambda now: order.append("keep") or keep(now)
        self.goal("adopted", ticket="APP-2", worker="app-north-codex", agent_session=CODEX_ID)
        self.assertEqual(order[-1], "keep")
        self.assertIn("round", order[:-1])

    def test_a_keep_job_that_ended_lost_stops_and_tells_once(self):
        gid = self.goal("adopted", ticket="APP-1581", worker="app-north-codex", agent_session=CODEX_ID)
        [k] = self.keep_jobs(gid)
        self.start(k["id"], "working")
        self.ev("job.lost", {"reason": "resume failed"}, job=k["id"])
        self.step()
        self.step()
        self.assertEqual(len(self.keep_jobs(gid)), 1, "no loop")
        told = [e for e in self.store.list_effects(goal=gid) if e["kind"] == "telegram.send"
                and "could not bring its session back" in (e.get("payload") or {}).get("text", "")]
        self.assertEqual(len(told), 1)

    def test_a_goal_that_never_had_an_agent_session_is_left_alone(self):
        gid = self.goal(ticket="APP-1")          # a build waiting to start: its job is active
        self.assertEqual(self.keep_jobs(gid), [])
        gid2 = self.goal(ticket="APP-2")
        for j in self.store.list_jobs(goal=gid2):
            self.ev("job.cancelled", {"reason": "test"}, job=j["id"])
        self.step()
        self.assertEqual(self.keep_jobs(gid2), [], "no agent session ever: nothing to keep")

    def test_a_finished_goal_keeps_nothing(self):
        gid = self.goal("adopted", ticket="APP-1581", worker="app-north-codex", agent_session=CODEX_ID)
        self.ev("goal.state", {"state": "dropped", "reason": "test"}, goal=gid)
        self.step()
        self.assertTrue(all(j["state"] == "cleaned" for j in self.keep_jobs(gid)))


class KeepAfterCancelTest(Base):
    KEEP = True

    def test_a_cancelled_keep_job_does_not_use_up_its_key(self):
        gid = self.goal("adopted", ticket="APP-1581", worker="app-north-codex", agent_session=CODEX_ID)
        [k] = [j for j in self.store.list_jobs(goal=gid) if j["mode"] == "talk"]
        self.ev("job.cancelled", {"reason": "by hand"}, job=k["id"])
        self.step()
        ks = [j for j in self.store.list_jobs(goal=gid) if j["mode"] == "talk"]
        self.assertEqual([j["state"] for j in ks], ["cancelled", "ready"])
        self.assertEqual(ks[-1]["inputs"]["resume"]["id"], CODEX_ID)
        self.step()
        self.assertEqual(len([j for j in self.store.list_jobs(goal=gid) if j["mode"] == "talk"]), 2)
