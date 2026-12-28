"""A rehearsal instance starts and stops (`.scratch/live-testing/spec.md`, part 1, checks 1 and 6):
the real `bin/start.sh` brings up `roci serve` and `roci runner` as two processes from a throwaway
home, and the real `bin/stop.sh` leaves nothing of them behind. Also when a test fails in between.

The scripts start their terminals through `hc`. Here that is `hc_tmux.py`, on a private tmux
server; its own calls are checked at the end.
"""

import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

from roci.agents.turn import parse_cli

from . import stub_agent
from ._home import NO_TMUX, REHEARSAL, TMUX, Home, RehearsalCase, running


class StartTest(RehearsalCase):
    """Check 1, on one instance that both tests share: neither changes what the other reads."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.home = Home(cls)
        cls.start = cls.home.start()

    def test_start_brings_up_both_processes_and_core_started_is_stored(self):
        home = self.home
        self.assertIn(f"{home.core_terminal}: started", self.start.stdout)
        self.assertIn(f"{home.runner_terminal}: started", self.start.stdout)

        started = home.wait_event("core.started")
        self.assertEqual(started["body"]["machine"], home.machine)
        self.assertEqual(len(home.events("core.started")), 1)
        # the runner has reached the core
        home.wait_event("runner.online", lambda e: e["body"].get("machine") == home.machine)

        terminals, processes = home.terminals(), home.processes()
        system = {n: t for n, t in terminals.items() if t["labels"].get("roci.role") == "system"}
        self.assertEqual(sorted(system), [home.core_terminal, home.runner_terminal])
        for name, role in ((home.core_terminal, "serve"), (home.runner_terminal, "runner")):
            t = system[name]
            self.assertEqual(t["state"], "running", name)
            self.assertEqual(t["labels"].get("roci"), home.name, name)
            self.assertIn(f"{home.core}/bin/roci {role} --config {home.config}",
                          processes.get(t["pid"], ""), name)
        self.assertNotEqual(system[home.core_terminal]["pid"], system[home.runner_terminal]["pid"])

        now = home.roci("now")
        self.assertEqual(now.returncode, 0, now.stderr)
        self.assertIn("Nothing waits on you", now.stdout)

    def test_a_job_starts_the_stub_agent_with_the_job_env(self):
        home = self.home
        goal = home.start_goal()
        job = home.wait_event("job.started", lambda e: e["goal"] == goal)["job"]

        ready = f"stub: ready job={job} url={home.url} token=set"
        home.until(lambda: ready in home.stub_screen(job), "the stub agent's ready line")
        # at rest: its program runs on, and it has reported nothing
        terminal = home.terminals()[home.job_terminal(job)]
        self.assertEqual(terminal["state"], "running")
        self.assertEqual(terminal["labels"].get("roci.worker"), "stub")
        self.assertEqual(home.client.get(f"/v1/jobs/{job}")["job"]["state"], "running")
        self.assertEqual(home.events("job.result"), [])
        self.assertEqual(home.events("question.asked"), [])


class StopTest(RehearsalCase):
    def test_stop_leaves_no_process_session_socket_or_temp_file(self):
        home = Home(self)
        home.start()
        home.wait_event("runner.online")
        self.assertEqual(len(home.terminals()), 2)
        self.assertGreaterEqual(len(home.processes()), 3)       # tmux, serve, runner
        self.assertTrue(os.path.exists(home.socket_path))

        out = home.stop().stdout
        self.assertIn(f"{home.runner_terminal}: stopped", out)
        self.assertIn(f"{home.core_terminal}: stopped", out)

        self.assertEqual(home.wait_gone(), [])
        self.assertEqual([k for k in running() if k in home.seen], [])
        self.assertFalse(os.path.exists(home.socket_path))
        # both ended by themselves on the stop, not by force
        for log, line in (("rocid.log", "rocid stopped"), (f"runner-{home.machine}.log", "runner stopped")):
            with open(os.path.join(home.state, "logs", log), encoding="utf-8") as f:
                self.assertIn(line, f.read(), log)
        again = home.stop().stdout
        self.assertIn(f"{home.core_terminal}: not running", again)

        home.close()
        self.assertFalse(os.path.exists(home.root))

    def test_a_test_that_fails_between_start_and_stop_leaves_nothing(self):
        homes = []

        class Fails(unittest.TestCase):
            def runTest(inner):
                home = Home(inner)
                homes.append(home)
                home.start()
                # a worker's session too: `stop.sh` would leave that one running
                goal = home.start_goal()
                job = home.wait_event("job.started", lambda e: e["goal"] == goal)["job"]
                home.until(lambda: "stub: ready" in home.stub_screen(job), "the stub agent")
                home.processes()
                inner.fail("on purpose")

        result = unittest.TestResult()
        Fails().run(result)
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)
        self.assertIn("on purpose", result.failures[0][1])

        home = homes[0]
        self.assertGreaterEqual(len(home.seen), 4)      # tmux, serve, runner, the stub agent
        self.assertEqual([k for k in running() if k in home.seen], [])
        self.assertEqual(home.leftovers(), [])
        self.assertFalse(os.path.exists(home.root))


class ScriptsTest(unittest.TestCase):
    """The two stand-in programs on their own, without an instance."""

    ENV = {"ROCI_JOB": "J-7", "ROCI_TOKEN": "tok-secret", "ROCI_URL": "http://127.0.0.1:9"}

    def test_the_stub_agent_says_it_is_ready_and_rests_until_its_input_ends(self):
        out = io.StringIO()
        self.assertEqual(stub_agent.main(["stub-agent"], self.ENV, io.StringIO("words\n"), out), 0)
        self.assertEqual(out.getvalue(), "stub: ready job=J-7 url=http://127.0.0.1:9 token=set\n"
                                         "stub: typed words\n")

    def test_the_stub_agent_outside_a_job_says_what_is_missing(self):
        out = io.StringIO()
        env = {k: v for k, v in self.ENV.items() if k != "ROCI_TOKEN"}
        self.assertEqual(stub_agent.main(["stub-agent"], env, io.StringIO(""), out), 2)
        self.assertEqual(out.getvalue(), "stub: not in a job: no ROCI_TOKEN\n")

    def test_the_stub_agent_follows_its_script_and_writes_down_what_it_did(self):
        tmp = tempfile.mkdtemp(prefix="roci-stub-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        script = os.path.join(tmp, "1.json")
        with open(script, "w", encoding="utf-8") as f:
            json.dump([["wait"], ["dialog", "Overwrite?"]], f)
        out = io.StringIO()
        first = f"Follow the script {script}\n\nReport to Roci."
        # Enter as a terminal sends it; the second "y" and Enter are typed after the dialog closed
        typed = io.StringIO("an answer\ry\ry\r")
        self.assertEqual(stub_agent.main(["stub-agent", first], self.ENV, typed, out), 0)
        with open(script + ".record", encoding="utf-8") as f:
            record = f.read().splitlines()
        self.assertEqual(record[1:], ["typed an answer", "dialog Overwrite?", "key y", "key enter", "typed y"])
        self.assertEqual(out.getvalue(), "".join(f"stub: {x}\n" for x in record))

    def test_the_fake_agent_answers_a_turn_with_one_note_at_no_cost(self):
        p = subprocess.run([sys.executable, os.path.join(REHEARSAL, "fake_agent.py"), "-p", "--model", "x"],
                           input="a prompt", capture_output=True, text=True, timeout=30)
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        answer, cost, error = parse_cli(p.stdout)
        self.assertEqual((cost, error), (0.0, ""))
        self.assertEqual([a["type"] for a in answer["actions"]], ["note"])


@unittest.skipUnless(TMUX, NO_TMUX)
class HcStandInTest(unittest.TestCase):
    """`hc_tmux.py`: the five `hc` calls of `bin/start.sh` and `bin/stop.sh`, on a private tmux
    server in a temp folder."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="roci-hc-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.socket = "hc" + uuid.uuid4().hex[:6]
        self.env = {"PATH": os.pathsep.join([os.path.dirname(TMUX), "/usr/bin", "/bin"]),
                    "TMUX_TMPDIR": self.tmp, "HOME": self.tmp}
        self.addCleanup(subprocess.run, ["tmux", "-L", self.socket, "kill-server"], env=self.env,
                        capture_output=True)

    def hc(self, *args):
        p = subprocess.run([sys.executable, os.path.join(REHEARSAL, "hc_tmux.py"), self.socket, *args],
                           env=self.env, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                           timeout=30)
        return p.returncode, p.stdout, p.stderr

    def get(self, name):
        rc, out, _ = self.hc("get", "--json", name)
        return json.loads(out) if rc == 0 else None

    def run_terminal(self, name, *argv, options=()):
        rc, _, err = self.hc("run", "--bg", "--no-parent", "--no-notify", *options, "--name", name,
                             "--cwd", self.tmp, "--label", "roci=x", "--label", "roci.role=system",
                             "--", *argv)
        self.assertEqual(rc, 0, err)

    def test_a_terminal_is_started_ended_and_removed(self):
        rc, out, err = self.hc("get", "--json", "one")
        self.assertEqual((rc, out, json.loads(err)["error"]["kind"]), (1, "", "not_found"))
        self.run_terminal("one", "/bin/sh", "-c", "trap 'exit 0' TERM; while :; do sleep 0.05; done")
        t = self.get("one")
        self.assertEqual((t["state"], t["labels"]), ("running", {"roci": "x", "roci.role": "system"}))
        self.assertIn(t["pid"], [pid for pid, _ in running()])
        self.assertEqual(self.hc("run", "--name", "one", "--", "true")[0], 1)       # the name is taken
        self.assertEqual(self.hc("rm", "one")[0], 1)                                # it still runs
        self.assertEqual(self.hc("wait", "one", "--timeout", "0.2")[0], 1)

        self.assertEqual(self.hc("kill", "one")[0], 0)
        self.assertEqual(self.hc("wait", "one", "--timeout", "15")[0], 0)
        self.assertEqual(self.get("one")["state"], "finished")                      # it stays until removed
        self.assertNotIn(t["pid"], [pid for pid, _ in running()])
        self.assertEqual(self.hc("rm", "one")[0], 0)
        self.assertIsNone(self.get("one"))
        # the last terminal: the server has ended and its socket file is gone
        self.assertEqual(os.listdir(os.path.join(self.tmp, f"tmux-{os.getuid()}")), [])

    def test_a_program_that_ends_leaves_a_finished_terminal_unless_started_with_rm(self):
        self.run_terminal("stays", "/bin/sh", "-c", "exit 3")
        self.run_terminal("goes", "/bin/sh", "-c", "exit 0", options=("--rm",))
        self.assertEqual(self.hc("wait", "stays", "--timeout", "15")[0], 0)
        self.assertEqual(self.hc("wait", "goes", "--timeout", "15")[0], 0)
        self.assertEqual(self.get("stays")["state"], "finished")
        self.assertIsNone(self.get("goes"))
        self.assertEqual(self.hc("rm", "stays")[0], 0)

    def test_a_terminal_is_typed_into_read_and_listed_and_says_how_it_is(self):
        """The calls the runner's hc backend makes for a worker's terminal."""
        me = f"{shlex.quote(sys.executable)} {shlex.quote(os.path.join(REHEARSAL, 'hc_tmux.py'))} {self.socket}"
        self.run_terminal("cat", "/bin/sh", "-c", f"{me} report working; {me} report idle; exec cat")
        self.run_terminal("other", "/bin/sh", "-c", "exec cat")
        self.wait_until(lambda: (self.get("cat").get("status") or {}).get("state") == "idle")
        self.assertEqual((self.get("cat")["turn"], self.get("other").get("status")), (1, None))

        rc, _, err = self.hc("send", "--json", "--if", "working", "--", "cat", "not typed")
        self.assertEqual((rc, json.loads(err)["error"]["kind"]), (1, "status_mismatch"))
        self.assertEqual(self.hc("send", "--json", "--if", "idle", "--", "cat", "-- typed"), (0, '{"turn": 1}\n', ""))
        self.assertEqual(self.hc("keys", "cat", "y", "enter")[0], 0)
        # each line twice: what was typed, and what `cat` says
        self.wait_until(lambda: self.hc("read", "--lines", "0", "cat")[1].split("\n")[:4]
                        == ["-- typed", "-- typed", "y", "y"])
        for call in (("send", "--", "none", "x"), ("keys", "none", "y"), ("read", "none")):
            rc, _, err = self.hc(*call)
            self.assertEqual((rc, json.loads(err)["error"]["kind"]), (1, "not_found"), call)

        rows = json.loads(self.hc("ls", "--json", "--all", "--label", "roci=x")[1])["terminals"]
        self.assertEqual(sorted(t["name"] for t in rows), ["cat", "other"])
        self.assertEqual(json.loads(self.hc("ls", "--json", "--label", "roci=y")[1]), {"terminals": []})
        self.assertIn(f"TMUX_TMPDIR={self.tmp}", self.hc("exec", "--", "env")[1].splitlines())

    def wait_until(self, fn):
        end = time.monotonic() + 15
        while not fn():
            self.assertLess(time.monotonic(), end, self.hc("read", "--lines", "0", "cat"))
            time.sleep(0.05)


if __name__ == "__main__":
    unittest.main()
