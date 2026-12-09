import json
import os
import shlex
import shutil
import stat
import subprocess
import tempfile
import threading
import unittest

from roci.backends.base import BackendError, SessionRef, SessionSpec
from roci.backends.hc import HcBackend, parse_info

from ._fakehc import FakeHc, mixed_run

NOT_FOUND = json.dumps({"error": {"kind": "not_found", "message": "no terminal", "hint": ""}})
OURS = {"roci": "1", "roci.job": "J-1", "roci.role": "worker"}


class HcCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="roci-hc-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.hc = FakeHc(self.tmp)
        self.other_calls = []
        self.answers = {}
        self.logs = []
        self.env_dir = os.path.join(self.tmp, "run")
        self.now = [0.0]
        self.sleeps = []

        def sleep(s):
            self.sleeps.append(s)
            self.now[0] += s
        self.b = HcBackend("m5", hc_bin=self.hc.path, env_dir=self.env_dir, log=self.logs.append,
                           run=mixed_run(self.hc.path, (self.other_calls, self.answers)),
                           app_host={"ssh": "laptop", "machine": "m5"},
                           sleep=sleep, clock=lambda: self.now[0])

    def spec(self, **kw):
        base = dict(name="g1-agent-j1", cwd="/work/x", argv=["claude", "--session-id", "u-1", "--name", "J-1 t"],
                    first_message="Build it", labels={"roci": "1", "roci.goal": "G-1", "roci.job": "J-1",
                                                      "roci.role": "worker", "herdr.space": "roci-g1",
                                                      "herdr.tab": "g1-agent-j1"},
                    space="roci-g1", tab="g1-agent-j1")
        base.update(kw)
        return SessionSpec(**base)

    def no_force_anywhere(self):
        for c in self.hc.calls():
            self.assertNotIn("--force", c)


