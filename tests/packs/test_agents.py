"""Agents as a setting (CONTRACTS § 8): the agent registry, workers that run on several agents,
aliases that pin an agent, `pick_agent` and its refusals, the job's `agent` (engine, fold, old
databases) and how the API and CLI show it."""

import os
import sqlite3
import tempfile
import unittest

from roci.cli import text
from roci.engine.sim import Simulator
from roci.model import Pack, running_refusal
from roci.packs import (LoadError, bind_worker, check_registry, load_builtin_agents, parse_agent,
                        parse_worker)
from roci.store import Store

from ..engine._util import UNTIL

FLOW = {"name": "flow", "handles": ["thing"], "start": "build", "step": {
    "build": {"type": "job", "worker": "@route", "on": {"ok": "clean", "partial": "end.parked",
                                                         "failed": "end.dropped", "lost": "manager"}},
    "clean": {"type": "job", "worker": "@same", "mode": "cleanup",
              "on": {"ok": "end.done", "partial": "end.done", "failed": "manager", "lost": "manager"}}}}


def route(view):
    return view.inputs.get("worker") or "build"


def make_registry():
    from types import SimpleNamespace
    from roci.packs import parse_workflow
    p = Pack(name="t", version="1", path="/virtual/t")
    p.hooks = SimpleNamespace(route=route)
    for d in ({"name": "build", "backend": "fake", "agents": ["codex", "claude"], "aliases": ["build-codex", "build-claude"],
               "kickoff": "{prefix}build {ticket}", "resume": "{prefix}build {ticket}",
               "args": {"codex": ["-c", "model=gpt-x"], "claude": ["--model", "claude-x"]}, "live": True},
              {"name": "review", "backend": "fake", "agents": ["claude"], "aliases": ["review-claude"],
               "kickoff": "{prefix}review {ticket}", "args": {"claude": ["--model", "claude-x"]}},
              {"name": "plain", "backend": "fake", "args": ["/bin/echo", "hi"]},
              {"name": "old", "backend": "fake", "host": "codex", "args": ["-m", "x"]}):
        w = parse_worker(d, f"/virtual/t/workers/{d['name']}.toml", "t")
        p.workers[w.name] = w
    wf = parse_workflow(FLOW, "/virtual/t/workflows/flow.toml", "t", p.hooks)
    p.workflows[wf.name] = wf
    return check_registry([p])


