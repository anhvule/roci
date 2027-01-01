"""The pack's config: where Autopilot is, under the pack's name or the one it had before, and what is said without it."""
import os
import tempfile
import unittest

from roci.cli import doctor
from roci.config import parse_config
from roci.packs import load_registry
from roci.runtime.ctx import pack_config

from .bugs import JIRA_PACK
from .world import CORE, CORE_PACK, PACK, World


class Config(unittest.TestCase):
    def load(self, text, packs=(CORE_PACK, PACK)):
        cfg = parse_config(f"[packs]\npaths = {[*packs]!r}\n{text}", "/nowhere", "/nowhere/home.toml")
        pack = load_registry(cfg, import_adapters=True).pack("autopilot")
        return pack.config, pack_config(cfg, pack)

    def test_it_is_opt_in_and_loads_beside_the_other_packs(self):
        others = [os.path.join(CORE, "packs", p) for p in ("core", "jira", "bug", "feature", "news-digest")]
        without = load_registry(parse_config(f"[packs]\npaths = {others!r}\n"))
        self.assertEqual([n for t in (without.packs, without.workflows, without.workers, without.kinds) for n in t if "autopilot" in n], [])
        both = load_registry(parse_config(f"[packs]\npaths = {[*others, PACK]!r}\n"), import_adapters=True)
        self.assertLessEqual({"autopilot-ticket", "autopilot-note", "autopilot-stop", "autopilot-investigate", "autopilot-fix"}, set(both.kinds))

    def test_the_path_has_no_default(self):
        for c in self.load(""):
            self.assertFalse(c["autopilot"])

    def test_it_is_read_under_both_names_and_the_new_one_wins(self):
        for text, path in (('[pack.autopilot]\nautopilot = "/new"', "/new"), ('[pack.harness]\nautopilot = "/old"', "/old"),
                           ('[pack.autopilot]\nautopilot = "/new"\n[pack.harness]\nautopilot = "/old"', "/new"),
                           ('[pack.autopilot]\nother = 1\n[pack.harness]\nautopilot = "/old"', "/old")):
            with self.subTest(text):
                for c in self.load(text):                   # what the hooks read, and what the adapters read
                    self.assertEqual(c["autopilot"], path)

    def test_every_effect_is_auto_and_the_trigger_has_its_name(self):
        pack = load_registry(parse_config(f"[packs]\npaths = {[CORE_PACK, PACK]!r}\n")).pack("autopilot")
        self.assertEqual({e["kind"]: e["policy"] for e in pack.effects},
                         {k: "auto" for k in ("autopilot.start", "autopilot.answer", "autopilot.look", "autopilot.investigate", "autopilot.gate")})
        self.assertEqual([(t["name"], t["class"]) for t in pack.triggers], [("autopilot", "adapters.autopilot.AutopilotStatus")])


class Doctor(unittest.TestCase):
    def line(self, text, packs=(CORE_PACK, PACK)):
        state = self.enterContext(tempfile.TemporaryDirectory())
        self.file = os.path.join(state, "autopilot.py")
        with open(self.file, "w", encoding="utf-8"):
            pass
        cfg = parse_config(f'state_dir = "{state}"\n[runner]\nbackends = ["headless"]\n[packs]\npaths = {[*packs]!r}\n'
                           + text.replace("HERE", state))

        class Nobody:
            url = "http://127.0.0.1:1"

            def get(self, path):
                raise RuntimeError("no core runs")
        got = doctor.run_doctor(cfg, client=Nobody(), run=lambda argv, timeout=60: (127, ""))
        self.assertTrue(any(x.startswith("ok   packs: ") for x in got.lines), got.lines)       # the instance still starts
        line, = [x for x in got.lines if "pack autopilot" in x]
        return line

    def test_without_the_path_it_says_what_to_set_and_where(self):
        line = self.line("")
        self.assertTrue(line.startswith("FAIL"), line)
        for word in ("`autopilot = \"/path/to/autopilot.py\"`", "[pack.autopilot]", "instance config"):
            self.assertIn(word, line)

    def test_a_path_that_is_no_file(self):
        for table in ("autopilot", "harness"):
            for path in ("HERE/gone.py", "HERE"):
                line = self.line(f'[pack.{table}]\nautopilot = "{path}"')
                self.assertTrue(line.startswith("FAIL"), line)
                self.assertIn("[pack.autopilot]", line)
                self.assertIn(path.replace("HERE", os.path.dirname(self.file)), line)

    def test_a_path_that_is_there(self):
        for table in ("autopilot", "harness"):
            self.assertTrue(self.line(f'[pack.{table}]\nautopilot = "HERE/autopilot.py"').startswith("ok"))

    def test_the_tables_for_bugs_need_the_jira_pack(self):
        """Without them the pack only follows tickets, and needs no other."""
        for table in ("autopilot", "harness"):
            text = f'[pack.{table}]\nautopilot = "HERE/autopilot.py"\n'
            bugs = text + f'[pack.{table}.investigate.shop]\nproject = "APP"\nreality = {{ "The cart" = "src/cart.py:1" }}\n'
            line = self.line(bugs)
            self.assertTrue(line.startswith("FAIL"), line)
            for word in ("pack `jira`", "`../core/packs/jira`", "[packs]", "instance config"):
                self.assertIn(word, line)
            self.assertTrue(self.line(bugs, packs=(CORE_PACK, PACK, JIRA_PACK)).startswith("ok"))
            self.assertTrue(self.line(text).startswith("ok"))

    def test_both_things_that_are_wrong_are_said(self):
        line = self.line('[pack.autopilot.investigate.shop]\nproject = "APP"\n')
        for word in ("/path/to/autopilot.py", "pack `jira`"):
            self.assertIn(word, line)

    def test_a_path_that_is_no_text(self):
        self.assertTrue(self.line("[pack.autopilot]\nautopilot = 3").startswith("FAIL"))


class WithoutThePath(unittest.TestCase):
    def test_a_goal_parks_with_the_same_sentence_and_the_owner_is_told_once(self):
        w = World(self)
        w.toml = w.toml.replace(f'autopilot = "{w.dir}/standin.py"', "")
        w.restart()
        w.poll(5)
        self.assertEqual(w.titles(), ["Roci cannot follow Autopilot"])
        g = w.ask()
        self.assertEqual(w.goal(g), ("parked", "asking"))
        for said in (w.reason(g), w.sent[0]["text"]):
            self.assertIn("`autopilot = \"/path/to/autopilot.py\"` under [pack.autopilot]", said)      # to be copied as it is
        self.assertEqual(w.calls(), [])
