import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from roci.backends import make_backend
from roci.backends.base import BackendError, SessionRef, SessionSpec, env_shell_line, program_name
from roci.backends.fake import FakeBackend
from roci.backends.headless import HeadlessBackend
from roci.backends.tmux import TmuxBackend

from ._fakehc import FakeHc


class TmuxTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="roci-tmux-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.fake = FakeHc(self.tmp)            # a generic argv recorder; here it plays tmux
        self.b = TmuxBackend("m1", tmux_bin=self.fake.path, env_dir=self.tmp)

    def L(self, *args):
        return ["-L", "roci", *args]

    def test_start_on_its_own_server_with_labels(self):
        self.fake.rule(self.L("has-session"), rc=1, err="can't find session")
        ref = self.b.start(SessionSpec(name="g1-w-j1", cwd="/w", argv=["claude"], first_message="go",
                                       labels={"roci": "1", "roci.job": "J-1"}, space="roci-g1"))
        self.assertEqual(ref.terminal_name, "g1-w-j1")
        calls = self.fake.calls()
        self.assertEqual(calls[0], self.L("has-session", "-t", "=g1-w-j1"))
        self.assertEqual(calls[1], self.L("new-session", "-d", "-s", "g1-w-j1", "-c", "/w", "claude", "go"))
        self.assertEqual(calls[2][:5], self.L("set-option", "-t", "=g1-w-j1:"))
        self.assertEqual(json.loads(calls[2][6]), {"roci": "1", "roci.job": "J-1", "herdr.space": "roci-g1"})
        self.assertEqual(calls[3], self.L("set-option", "-t", "=g1-w-j1:", "remain-on-exit", "on"))
        self.assertTrue(all(c[:2] == ["-L", "roci"] for c in calls))

    def test_status_is_working_done_or_gone(self):
        labels = json.dumps({"roci.job": "J-1"})
        self.fake.rule(self.L("has-session"), rc=1, once=True)
        self.fake.rule(self.L("display-message"), out=f"0|{labels}\n", once=True)
        self.fake.rule(self.L("display-message"), out=f"1|{labels}\n", once=True)
        ref = SessionRef("tmux", "m1", "g1-w-j1", "g1-w-j1")
        self.assertEqual(self.b.status(ref), "gone")
        i = self.b.info(ref)
        self.assertEqual((i.status, i.agent, i.labels), ("working", True, {"roci.job": "J-1"}))
        i = self.b.info(ref)
        self.assertEqual((i.status, i.alive, i.agent), ("done", True, False))
        self.assertIn(self.L("display-message", "-p", "-t", "=g1-w-j1:", "#{pane_dead}|#{@roci_labels}"),
                      self.fake.calls())

    def test_every_target_is_exact(self):
        """`-t name` prefix-matches: stopping a gone `g1-agent-j1` must not reach `g1-agent-j12`."""
        ref = SessionRef("tmux", "m1", "g1-agent-j1", "g1-agent-j1")
        self.fake.rule(self.L("has-session", "-t", "=g1-agent-j1"), rc=1, err="can't find session")
        self.b.stop(ref)
        self.assertEqual(self.b.status(ref), "gone")
        for c in self.fake.calls():
            self.assertIn(c[c.index("-t") + 1], ("=g1-agent-j1", "=g1-agent-j1:"), c)
        self.assertFalse([c for c in self.fake.calls() if "kill-session" in c])

    def test_send_stop_and_respawn(self):
        ref = SessionRef("tmux", "m1", "s", "s")
        self.b.send(ref, "hello")
        self.assertEqual(self.fake.calls()[-2:], [self.L("send-keys", "-t", "=s:", "-l", "hello"),
                                                  self.L("send-keys", "-t", "=s:", "Enter")])
        self.b.send_line(ref, ["claude", "--resume", "u"], {})
        self.assertEqual(self.fake.calls()[-1], self.L("respawn-pane", "-k", "-t", "=s:", "claude", "--resume", "u"))
        self.fake.rule(self.L("display-message"), out="0|{}\n", once=True)
        with self.assertRaises(BackendError):
            self.b.stop(ref)
        self.fake.rule(self.L("display-message"), out='0|{"roci.role": "test"}\n')
        self.b.stop(ref)
        self.assertEqual(self.fake.calls()[-1], self.L("kill-session", "-t", "=s"))
        with self.assertRaises(BackendError) as cm:
            self.b.send(ref, "x", only_if="idle")
        self.assertEqual(cm.exception.kind, "status_mismatch")

    def test_list_filters_labels(self):
        self.fake.rule(self.L("list-sessions"), out='a|{"roci": "1"}\nb|\nc|{"roci": "1", "x": "y|z"}\n')
        self.assertEqual([r.terminal_name for r in self.b.list({"roci": "1"})], ["a", "c"])