class StartTest(HcCase):
    def test_rule_1_exact_flags(self):
        self.hc.rule(["run"], {"address": "t5", "name": "g1-agent-j1",
                               "first_message": {"sent": True}})
        ref = self.b.start(self.spec())
        self.assertEqual(ref.terminal_address, "t5")
        self.assertEqual(self.hc.calls()[0], [
            "run", "--json", "--bg", "--no-parent", "--no-notify", "--keep",
            "--name", "g1-agent-j1", "--cwd", "/work/x",
            "--label", "roci=1", "--label", "roci.goal=G-1", "--label", "roci.job=J-1",
            "--label", "roci.role=worker", "--label", "herdr.space=roci-g1",
            "--label", "herdr.tab=g1-agent-j1",
            "--", "claude", "--session-id", "u-1", "--name", "J-1 t", "Build it"])
        self.no_force_anywhere()

    def test_env_goes_through_a_private_file_never_argv(self):
        self.hc.rule(["run"], {"address": "t5", "first_message": {"sent": True}})
        self.b.start(self.spec(env={"ROCI_JOB": "J-1", "ROCI_TOKEN": "s3cr3t-token-value"}))
        call = self.hc.calls()[0]
        self.assertNotIn("s3cr3t-token-value", json.dumps(self.hc.calls()))
        tail = call[call.index("--") + 1:]
        self.assertEqual(tail[:2], ["/bin/sh", "-c"])
        env_file = tail[3]
        self.assertEqual(tail[4:], ["claude", "--session-id", "u-1", "--name", "J-1 t", "Build it"])
        self.assertEqual(stat.S_IMODE(os.stat(env_file).st_mode), 0o600)
        with open(env_file) as f:
            self.assertIn("ROCI_TOKEN=s3cr3t-token-value", f.read())
        self.assertIn('rm -f "$0"', tail[2])

    def test_failed_start_removes_the_env_file(self):
        self.hc.rule(["run"], err=json.dumps({"error": {"kind": "spawn_failed"}}), rc=1)
        with self.assertRaises(BackendError):
            self.b.start(self.spec(env={"ROCI_TOKEN": "zz-secret-value"}))
        self.assertEqual(os.listdir(self.env_dir), [])

    def test_bad_name_refused_before_any_call(self):
        with self.assertRaises(BackendError):
            self.b.start(self.spec(name="Bad Name"))
        with self.assertRaises(BackendError):
            self.b.start(self.spec(name="x" * 33))
        self.assertEqual(self.hc.calls(), [])

    def test_first_message_not_sent_trust_dialog_then_send_once(self):
        self.hc.rule(["run"], {"address": "t5", "first_message": {"sent": False, "reason": "not ready"}})
        self.hc.rule(["get"], {"address": "t5", "state": "live", "status": {"state": "idle"}})
        self.hc.rule(["read"], out=TRUST_NO, once=True)
        self.hc.rule(["read"], out=TRUST_NO, once=True)
        self.hc.rule(["read"], out=TRUST_YES, once=True)
        self.hc.rule(["read"], out="> ")
        self.hc.rule(["send"], {"started": True, "turn": 1})
        self.b.start(self.spec())
        subs = [c[0] for c in self.hc.calls()]
        self.assertEqual(subs, ["run", "get", "read", "read", "keys", "read", "keys", "wait", "read",
                                "send"])
        self.assertEqual(self.hc.calls()[4], ["keys", "--json", "t5", "down"])
        self.assertEqual(self.hc.calls()[6], ["keys", "--json", "t5", "enter"])
        self.assertEqual(self.hc.calls()[9], ["send", "--json", "--", "t5", "Build it"])
        self.no_force_anywhere()

    def test_first_message_again_never_sends_while_trust_stays(self):
        self.hc.rule(["run"], {"address": "t5", "first_message": {"sent": False}})
        self.hc.rule(["get"], {"address": "t5", "state": "live", "status": {"state": "idle"}})
        self.hc.rule(["read"], out=TRUST_NO)
        self.b.start(self.spec())
        subs = [c[0] for c in self.hc.calls()]
        self.assertNotIn("send", subs)
        self.assertNotIn(["keys", "--json", "t5", "enter"], self.hc.calls())

    def test_first_message_sitting_in_the_box_gets_enter_not_a_resend(self):
        self.hc.rule(["run"], {"address": "t5", "first_message": {"sent": False}})
        self.hc.rule(["get"], {"address": "t5", "state": "live", "status": {"state": "idle"}})
        self.hc.rule(["read"], out="> Build it")
        self.b.start(self.spec())
        subs = [c[0] for c in self.hc.calls()]
        self.assertEqual(subs, ["run", "get", "read", "keys"])
        self.assertNotIn("send", subs)

    def test_first_message_missing_falls_back_to_get(self):
        self.hc.rule(["run"], {"address": "t5"})
        self.hc.rule(["get"], {"address": "t5", "state": "live", "status": {"state": "working"},
                               "first_message": {"sent": True}})
        self.b.start(self.spec())
        self.assertEqual([c[0] for c in self.hc.calls()], ["run", "get", "get"])


TRUST_NO = ("Quick safety check: Is this a project you created or one you trust?\n"
            " ❯ No, exit\n   Yes, I trust this folder\n")
TRUST_YES = ("Quick safety check: Is this a project you created or one you trust?\n"
             "   No, exit\n ❯ Yes, I trust this folder\n")
TRUST_GET = {"address": "t5", "state": "live", "turn": 0, "first_message": None,
             "status": {"app": "claude-code", "kind": "permission", "msg": "trust this folder",
                        "state": "blocked"}}


