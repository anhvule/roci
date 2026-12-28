"""`roci notify`: CLI -> API -> core pack `notify` goal -> one telegram.send on the ConsoleBot ->
goal done, with no Started or Result message."""

import io
import os
import time
import unittest

from roci.cli import main as cli_main
from roci.daemon import Daemon
from roci.telegram.service import KV_CURSOR

from ._util import CORE_PACK, config, tmpdir


def cfg_text(state):
    return (f'machine = "test"\nstate_dir = "{state}"\n[api]\nport = 0\n'
            f'[packs]\npaths = ["{CORE_PACK}"]\n[effects]\nlive = ["telegram.send"]\n'
            '[agents]\nclaude_bin = "/nonexistent/claude"\n')


class NotifyTest(unittest.TestCase):
    def setUp(self):
        state = tmpdir(self)
        self.state = state
        self.d = Daemon(config(cfg_text(state)), service_modules=("roci.api", "roci.telegram.service"),
                        factories=[], secret_fn=lambda name, env_var=None: None, loop_interval_s=1)
        self.d.start()
        self.addCleanup(self.d.stop)
        api = next(s for s in self.d.services if hasattr(s, "server"))
        self.url = api.server.url
        self.tg = next(s for s in self.d.services if hasattr(s, "bot"))
        self.assertTrue(self.tg.console)

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        rc = cli_main(list(argv), env={"ROCI_URL": self.url}, out=out, err=err)
        return rc, out.getvalue(), err.getvalue()

    def wait_done(self, gid, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            g = self.d.store.get_goal(gid)
            if g and g["state"] in ("done", "parked"):
                return g
            time.sleep(0.05)
        self.fail(f"{gid} did not finish: {self.d.store.get_goal(gid)}")

    def sent_texts(self, timeout=10):
        """What was sent, once the sync has handled every event stored so far. Called when the goal
        is done, so a Started or a Result message would be among them."""
        last, deadline = self.d.store.last_seq(), time.time() + timeout
        while int(self.d.store.kv_get(KV_CURSOR) or 0) < last:
            self.assertLess(time.time(), deadline, "the Telegram sync did not reach the last event")
            time.sleep(0.02)
        return [m["text"] for m in self.tg.bot.sent]

    def test_notify_text_reaches_the_console_bot_once(self):
        rc, out, err = self.cli("notify", "Roci is online.")
        self.assertEqual(rc, 0, err)
        gid = out.split()[-1]
        g = self.wait_done(gid)
        self.assertEqual(g["state"], "done")
        self.assertEqual(g["kind"], "notify")
        self.assertEqual(self.sent_texts(), ["\U0001F514 Roci is online."])
        [eff] = self.d.store.list_effects(goal=gid)
        self.assertEqual(eff["kind"], "telegram.send")
        self.assertEqual(eff["state"], "sent")

    def test_notify_from_a_file(self):
        path = os.path.join(self.state, "report.md")
        with open(path, "w") as f:
            f.write("Roci end report\n\nAll green.\n")
        rc, out, err = self.cli("notify", "--file", path)
        self.assertEqual(rc, 0, err)
        gid = out.split()[-1]
        self.wait_done(gid)
        self.assertEqual(self.d.store.get_goal(gid)["title"], "Roci end report")
        self.assertEqual(self.sent_texts(), ["\U0001F514 Roci end report\nAll green."])

    def test_usage_and_job_refusal(self):
        self.assertEqual(self.cli("notify")[0], 2)
        self.assertEqual(self.cli("notify", "x", "--file", "y")[0], 2)
        self.assertEqual(self.cli("notify", "   ")[0], 2)
        out, err = io.StringIO(), io.StringIO()
        rc = cli_main(["notify", "hi"], env={"ROCI_URL": self.url, "ROCI_JOB": "J-1"}, out=out, err=err)
        self.assertEqual(rc, 2)
        self.assertIn("refused inside a job session", err.getvalue())


if __name__ == "__main__":
    unittest.main()
