"""The smoke check of a live instance (`tests/live/instance_smoke.py`) against a rehearsal instance:
it passes there, writes nothing, and names what is wrong when something is.

The home is what the check expects of a real one: `core/` is a git checkout with the script in it,
and `tailscale`, which `roci doctor` asks for the board's route, is a stand-in that has one.
"""

import contextlib
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest

from roci import commit
from tests.live import instance_smoke as smoke

from ._home import CORE, Home, RehearsalCase

GIT = shutil.which("git")
TELEGRAM = '\n[telegram]\nkeychain = "rehearsal-no-such-item"\n'      # its own name, as doctor asks


def git(folder: str, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
    return subprocess.run(["git", "-C", folder, "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          env=env, capture_output=True, text=True, check=True, timeout=60).stdout.strip()


def checkout(folder: str) -> None:
    git(folder, "init", "-q")
    with open(os.path.join(folder, ".git", "info", "exclude"), "a", encoding="utf-8") as f:
        f.write("__pycache__/\n")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "one")


def make_home(test) -> Home:
    home = Home(test)
    live = os.path.join(home.core, "tests", "live")
    os.makedirs(live)
    shutil.copy(os.path.join(CORE, "tests", "live", "instance_smoke.py"), live)
    with open(home.config, "a", encoding="utf-8") as f:
        f.write(TELEGRAM)
    path = os.path.join(home.bin, "tailscale")
    with open(path, "w", encoding="utf-8") as f:
        f.write("#!/bin/sh\necho 'https://rehearsal.example.ts.net (tailnet only)'\n"
                f"echo '|-- / proxy {home.url}'\n")
    os.chmod(path, 0o755)
    return home


def run_smoke(home: Home, *args: str):
    """`(exit code, {check: line}, everything it printed)`."""
    p = home.run(["python3", os.path.join(home.core, "tests", "live", "instance_smoke.py"),
                  "--config", home.config, *args])
    lines = {ln[5:].split(":", 1)[0]: ln for ln in p.stdout.splitlines() if ln[:5] in ("ok   ", "FAIL ", "note ")}
    return p.returncode, lines, p.stdout + p.stderr


def failed(lines: dict) -> list:
    return [name for name, ln in lines.items() if ln.startswith("FAIL")]


def files(*folders: str) -> dict:
    out = {}
    for folder in folders:
        for d, _, names in os.walk(folder):
            for n in names:
                st = os.stat(os.path.join(d, n))
                out[os.path.join(d, n)] = (st.st_mtime_ns, st.st_size)
    return out


def database(home: Home):
    return contextlib.closing(sqlite3.connect(os.path.join(home.state, "roci.db"), timeout=5))


@unittest.skipUnless(GIT, "git is not installed: core/ of the home is a git checkout")
class LiveTest(RehearsalCase):
    """One running instance for all tests; each puts back what it changed."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.home = make_home(cls)
        checkout(cls.home.core)
        cls.home.start()
        cls.home.wait_event("runner.online", lambda e: "runner" in e["body"])
        log = os.path.join(cls.home.state, "logs", f"runner-{cls.home.machine}.log")
        cls.home.until(lambda: os.path.exists(log), "the runner's log")

    def test_it_passes_and_writes_nothing(self):
        home = self.home
        folders = [os.path.join(home.root, d) for d in ("bin", "core", "instance", "packs", "tmp", "user")]
        with database(home) as c:
            count = "SELECT count(*) FROM events WHERE type != 'runner.online'"
            events = c.execute(count).fetchone()
            before = files(*folders)
            code, lines, out = run_smoke(home)
            self.assertEqual(files(*folders), before)
            self.assertEqual(c.execute(count).fetchone(), events)
        self.assertEqual((code, failed(lines)), (0, []), out)
        self.assertEqual(list(lines), ["core", "core commit", "runner", "runner commit", "doctor", "api",
                                       "paused packs", "errors", "core log", "runner log"])
        head = commit.head(home.core)
        self.assertRegex(head, r"^[0-9a-f]{12}$")
        for name in ("core commit", "runner commit"):
            self.assertEqual(lines[name], f"ok   {name}: started from {head}")
        self.assertTrue(lines["paused packs"].startswith("note paused packs: none;"), out)
        self.assertTrue(out.endswith("PASSED\n"), out)

    def test_a_core_that_moved_on_since_the_start_fails(self):
        home, was = self.home, commit.head(self.home.core)
        git(home.core, "commit", "-q", "--allow-empty", "-m", "two")
        try:
            code, lines, out = run_smoke(home)
        finally:
            git(home.core, "reset", "-q", "--soft", "HEAD~1")
        self.assertEqual((code, failed(lines)), (1, ["core commit", "runner commit"]), out)
        self.assertIn(f"started from {was}, core/ is now at ", lines["runner commit"])

    def test_a_stopped_runner_fails(self):
        home = self.home
        home.run(["hc", "kill", home.runner_terminal])
        home.run(["hc", "wait", home.runner_terminal, "--timeout", "15"])
        try:
            code, lines, out = run_smoke(home)
        finally:
            seq = home.events()[-1]["seq"]
            home.start()
            home.wait_event("runner.online", lambda e: "runner" in e["body"], after=seq)
        self.assertEqual((code, failed(lines)), (1, ["runner"]), out)
        self.assertIn("no `roci runner` process", lines["runner"])

    def test_an_error_key_fails(self):
        with database(self.home) as c:
            c.execute("INSERT INTO kv(key, value) VALUES('core:error:keep', 'RuntimeError: boom')")
            c.commit()
            try:
                code, lines, out = run_smoke(self.home)
            finally:
                c.execute("DELETE FROM kv WHERE key = 'core:error:keep'")
                c.commit()
        self.assertEqual((code, failed(lines)), (1, ["errors"]), out)
        self.assertIn("core:error:keep: RuntimeError: boom", lines["errors"])

    def test_a_doctor_check_that_may_fail_is_a_note(self):
        home, route = self.home, ("--doctor-may-fail", "tailnet route")
        code, lines, out = run_smoke(home, *route)
        self.assertEqual((code, failed(lines)), (0, []), out)       # it passes: no error, and no note
        self.assertNotIn("doctor may fail", lines, out)

        path = os.path.join(home.bin, "tailscale")
        with open(path, encoding="utf-8") as f:
            works = f.read()
        with open(path, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nexit 1\n")
        try:
            unnamed, named, other = (run_smoke(home, *a) for a in ((), route, ("--doctor-may-fail", "api")))
        finally:
            with open(path, "w", encoding="utf-8") as f:
                f.write(works)
        why = "tailnet route: tailscale serve status failed"
        for code, lines, out in (unnamed, other):
            self.assertEqual((code, failed(lines)), (1, ["doctor"]), out)
            self.assertEqual(lines["doctor"], f"FAIL doctor: {why}")
            self.assertNotIn("doctor may fail", lines, out)
        self.assertEqual((named[0], failed(named[1])), (0, []), named[2])
        self.assertEqual(named[1]["doctor may fail"], f"note doctor may fail: {why}")
        self.assertTrue(named[2].endswith("PASSED\n"), named[2])

    def test_the_paused_packs_are_those_named(self):
        home = self.home
        code, lines, out = run_smoke(home, "--paused", "rehearsal")
        self.assertEqual((code, failed(lines)), (1, ["paused packs"]), out)
        self.assertIn("rehearsal is not paused", lines["paused packs"])

        self.assertEqual(home.roci("pause", "rehearsal").returncode, 0)
        try:
            named, unnamed, other = (run_smoke(home, *a) for a in
                                     (("--paused", "rehearsal"), (), ("--paused", "core")))
        finally:
            self.assertEqual(home.roci("resume", "rehearsal").returncode, 0)
        self.assertEqual((named[0], named[1]["paused packs"]), (0, "ok   paused packs: rehearsal"), named[2])
        self.assertEqual(unnamed[0], 0, unnamed[2])
        self.assertTrue(unnamed[1]["paused packs"].startswith("note paused packs: rehearsal;"), unnamed[2])
        self.assertEqual((other[0], failed(other[1])), (1, ["paused packs"]), other[2])
        self.assertIn("core is not paused; rehearsal is paused and was not named", other[1]["paused packs"])

    def test_a_traceback_in_a_log_since_the_start_fails(self):
        path = os.path.join(self.home.state, "logs", "rocid.log")
        size = os.path.getsize(path)
        with open(path, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + ",001 ERROR roci: a part failed\n"
                    f"{smoke.TRACEBACK}:\n  File \"x.py\", line 1, in f\nKeyError: 'k'\n")
        try:
            code, lines, out = run_smoke(self.home)
        finally:
            os.truncate(path, size)
        self.assertEqual((code, failed(lines)), (1, ["core log"]), out)
        self.assertIn("the last: ERROR roci: a part failed (KeyError: 'k')", lines["core log"])

    def test_tell_sends_one_message(self):
        home = self.home
        code, lines, out = run_smoke(home, "--tell")
        self.assertEqual((code, failed(lines)), (0, []), out)
        self.assertEqual(out.count("--- message "), 1, out)         # the console bot
        self.assertIn(f"Smoke check of {home.name} on {home.machine}: passed.", out)
        code, lines, out = run_smoke(home, "--tell", "--paused", "rehearsal")
        self.assertEqual((code, failed(lines)), (1, ["paused packs"]), out)
        self.assertEqual(out.count("--- message "), 1, out)
        self.assertIn("failed.\n- paused packs: rehearsal is not paused", out)


class GoalErrorTest(RehearsalCase):
    def test_the_error_key_of_a_goal_fails_until_the_goal_is_over(self):
        home = make_home(self)
        home.start()
        home.wait_event("runner.online", lambda e: "runner" in e["body"])
        log = os.path.join(home.state, "logs", f"runner-{home.machine}.log")
        home.until(lambda: os.path.exists(log), "the runner's log")
        done = home.start_goal(["result", "--ok", "--summary", "done"])
        home.wait_event("goal.state", lambda e: e["goal"] == done and e["body"]["state"] == "done")
        goal = home.start_goal(["wait"], kind="rehearsal-open")
        home.wait_event("job.started", lambda e: e["goal"] == goal)
        with database(home) as c:
            c.executemany("INSERT INTO kv(key, value) VALUES(?, ?)",
                          [(f"core:error:{done}", "EngineError: one"), (f"core:error:{goal}", "EngineError: two")])
            c.commit()

        code, lines, out = run_smoke(home)
        self.assertEqual((code, failed(lines)), (1, ["errors"]), out)
        self.assertEqual(lines["errors"], f"FAIL errors: core:error:{goal}: EngineError: two")
        self.assertEqual(lines["errors of ended goals"],
                         f"note errors of ended goals: core:error:{done} (goal done): EngineError: one")

        self.assertEqual(home.roci("stop", goal).returncode, 0)
        home.wait_event("goal.state", lambda e: e["goal"] == goal and e["body"]["state"] == "dropped")
        code, lines, out = run_smoke(home)
        self.assertEqual((code, failed(lines)), (0, []), out)
        self.assertIn(f"core:error:{done} (goal done): EngineError: one", lines["errors of ended goals"])
        self.assertIn(f"core:error:{goal} (goal dropped): EngineError: two", lines["errors of ended goals"])


class PlainCopyTest(RehearsalCase):
    def test_a_plain_copy_passes_with_an_unknown_commit_and_a_stopped_one_fails(self):
        home = make_home(self)
        home.start()
        home.wait_event("runner.online", lambda e: "runner" in e["body"])
        log = os.path.join(home.state, "logs", f"runner-{home.machine}.log")
        home.until(lambda: os.path.exists(log), "the runner's log")
        self.assertEqual([e["body"].get("commit") for e in home.events("core.started")], [""])
        code, lines, out = run_smoke(home)
        self.assertEqual((code, failed(lines)), (0, []), out)
        for name in ("core commit", "runner commit"):
            self.assertEqual(lines[name], f"note {name}: unknown, core/ is not a git checkout")

        home.stop()
        self.assertEqual(home.wait_gone(), [])
        before = files(home.root)
        code, lines, out = run_smoke(home)
        self.assertEqual(files(home.root), before)          # nor a -wal or -shm beside the database
        self.assertEqual((code, failed(lines)), (1, ["core", "runner", "doctor", "api"]), out)


ZONES = ("UTC", "Asia/Singapore", "America/Los_Angeles")


class RulesTest(unittest.TestCase):
    """What the check decides, without an instance."""

    def test_which_process_is_of_this_config(self):
        cfg, core = "/h/instance/a.toml", "/h/core/bin/roci"
        folder = {"": "/h"}.get
        for command, role in (
                (f"python3 {core} serve --config {cfg}", "serve"),
                (f"/x/Python.app/Contents/MacOS/Python -B {core} runner --config {cfg}", "runner"),
                (f"python3 {core} runner --machine m --config={cfg} -v", "runner"),
                ("python3 core/bin/roci serve --config instance/a.toml", "serve"),
                (f"python3 {core} serve", "serve"),                         # its home's config
                (f"python3 {core} runner --machine other --config {cfg}", None),
                (f"python3 {core} serve --config /h/instance/b.toml", None),
                ("python3 /other/core/bin/roci serve", None),
                (f"python3 {core} doctor --config {cfg}", None),
                (f"tmux -L s new-session -d python3 {core} serve --config {cfg}", None),
                (f"python3 hc.py run --bg -- python3 {core} serve --config {cfg}", None)):
            self.assertEqual(smoke.role_of(command, cfg, "m", lambda: folder("")), role, command)
        spaced = "/my home/instance/a.toml"
        self.assertEqual(smoke.role_of(f"python3 /my home/core/bin/roci serve --config {spaced} -v", spaced, "m"),
                         "serve")

    def test_the_commit_of_a_start(self):
        for now, body, stores, want in (
                ("", {"commit": "a"}, True, None), ("", {}, True, None),
                ("a", {"commit": "a"}, True, True), ("a", {"commit": "b"}, True, False),
                ("a", {"commit": ""}, True, False),
                ("a", {}, True, False),             # an older core still runs: not restarted
                ("a", {}, False, None),             # the core in core/ stores none either
                ("a", None, True, False)):
            self.assertIs(smoke.compare_commit(now, body, stores)[0], want, (now, body, stores))

    def test_the_commit_of_a_folder_is_its_own(self):
        if not GIT:
            self.skipTest("git is not installed")
        tmp = tempfile.mkdtemp(prefix="roci-smoke-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        core = os.path.join(tmp, "core")
        os.makedirs(core)
        with open(os.path.join(core, "f"), "w", encoding="utf-8") as f:
            f.write("x")
        self.assertEqual(commit.head(core), "")
        checkout(tmp)                               # the home is a repo, core/ a copy inside it
        self.assertEqual(commit.head(core), "")
        self.assertTrue(git(tmp, "rev-parse", "HEAD").startswith(commit.head(tmp)))
        self.assertEqual(commit.head(os.path.join(tmp, "nowhere")), "")

    def test_paused_goals_and_machines_are_not_judged(self):
        judge = smoke.judge_paused
        self.assertEqual(judge(["G-4", "a", "runner:m"], {"a", "b"}, ["a"]),
                         (True, "a; also paused, not judged: G-4, runner:m"))
        self.assertIs(judge(["all"], {"a"}, ["a"])[0], False)
        self.assertIs(judge(["all"], {"a"}, ["all"])[0], True)
        self.assertIs(judge(["x"], None, ["a"])[0], False)
        self.assertIsNone(judge(["a"], {"a"}, [])[0])

    def test_only_the_errors_of_ended_goals_are_let_through(self):
        for state, over in (("open", False), ("waiting_you", False), ("parked", False), ("done", True),
                            ("dropped", True), (None, False)):          # None: no such goal
            bad, ended = smoke.judge_errors({"G-1": "E: x"}, {"G-1": state} if state else {})
            self.assertEqual((bad, ended), ([], [f"core:error:G-1 (goal {state}): E: x"]) if over else
                             (["core:error:G-1: E: x"], []), state)
        self.assertEqual(smoke.judge_errors({"keep": "E: x"}, {"G-1": "done"}), (["core:error:keep: E: x"], []))

    def test_only_the_named_doctor_checks_may_fail(self):
        route, trigger = "tailnet route: no path", "trigger:a:b: never polled"
        for named, bad, allowed in (
                ([], [route, trigger], []),
                (["tailnet route"], [trigger], [route]),
                (["tailnet route", "trigger:a:b"], [], [route, trigger]),
                (["tailnet", "trigger", "trigger:a", "never polled"], [route, trigger], [])):   # the whole name
            self.assertEqual(smoke.judge_doctor([route, trigger], named), (bad, allowed), named)
        self.assertEqual(smoke.judge_doctor(["packs"], ["packs"]), ([], ["packs"]))     # a line with no detail

    def in_zone(self, zone):
        """The rest of the test runs in this time zone."""
        def use(value):
            if value is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = value
            time.tzset()
        self.addCleanup(use, os.environ.get("TZ"))
        use(zone)

    def test_the_time_of_a_log_line_in_any_time_zone(self):
        ten = 1798452000.0                          # 2026-12-28T10:00:00Z
        for zone, local in (("UTC", "2026-12-28 10:00:00"), ("Asia/Singapore", "2026-12-28 18:00:00"),
                            ("America/Los_Angeles", "2026-12-28 02:00:00")):
            with self.subTest(zone):
                self.in_zone(zone)
                self.assertEqual(smoke.log_time(f"{local},123 ERROR roci: x"), ten)      # the core
                self.assertEqual(smoke.log_time("2026-12-28T10:00:00Z x"), ten)          # the runner
                self.assertIsNone(smoke.log_time("ValueError: x"))

    def test_only_tracebacks_since_the_start_count_also_in_rotated_files(self):
        for zone in ZONES:
            with self.subTest(zone):
                self.in_zone(zone)
                self.only_tracebacks_since_the_start()

    def only_tracebacks_since_the_start(self):
        tmp = tempfile.mkdtemp(prefix="roci-smoke-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        path = os.path.join(tmp, "rocid.log")
        start = 1798452000.0                        # 2026-12-28T10:00:00Z

        def entry(t, text):
            return (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))
                    + f",123 ERROR roci: {text}\n{smoke.TRACEBACK}:\n  File\nValueError: {text}\n")
        for name, text, at in ((".2", entry(start - 900, "older"), start - 800),
                               (".1", entry(start - 60, "old") + entry(start + 5, "one"), start + 10),
                               ("", entry(start + 20, "two"), start + 30), ("-notes", entry(start, "x"), start + 40)):
            with open(path + name, "w", encoding="utf-8") as f:
                f.write(text)
            os.utime(path + name, (at, at))
        self.assertEqual(smoke.tracebacks(path, start + 0.5),
                         ["ERROR roci: one (ValueError: one)", "ERROR roci: two (ValueError: two)"])
        # the runner's log has UTC times
        path = os.path.join(tmp, "runner.log")
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"2026-12-28T10:00:00Z a\n{smoke.TRACEBACK}:\nE: 1\n2026-12-28T10:00:09Z b\n{smoke.TRACEBACK}:\nE: 2\n")
        os.utime(path, (start + 10, start + 10))
        self.assertEqual(smoke.tracebacks(path, start + 5), ["b (E: 2)"])


if __name__ == "__main__":
    unittest.main()