class TrustHandshakeTest(HcCase):
    """Roci passes the first message as a positional arg, so hc reports `first_message: null`."""

    def keys(self):
        return [c[2:] for c in self.hc.calls() if c[0] == "keys"]

    def test_down_then_enter_only_once_yes_is_selected(self):
        self.hc.rule(["run"], {"address": "t5", "first_message": None})
        self.hc.rule(["get"], {"address": "t5", "state": "live", "status": None}, once=True)
        self.hc.rule(["get"], TRUST_GET, once=True)
        self.hc.rule(["get"], {"address": "t5", "state": "live", "status": {"state": "working"}})
        self.hc.rule(["read"], out="Starting…", once=True)   # dialog not drawn yet
        self.hc.rule(["read"], out=TRUST_NO, once=True)      # menu shows, No selected
        self.hc.rule(["read"], out=TRUST_NO, once=True)      # first Down dropped
        self.hc.rule(["read"], out=TRUST_YES)
        self.b.start(self.spec())
        self.assertEqual(self.keys(), [["t5", "down"], ["t5", "down"], ["t5", "enter"]])
        calls = self.hc.calls()
        enter_at = calls.index(["keys", "--json", "t5", "enter"])
        self.assertEqual(calls[enter_at - 1][0], "read")
        self.assertNotIn("send", [c[0] for c in calls], "positional message is never resent")
        self.assertTrue(all(s <= 1.5 for s in self.sleeps))
        self.no_force_anywhere()

    def test_yes_never_selected_means_no_enter(self):
        self.hc.rule(["run"], {"address": "t5"})
        self.hc.rule(["get"], TRUST_GET)
        self.hc.rule(["read"], out=TRUST_NO)
        self.b.start(self.spec())
        self.assertEqual(self.keys(), [["t5", "down"]] * 5)
        self.assertTrue(any("left blocked" in m for m in self.logs))
        self.assertNotIn("send", [c[0] for c in self.hc.calls()])

    def test_menu_never_drawn_means_no_keys(self):
        self.hc.rule(["run"], {"address": "t5"})
        self.hc.rule(["get"], TRUST_GET)
        self.hc.rule(["read"], out="Do you trust the files in this folder?")
        self.b.start(self.spec())
        self.assertEqual(self.keys(), [])
        self.assertTrue(any("left blocked" in m for m in self.logs))

    def test_no_trust_dialog_no_keys(self):
        self.hc.rule(["run"], {"address": "t5"})
        self.hc.rule(["get"], {"address": "t5", "state": "live", "status": None}, once=True)
        self.hc.rule(["get"], {"address": "t5", "state": "live", "turn": 1,
                               "status": {"app": "claude-code", "state": "done"}})
        self.b.start(self.spec())
        self.assertEqual(self.keys(), [])
        self.assertEqual([c[0] for c in self.hc.calls()], ["run", "get", "get", "get"])
        self.assertNotIn("send", [c[0] for c in self.hc.calls()])

    def test_other_block_is_left_for_the_owner(self):
        self.hc.rule(["run"], {"address": "t5"})
        self.hc.rule(["get"], {"address": "t5", "state": "live",
                               "status": {"state": "blocked", "msg": "allow Bash?"}})
        self.hc.rule(["read"], out="Allow Bash(rm -rf build)?\n ❯ Yes\n   No")
        self.b.start(self.spec())
        self.assertEqual(self.keys(), [])

    def test_no_status_gives_up_after_the_wait(self):
        self.hc.rule(["run"], {"address": "t5"})
        self.b.trust_wait_s = 3
        self.hc.rule(["get"], {"address": "t5", "state": "live", "status": None})
        self.b.start(self.spec(first_message=""))
        self.assertEqual(self.keys(), [])
        self.assertTrue(any("no status" in m for m in self.logs))

    def test_plain_program_skips_the_handshake(self):
        self.hc.rule(["run"], {"address": "t5"})
        self.b.start(self.spec(argv=["/bin/sh"], first_message=""))
        self.assertEqual([c[0] for c in self.hc.calls()], ["run"])

    def test_no_keep_flag_when_spec_says_so(self):
        self.hc.rule(["run"], {"address": "t5"})
        self.b.start(self.spec(keep=False, first_message=""))
        self.assertNotIn("--keep", self.hc.calls()[0])

    def test_agy_prompt_flag_and_trust_screen(self):
        self.hc.rule(["run"], {"address": "t9"})
        self.hc.rule(["get"], {"address": "t9", "state": "live",
                               "status": {"app": "antigravity", "state": "blocked", "msg": "Trust this folder?"}},
                     once=True)
        self.hc.rule(["get"], {"address": "t9", "state": "live", "turn": 1,
                               "status": {"app": "antigravity", "state": "done"}})
        self.hc.rule(["read"], out="Do you trust the contents of this project?\n> Yes, I trust this folder\n  No, exit\n")
        self.b.start(self.spec(argv=["agy", "--model", "gemini-4-neon-high"], first_message="/build X-1",
                               prompt_flag="-i"))
        self.assertEqual(self.hc.calls()[0][-4:], ["--model", "gemini-4-neon-high", "-i", "/build X-1"])
        self.assertEqual(self.keys(), [["t9", "enter"]])

    def test_agy_idle_start_omits_prompt_flag(self):
        self.hc.rule(["run"], {"address": "t10"})
        self.hc.rule(["get"], {"address": "t10", "state": "live", "status": {"state": "idle"}})
        self.b.start(self.spec(argv=["agy", "--model", "gemini-4-neon-medium"], first_message="", prompt_flag="-i"))
        self.assertNotIn("-i", self.hc.calls()[0])


