import unittest

from roci.packs import load_builtin_agents
from roci.runner import naming

AG = load_builtin_agents()
CLAUDE, CODEX = AG["claude"], AG["codex"]


class NameTest(unittest.TestCase):
    def test_first_attempt_has_no_suffix(self):
        self.assertEqual(naming.session_name("G-12", "build-worker", "J-107", 1), "g12-build-worker-j107")

    def test_later_attempt_suffix(self):
        self.assertEqual(naming.session_name("G-12", "build-worker", "J-107", 2), "g12-build-worker-j107-a2")

    def test_lower_case_and_slug(self):
        self.assertEqual(naming.session_name("G-3", "My Worker_X", "J-4"), "g3-my-worker-x-j4")

    def test_32_character_limit_cuts_the_short_word_only(self):
        name = naming.session_name("G-12345", "a-very-long-worker-name-that-goes-on", "J-987654", 12)
        self.assertLessEqual(len(name), 32)
        self.assertTrue(name.startswith("g12345-a-very"))
        self.assertTrue(name.endswith("-j987654-a12"))
        self.assertNotIn("--", name)

    def test_short_word_dropped_when_no_room(self):
        name = naming.session_name("G-123456789012", "worker", "J-1234567890123", 99)
        self.assertEqual(name, "g123456789012-j1234567890123-a99")
        self.assertLessEqual(len(name), 32)

    def test_every_name_fits(self):
        for g in (1, 99, 12345):
            for j in (1, 777, 123456):
                for a in (1, 2, 30):
                    n = naming.session_name(f"G-{g}", "some-worker-with-a-long-name", f"J-{j}", a)
                    self.assertLessEqual(len(n), 32)
                    self.assertRegex(n, r"^[a-z0-9_-]{1,32}$")


class SpaceTest(unittest.TestCase):
    def test_goal_space_wins(self):
        self.assertEqual(naming.space_id({"id": "G-5", "space": "roci-g2"}, "shared", "dev"), "roci-g2")

    def test_per_goal(self):
        self.assertEqual(naming.space_id({"id": "G-5", "space": None}, "per_goal", "dev"), "roci-g5")

    def test_shared(self):
        self.assertEqual(naming.space_id({"id": "G-5"}, "shared", "news-digest"), "roci-news-digest")


class LabelTest(unittest.TestCase):
    def test_worker_labels(self):
        labels = naming.worker_labels(goal="G-1", job="J-2", worker="w", pack="p", space="roci-g1",
                                      tab="g1-w-j2")
        self.assertEqual(labels, {"roci": "1", "roci.goal": "G-1", "roci.job": "J-2", "roci.worker": "w",
                                  "roci.pack": "p", "roci.role": "worker", "herdr.space": "roci-g1",
                                  "herdr.tab": "g1-w-j2"})

    def test_system_labels_have_no_space(self):
        labels = naming.system_labels(machine="m5")
        self.assertEqual(labels["roci.role"], "system")
        self.assertNotIn("herdr.space", labels)

    def test_hidden_worker_without_space(self):
        labels = naming.worker_labels(goal="G-1", job="J-2", worker="w", pack="p", space=None, tab=None)
        self.assertNotIn("herdr.space", labels)


class ArgvTest(unittest.TestCase):
    """The command lines come from the core pack's agents/*.toml (registry data, no branches)."""

    def test_claude_start_and_resume(self):
        self.assertEqual(naming.agent_argv(CLAUDE, ["--model", "m"], session_id="u-1", title="J-1 x"),
                         ["claude", "--model", "m", "--session-id", "u-1", "--name", "J-1 x"])
        self.assertEqual(naming.agent_argv(CLAUDE, ["--model", "m"], resume_id="u-1"),
                         ["claude", "--model", "m", "--resume", "u-1"])

    def test_codex_start_and_resume(self):
        self.assertEqual(naming.agent_argv(CODEX, ["-c", "model=x"], session_id="ignored", title="t"),
                         ["codex", "--no-daemon", "-c", "model=x"])
        self.assertEqual(naming.agent_argv(CODEX, ["-c", "model=x"], resume_id="01a1-b2"),
                         ["codex", "--no-daemon", "-c", "model=x", "resume", "01a1-b2"])

    def test_headless(self):
        self.assertEqual(naming.agent_argv(CLAUDE, ["--model", "m"], session_id="u", title="t", headless=True),
                         ["claude", "-p", "--model", "m", "--session-id", "u"])
        self.assertEqual(naming.agent_argv(CLAUDE, ["-p"], resume_id="u", headless=True),
                         ["claude", "-p", "--resume", "u"])
        self.assertEqual(naming.agent_argv(CODEX, ["-m", "x"], headless=True), ["codex", "exec", "-m", "x"])
        self.assertEqual(naming.agent_argv(CODEX, ["--no-daemon", "-m", "x"], headless=True),
                         ["codex", "exec", "-m", "x"])

    def test_codex_no_daemon_once(self):
        self.assertEqual(naming.agent_argv(CODEX, ["--no-daemon", "-m", "x"]),
                         ["codex", "--no-daemon", "-m", "x"])

    def test_none_needs_args(self):
        self.assertEqual(naming.agent_argv("none", ["/bin/echo", "hi"]), ["/bin/echo", "hi"])
        self.assertEqual(naming.agent_argv(None, ["/bin/echo", "hi"]), ["/bin/echo", "hi"])
        with self.assertRaises(ValueError):
            naming.agent_argv("none", [])
        with self.assertRaises(ValueError):
            naming.agent_argv("claude", ["x"])          # a bare name: the registry entry is needed

    def test_resumable(self):
        self.assertTrue(naming.resumable(CLAUDE, "u"))
        self.assertTrue(naming.resumable(CODEX, "u"))         # session = lookup, once the id is known
        self.assertFalse(naming.resumable(CODEX, None))
        self.assertFalse(naming.resumable(CLAUDE, None))
        self.assertFalse(naming.resumable("claude", "u"))     # no registry entry at hand

    def test_title(self):
        self.assertEqual(naming.session_title("J-1", "a\nb   c"), "J-1 a b c")
        self.assertLessEqual(len(naming.session_title("J-1", "x" * 200)), 60)


if __name__ == "__main__":
    unittest.main()