@unittest.skipUnless(shutil.which("tmux"), "tmux not installed")
class TmuxRealTest(unittest.TestCase):
    """Against a real tmux on a private socket: exact targets and the field separator."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="roci-tmux-real-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.sock = f"roci-test-{os.getpid()}"
        self.b = TmuxBackend("m1", socket=self.sock, env_dir=self.tmp)
        self.addCleanup(subprocess.run, ["tmux", "-L", self.sock, "kill-server"],
                        capture_output=True, stdin=subprocess.DEVNULL)

    def test_prefix_names_stay_apart(self):
        self.b.start(SessionSpec(name="g1-agent-j12", cwd=self.tmp, argv=["sleep", "30"],
                                 first_message="", labels={"roci.job": "J-12", "x": "a b|c"}))
        mine = SessionRef("tmux", "m1", "g1-agent-j1", "g1-agent-j1")
        self.assertFalse(self.b.info(mine).exists)
        self.b.stop(mine)
        other = self.b.info(SessionRef("tmux", "m1", "g1-agent-j12", "g1-agent-j12"))
        self.assertTrue(other.exists and other.alive)
        self.assertEqual(other.labels, {"roci.job": "J-12", "x": "a b|c"})


class HeadlessTest(unittest.TestCase):
    def test_run_to_completion_with_env_not_argv(self):
        b = HeadlessBackend("m1")
        r = b.run([sys.executable, "-c", "import os; print(os.environ['ROCI_X'])"], env={"ROCI_X": "v-123"})
        self.assertTrue(r.ok)
        self.assertEqual(r.stdout.strip(), "v-123")

    def test_timeout_and_missing_program(self):
        b = HeadlessBackend("m1")
        r = b.run([sys.executable, "-c", "import time; time.sleep(5)"], timeout=1)
        self.assertTrue(r.timed_out)
        self.assertFalse(r.ok)
        r = b.run(["/no/such/program"])
        self.assertIsNotNone(r.error)

    def test_session_interface(self):
        b = HeadlessBackend("m1", timeout=30)
        ref = b.start(SessionSpec(name="h1", cwd=tempfile.gettempdir(),
                                  argv=[sys.executable, "-c", "import sys; print('got', sys.argv[1])"],
                                  first_message="task", labels={"roci": "1", "roci.job": "J-1"}))
        b.wait(ref, 10)
        i = b.info(ref)
        self.assertEqual((i.status, i.alive), ("done", False))
        self.assertEqual(b.read(ref).strip(), "got task")
        with self.assertRaises(BackendError):
            b.send(ref, "more")
        self.assertEqual([r.terminal_name for r in b.list({"roci.job": "J-1"})], ["h1"])
        ref2 = b.start(SessionSpec(name="h2", cwd=tempfile.gettempdir(),
                                   argv=[sys.executable, "-c", "raise SystemExit(3)"]))
        b.wait(ref2, 10)
        self.assertEqual(b.status(ref2), "error")
        b.stop(ref2)
        self.assertEqual(b.status(ref2), "gone")


class FakeAndHelpersTest(unittest.TestCase):
    def test_fake_scripting(self):
        b = FakeBackend("m1")
        ref = b.start(SessionSpec(name="n", cwd="/", argv=["x"], labels={"roci.job": "J-1"}))
        self.assertEqual(b.status(ref), "working")
        b.set_status("n", "idle", turn=2)
        self.assertEqual((b.info(ref).status, b.info(ref).turn), ("idle", 2))
        b.kill_agent("n")
        self.assertFalse(b.info(ref).agent)
        b.lose("n")
        self.assertEqual(b.status(ref), "gone")

    def test_make_backend(self):
        for name in ("hc", "tmux", "headless", "fake"):
            self.assertEqual(make_backend(name, "m1").name, name)
        with self.assertRaises(ValueError):
            make_backend("nope", "m1")

    def test_env_shell_line_hides_values(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        line = env_shell_line(["claude", "--resume", "u", "Continue it"], {"ROCI_TOKEN": "zzz-secret"}, d)
        self.assertNotIn("zzz-secret", line)
        self.assertIn("exec claude --resume u 'Continue it'", line)

    def test_program_name(self):
        self.assertEqual(program_name("/bin/zsh"), "zsh")
        self.assertEqual(program_name("-zsh"), "zsh")
        self.assertEqual(program_name(["bash", "-l"]), "bash")
        self.assertEqual(program_name(None), "")


if __name__ == "__main__":
    unittest.main()