class InfoTest(HcCase):
    def test_parse(self):
        i = parse_info({"address": "t1", "name": "n", "state": "live", "status": {"state": "idle"}, "turn": 3,
                        "labels": OURS})
        self.assertEqual((i.status, i.turn, i.alive, i.agent), ("idle", 3, True, True))
        self.assertEqual(i.labels["roci.job"], "J-1")
        i = parse_info({"address": "t1", "state": "finished", "status": None})
        self.assertEqual((i.status, i.alive, i.agent), ("done", False, False))
        i = parse_info({"address": "t1", "state": "live", "status": None, "foreground": {"command": "/bin/zsh"}})
        self.assertEqual((i.status, i.alive, i.agent), ("done", True, False))
        i = parse_info({"address": "t1", "state": "live", "status": None, "turn": 2})
        self.assertFalse(i.agent, "status cleared after turns: the agent is gone")
        i = parse_info({"address": "t1", "state": "live", "status": None, "turn": 0,
                        "foreground": {"command": "claude"}})
        self.assertEqual((i.status, i.agent), ("working", True))
        i = parse_info({"address": "t1", "state": "live", "status": None, "turn": 0, "reported": True})
        self.assertFalse(i.agent, "reported once, status cleared: the shell is back")
        i = parse_info({"address": "t1", "state": "live", "status": None, "turn": 0, "reported": False,
                        "argv": ["/bin/sh"]})
        self.assertEqual((i.status, i.agent), ("working", True), "a plain program runs")
        i = parse_info({"address": "t1", "state": "live", "status": None, "turn": 5, "recovered": True,
                        "foreground": {"command": "claude --resume u-1"}})
        self.assertEqual((i.status, i.agent), ("working", True),
                         "a resumed agent that reports no status yet is there, not a kept shell")
        i = parse_info({"address": "t1", "labels": ["roci=1", "roci.job=J-2"], "status": {"state": "blocked"}})
        self.assertEqual((i.status, i.labels["roci.job"]), ("blocked", "J-2"))

    def test_status_only_from_get_json(self):
        self.hc.rule(["get"], {"address": "t5", "state": "live", "status": {"state": "error"}, "turn": 4})
        self.assertEqual(self.b.status(SessionRef("hc", "m5", "n", "t5")), "error")
        self.assertEqual(self.hc.calls(), [["get", "--json", "t5"]])

    def test_falls_back_to_name_then_gone(self):
        self.hc.rule(["get", "--json", "t5"], err=NOT_FOUND, rc=3)
        self.hc.rule(["get", "--json", "g1-a-j1"], {"address": "t8", "state": "live",
                                                    "status": {"state": "working"}})
        i = self.b.info(SessionRef("hc", "m5", "g1-a-j1", "t5"))
        self.assertEqual(i.address, "t8")
        self.hc.rule(["get"], err=NOT_FOUND, rc=3)
        self.assertEqual(self.b.info(SessionRef("hc", "m5", "zz", "t9")).status, "gone")


