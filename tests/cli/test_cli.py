import io
import os
import socket
import subprocess
import sys
import types
import unittest
from unittest.mock import patch

from roci.cli import main
from roci.cli.main import CORE_DIR

from ._util import SAMPLE, ServerCase


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def run(argv, env=None):
    out, err = io.StringIO(), io.StringIO()
    rc = main(argv, env=dict(env or {}), out=out, err=err)
    return rc, out.getvalue(), err.getvalue()


class Refusals(unittest.TestCase):
    def test_answer_refused_inside_a_job(self):
        rc, out, err = run(["answer", "Q-1", "yes"], {"ROCI_JOB": "J-1", "ROCI_URL": "http://127.0.0.1:9"})
        self.assertEqual(rc, 2)
        self.assertIn("refused inside a job session", err)
        self.assertIn("ROCI_JOB=J-1", err)
        self.assertIn("answering a question is the owner's call", err)

    def test_say_and_msg_refused_inside_a_job(self):
        for argv in (["say", "hi"], ["msg", "J-2", "hi"]):
            rc, _, err = run(argv, {"ROCI_JOB": "J-1"})
            self.assertEqual(rc, 2, argv)
            self.assertIn("refused", err)

    def test_goal_control_refused_inside_a_job(self):
        # A job that paused its own goal froze the failure path, so the owner never heard.
        for argv in (["pause", "G-2"], ["resume", "G-2"], ["stop", "G-2"], ["retry", "J-2"], ["clean", "G-2"]):
            rc, _, err = run(argv, {"ROCI_JOB": "J-1", "ROCI_URL": "http://127.0.0.1:9"})
            self.assertEqual(rc, 2, argv)
            self.assertIn("refused inside a job session", err)

    def test_job_commands_need_the_job_env(self):
        for command in ("progress", "title"):
            rc, _, err = run([command, "x"], {})
            self.assertEqual(rc, 2)
            self.assertIn("ROCI_JOB and ROCI_TOKEN", err)

    def test_title_is_short_and_targets_the_current_terminal(self):
        from roci.config import Config

        config = Config(machine="m5", app_host={"ssh": "macbook"})
        env = {"ROCI_JOB": "J-19", "ROCI_TOKEN": "tok", "HC_TERMINAL_ID": "t4",
               "ROCI_MACHINE": "m5"}
        topic = "Swap quote\n\x1b delays " + "x" * 100
        with patch("roci.cli.main._config", return_value=config), patch(
                "roci.backends.hc.HcBackend") as hc:
            self.assertEqual(run(["title", topic], env)[0], 0)
            self.assertEqual(run(["title", "\n\x1b"], env)[0], 2)
            self.assertEqual(run(["title", "Quote delays"], {**env, "HC_TERMINAL_ID": ""})[0], 2)
        hc.assert_called_once_with("m5", hc_bin="hc", app_host={"ssh": "macbook"},
                                   env_dir=None, log=None)
        rename = hc.return_value.rename_tab
        rename.assert_called_once()
        ref, job, title = rename.call_args.args
        self.assertEqual((ref.target, job), ("t4", "J-19"))
        self.assertEqual(title, "J-19 Swap quote delays " + "x" * 37)

    def test_usage_errors_exit_2(self):
        self.assertEqual(run(["bogus"])[0], 2)
        self.assertEqual(run(["result", "--summary", "x"])[0], 2)
        self.assertEqual(run([])[0], 2)

    def test_unreachable_server(self):
        rc, _, err = run(["now"], {"ROCI_URL": f"http://127.0.0.1:{free_port()}"})
        self.assertEqual(rc, 1)
        self.assertIn("cannot reach Roci", err)


