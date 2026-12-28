"""The talk plan (`roci.talk`), pure: every branch of the six steps, the agent helper, rehome items."""

import os
import unittest

from roci import talk
from roci.packs import load_packs

TESTS = os.path.dirname(os.path.abspath(__file__))
PACK = os.path.join(TESTS, "fixtures", "pack_talk")
CODEX_ID = "01a1ecec-a2be-7313-b740-e793ae38cc3a"
CLAUDE_ID = "0726e9b9-da90-4433-b276-899770f5976e"
LIVE = {"app-north-codex", "app-north-claude", "app-north"}


def goal(gid="G-9", state="open", space="roci-dev", **inputs):
    return {"id": gid, "state": state, "space": space, "step": "review", "workflow": "adopt",
            "inputs": inputs}


def job(jid, state="running", worker="app-north-codex", mode="run", machine=None):
    return {"id": jid, "goal": "G-9", "state": state, "worker": worker, "mode": mode, "kind": mode,
            "step": "talk" if mode == "talk" else "build", "machine": machine}


def session(sid, jid, status="idle", host="codex", agent_session=None, closed=None, cwd="/w/app",
            terminal="g9-app-north-codex-j1"):
    return {"id": sid, "job": jid, "status": status, "agent_host": host, "agent_session": agent_session,
            "closed": closed, "cwd": cwd, "terminal_name": terminal, "space": "roci-dev", "machine": "m5"}