class SendStopTest(HcCase):
    def test_send_returns_turn_and_never_forces(self):
        self.hc.rule(["send"], {"started": True, "status": "working", "turn": 7})
        self.assertEqual(self.b.send(SessionRef("hc", "m5", "n", "t5"), "hello"), 7)
        self.assertEqual(self.hc.calls()[-1], ["send", "--json", "--", "t5", "hello"])
        self.no_force_anywhere()

    def test_keys_presses_esc_only_in_the_named_status(self):
        self.hc.rule(["get"], {"address": "t5", "state": "live", "status": {"state": "blocked"}}, once=True)
        self.hc.rule(["keys"], {})
        self.b.keys(SessionRef("hc", "m5", "n", "t5"), ["esc"], only_if="blocked")
        self.assertEqual(self.hc.calls()[-1], ["keys", "--json", "t5", "esc"])
        self.hc.rule(["get"], {"address": "t5", "state": "live", "status": {"state": "working"}})
        n = len(self.hc.calls())
        with self.assertRaises(BackendError) as cm:
            self.b.keys(SessionRef("hc", "m5", "n", "t5"), ["esc"], only_if="blocked")
        self.assertEqual(cm.exception.kind, "status_mismatch")
        self.assertNotIn("keys", [c[0] for c in self.hc.calls()[n:]])
        self.no_force_anywhere()

    def test_keys_never_press_esc_on_a_permission_prompt(self):
        self.hc.rule(["get"], {"address": "t5", "state": "live", "status": {"state": "blocked", "kind": "permission"}})
        with self.assertRaises(BackendError) as cm:
            self.b.keys(SessionRef("hc", "m5", "n", "t5"), ["esc"], only_if="blocked", kind="question")
        self.assertEqual(cm.exception.kind, "status_mismatch")
        self.assertNotIn("keys", [c[0] for c in self.hc.calls()])

    def test_send_only_if_idle_is_one_hc_call(self):
        self.hc.rule(["send"], {"started": True, "turn": 3}, once=True)
        self.hc.rule(["send"], err=json.dumps({"error": {"kind": "status_mismatch"}}), rc=10)
        self.b.send(SessionRef("hc", "m5", "n", "t5"), "hello", only_if="idle")
        self.assertEqual(self.hc.calls()[-1], ["send", "--json", "--if", "idle", "--", "t5", "hello"])
        with self.assertRaises(BackendError) as cm:
            self.b.send(SessionRef("hc", "m5", "n", "t5"), "hello", only_if="idle")
        self.assertEqual(cm.exception.kind, "status_mismatch")
        self.no_force_anywhere()

    def test_send_waits_longer_than_hcs_draft_hold(self):
        seen = []

        def run(argv, **kw):
            seen.append((argv[1], kw.get("timeout")))
            return subprocess.CompletedProcess(argv, 0, '{"turn": 2}', "")
        b = HcBackend("m5", hc_bin="hc", run=run)
        b.send(SessionRef("hc", "m5", "n", "t5"), "hello")
        self.assertEqual(seen[0][0], "send")
        self.assertGreater(seen[0][1], 60, "hc holds a send up to 60 s for a person's draft")

    def test_blocked_send_raises(self):
        self.hc.rule(["send"], err=json.dumps({"error": {"kind": "blocked", "message": "blocked"}}), rc=9)
        with self.assertRaises(BackendError) as cm:
            self.b.send(SessionRef("hc", "m5", "n", "t5"), "hello")
        self.assertEqual(cm.exception.kind, "blocked")
        self.no_force_anywhere()

    def test_stop_kills_then_removes_ours(self):
        self.hc.rule(["get"], {"address": "t5", "state": "live", "status": {"state": "idle"}, "labels": OURS})
        self.b.stop(SessionRef("hc", "m5", "n", "t5"))
        self.assertEqual([c[:3] for c in self.hc.calls()],
                         [["get", "--json", "t5"], ["kill", "--json", "t5"], ["rm", "--json", "t5"]])

    def test_stop_finished_only_removes(self):
        self.hc.rule(["get"], {"address": "t5", "state": "finished", "labels": {"roci.role": "test"}})
        self.b.stop(SessionRef("hc", "m5", "n", "t5"))
        self.assertEqual([c[0] for c in self.hc.calls()], ["get", "rm"])

    def test_stop_refuses_a_terminal_without_roci_job_or_role(self):
        self.hc.rule(["get"], {"address": "t5", "state": "live", "labels": {"roci": "1"}})
        with self.assertRaises(BackendError) as cm:
            self.b.stop(SessionRef("hc", "m5", "n", "t5"))
        self.assertEqual(cm.exception.kind, "refused")
        self.assertEqual([c[0] for c in self.hc.calls()], ["get"])

    def test_stop_gone_is_fine(self):
        self.hc.rule(["get"], err=NOT_FOUND, rc=3)
        self.b.stop(SessionRef("hc", "m5", "n", "t5"))
        self.assertEqual([c[0] for c in self.hc.calls()], ["get"])

    def test_read_and_interrupt(self):
        self.hc.rule(["read"], out="screen text")
        self.assertEqual(self.b.read(SessionRef("hc", "m5", "n", "t5"), 40), "screen text")
        self.assertEqual(self.hc.calls()[-1], ["read", "--lines", "40", "t5"])
        self.b.interrupt(SessionRef("hc", "m5", "n", "t5"))
        self.assertEqual(self.hc.calls()[-1], ["interrupt", "--json", "t5"])

    def test_list_includes_finished_and_filters_labels(self):
        self.hc.rule(["ls"], {"terminals": [{"address": "t5", "name": "a", "state": "finished",
                                             "labels": OURS}]})
        infos = self.b.list_info({"roci": "1"})
        self.assertEqual(self.hc.calls()[-1], ["ls", "--json", "--all", "--label", "roci=1"])
        self.assertEqual((infos[0].name, infos[0].alive), ("a", False))
        self.assertEqual(self.b.list({"roci": "1"})[0].terminal_address, "t5")

    def test_list_info_reads_labels_with_get_when_ls_has_none(self):
        # live 2026-11-22: `hc ls --json --label …` filters but returns rows with no `labels`
        self.hc.rule(["ls"], {"terminals": [{"address": "t5", "name": "g1-agent-j1", "state": "live",
                                             "status": "idle", "turn": 1},
                                            {"address": "t6", "name": "gone-now", "state": "live"}]})
        self.hc.rule(["get", "--json", "t5"], {"address": "t5", "name": "g1-agent-j1", "state": "live",
                                     "status": {"state": "idle"}, "turn": 1, "labels": OURS})
        self.hc.rule(["get", "--json", "t6"], err=NOT_FOUND, rc=3)
        infos = self.b.list_info({"roci": "1"})
        self.assertEqual([(i.name, i.labels.get("roci.job"), i.status) for i in infos],
                         [("g1-agent-j1", "J-1", "idle")], "labels come from hc get; a vanished row drops out")


