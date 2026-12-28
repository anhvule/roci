"""The leak check itself: a passing test that leaks must fail the run, and in CI a skipped one."""

import os
import subprocess
import sys
import tempfile
import textwrap
import unittest

CORE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLE = os.path.join(CORE, "tests", "fixtures", "pack_sample")


class LeakCheckTest(unittest.TestCase):
    def run_body(self, body, flags=("-W", "error::ResourceWarning"), args=()):
        """Run one test with `body` under the check, `args` before unittest's: (exit code, stderr)."""
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        with open(os.path.join(d.name, "test_it.py"), "w", encoding="utf-8") as f:
            f.write("import socket, unittest\nfrom roci.engine.sim import run_pack_tests\n"
                    "from roci.store import Store\n\n\nclass T(unittest.TestCase):\n    def test_it(self):\n"
                    + textwrap.indent(textwrap.dedent(body), " " * 8))
        env = {k: v for k, v in os.environ.items() if k != "PYTHONWARNINGS"}
        p = subprocess.run([sys.executable, *flags, "-m", "tests.leakcheck", *args, "discover", "-s", d.name],
                           cwd=CORE, env=env, capture_output=True, text=True, timeout=60)
        return p.returncode, p.stderr

    def test_a_closed_store_passes(self):
        code, err = self.run_body('''
            s = Store.open(":memory:")
            self.addCleanup(s.close)
            ''')
        self.assertEqual(code, 0, err)
        self.assertNotIn("LEAK", err)

    def test_a_forgotten_store_fails_and_names_the_test(self):
        code, err = self.run_body('Store.open(":memory:")\n')
        self.assertEqual(code, 1, err)
        self.assertIn("LEAK: test_it.T.test_it: Store opened at", err)

    def test_a_resource_warning_python_only_prints_fails(self):
        code, err = self.run_body("socket.socket()\n")
        self.assertEqual(code, 1, err)
        self.assertIn("LEAK: unclosed <socket.socket", err)

    def test_a_leak_in_a_reference_cycle_of_the_last_test_fails(self):
        code, err = self.run_body('''
            ring = [socket.socket()]
            ring.append(ring)
            ''')
        self.assertEqual(code, 1, err)
        self.assertIn("LEAK: unclosed <socket.socket", err)

    def test_a_store_the_package_keeps_to_itself_is_reported_but_passes(self):
        code, err = self.run_body(f"run_pack_tests({SAMPLE!r})\n")
        self.assertEqual(code, 0, err)
        self.assertIn("3 stores left open inside the package", err)

    def test_a_skipped_test_passes_and_is_listed_with_its_reason(self):
        code, err = self.run_body('self.skipTest("no such program")\n')
        self.assertEqual(code, 0, err)
        self.assertIn("SKIPPED: test_it.T.test_it: no such program", err)

    def test_a_skipped_test_fails_with_no_skips(self):
        code, err = self.run_body('self.skipTest("no such program")\n', args=("--no-skips",))
        self.assertEqual(code, 1, err)
        self.assertIn("SKIPPED: test_it.T.test_it: no such program", err)
        self.assertIn("FAILED (skipped=1)", err)

    def test_a_run_that_skips_nothing_passes_with_no_skips(self):
        code, err = self.run_body("pass\n", args=("--no-skips",))
        self.assertEqual(code, 0, err)
        self.assertNotIn("SKIPPED", err)

    def test_it_refuses_to_run_without_the_flag(self):
        code, err = self.run_body("pass\n", flags=())
        self.assertEqual(code, 2, err)


if __name__ == "__main__":
    unittest.main()