class PlanTest(unittest.TestCase):
    reg = load_packs([PACK])

    def plan(self, g, jobs=(), sessions=(), worker=None, reason="message", live=LIVE):
        return talk.plan(g, list(jobs), list(sessions), self.reg, worker, reason=reason, live_workers=live)

    # 1. final
    def test_final_goal_refuses(self):
        for state in ("done", "dropped"):
            p = self.plan(goal(state=state), [job("J-1", "done")], [session("S-1", "J-1")], "app-north-codex")
            self.assertEqual((p.how, p.text), ("refuse", f"G-9 is {state}; nothing to prompt."))
            self.assertFalse(p.new_job)

    # 2. the newest active job
    def test_active_job_at_rest_is_live(self):
        p = self.plan(goal(), [job("J-1")], [session("S-1", "J-1", "idle", agent_session=CODEX_ID)])
        self.assertEqual((p.how, p.job, p.session, p.agent, p.terminal), ("live", "J-1", "S-1", "codex",
                                                                            "g9-app-north-codex-j1"))
        self.assertEqual(p.text, "G-9: I will type this into J-1's Codex session 01a1ecec (terminal "
                                 "g9-app-north-codex-j1, space roci-dev); it is at rest.")
        self.assertEqual(self.plan(goal(), [job("J-1")], [session("S-1", "J-1", "done")]).how, "live")

    def test_active_job_working_is_busy(self):
        p = self.plan(goal(), [job("J-1")], [session("S-1", "J-1", "working", agent_session=CODEX_ID)])
        self.assertEqual(p.how, "busy")
        self.assertEqual(p.text, "G-9: J-1's Codex session 01a1ecec (terminal g9-app-north-codex-j1, space "
                                 "roci-dev) is working; your words wait until it is at rest.")
        self.assertFalse(p.new_job)

    def test_active_job_gone_is_recovered(self):
        p = self.plan(goal(), [job("J-1")], [session("S-1", "J-1", "gone", agent_session=CODEX_ID)])
        self.assertEqual((p.how, p.job), ("recover", "J-1"))
        self.assertEqual(p.text, "G-9: J-1's terminal is gone; the runner brings its Codex session 01a1ecec "
                                 "back in space roci-dev first, then types this.")

    def test_active_job_with_no_session_yet(self):
        p = self.plan(goal(), [job("J-1", "ready")], [])
        self.assertEqual((p.how, p.job), ("busy", "J-1"))
        self.assertIn("has not started its session yet", p.text)

    def test_ready_job_of_a_worker_that_is_not_live_refuses(self):
        p = self.plan(goal(), [job("J-1", "ready", worker="idle-north")], [])
        self.assertEqual(p.how, "refuse")
        self.assertEqual(p.text, "G-9: J-1 waits for worker idle-north, which is not live, so nothing would "
                                 "read your words; nothing was sent.")

    def test_an_active_talk_job_counts_and_cleanup_does_not(self):
        jobs = [job("J-1", "done"), job("J-2", "ready", mode="talk"), job("J-3", "running", mode="cleanup")]
        p = self.plan(goal(), jobs, [session("S-1", "J-1", "gone", closed=None)])
        self.assertEqual((p.how, p.job), ("busy", "J-2"))

    # 3. an open session of a finished job
    def test_done_job_with_an_open_session_is_live(self):
        p = self.plan(goal(), [job("J-1", "done")], [session("S-1", "J-1", "idle", agent_session=CODEX_ID)])
        self.assertEqual((p.how, p.job, p.session), ("live", "J-1", "S-1"))
        self.assertEqual(p.text, "G-9: I will type this into the open Codex session 01a1ecec (terminal "
                                 "g9-app-north-codex-j1, space roci-dev) of J-1 (done) when it is at rest.")

    def test_done_job_on_a_backend_without_a_rest_status_promises_no_typing(self):
        s = {**session("S-1", "J-1", "working", agent_session=CODEX_ID), "backend": "tmux"}
        p = self.plan(goal(), [job("J-1", "done")], [s])
        self.assertEqual((p.how, p.job, p.session), ("live", "J-1", "S-1"))
        self.assertNotIn("when it is at rest", p.text)
        self.assertIn("You are told if it is not typed.", p.text)
        for backend in ("hc", "fake"):
            self.assertTrue(self.plan(goal(), [job("J-1", "done")], [{**s, "backend": backend}]).text.endswith(
                "of J-1 (done) when it is at rest."), backend)
        self.assertNotIn("told", self.plan(goal(), [job("J-1", "done")], [s], reason="open").text)

    def test_newest_open_session_wins_over_older_ones(self):
        jobs = [job("J-1", "done"), job("J-2", "done", worker="app-north-claude")]
        sessions = [session("S-1", "J-1", "idle"), session("S-2", "J-2", "idle", host="claude",
                                                             agent_session=CLAUDE_ID, terminal="t2")]
        p = self.plan(goal(), jobs, sessions)
        self.assertEqual((p.job, p.agent), ("J-2", "claude"))
        self.assertIn("Claude session 0726e9b9", p.text)

    def test_failed_lost_cancelled_jobs_with_unclosed_sessions_are_not_live(self):
        for state in ("lost", "failed", "cancelled", "cleaned"):
            jobs = [
                job("J-1", "done", worker="app-north-claude"),
                job("J-2", state, worker="app-north-claude", mode="talk"),
            ]
            sessions = [
                session("S-1", "J-1", "closed", host="claude", agent_session=CLAUDE_ID, closed="t"),
                session("S-2", "J-2", "working", host="claude", agent_session=CLAUDE_ID, closed=None),
            ]
            p = self.plan(goal(ticket="APP-1"), jobs, sessions, "app-north-claude")
            self.assertEqual(p.how, "resume", state)
            self.assertIsNone(p.job, state)
            self.assertEqual(p.resume["id"], CLAUDE_ID, state)

    # 4. a known agent session id
    def test_g9_shaped_adopted_goal_resumes_its_codex_session(self):
        g = goal(ticket="APP-1581", worker="app-north-codex", agent_session=CODEX_ID)
        p = self.plan(g, [], [], "app-north-codex")
        self.assertEqual(p.how, "resume")
        self.assertEqual(p.text, "G-9 has no live session; I will resume its Codex session 01a1ecec in a new "
                                 "terminal in space roci-dev and send this.")
        self.assertEqual(p.resume, {"agent": "codex", "id": CODEX_ID, "cwd": "~/projects/app",
                                    "from_session": None, "from_job": None})
        self.assertEqual((p.worker, p.agent, p.agent_title), ("app-north-codex", "codex", "Codex"))
        self.assertTrue(p.new_job)
        inputs = talk.talk_inputs(p, g)
        self.assertEqual((inputs["ticket"], inputs["reason"], inputs["resume"]["id"]), ("APP-1581", "message",
                                                                                         CODEX_ID))

    def test_g8_shaped_adopted_goal_resumes_its_claude_session(self):
        g = goal("G-8", ticket="APP-1335", worker="app-north-claude", agent_session=CLAUDE_ID)
        p = self.plan(g, [], [], "app-north-claude", reason="open")
        self.assertEqual(p.text, "G-8 has no live session; I will resume its Claude session 0726e9b9 in a new "
                                 "terminal in space roci-dev and you can open it.")
        self.assertEqual(p.resume["agent"], "claude")

    def test_a_closed_session_with_an_id_is_resumed_from(self):
        jobs = [job("J-1", "done")]
        sessions = [session("S-1", "J-1", "closed", host="claude", agent_session=CLAUDE_ID, closed="t",
                            cwd="/w/run")]
        p = self.plan(goal(), [{**jobs[0], "worker": "app-north-claude"}], sessions, "app-north-claude")
        self.assertEqual(p.how, "resume")
        self.assertEqual(p.resume, {"agent": "claude", "id": CLAUDE_ID, "cwd": "/w/run", "from_session": "S-1",
                                    "from_job": "J-1"})
        self.assertEqual((p.session, p.machine), ("S-1", "m5"))

    def test_a_session_id_beats_the_goal_input(self):
        g = goal(agent_session="ffffffff-0000")
        sessions = [session("S-1", "J-1", "gone", agent_session=CODEX_ID)]
        p = self.plan(g, [job("J-1", "done")], sessions, "app-north-codex")
        self.assertEqual(p.resume["id"], CODEX_ID)

    def test_an_unknown_agent_is_not_resumed_by_id(self):
        sessions = [session("S-1", "J-1", "gone", host="none", agent_session="abcdefgh")]
        p = self.plan(goal(ticket="APP-1"), [job("J-1", "done")], sessions, "app-north-codex")
        self.assertEqual(p.how, "fresh")
        g = goal(agent_session=CODEX_ID)          # no agent word and no worker: unknown agent
        self.assertEqual(self.plan(g, [], [], None).how, "refuse")

    def test_a_session_id_with_no_worker_or_a_worker_not_live_refuses(self):
        g = goal(agent=" Codex ", agent_session=CODEX_ID)
        p = self.plan(g, [], [], None)
        self.assertEqual((p.how, p.text), ("refuse", "G-9 has a Codex session 01a1ecec but no worker to resume "
                                                     "it on; nothing was sent."))
        p = self.plan(goal(worker="idle-north", agent_session=CLAUDE_ID), [], [], "idle-north")
        self.assertEqual(p.how, "refuse")
        self.assertIn("worker idle-north is not live", p.text)

    # 5. a worker that reloads the run
    def test_fresh_runs_the_workers_resume_command(self):
        g = goal(ticket="APP-1581", worker="app-north-codex")
        p = self.plan(g, [], [], "app-north-codex")
        self.assertEqual((p.how, p.command, p.cwd), ("fresh", "$app-north APP-1581", "~/projects/app"))
        self.assertEqual(p.text, "G-9 has no live session and no session id; I will open a fresh Codex session "
                                 "in ~/projects/app (a new terminal in space roci-dev) and send this (nothing else "
                                 "is typed). To reload the run there, type `$app-north APP-1581`.")
        self.assertIsNone(talk.talk_inputs(p, g)["resume"])
        p = self.plan(g, [], [], "app-north-codex", reason="open")
        self.assertIn("; nothing is typed. To reload the run there, type `$app-north APP-1581`.", p.text)
        p = self.plan(g, [], [], "app-north-codex", reason="keep")
        self.assertEqual((p.how, p.space), ("fresh", "roci-dev"))

    def test_fresh_takes_the_newest_jobs_machine_unless_the_goal_names_one(self):
        jobs = [job("J-1", "done", machine="m5"), job("J-2", "cancelled", machine="laptop")]
        p = self.plan(goal(ticket="APP-1"), jobs, [], "app-north-codex")
        self.assertEqual((p.how, p.machine), ("fresh", "laptop"))
        p = self.plan(goal(ticket="APP-1", machine="m5"), jobs, [], "app-north-codex")
        self.assertEqual(p.machine, "m5")
        p = self.plan(goal(agent_session=CODEX_ID, worker="app-north-codex"), jobs, [], "app-north-codex")
        self.assertEqual((p.how, p.machine), ("resume", "laptop"))

    def test_fresh_refuses_a_command_with_an_unknown_placeholder(self):
        p = self.plan(goal(worker="app-north-codex"), [], [], "app-north-codex")       # no ticket
        self.assertEqual((p.how, p.command), ("refuse", None))
        self.assertEqual(p.text, "G-9: the app-north-codex resume command needs {ticket}, which this goal does not "
                                 "have; nothing was sent.")

    def test_fresh_refuses_an_unknown_or_idle_worker(self):
        p = self.plan(goal(ticket="X"), [], [], "nobody")
        self.assertEqual((p.how, p.text), ("refuse", "G-9: no loaded pack defines worker nobody; nothing was sent."))
        p = self.plan(goal(ticket="X"), [], [], "idle-north")
        self.assertEqual(p.how, "refuse")

    # 6. nothing
    def test_nothing_to_reach_refuses(self):
        p = self.plan(goal(), [], [], None)
        self.assertEqual((p.how, p.text), ("refuse", "G-9 has no session, no session id and no worker I could "
                                                     "start; nothing was sent."))

    def test_open_texts_for_a_live_session(self):
        p = self.plan(goal(), [job("J-1")], [session("S-1", "J-1", "idle", agent_session=CODEX_ID)], reason="open")
        self.assertEqual(p.text, "G-9 is live: J-1's Codex session 01a1ecec (terminal g9-app-north-codex-j1, "
                                 "space roci-dev).")
        self.assertEqual(p.reason, "open")