class RegistryTest(unittest.TestCase):
    def setUp(self):
        self.reg = make_registry()

    def test_the_core_pack_ships_claude_and_codex(self):
        ag = load_builtin_agents()
        self.assertEqual(set(ag), {"claude", "codex", "agy"})
        self.assertEqual((ag["claude"].prefix, ag["claude"].session, ag["claude"].login_fix),
                         ("/", "assign", "claude auth login"))
        self.assertEqual((ag["codex"].prefix, ag["codex"].session, ag["codex"].base_args, ag["codex"].model_check),
                         ("$", "lookup", ["--no-daemon"], "codex_cache"))
        self.assertEqual((ag["agy"].prefix, ag["agy"].session, ag["agy"].prompt_flag, ag["agy"].resume_args),
                         ("/", "lookup", "-i", ["--conversation", "{id}"]))
        self.assertEqual(set(self.reg.agents), {"claude", "codex", "agy"})

    def test_smoke_agent_includes_agy_and_respects_agents_off(self):
        from roci.packs import load_packs
        core_pack = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                                 "packs", "core")
        reg = load_packs([core_pack])
        w = reg.worker("smoke-agent")
        self.assertEqual(w.agents, ["claude", "codex", "agy"])
        self.assertIn("agy", w.agent_args)
        reg_off = load_packs([core_pack], agents_off=["agy"])
        w_off = reg_off.worker("smoke-agent")
        self.assertEqual(w_off.agents, ["claude", "codex"])
        self.assertNotIn("agy", w_off.agent_args)

    def test_agent_by_name_or_word(self):
        self.assertEqual(self.reg.agent("Codex").name, "codex")
        self.assertEqual(self.reg.agent(" gpt ").name, "codex")
        self.assertEqual(self.reg.agent("opus").name, "claude")
        self.assertEqual(self.reg.agent("gemini").name, "agy")
        self.assertEqual(self.reg.agent("antigravity").name, "agy")
        self.assertIsNone(self.reg.agent("unknown-ai"))
        self.assertIsNone(self.reg.agent(""))

    def test_parse_agent_checks_its_fields(self):
        ok = parse_agent({"name": "x", "program": "x", "session": "lookup", "resume_args": ["r", "{id}"]}, "/v/x.toml")
        self.assertEqual((ok.title, ok.prefix), ("X", "/"))
        for bad in ({"name": "x"}, {"name": "X", "program": "x"}, {"name": "x", "program": "x", "session": "maybe"},
                    {"name": "x", "program": "x", "session": "lookup"},
                    {"name": "x", "program": "x", "session": "assign", "resume_args": ["{id}"]},
                    {"name": "x", "program": "x", "colour": "red"}):
            with self.assertRaises(LoadError, msg=bad):
                parse_agent(bad, "/v/x.toml")

    def test_a_worker_names_its_agents_and_args_per_agent(self):
        w = self.reg.worker("build")
        self.assertEqual((w.agents, w.default_agent, w.host), (["codex", "claude"], "codex", "codex"))
        self.assertEqual(w.args, ["-c", "model=gpt-x"])
        self.assertEqual(w.kickoff, "$build {ticket}")
        c = self.reg.worker("build", agent="claude")
        self.assertEqual((c.host, c.args, c.kickoff, c.resume), ("claude", ["--model", "claude-x"],
                                                                 "/build {ticket}", "/build {ticket}"))
        self.assertIs(self.reg.worker("build", agent="unknown-ai"), w)      # an agent it lacks: the default
        self.assertEqual(self.reg.worker("old").agents, ["codex"])       # `host = "codex"` still loads
        self.assertEqual((self.reg.worker("plain").agents, self.reg.worker("plain").host), ([], "none"))
        self.assertIs(bind_worker(self.reg.worker("plain"), self.reg.agent("claude")), self.reg.worker("plain"))

    def test_worker_file_errors(self):
        for bad in ({"name": "a", "backend": "f", "agents": []},
                    {"name": "a", "backend": "f", "agents": ["claude", "claude"]},
                    {"name": "a", "backend": "f", "agents": ["claude"], "host": "claude"},
                    {"name": "a", "backend": "f", "agents": ["claude"], "args": {"codex": []}},
                    {"name": "a", "backend": "f", "args": {"claude": []}}):
            with self.assertRaises(LoadError, msg=bad):
                parse_worker(bad, "/v/a.toml")
        p = Pack(name="t", version="1", path="/virtual/t")
        w = parse_worker({"name": "a", "backend": "f", "agents": ["unknown-ai"]}, "/v/a.toml", "t")
        p.workers[w.name] = w
        with self.assertRaises(LoadError) as cm:
            check_registry([p])
        self.assertIn("no loaded pack defines agent 'unknown-ai'", str(cm.exception))

    def test_aliases_pin_an_agent(self):
        w, pin = self.reg.resolve("build-claude")
        self.assertEqual((w.name, pin), ("build", "claude"))
        self.assertEqual(self.reg.resolve("build")[1], None)
        self.assertEqual(self.reg.resolve("nope"), (None, None))
        self.assertEqual(self.reg.canonical("build-claude"), "build")
        self.assertEqual(self.reg.worker("build-claude").host, "claude")
        self.assertEqual(self.reg.cap_key("build-codex"), "build")

    def test_pick_agent(self):
        pick = self.reg.pick_agent
        self.assertEqual(pick("build", {}), ("codex", None))                       # the default
        self.assertEqual(pick("build-claude", {}), ("claude", None))               # the alias pins
        self.assertEqual(pick("build-claude", {"ai": "codex"}), ("codex", None))   # inputs win
        self.assertEqual(pick("build", {"agent": "claude", "ai": "codex"}), ("claude", None))
        self.assertEqual(pick("build", {"agent": "gpt"}), ("codex", None))         # a word
        self.assertEqual(pick("build", {}, pin="claude"), ("claude", None))
        self.assertEqual(pick("plain", {"agent": "claude"}), (None, None))         # a plain program
        self.assertEqual(pick("review", {"agent": "codex"}),
                         (None, "review runs only on Claude; it cannot run on Codex."))
        self.assertEqual(pick("build", {"agent": "unknown-ai"})[1],
                         "the agent 'unknown-ai' is not known (known: agy, claude, codex).")
        self.assertIn("no loaded pack defines worker", pick("ghost", {})[1])

    def test_job_agent_reads_old_jobs(self):
        ja = self.reg.job_agent
        self.assertEqual(ja({"worker": "build", "agent": "claude"}), "claude")
        self.assertEqual(ja({"worker": "build-codex"}), "codex")
        self.assertEqual(ja({"worker": "build-claude"}), "claude")
        self.assertEqual(ja({"worker": "build"}), "codex")
        self.assertIsNone(ja({"worker": "plain"}))
        self.assertEqual(self.reg.job_view({"id": "J-1", "worker": "build-claude"}),
                         {"id": "J-1", "worker": "build", "agent": "claude"})

    def test_running_refusal_text(self):
        self.assertEqual(running_refusal("J-12", "build", "running", "codex"),
                         "J-12 is running on Codex; the new agent applies to a job not started yet or to a "
                         "retry. Stop or finish J-12 first. (A follow-up message to the goal keeps resuming "
                         "the agent of its existing session.)")
        self.assertIn("on Claude;", running_refusal("J-1", "build-claude", "waiting"))


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.reg = make_registry()
        self.sim = Simulator(self.reg)
        self.addCleanup(self.sim.store.close)

    def start(self, **inputs):
        g = self.sim.start_goal("flow", title="t", inputs={"ticket": "T-1", **inputs})
        return g, [c for c in self.sim.commands if c["type"] == "StartJob"]

    def test_start_job_carries_the_canonical_worker_and_the_agent(self):
        _, starts = self.start(worker="build-claude")
        self.assertEqual((starts[-1]["worker"], starts[-1]["agent"]), ("build", "claude"))
        j = self.sim.store.list_jobs()[-1]
        self.assertEqual((j["worker"], j["agent"]), ("build", "claude"))

    def test_same_keeps_the_agent_of_the_job_it_repeats(self):
        g, _ = self.start(agent="claude")
        j = self.sim.store.list_jobs(goal=g)[-1]["id"]
        self.sim.feed({"type": "job.leased", "job": j, "body": {"runner": "r1", "until": UNTIL}})
        self.sim.feed({"type": "job.started", "job": j, "body": {"session": "S-1"}})
        self.sim.feed({"type": "job.result", "job": j, "body": {"verdict": "ok", "summary": "s"}})
        self.sim.store.record({"type": "goal.inputs", "goal": g, "source": "cli", "body": {"set": {"agent": "codex"}}})
        self.sim.step()
        clean = self.sim.store.list_jobs(goal=g)[-1]
        self.assertEqual((clean["step"], clean["worker"], clean["agent"]), ("clean", "build", "claude"))

    def test_a_worker_that_lacks_the_agent_gets_no_job(self):
        g, starts = self.start(worker="review", agent="codex")
        self.assertEqual(starts, [])
        self.assertEqual(self.sim.store.list_jobs(goal=g), [])
        goto = [c for c in self.sim.commands if c["type"] == "Advance" and c["to"] == "manager"]
        self.assertIn("review runs only on Claude; it cannot run on Codex.", goto[-1]["reason"])

    def test_a_reroute_moves_worker_and_agent(self):
        g, _ = self.start(worker="build")
        j = self.sim.store.list_jobs(goal=g)[-1]
        self.assertEqual(j["agent"], "codex")
        self.sim.store.record({"type": "goal.inputs", "goal": g, "source": "cli", "body": {"set": {"agent": "claude"}}})
        self.sim.step()
        j = self.sim.store.get_job(j["id"])
        self.assertEqual((j["worker"], j["agent"]), ("build", "claude"))
        ev = self.sim.store.events(job=j["id"], type="job.worker")[-1]
        self.assertEqual((ev.body["agent"], ev.body["was_agent"]), ("claude", "codex"))

    def test_the_fold_refuses_a_new_agent_while_a_job_runs(self):
        g, _ = self.start(worker="build")
        j = self.sim.store.list_jobs(goal=g)[-1]["id"]
        self.sim.feed({"type": "job.leased", "job": j, "body": {"runner": "r1", "until": UNTIL}})
        ev = self.sim.store.record({"type": "goal.inputs", "goal": g, "source": "cli", "body": {"set": {"agent": "claude"}}})
        self.assertIn(f"{j} is leased on Codex; the new agent applies", ev.body["_rejected"])
        ev = self.sim.store.record({"type": "goal.inputs", "goal": g, "source": "cli", "body": {"set": {"stacked": True}}})
        self.assertIn(f"job {j} (build) is leased", ev.body["_rejected"])


