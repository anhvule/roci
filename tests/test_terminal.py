"""Open session: what a terminal window can show of a goal (`roci/terminal.py`), and opening it."""

import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from types import SimpleNamespace

from roci import terminal
from roci.config import ConfigError, parse_config
from roci.packs import load_packs

SAMPLE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "pack_sample")
SID = "889fde6a-0fc7-43ca-9e43-514fc0a42c98"


def job(n, state="done", **kw):
    return {"id": f"J-{n}", "state": state, "mode": "run", "machine": "local", **kw}


def session(n, backend="headless", status="done", **kw):
    return {"id": f"S-{n}", "job": f"J-{n}", "backend": backend, "status": status, "closed": None, "turn": 0,
            "machine": "local", "agent_host": "claude", "agent_session": SID, "cwd": "/tmp/a b",
            "terminal_name": f"g1-dev-j{n}", **kw}


class Find(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reg = load_packs([SAMPLE])

    def find(self, jobs, sessions, state="done", **kw):
        return terminal.find({"id": "G-1", "state": state}, jobs, sessions, self.reg, **kw)

    def test_a_done_goal_resumes_its_saved_conversation(self):
        v = self.find([job(1)], [session(1)])
        self.assertEqual((v.how, v.command), ("resume", f"cd '/tmp/a b' && claude --resume {SID}"))

    def test_a_job_without_an_agent_is_passed_over(self):
        v = self.find([job(1), job(2)], [session(1), session(2, agent_host="none", agent_session=None)])
        self.assertEqual((v.how, v.job), ("resume", "J-1"))

    def test_a_tmux_session_that_is_there_is_attached_to(self):
        v = self.find([job(1, "running")], [session(1, "tmux", "working")], "open", tmux_socket="home")
        self.assertEqual((v.how, v.command), ("attach", "tmux -L home attach-session -t =g1-dev-j1"))

    def test_a_tmux_session_that_is_gone_is_resumed(self):
        for s, kw in ((session(1, "tmux", "gone"), {}), (session(1, "tmux", "done"), {"missing": ("S-1",)}),
                      (session(1, "tmux", "done", closed="2026-01-01T00:00:00Z"), {})):
            self.assertEqual(self.find([job(1)], [s], **kw).how, "resume")

    def test_a_headless_job_at_work_is_left_alone(self):
        v = self.find([job(1), job(2, "running")], [session(1), session(2, status="working")], "open")
        self.assertEqual((v.how, v.command), ("none", None))
        self.assertIn("J-2 is at work without a terminal", v.text)

    def test_herdr_keeps_what_it_had(self):
        self.assertEqual(self.find([job(1, "running")], [session(1, "hc", "working")], "open", herdr=True).how, "place")
        gone = [session(1, "hc", "gone")]
        self.assertEqual(self.find([job(1)], gone, "parked", herdr=True).how, "place")
        self.assertEqual(self.find([], [], "open", herdr=True).how, "place")
        self.assertEqual(self.find([job(1)], gone, "done", herdr=True).how, "resume")

    def test_nothing_to_open(self):
        for s in ([], [session(1, agent_session=None)], [session(1, agent_session="--help")],
                  [session(1, agent_host="none")]):
            v = self.find([job(1)], s)
            self.assertEqual((v.how, v.command), ("none", None))
        empty = self.find([job(1, mode="talk")], [session(1, "tmux", "gone")])
        self.assertEqual(empty.how, "none", "a fresh session nobody typed in holds no conversation")


class Window(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="roci-terminal-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, "run dir", "open-G-1.command")

    def test_the_script_runs_the_command_and_removes_itself(self):
        calls = []
        self.assertIsNone(terminal.open_window("echo 'it ran'", self.path, run=lambda argv, **kw: (
            calls.append(argv), SimpleNamespace(returncode=0, stderr=""))[1]))
        self.assertEqual(calls, [["/usr/bin/open", "-a", "Terminal", self.path]])
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o700)
        p = subprocess.run([self.path], capture_output=True, text=True)
        self.assertEqual(p.stdout, "it ran\n")
        self.assertFalse(os.path.exists(self.path))

    def test_a_failure_says_why(self):
        def no_app(argv, **kw):
            return SimpleNamespace(returncode=1, stderr="Unable to find application\n")

        def no_open(argv, **kw):
            raise FileNotFoundError("open")
        self.assertEqual(terminal.open_window("true", self.path, run=no_app), "Unable to find application")
        self.assertIn("FileNotFoundError", terminal.open_window("true", self.path, run=no_open))


class Setting(unittest.TestCase):
    def test_it_is_true_or_false(self):
        self.assertIs(parse_config("[board]\nopen_terminal = true\n").section("board")["open_terminal"], True)
        with self.assertRaises(ConfigError):
            parse_config('[board]\nopen_terminal = "yes"\n')