class AgentTest(unittest.TestCase):
    reg = load_packs([PACK])

    def test_pick_agent_order(self):
        self.assertEqual(talk.pick_agent(session={"agent_host": "codex"}).title, "Codex")
        self.assertIsNone(talk.pick_agent(session={"agent_host": "none"}))
        g = {"inputs": {"agent": "claude", "ai": "codex", "worker": "app-north-codex"}}
        self.assertEqual(talk.pick_agent(goal=g).name, "claude")
        g = {"inputs": {"ai": "codex", "worker": "app-north-claude"}}
        self.assertEqual(talk.pick_agent(goal=g).name, "codex")
        self.assertEqual(talk.pick_agent(goal={"inputs": {"worker": "app-north-claude"}}).name, "claude")
        self.assertEqual(talk.pick_agent(goal={"inputs": {}}, worker="x-codex").name, "codex")
        self.assertEqual(talk.pick_agent(self.reg, goal={"inputs": {}}, worker="app-north").name, "codex")
        self.assertIsNone(talk.pick_agent(goal={"inputs": {"worker": "app-north"}}))
        self.assertTrue(talk.pick_agent(goal={"inputs": {"ai": "codex"}}).resumes_by_id)

    def test_short_and_command(self):
        self.assertEqual(talk.short(CODEX_ID), "01a1ecec")
        self.assertEqual(talk.short(""), "")
        a = talk.pick_agent(goal={"inputs": {"ai": "claude"}})
        self.assertEqual(talk.render_command("{prefix}app-north {ticket}{mc_flag}", {"inputs": {"ticket": "T-1"}},
                                             a), "/app-north T-1")
        self.assertEqual(talk.render_command("$app {missing}", {"inputs": {}}, None), "$app {missing}")