class OldDatabaseTest(unittest.TestCase):
    OLD_JOBS = """CREATE TABLE jobs(id TEXT PRIMARY KEY, goal TEXT, step TEXT, kind TEXT, worker TEXT, mode TEXT,
      state TEXT, attempt INTEGER, inputs TEXT, result TEXT, machine TEXT, auto_merge INTEGER, waiting_on TEXT,
      lease_owner TEXT, lease_until TEXT, session TEXT, progress TEXT, created TEXT, updated TEXT)"""

    def test_open_adds_the_agent_column_and_rebuild_fills_it(self):
        d = tempfile.mkdtemp(prefix="roci-old-db-")
        path = os.path.join(d, "roci.db")
        c = sqlite3.connect(path)
        c.execute(self.OLD_JOBS)
        c.execute("INSERT INTO jobs(id, goal, worker, state) VALUES('J-50', 'G-50', 'build-codex', 'done')")
        c.commit()
        c.close()
        st = Store.open(path)
        try:
            cols = [r[1] for r in st.conn.execute("PRAGMA table_info(jobs)").fetchall()]
            self.assertIn("agent", cols)
            old = st.get_job("J-50")
            self.assertIsNone(old["agent"])
            self.assertEqual(make_registry().job_view(old)["agent"], "codex")
            st.record({"type": "goal.created", "source": "test", "body": {
                "kind": "thing", "pack": "t", "workflow": "flow", "title": "t", "inputs": {}, "links": {},
                "space": "s", "step": "build"}})
            ev = st.record({"type": "job.created", "goal": "G-1", "source": "test", "body": {
                "step": "build", "worker": "build", "agent": "claude", "attempt": 1}})
            self.assertEqual(st.get_job(ev.job)["agent"], "claude")
            st.rebuild()
            self.assertEqual(st.get_job(ev.job)["agent"], "claude")
        finally:
            st.close()
        Store.open(path).close()                    # a second open adds nothing twice