class PreflightTest(HcCase):
    def test_clean(self):
        self.hc.rule(["exec", "--", "env"], out="PATH=/bin\nHOME=/Users/x\nHC_SESSION=y\n")
        self.assertEqual(self.b.preflight(), [])
        self.assertEqual(self.hc.calls(), [["exec", "--", "env"]], "agent logins are the runner's host checks")

    def test_dirty_env(self):
        self.hc.rule(["exec", "--", "env"], out="PATH=/bin\nCLAUDE_CODE_X=abc-value\nHERDR_ENV=1\n")
        problems = self.b.preflight()
        self.assertEqual(len(problems), 1)
        self.assertIn("CLAUDE_CODE_X", problems[0])
        self.assertIn("HERDR_ENV", problems[0])
        self.assertNotIn("abc-value", " ".join(problems))
        self.assertFalse(any(c[0] in ("server",) for c in self.hc.calls()), "never touches the core")

    def test_core_not_reachable(self):
        self.hc.rule(["exec", "--", "env"], err="no server", rc=1)
        self.assertIn("not reachable", self.b.preflight()[0])


class GroupTest(HcCase):
    def test_renames_over_ssh(self):
        self.answers["ssh"] = (0, json.dumps({"spaces": [{"id": "m5/roci-g1", "name": "work-repo"}]}), "")
        self.assertTrue(self.b.group("roci-g1", "G-1 Fix it"))
        self.assertEqual(len(self.other_calls), 2)
        ls, rename = self.other_calls
        self.assertEqual(ls[:3], ["ssh", "-o", "BatchMode=yes"])
        self.assertEqual(ls[3], "laptop")
        self.assertIn("herdr-app ls", ls[4])
        self.assertIn("space.rename --id m5/roci-g1 --name 'G-1 Fix it'", rename[4])

    def test_failure_is_logged_never_raised(self):
        self.answers["ssh"] = (255, "", "ssh: connect to host laptop: timed out")
        self.assertIsNone(self.b.group("roci-g1", "G-1"), "another error: the runner stops")
        self.assertTrue(any("not reachable" in m for m in self.logs))

    def test_rename_saying_no_space_is_not_there_yet(self):
        listed = json.dumps({"spaces": [{"id": "m5/roci-g7", "name": "J-2"}]})
        calls = iter([(0, listed, ""), (1, "", '{"error": "no space \\"m5/roci-g7\\""}')])
        self.answers["ssh"] = lambda: next(calls)
        self.assertFalse(self.b.group("roci-g7", "G-7 Smoke"))
        self.assertFalse(any("rename failed" in m for m in self.logs))

    def test_no_space_yet_does_nothing(self):
        self.answers["ssh"] = (0, json.dumps({"spaces": []}), "")
        self.assertFalse(self.b.group("roci-g1", "G-1"), "not there yet: the runner tries later")
        self.assertEqual(len(self.other_calls), 1)

    def test_already_named_is_done(self):
        self.answers["ssh"] = (0, json.dumps({"spaces": [{"id": "m5/roci-g1", "name": "G-1"}]}), "")
        self.assertTrue(self.b.group("roci-g1", "G-1"))
        self.assertEqual(len(self.other_calls), 1)

    def test_ssh_uses_the_configured_bin(self):
        self.b.app_host["bin"] = "/opt/herdr/bin/herdr-app"
        self.answers["ssh"] = (0, json.dumps({"spaces": []}), "")
        self.b.group("roci-g1", "G-1")
        self.assertTrue(self.other_calls[0][4].startswith("/opt/herdr/bin/herdr-app ls"))


