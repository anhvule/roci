"""What the guides tell a new home to write is read out of them and used: the config loads, `roci doctor` has nothing against it, and
the test command passes. Nothing is copied from another home, and nothing real is asked: no Autopilot, no Jira, no Telegram."""
import glob
import os
import re
import shlex
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest import mock

from roci import instance
from roci.cli import doctor
from roci.config import load_config, parse_config
from roci.packs import load_registry
from roci.store import Store

from .world import CORE, CORE_PACK, PACK

SETUP, WORKFLOWS, README = (os.path.join(CORE, *p) for p in (("docs", "setup-with-autopilot.md"), ("BUILD-WORKFLOWS.md",), ("README.md",)))
SECTION = "Building tickets with Autopilot (the built-in pack `autopilot`)"


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def section(text, title):
    """The `##` section whose heading has `title` in it."""
    found = [s for s in re.split(r"(?m)^(?=## )", text) if title in s.partition("\n")[0]]
    if len(found) != 1:
        raise AssertionError(f"{len(found)} sections named {title!r}")
    return found[0]


def blocks(text, language):
    return re.findall(rf"(?ms)^```{language}\n(.*?)^```", text)


def tables(toml):
    """`[(name, text)]`: the config cut before each `[table]`, and what stands before the first under an empty name."""
    return [(re.match(r"\[+([^\]]+)\]", part).group(1) if part.startswith("[") else "", part)
            for part in re.split(r"(?m)^(?=\[)", toml) if part.strip()]


class FreshHome(unittest.TestCase):
    """A home that follows `docs/setup-with-autopilot.md`, in a folder that stands for the owner's own."""

    def setUp(self):
        self.user = os.path.realpath(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, {"HOME": self.user}))
        self.addCleanup(instance.use, None)         # `load_config` names the instance for the whole process
        self.guide = read(SETUP)
        for d in ("my-roci/instance", "my-roci/packs", "code/my-app", "code/autopilot-main/autopilot"):
            os.makedirs(os.path.join(self.user, d))
        os.symlink(CORE, os.path.join(self.user, "my-roci", "core"))
        with open(os.path.join(self.user, "code/autopilot-main/autopilot/autopilot.py"), "w", encoding="utf-8"):
            pass
        given = "\n".join(blocks(section(self.guide, "## 6."), "toml") + blocks(section(self.guide, "## 7."), "toml"))
        own = {name for name, _ in tables(given)}
        minimal, = [b for b in blocks(section(read(WORKFLOWS), "Minimal instance config"), "toml")]
        text = "".join(part for name, part in tables(minimal) if name not in own) + given       # the guide's table in place of the same one
        text = re.sub(r'(?m)^name = "myroci".*$', 'name = "mine"', text).replace("/Users/you/", self.user + "/")
        port = re.search(r"`port = \d+`", section(self.guide, "## 5."))      # without one the doctor says that two instances share it
        text = re.sub(r"(?m)^port = \d+", port[0].strip("`") if port else "\\g<0>", text)
        self.config = os.path.join(self.user, "my-roci", "instance", "mine.toml")
        with open(self.config, "w", encoding="utf-8") as f:
            f.write(text)

    def test_the_config_loads_with_the_built_in_packs_only(self):
        cfg = load_config(self.config)
        reg = load_registry(cfg, import_adapters=True)
        self.assertEqual(set(reg.packs), {"core", "jira", "bug", "feature", "autopilot"})
        for p in reg.packs.values():
            self.assertEqual(os.path.realpath(p.path), os.path.join(CORE, "packs", p.name))
        self.assertEqual(reg.pack("autopilot").config["autopilot"], os.path.join(self.user, "code/autopilot-main/autopilot/autopilot.py"))
        self.assertIn("my-app", reg.pack("autopilot").config["investigate"])
        self.assertLessEqual({e["kind"] for e in reg.pack("autopilot").effects}, set(cfg.raw["effects"]["live"]))
        self.assertLessEqual(set(cfg.raw["effects"]["live"]), {e["kind"] for p in reg.packs.values() for e in p.effects} | {"telegram.send"})
        for who in ("investigator", "fixer"):
            self.assertIn(reg.pack("bug").config[who]["kind"], reg.pack("autopilot").workflows)

    def test_the_doctor_has_nothing_against_it(self):
        """Its core answers and has polled each trigger. Those answers are made up, and the checks of the home are the real ones."""
        cfg = load_config(self.config)
        os.makedirs(cfg.state_dir)
        Store.open(cfg.db_path).close()

        class Core:
            url = "http://127.0.0.1"

            def get(self, path):
                polled = [{"name": n, "last_poll": "2026-01-01T12:00:00Z", "fails": 0} for n in doctor.trigger_names(load_registry(cfg))]
                return {"ok": True, "last_seq": 1, "core_started": {"ts": "2026-01-01T12:00:00Z"}, "cursors": polled}
        route = f"https://me.example.ts.net (tailnet only)\n|-- / proxy http://127.0.0.1:{cfg.api_port}\n"
        got = doctor.run_doctor(cfg, client=Core(), run=lambda argv, timeout=60: (0, route), secret=lambda name: "a-token")
        self.assertEqual([x for x in got.lines if x.startswith("FAIL")], [])
        self.assertIn("ok   pack autopilot", got.lines)

    def test_the_command_that_tests_the_pack_passes(self):
        command, = [b for b in blocks(self.guide, "bash") if "roci test" in b]
        argv = [os.path.expanduser(a) for a in shlex.split(command)]
        self.assertEqual(argv[0], "python3")
        r = subprocess.run([sys.executable, *argv[1:]], capture_output=True, text=True, timeout=300, cwd=self.user)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        done, _, all_ = r.stdout.splitlines()[-1].removesuffix(" passed").partition("/")
        self.assertEqual(done, all_)

    def test_nothing_is_copied_from_another_home(self):
        for gone in ("packs/harness", "[pack.harness", "from a home", "not in either repo"):
            self.assertNotIn(gone, self.guide)