class ShownTest(unittest.TestCase):
    def test_worker_and_agent_in_now_goal_and_why(self):
        job = {"id": "J-12", "state": "running", "worker": "build", "agent": "codex", "goal": "G-9", "step": "build"}
        now = text.format_now({"time": "2026-11-22T10:00:00Z", "jobs": [job]})
        self.assertIn("J-12  running  build · codex  G-9", now)
        goal = text.format_goal({"goal": {"id": "G-9", "title": "t"}, "jobs": [job]})
        self.assertIn("build · codex", goal)
        why = text.format_why(job, [{"seq": 1, "type": "job.created", "job": "J-12", "ts": "",
                                     "body": {"step": "build", "worker": "build", "agent": "codex", "attempt": 1}}])
        self.assertIn("worker build · codex) is running", why)
        self.assertIn("for build · codex (attempt 1)", why)
        self.assertEqual(text.worker_agent({"worker": "plain"}), "plain")

    def test_workers_list(self):
        out = text.format_workers([{"name": "build", "agents": ["codex", "claude"], "cap": 4, "live": True,
                                    "aliases": ["build-codex"]},
                                   {"name": "plain", "agents": [], "cap": 1, "live": False, "aliases": []}])
        self.assertIn("build   codex*, claude", out)
        self.assertIn("plain   (program)", out)
        self.assertIn("* = the agent", out)


if __name__ == "__main__":
    unittest.main()