class RenameTabTest(HcCase):
    def setUp(self):
        super().setUp()
        self.ref = SessionRef("hc", "m5", "", "t5")
        labels = {**OURS, "herdr.tab": "g1-agent-j1"}
        self.hc.rule(["get", "--json", "t5"], {"address": "t5", "labels": labels})
        self.tab = {"id": "m5/g1-agent-j1", "name": "2",
                    "terminals": [{"terminal": "m5/t5"}]}
        self.answers["ssh"] = lambda: (0, json.dumps({"spaces": [{"tabs": [self.tab]}]}), "")

    def test_renames_only_the_tab_of_the_job_terminal(self):
        title = "J-1 Fix Bob's quote $ delay"
        self.b.rename_tab(self.ref, "J-1", title)
        ls, rename = self.other_calls
        self.assertTrue(ls[4].endswith("herdr-app ls"))
        command = shlex.split(rename[4])
        self.assertEqual(command[1:3], ["do", "tab.rename"])
        self.assertEqual(json.loads(command[3]), {"id": "m5/g1-agent-j1", "name": title})

    def test_repairs_only_the_previous_generated_title(self):
        title = "G-1 X-1 agent"
        self.tab["name"] = "X-1 agent"
        self.b.rename_tab(self.ref, "J-1", title, previous_title="X-1 agent")
        self.assertEqual(len(self.other_calls), 2)
        self.assertEqual(json.loads(shlex.split(self.other_calls[-1][4])[3])["name"], title)

        for current in ("J-1 My title", title):
            self.other_calls.clear()
            self.tab["name"] = current
            self.b.rename_tab(self.ref, "J-1", title, previous_title="X-1 agent")
            self.assertEqual(len(self.other_calls), 1, "only read the tab")

    def test_refuses_other_jobs_and_tabs_with_other_terminals(self):
        with self.assertRaises(BackendError):
            self.b.rename_tab(self.ref, "J-2", "J-2 Quote delay")
        self.assertEqual(self.other_calls, [])
        self.tab["terminals"].append({"terminal": "m5/t6"})
        with self.assertRaises(BackendError):
            self.b.rename_tab(self.ref, "J-1", "J-1 Quote delay")
        self.assertEqual(len(self.other_calls), 1)