class TheSection(unittest.TestCase):
    """`BUILD-WORKFLOWS.md` on the pack."""

    def setUp(self):
        self.text = section(read(WORKFLOWS), SECTION)
        self.pack = load_registry(parse_config(f"[packs]\npaths = {[CORE_PACK, PACK]!r}\n")).pack("autopilot")

    def test_it_names_each_config_key_effect_and_goal_kind(self):
        for word in (*self.pack.raw["config"], *(e["kind"] for e in self.pack.effects), *self.pack.workflows):
            self.assertIn(f"`{word}", self.text)

    def test_its_example_sets_the_path_and_the_live_effects(self):
        cfg = tomllib.loads(blocks(self.text, "toml")[0])
        self.assertIn("../core/packs/autopilot", cfg["packs"]["paths"])
        self.assertTrue(cfg["pack"]["autopilot"]["autopilot"])
        self.assertLessEqual({"autopilot.start", "autopilot.answer", "autopilot.look"}, set(cfg["effects"]["live"]))

    def test_the_sections_are_numbered_in_order(self):
        numbers = [int(n) for n in re.findall(r"(?m)^## (\d+)\. ", read(WORKFLOWS))]
        self.assertEqual(numbers, list(range(1, len(numbers) + 1)))
        self.assertRegex(read(WORKFLOWS), r"(?s)\n## \d+\. Investigating a bug.*?\n## \d+\. " + re.escape(SECTION))


class TheReadme(unittest.TestCase):
    def test_it_lists_every_built_in_pack(self):
        text = read(README)
        for f in glob.glob(os.path.join(CORE, "packs", "*", "pack.toml")):
            self.assertRegex(text, rf"(?m)^packs/{os.path.basename(os.path.dirname(f))}\s")


if __name__ == "__main__":
    unittest.main()
