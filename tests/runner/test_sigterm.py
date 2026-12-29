"""The runner stops on SIGTERM whatever its main thread does at that moment (ticket 45)."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from ._util import PACK

CORE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Run in a child process: `main()` as `roci runner` calls it, on a store in memory.
MAIN = """
import signal, sys, threading
import roci.runner.client as client
from roci.runner import main
from roci.runner.runner import Runner
from roci.store import Store
store = Store.open(":memory:")
client.ApiClient = lambda url: client.StoreClient(store)
def core_down(self):
    raise client.ClientError("connection refused")
"""
# SIGTERM at one exact moment: in the wait number `nth` that the function `where` begins.
AT_THE_LOCK = """
wait, waits = threading.Condition.wait, []
def wait_after_the_signal(self, timeout=None):      # the caller, Event.wait, holds the event's lock
    if threading.current_thread() is threading.main_thread() and sys._getframe(2).f_code.co_name == where:
        waits.append(1)
        if len(waits) == nth:
            print("SIGTERM sent", file=sys.stderr, flush=True)
            signal.raise_signal(signal.SIGTERM)
    return wait(self, timeout)
threading.Condition.wait = wait_after_the_signal
"""
START_FAILS = """
def start(self):
    print("SIGTERM sent", file=sys.stderr, flush=True)
    signal.raise_signal(signal.SIGTERM)
    raise RuntimeError("cut off")
Runner.start = start
"""
RUN = "sys.exit(main([]))\n"


class SigtermMomentTest(unittest.TestCase):
    """Python runs a signal handler in the main thread, between any two steps of what it does."""

    def stops(self, code, *, tick_s, wake_min_s=0):
        tmp = tempfile.mkdtemp(prefix="roci-runner-sigterm-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        path = os.path.join(tmp, "roci.toml")
        with open(path, "w") as f:
            f.write(f'machine = "m1"\nstate_dir = "{tmp}/state"\n[packs]\npaths = ["{PACK}"]\n'
                    f'[runner]\nbackends = ["fake"]\nkeep_awake = false\n'
                    f'tick_s = {tick_s}\nwake_min_s = {wake_min_s}\n')
        env = {k: v for k, v in os.environ.items() if not k.startswith("ROCI_")}
        env.update(PYTHONPATH=CORE, ROCI_CONFIG=path)
        try:
            p = subprocess.run([sys.executable, "-c", MAIN + code + RUN], cwd=CORE, env=env,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.PIPE, timeout=15)
        except subprocess.TimeoutExpired as e:
            self.fail("still running after 15 s:\n" + (e.stderr or b"").decode())
        err = p.stderr.decode()
        self.assertIn("SIGTERM sent", err)
        self.assertEqual(p.returncode, 0, err)
        return err

    # The long waits (60 s) end only when the signal sets the event they wait on.

    def test_in_the_wait_for_a_core_that_does_not_answer(self):
        self.stops("Runner.start = core_down\nwhere, nth = '_start', 1\n" + AT_THE_LOCK, tick_s=60)

    def test_in_the_wait_for_the_next_pass(self):
        err = self.stops("where, nth = 'run_forever', 1\n" + AT_THE_LOCK, tick_s=60)
        self.assertIn("runner stopped", err)

    def test_in_the_wait_that_makes_a_burst_one_pass(self):
        err = self.stops("where, nth = 'run_forever', 2\n" + AT_THE_LOCK, tick_s=0.01, wake_min_s=60)
        self.assertIn("runner stopped", err)

    def test_a_start_that_fails_right_after_the_signal_still_exits_0(self):
        self.assertIn("runner start failed: RuntimeError: cut off", self.stops(START_FAILS, tick_s=60))


if __name__ == "__main__":
    unittest.main()