class Processes(unittest.TestCase):
    def test_serve_calls_daemon_main(self):
        calls = []
        fake = types.ModuleType("roci.daemon")
        fake.main = lambda argv=None: calls.append(argv) or 0
        saved = sys.modules.get("roci.daemon")
        sys.modules["roci.daemon"] = fake
        try:
            rc, _, _ = run(["serve", "--once"])
        finally:
            if saved is None:
                del sys.modules["roci.daemon"]
            else:
                sys.modules["roci.daemon"] = saved
        self.assertEqual((rc, calls), (0, [["--once"]]))

    def test_runner_calls_runner_main(self):
        calls = []
        fake = types.ModuleType("roci.runner")
        fake.main = lambda: calls.append("ran") or 3
        saved = sys.modules.get("roci.runner")
        sys.modules["roci.runner"] = fake
        try:
            rc, _, _ = run(["runner"])
        finally:
            if saved is None:
                del sys.modules["roci.runner"]
            else:
                sys.modules["roci.runner"] = saved
        self.assertEqual((rc, calls), (3, ["ran"]))

    def test_missing_process_module(self):
        import argparse
        from roci.cli.main import _process
        err = io.StringIO()
        rc = _process(argparse.Namespace(args=[]), {}, io.StringIO(), err, "roci.no_such_module", "serve")
        self.assertEqual(rc, 2)
        self.assertIn("not installed", err.getvalue())

    def test_bin_roci_runs(self):
        p = subprocess.run([sys.executable, os.path.join(CORE_DIR, "bin", "roci"), "test", SAMPLE],
                           capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("3/3 passed", p.stdout)


class Offline(unittest.TestCase):
    def test_roci_test(self):
        rc, out, _ = run(["test", SAMPLE])
        self.assertEqual(rc, 0)
        self.assertIn("ok   happy.json", out)

    def test_roci_test_missing_folder(self):
        self.assertEqual(run(["test", "/no/such/pack"])[0], 2)

    def test_rebuild_keeps_the_configured_owners_answers(self):
        import tempfile
        from roci.store import Store
        from ..store._util import ev, make_goal
        with tempfile.TemporaryDirectory() as d:
            db, cfg = os.path.join(d, "roci.db"), os.path.join(d, "roci.toml")
            with open(cfg, "w") as f:
                f.write(f'machine = "t"\nstate_dir = "{d}"\n[owner]\nactor = "pat"\nname = "Pat"\n')
            with Store.open(db, "pat") as s:
                g = make_goal(s)
                q = s.record(ev("question.asked", {"text": "A or B?", "tags": ["product"]}, goal=g)).question
                s.append(ev("question.answered", {"answer": "A", "by": "you"}, question=q, actor="pat"))
            down = {"ROCI_URL": f"http://127.0.0.1:{free_port()}"}
            rc, _, err = run(["rebuild", "--config", cfg], down)
            self.assertEqual(rc, 0, err)
            with Store.open(db, "pat") as s:
                self.assertEqual(s.get_question(q)["state"], "answered")


class AgainstServer(ServerCase):
    def env(self, **kw):
        return {"ROCI_URL": self.srv.url, **kw}

    def test_now_goals_goal_why_are_readable(self):
        self.drive_to_jobs()
        self.lease()
        self.start_job("J-1")
        rc, out, _ = run(["now"], self.env())
        self.assertEqual(rc, 0)
        self.assertIn("Nothing waits on you.", out)
        self.assertIn("Active goals (3)", out)
        self.assertIn("J-1  running  sample-worker  G-2", out)
        self.assertNotIn("{", out)

        rc, out, _ = run(["goals"], self.env())
        self.assertEqual(rc, 0)
        lines = out.splitlines()
        self.assertEqual(lines[0].split(), ["ID", "STATE", "STEP", "KIND", "TITLE"])
        self.assertEqual(lines[1].split(), ["G-1", "open", "split", "sample", "Demo"])
        self.assertEqual(lines[2].split()[:4], ["G-2", "open", "work", "sample-part"])

        rc, out, _ = run(["goals", "--state", "parked"], self.env())
        self.assertEqual(out.strip(), "No goals.")

        rc, out, _ = run(["goal", "G-1"], self.env())
        self.assertEqual(rc, 0)
        self.assertIn("G-1  Demo", out)
        self.assertIn("state open at step split", out)
        self.assertIn("Q-1  answered  Split 'Demo' into 3 parts? -> yes (you)", out)
        self.assertIn("Child goals", out)

        rc, out, _ = run(["why", "G-1"], self.env())
        self.assertEqual(rc, 0)
        self.assertIn('G-1 "Demo" is open at step split', out)
        for frag in ("created: kind sample, workflow sample-flow, start wait_go",
                     "said: go (reply to G-1)  [owner via cli]",
                     "step wait_go -> confirm",
                     "Q-1 asked: Split 'Demo' into 3 parts?",
                     "tapped yes on Q-1  [owner via telegram]",
                     "step confirm -> split"):
            self.assertIn(frag, out)
        self.assertLess(out.index("wait_go -> confirm"), out.index("confirm -> split"))

        rc, out, _ = run(["why", "J-1"], self.env())
        self.assertEqual(rc, 0)
        self.assertIn("J-1 (goal G-2, step work, worker sample-worker) is running, attempt 1", out)
        self.assertIn("J-1 created at step work for sample-worker", out)
        self.assertIn("J-1 leased by r1", out)
        self.assertEqual(run(["why", "X-1"], self.env())[0], 2)

    def test_now_shows_what_waits(self):
        r = self.c.post("/v1/goals", {"kind": "sample", "title": "Demo", "inputs": {"count": 2, "parts": ["a"]}})
        self.step()
        run(["say", "go", "--reply-to", r["goal"]], self.env())
        self.step()
        rc, out, _ = run(["now"], self.env())
        self.assertIn("Waiting on you (1)", out)
        self.assertIn("Q-1  G-1  Split 'Demo' into 2 parts?  [yes=Split it, no=Drop it]", out)
        rc, out, _ = run(["answer", "Q-1", "no"], self.env())
        self.assertEqual(rc, 0)
        self.step()
        self.assertEqual(self.store.get_goal("G-1")["state"], "dropped")

    def test_build_posts_one_ticket_goal_each(self):
        rc, out, _ = run(["build", "T-1", "T-2"], self.env())
        self.assertEqual(rc, 0)
        self.assertEqual(out.splitlines(), ["T-1: started G-1", "T-2: started G-2"])
        g = self.store.get_goal("G-2")
        self.assertEqual((g["kind"], g["inputs"], g["links"]), ("ticket", {"ticket": "T-2"}, {"ticket": "T-2"}))
        ev = self.store.events(type="goal.created")[0]
        self.assertEqual((ev.actor, ev.source), ("owner", "cli"))

    def test_build_stacked_with_an_mc_slug(self):
        rc, out, _ = run(["build", "T-1", "T-2", "--stacked", "--mc", "my-task"], self.env())
        self.assertEqual(rc, 0)
        self.assertEqual(out.splitlines(), ["T-1: started G-1", "T-2: started G-2"])
        g = self.store.get_goal("G-1")
        self.assertEqual(g["inputs"], {"ticket": "T-1", "stacked": True, "mc": "my-task"})
        self.assertEqual(g["words"], "roci build T-1 --stacked --mc my-task")

    def test_build_with_a_repo(self):
        rc, out, _ = run(["build", "T-1", "--repo", "Some-Repo", "--mc", "my-task"], self.env())
        self.assertEqual(rc, 0)
        g = self.store.get_goal("G-1")
        self.assertEqual(g["inputs"], {"ticket": "T-1", "mc": "my-task", "repo": "some-repo"})
        self.assertEqual(g["words"], "roci build T-1 --mc my-task --repo some-repo")

    def test_ticket_input_hooks_add_but_never_override(self):
        import io
        from roci.cli.main import _ticket_inputs
        seen = []

        def by_ticket(t, extra, cfg):
            seen.append((t, extra, cfg))
            return {"repo": "r-" + t.lower(), "mc": "other", "empty": ""}

        def broken(t, extra, cfg):
            raise RuntimeError("boom")

        err = io.StringIO()
        got = _ticket_inputs("T-1", {"mc": "my-task"}, [broken, by_ticket, lambda *a: None], "cfg", err)
        self.assertEqual(got, {"ticket": "T-1", "mc": "my-task", "repo": "r-t-1"})
        self.assertEqual(seen, [("T-1", {"mc": "my-task"}, "cfg")])
        self.assertIn("T-1: input hook failed: boom", err.getvalue())
        got = _ticket_inputs("T-2", {"repo": "typed"}, [by_ticket], None, err)
        self.assertEqual(got["repo"], "typed", "a flag the owner typed wins")

    def test_build_on_another_machine(self):
        cfg = os.path.join(self.tmp, "roci.toml")
        with open(cfg, "w") as f:
            f.write('machine = "test"\n[machines.macbook]\nurl = "https://box.example/roci"\n')
        rc, _, err = run(["build", "T-1", "--machine", "nope"], self.env(ROCI_CONFIG=cfg))
        self.assertEqual(rc, 2)
        self.assertIn("unknown machine 'nope' (known: test, macbook)", err)
        self.assertIsNone(self.store.get_goal("G-1"), "nothing is handed over")
        rc, _, err = run(["build", "T-1", "--machine", "macbook"], self.env())
        self.assertEqual(rc, 1, "the API refuses a machine it does not know")
        self.assertIn("unknown machine", err)
        self.srv.api.machines = ["test", "macbook"]
        rc, out, _ = run(["build", "T-1", "--machine", "macbook"], self.env(ROCI_CONFIG=cfg))
        self.assertEqual(rc, 0)
        g = self.store.get_goal("G-1")
        self.assertEqual(g["inputs"], {"ticket": "T-1", "machine": "macbook"})
        self.assertEqual(g["words"], "roci build T-1 --machine macbook")

    def test_build_with_an_ai_and_set_on_a_goal(self):
        rc, out, _ = run(["build", "T-1", "--ai", "Codex"], self.env())
        self.assertEqual(rc, 0)
        g = self.store.get_goal("G-1")
        self.assertEqual(g["inputs"], {"ticket": "T-1", "agent": "codex"})     # --ai is the old --agent
        self.assertEqual(g["words"], "roci build T-1 --agent codex")
        rc, out, _ = run(["build", "T-2", "--agent", "claude"], self.env())
        self.assertEqual((rc, self.store.get_goal("G-2")["inputs"]["agent"]), (0, "claude"))
        rc, out, _ = run(["set", "G-1", "ai=Claude", "stacked=true"], self.env())
        self.assertEqual(rc, 0)
        self.assertEqual(self.store.get_goal("G-1")["inputs"], {"ticket": "T-1", "agent": "claude", "stacked": True})
        self.assertIn("stacked=True, agent=claude", out)
        rc, out, _ = run(["set", "G-1", "agent=codex"], self.env())
        self.assertEqual((rc, self.store.get_goal("G-1")["inputs"]["agent"]), (0, "codex"))
        rc, out, _ = run(["set", "G-1", "stacked="], self.env())
        self.assertNotIn("stacked", self.store.get_goal("G-1")["inputs"])
        for bad in (["nopair"], ["ticket=X-2"], ["stacked=maybe"], ["ai=nobody"], ["allowed_paths=src/**"]):
            rc, _, err = run(["set", "G-1", *bad], self.env())
            self.assertIn(rc, (1, 2), bad)      # an unknown agent word is refused by the API (1)
        self.assertEqual(self.store.get_goal("G-1")["inputs"]["ticket"], "T-1")
        rc, _, err = run(["build", "T-9", "--ai", "nobody"], self.env())
        self.assertEqual(rc, 1)
        self.assertIn("unknown agent 'nobody'", err)
        rc, _, _ = run(["build", "T-8", "--ai", "gpt"], self.env())     # an agent word maps to its agent
        g8 = [g for g in self.store.list_goals() if g["title"] == "T-8"][0]
        self.assertEqual((rc, g8["inputs"]["agent"]), (0, "codex"))
        rc, _, err = run(["set", "G-1", "ai=x"], {**self.env(), "ROCI_JOB": "J-1"})
        self.assertEqual(rc, 2)
        self.assertIn("refused inside a job session", err)

    def test_pause_resume_stop_retry_msg_clean(self):
        self.drive_to_jobs()
        self.assertEqual(run(["pause"], self.env())[0], 0)
        self.assertTrue(self.store.paused())
        self.assertEqual(run(["resume"], self.env())[0], 0)
        self.assertFalse(self.store.paused())
        run(["pause", "G-2"], self.env())
        self.assertTrue(self.store.paused("G-2"))
        run(["resume", "G-2"], self.env())
        self.assertFalse(self.store.paused("G-2"))
        rc, _, _ = run(["msg", "J-1", "look at x"], self.env())
        self.assertEqual(rc, 0)
        self.assertEqual(self.store.inbox("J-1")[0]["text"], "Owner (via Roci): look at x")
        rc, out, _ = run(["clean", "G-3"], self.env())
        self.assertEqual(rc, 0)
        self.assertIn("cancelled: J-2", out)
        rc, _, err = run(["retry", "J-1"], self.env())
        self.assertEqual(rc, 1)
        self.assertIn("is ready, not failed or lost", err)
        self.assertEqual(run(["stop", "G-1"], self.env())[0], 0)
        self.assertEqual(self.store.get_goal("G-1")["state"], "dropped")

    def test_job_session_commands(self):
        self.drive_to_jobs()
        tok = {j["id"]: j["token"] for j in self.lease()["jobs"]}
        self.start_job("J-1")
        env = self.env(ROCI_JOB="J-1", ROCI_TOKEN=tok["J-1"])
        self.assertEqual(run(["progress", "reading"], env)[0], 0)
        self.assertEqual(self.store.get_job("J-1")["progress"], "reading")
        rc, out, _ = run(["ask", "--text", "Which db?", "--tag", "risk", "--option", "A:sqlite",
                          "--effect", "A:Keeps storage local only",
                          "--option", "B:postgres", "--effect", "B:Requires DB migration",
                          "--recommended", "A"], env)
        self.assertEqual(rc, 0)
        self.assertIn("asked Q-2", out)
        q = self.store.get_question("Q-2")
        self.assertEqual([o["id"] for o in q["options"]], ["A", "B"])
        self.assertEqual(q["options"][0]["effect"], "Keeps storage local only")
        self.assertEqual(q["options"][1]["effect"], "Requires DB migration")
        rc, _, err = run(["ask", "--text", "Which?", "--option", "A:yes", "--effect", "Z:oops"], env)
        self.assertEqual(rc, 2)
        self.assertIn("does not match any --option", err)
        self.assertEqual(run(["ask", "--text", "x", "--non-blocking"], env)[0], 2)
        rc, _, _ = run(["handoff", "--kind", "review", "--inputs", '{"pr": 3}', "--note", "n"], env)
        self.assertEqual(rc, 0)
        self.assertEqual(run(["handoff", "--kind", "r", "--inputs", "[1]"], env)[0], 2)

        path = os.path.join(self.tmp, "PRD.md")
        with open(path, "w") as f:
            f.write("# PRD")
        rc, out, _ = run(["file", "put", "spec/PRD.md", path], env)
        self.assertEqual((rc, out.strip()), (0, "stored spec/PRD.md (5 bytes)"))
        rc, out, _ = run(["file", "get", "spec/PRD.md"], env)
        self.assertEqual(out, "# PRD")
        rc, _, err = run(["file", "put", "../x", path], env)
        self.assertEqual(rc, 1)
        self.assertIn("not allowed", err)

        rc, out, _ = run(["result", "--ok", "--summary", "built it", "--output", "PR=https://example.test/pr/1",
                          "--file", path, "--needs-you", "approval:merge it", "--next", 'review:{"pr": 1}'], env)
        self.assertEqual(rc, 0, out)
        r = self.store.get_job("J-1")["result"]
        self.assertEqual(r["verdict"], "ok")
        self.assertEqual(r["outputs"], [{"name": "PR", "url": "https://example.test/pr/1"},
                                        {"name": "PRD.md", "file": "PRD.md"}])
        self.assertEqual(r["needs_you"], [{"tag": "approval", "text": "merge it"}])
        self.assertEqual(r["next"], [{"kind": "review", "inputs": {"pr": 1}, "blocked_by": []}])
        self.assertTrue(os.path.exists(os.path.join(self.results, "J-1", "PRD.md")))

        env2 = self.env(ROCI_JOB="J-1", ROCI_TOKEN=tok["J-2"])
        rc, _, err = run(["progress", "x"], env2)
        self.assertEqual(rc, 1)
        self.assertIn("this token is for J-2", err)

    def test_result_answer_and_source(self):
        self.drive_to_jobs()
        tok = {j["id"]: j["token"] for j in self.lease()["jobs"]}
        self.start_job("J-1")
        env = self.env(ROCI_JOB="J-1", ROCI_TOKEN=tok["J-1"])
        rc, _, err = run(["result", "--ok", "--summary", "s", "--answer", "  "], env)
        self.assertEqual(rc, 2)
        self.assertIn("--answer needs text", err)
        self.assertEqual(self.store.get_job("J-1")["state"], "running")
        rc, out, err = run(["result", "--ok", "--summary", "answered", "--answer", "use v2",
                            "--source", "docs/api.md"], env)
        self.assertEqual(rc, 0, err)
        r = self.store.get_job("J-1")["result"]
        self.assertEqual((r["answer"], r["source"]), ("use v2", "docs/api.md"))

    def test_clean_posts_the_goal_clean_route(self):
        self.drive_to_jobs()
        rc, out, _ = run(["clean", "G-2"], self.env())
        self.assertEqual(rc, 0)
        self.assertIn("cancelled: J-1", out)
        ev = self.store.events(type="job.cancelled")[0]
        self.assertEqual((ev.job, ev.actor, ev.source), ("J-1", "owner", "cli"))
        self.assertEqual(self.store.get_job("J-2")["state"], "ready")
        rc, _, err = run(["clean", "G-99"], self.env())
        self.assertEqual(rc, 1)
        self.assertIn("unknown goal G-99", err)

    def test_rebuild_refuses_while_core_runs(self):
        rc, _, err = run(["rebuild", "--db", self.db], self.env())
        self.assertEqual(rc, 2)
        self.assertIn("stop it first", err)

    def test_backup_rebuild_replay_offline(self):
        self.drive_to_jobs()
        dest = os.path.join(self.tmp, "b", "copy.db")
        rc, out, _ = run(["backup", "--db", self.db, "--to", dest], self.env())
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.exists(dest))
        down = {"ROCI_URL": f"http://127.0.0.1:{free_port()}"}
        rc, out, _ = run(["rebuild", "--db", dest], down)
        self.assertEqual(rc, 0)
        self.assertRegex(out, r"rebuilt projections from \d+ events")
        rc, out, err = run(["replay", "G-1", "--db", dest, "--pack", SAMPLE], down)
        self.assertEqual(rc, 0, err)
        self.assertIn("Ask            G-1:confirm:ask:1", out)
        self.assertIn("CreateGoal     G-1:split:child:a:1", out)
        self.assertEqual(run(["replay", "G-99", "--db", dest, "--pack", SAMPLE], down)[0], 1)

    def test_doctor_sees_the_api(self):
        from unittest import mock
        cfg = os.path.join(self.tmp, "roci.toml")
        with open(cfg, "w") as f:
            f.write(f'machine = "test"\nstate_dir = "{self.tmp}"\n[packs]\npaths = ["{SAMPLE}"]\n'
                    '[runner]\nbackends = ["fake"]\n')
        status = "https://box.example.ts.net (tailnet only)\n|-- /roci proxy http://127.0.0.1:7624\n"
        patch = mock.patch("roci.cli.doctor._run", lambda argv, timeout=60: (0, status))
        patch.start()
        self.addCleanup(patch.stop)
        rc, out, _ = run(["doctor", "--config", cfg], self.env())
        self.assertIn("ok   database", out)
        self.assertIn("ok   tailnet route: https://box.example.ts.net/roci", out)
        self.assertIn("ok   api", out)
        self.assertIn("ok   packs: sample", out)
        self.assertIn("FAIL core started", out)
        self.assertEqual(rc, 1)
        self.store.append({"type": "core.started", "source": "core", "body": {"version": "0.1.0"}})
        rc, out, _ = run(["doctor", "--config", cfg], self.env())
        self.assertEqual(rc, 0, out)
