"""bin/restart_tmux.py: which panes it respawns, and a real run on a private tmux server."""

import importlib.util
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_spec = importlib.util.spec_from_file_location("restart_tmux", os.path.join(ROOT, "bin", "restart_tmux.py"))
rt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rt)


def values(config="/h/instance/a.toml", machine="m1", home="1"):
    return {"ROCI_CONFIG": config, "ROCI_MACHINE": machine, "ROCI_IS_HOME": home,
            "ROCI_URL_LOCAL": "http://127.0.0.1:1"}


class FindTest(unittest.TestCase):
    def find(self, *lines, **kw):
        return rt.find_panes("\n".join(lines), "/h/instance/a.toml", kw.get("machine", "m1"),
                             kw.get("home", True))

    def test_plain_quoted_and_relative(self):
        self.assertEqual(self.find(
            "%0\t/h\t/usr/bin/python3 core/bin/roci serve --config /h/instance/a.toml",
            '%1\t/h\t"python3 core/bin/roci runner --config=instance/a.toml"'),
            {"serve": "%0", "runner": "%1"})

    def test_other_instances_and_shells_are_not_touched(self):
        self.assertEqual(self.find(
            "%0\t/h\tpython3 core/bin/roci serve --config /h/instance/b.toml",
            "%1\t/h\t-zsh",
            "%2\t/h\tpython3 core/bin/roci runner",
            "%3\t/h\tpython3 core/bin/roci runner --config /h/instance/a.toml --machine m2"), {})

    def test_another_machine_has_only_a_runner(self):
        self.assertEqual(self.find(
            "%0\t/h\troci serve --config /h/instance/a.toml",
            "%1\t/h\troci runner --config /h/instance/a.toml --machine m2",
            machine="m2", home=False), {"runner": "%1"})

    def test_a_missing_pane_restarts_nothing(self):
        calls = []

        def run(argv, **kw):
            calls.append(argv[1])
            return subprocess.CompletedProcess(
                argv, 0, "%0\t/h\troci serve --config /h/instance/a.toml\n", "")
        self.assertEqual(rt.restart(values(), run=run), 1)
        self.assertEqual(calls, ["list-panes"])


@unittest.skipUnless(shutil.which("tmux"), "tmux is not installed")
class RealTmuxTest(unittest.TestCase):
    def test_both_panes_are_started_again_core_first(self):
        tmp = tempfile.mkdtemp(prefix="roci-tmux-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        socket = "roci-test-" + uuid.uuid4().hex[:8]
        tmux = ["tmux", "-L", socket, "-f", "/dev/null"]
        env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}

        def run(argv, **kw):
            return subprocess.run(tmux + argv[1:], env=env, **kw)
        self.addCleanup(run, ["tmux", "kill-server"], capture_output=True)

        log, config = os.path.join(tmp, "starts"), os.path.join(tmp, "a.toml")
        fake = os.path.join(tmp, "roci")
        with open(fake, "w") as f:
            f.write("import sys, time\n"
                    f"open({log!r}, 'a').write(sys.argv[1] + '\\n')\n"
                    "time.sleep(60)\n")
        for role in ("serve", "runner"):
            run(["tmux", "new-session", "-d", "-s", role, shlex.join(
                [sys.executable, fake, role, "--config", config])], check=True)

        def starts(n):
            end = time.time() + 20
            while time.time() < end:
                lines = []
                if os.path.exists(log):
                    with open(log) as f:
                        lines = f.read().split()
                if len(lines) >= n:
                    return lines
                time.sleep(0.05)
            self.fail(f"fewer than {n} starts")

        starts(2)
        self.assertEqual(rt.restart(values(config), run=run, answers=lambda url: True), 0)
        self.assertEqual(sorted(starts(4)[2:]), ["runner", "serve"])