class PlaceTabTest(HcCase):
    def setUp(self):
        super().setUp()
        self.ref = SessionRef("hc", "m5", "", "t5")
        self.hc.rule(["get", "--json", "t5"], {"address": "t5", "labels": {**OURS, "herdr.tab": "g9-ios-north-j9"}})

    def listing(self, *ids):
        tabs = [{"id": f"m5/{i}", "name": "x", "terminals": []} for i in ids]
        self.answers["ssh"] = lambda: (0, json.dumps({"spaces": [{"id": "m5/roci-mc", "tabs": tabs}]}), "")

    def family(self, tab_id):
        return tab_id.startswith(("g4-", "g9-"))

    def test_moves_right_after_the_last_relative(self):
        self.listing("g4-mc-j4", "g5-mc-j5", "g6-mc-j6", "g9-ios-north-j9")
        self.b.place_tab(self.ref, "J-1", self.family)
        ls, move = self.other_calls
        command = shlex.split(move[4])
        self.assertEqual(command[1:3], ["do", "tab.move"])
        self.assertEqual(json.loads(command[3]), {"id": "m5/g9-ios-north-j9", "index": 2})

    def test_already_beside_or_alone_does_nothing(self):
        self.listing("g5-mc-j5", "g4-mc-j4", "g9-ios-north-j9")
        self.b.place_tab(self.ref, "J-1", self.family)
        self.assertEqual(len(self.other_calls), 1)
        self.listing("g5-mc-j5", "g9-ios-north-j9")
        self.b.place_tab(self.ref, "J-1", self.family)
        self.assertEqual(len(self.other_calls), 2)


class WatchTest(HcCase):
    def test_follows_events_with_the_roci_label(self):
        self.hc.rule(["events"], lines=[json.dumps({"terminal": "t5", "status": "idle"}), "not json",
                                        json.dumps({"terminal": "t6"})])
        got = []
        done = threading.Event()

        def on(ev):
            got.append(ev)
            if len(got) == 2:
                done.set()
        w = self.b.watch({"roci": "1"}, on)
        self.assertTrue(done.wait(10))
        w.thread.join(10)
        self.assertEqual([g["terminal"] for g in got], ["t5", "t6"])
        self.assertEqual(self.hc.calls()[-1], ["events", "--json", "--label", "roci=1"])
        w.stop()


if __name__ == "__main__":
    unittest.main()