class RehomeItemsTest(unittest.TestCase):
    def items(self, jobs, sessions, inbox, g=None, **kw):
        return [(i["seq"], why) for i, why in talk.rehome_items(g or goal(), jobs, sessions, inbox, {"pat", "you"},
                                                               **kw)]

    @staticmethod
    def inbox(*rows):
        return [{"seq": seq, "job": jid, "sender": sender, "sent": False} for seq, jid, sender in rows]

    def test_only_owner_input_on_a_done_job_with_no_live_session(self):
        jobs = [job("J-1", "done"), job("J-2", "running"), job("J-3", "failed"), job("J-4", "done", mode="cleanup"),
                job("J-5", "done", mode="talk")]
        sessions = [session("S-1", "J-1", "gone"), session("S-2", "J-2", "gone"),
                    session("S-3", "J-3", "closed", closed="t"), session("S-4", "J-4", "gone"),
                    session("S-5", "J-5", "closed", closed="t")]
        inbox = self.inbox((1, "J-1", "pat"), (2, "J-1", "core"), (3, "J-2", "pat"), (4, "J-3", "pat"),
                           (6, "J-4", "pat"), (7, "J-5", "you"))
        inbox.append({"seq": 5, "job": "J-1", "sender": "pat", "sent": True})
        self.assertEqual(self.items(jobs, sessions, inbox), [(1, None), (7, None)])

    def test_never_from_cancelled_cleaned_failed_lost_run_jobs_or_jobs_with_no_session(self):
        inbox = self.inbox((1, "J-1", "pat"))
        for state in ("cancelled", "cleaned", "failed", "lost"):
            self.assertEqual(self.items([job("J-1", state)], [session("S-1", "J-1", "gone")], inbox), [], state)
        self.assertEqual(self.items([job("J-1", "done")], [], inbox), [], "never had a session")
        self.assertEqual(self.items([job("J-1", "done")], [session("S-1", "J-1", "idle")], inbox), [])

    def test_refusals_carry_a_reason(self):
        inbox = self.inbox((1, "J-1", "pat"))
        gone = [session("S-1", "J-1", "gone")]
        [(seq, why)] = self.items([job("J-1", "done")], gone, inbox, goal(state="dropped"))
        self.assertEqual(why, "G-9 is dropped")
        [(seq, why)] = self.items([job("J-1", "done")], gone, inbox, hopped={1})
        self.assertEqual(why, "it was already moved once from a closed session")
        for state in ("failed", "lost"):
            [(seq, why)] = self.items([job("J-1", state, mode="talk")], [], inbox)
            self.assertEqual(why, f"the talk job J-1 that held it ended {state}")

    def test_rehome_reports_non_owner_input_on_failed_or_lost_talk_job(self):
        inbox = self.inbox((1, "J-1", "roci"), (2, "J-1", "answer:Q-1"))
        for state in ("failed", "lost"):
            got = self.items([job("J-1", state, mode="talk")], [], inbox)
            self.assertEqual(got, [
                (1, f"the talk job J-1 that held it ended {state}"),
                (2, f"the talk job J-1 that held it ended {state}"),
            ])

    def test_cutover(self):
        inbox = self.inbox((4, "J-1", "pat"), (5, "J-1", "pat"))
        got = self.items([job("J-1", "done")], [session("S-1", "J-1", "gone")], inbox, cutover=4)
        self.assertEqual(got, [(5, None)])


class OwnSpaceTest(unittest.TestCase):
    class _Pack:
        def __init__(self, space):
            self.space = space

        def space_policy(self, kind):
            return self.space.get(kind) or self.space.get("default") or "shared"

    class _Reg:
        def __init__(self, pack):
            self._pack = pack

        def pack(self, name):
            return self._pack if name == "dev" else None

    def setUp(self):
        self.reg = self._Reg(self._Pack({"ticket": "builds", "mc": "mc", "feature": "per_goal"}))

    def test_a_goal_with_a_work_type_space_keeps_it(self):
        self.assertEqual(talk.own_space({"id": "G-5", "pack": "dev", "kind": "ticket", "space": "roci-builds"},
                                        self.reg), "roci-builds")

    def test_a_goal_from_before_work_types_gets_the_current_policy(self):
        self.assertEqual(talk.own_space({"id": "G-5", "pack": "dev", "kind": "mc", "space": "roci-dev"},
                                        self.reg), "roci-mc")

    def test_a_per_goal_kind_gets_its_own_space(self):
        self.assertEqual(talk.own_space({"id": "G-5", "pack": "dev", "kind": "feature", "space": "@own"},
                                        self.reg), "roci-g5")
        self.assertEqual(talk.own_space("G-7"), "roci-g7")

    def test_space_by_input_upgrades_shared_and_keeps_legacy_per_goal(self):
        from roci.model import Pack
        pack = Pack(name="dev", version="1", path="/virtual/dev",
                    space={"ticket": "builds", "feature": "per_goal"}, space_by_input="topic")
        reg = self._Reg(pack)
        self.assertEqual(talk.own_space({"id": "G-5", "pack": "dev", "kind": "ticket",
                                         "space": "roci-builds", "inputs": {"topic": "earn-tab"}}, reg),
                         "roci-s-earn-tab")
        self.assertEqual(talk.own_space({"id": "G-5", "pack": "dev", "kind": "ticket",
                                         "space": "roci-g4", "inputs": {"topic": "earn-tab"}}, reg),
                         "roci-g4")
        self.assertEqual(talk.own_space({"id": "G-5", "pack": "dev", "kind": "ticket",
                                         "space": "roci-builds", "inputs": {}}, reg),
                         "roci-builds")


if __name__ == "__main__":
    unittest.main()
