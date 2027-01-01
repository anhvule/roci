"""`[settings]` in pack.toml: how a pack's `[config]`, with the instance's `[pack.<name>]` on top, is
checked and used when the packs load: roles (worker and model per role), text files, a check hook."""

import os
import tempfile
import textwrap
import unittest

from roci.config import parse_config
from roci.packs import LoadError, load_packs, load_registry
from roci.runner.hosts import pinned_model

PACK = """
name = "p"
[config]
size = 3
template = "templates/own.md"
[settings]
check = "check_config"
files = ["template"]
roles = { reader = "w", writer = "w" }
"""
HOOKS = """
def check_config(config):
    return [] if isinstance(config.get("size"), int) else ["size: must be a whole number"]
"""
FILES = {
    "p/pack.toml": PACK, "p/hooks.py": HOOKS, "p/templates/own.md": "# Own\n",
    "p/workers/w.toml": 'name = "w"\nbackend = "fake"\nagents = ["claude", "codex"]\n'
                        '[args]\nclaude = ["--model", "old", "--x"]\ncodex = ["-c", "model=old", "--y"]\n',
    "home/pack.toml": 'name = "home"\n',
    "home/workers/mine.toml": 'name = "mine"\nbackend = "fake"\nagents = ["codex"]\nargs = ["--z"]\naliases = ["my"]\n',
    "home/workers/plain.toml": 'name = "plain"\nbackend = "fake"\nhost = "none"\n',
    "instance/ticket.md": "# Mine\n",
}


class SettingsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        for rel, text in FILES.items():
            self.write(rel, text)

    def write(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(textwrap.dedent(text))

    def load(self, config="", packs=("p", "home")):
        where = os.path.join(self.root, "instance")
        paths = ", ".join(f'"../{p}"' for p in packs)
        return load_registry(parse_config(f"[packs]\npaths = [{paths}]\n{config}", where,
                                          os.path.join(where, "home.toml")))

    def rejects(self, config, *texts):
        with self.assertRaises(LoadError) as cm:
            self.load(config)
        for t in texts:
            self.assertIn(t, str(cm.exception))

    def model(self, reg, worker, role, agent=None):
        w = reg.worker(worker, agent=agent, role=role)
        return pinned_model(reg.agents[w.host], w.args), w.args

    def test_without_instance_config_the_pack_runs_on_its_own(self):
        for reg in (self.load(), load_packs([os.path.join(self.root, "p")])):
            p = reg.pack("p")
            self.assertEqual((p.config["size"], p.roles, p.files), (3, {"reader": "w", "writer": "w"},
                                                                    {"template": "# Own\n"}))
            self.assertEqual(self.model(reg, "w", "reader"), ("old", ["--model", "old", "--x"]))

    def test_a_pack_without_settings_has_its_config_and_no_roles(self):
        reg = self.load('[pack.home]\nanything = { goes = "here" }\nmodels = { x = "y" }')
        p = reg.pack("home")
        self.assertEqual((p.config, p.roles, p.files),
                         ({"anything": {"goes": "here"}, "models": {"x": "y"}}, {}, {}))

    def test_a_pack_reads_the_config_of_a_name_it_had_before(self):
        self.write("p/pack.toml", 'old_names = ["q", "r"]\n' + PACK)
        reg = self.load("[pack.q]\nsize = 5\nmore = 1\n[pack.r]\nmore = 2\n[pack.p]\nsize = 4")
        self.assertEqual({k: reg.pack("p").config[k] for k in ("size", "more")}, {"size": 4, "more": 1})
        self.assertEqual(self.load("[pack.r]\nsize = 5").pack("p").config["size"], 5)
        self.rejects('[pack.q]\nsize = "x"', "home.toml: pack.q.size: must be a whole number")
        self.rejects('[pack.p]\nsize = "x"\n[pack.q]\nsize = 5', "home.toml: pack.p.size: must be a whole number")

    def test_old_names_must_be_a_list_of_names(self):
        for bad in ('"q"', "[3]", '[""]', '["p"]'):
            self.write("p/pack.toml", f"old_names = {bad}\n" + PACK)
            self.rejects("", "pack.toml: old_names: ")

    def test_a_role_with_a_model_runs_on_it_and_the_others_do_not(self):
        reg = self.load('[pack.p.models]\nreader = "cheap"')
        self.assertEqual(self.model(reg, "w", "reader"), ("cheap", ["--x", "--model", "cheap"]))
        self.assertEqual(self.model(reg, "w", "writer")[0], "old")
        self.assertEqual(self.model(reg, "w", None)[0], "old")
        self.assertEqual(self.model(reg, "w", "reader", "codex")[0], "old", "the model is one of the default agent")

    def test_a_role_may_run_on_a_worker_of_the_home_with_a_model(self):
        reg = self.load('[pack.p]\nworkers = { reader = "my" }\nmodels = { reader = "cheap" }')
        self.assertEqual(reg.pack("p").roles, {"reader": "mine", "writer": "w"})
        self.assertEqual(self.model(reg, "mine", "reader"), ("cheap", ["--z", "-c", "model=cheap"]))
        self.assertEqual(self.model(reg, "w", "reader")[0], "old")

    def test_a_bad_role_worker_or_model_fails_the_load_with_the_key_named(self):
        self.rejects('[pack.p.models]\nraeder = "x"', "home.toml: pack.p.models.raeder: ", "reader, writer")
        self.rejects('[pack.p.workers]\nraeder = "w"', "pack.p.workers.raeder: ")
        self.rejects('[pack.p.workers]\nreader = "nobody"', "pack.p.workers.reader: ", "'nobody'")
        self.rejects('[pack.p.models]\nreader = 3', "pack.p.models.reader: ", "name of a model")
        self.rejects('[pack.p]\nmodels = "x"', "pack.p.models: ", "table")
        self.rejects('[pack.p]\nworkers = { reader = "plain" }\nmodels = { reader = "x" }',
                     "pack.p.models.reader: ", "runs no agent")

    def test_a_file_of_the_instance_is_read_from_beside_its_config(self):
        self.assertEqual(self.load('[pack.p]\ntemplate = "ticket.md"').pack("p").files, {"template": "# Mine\n"})
        self.assertEqual(self.load(f'[pack.p]\ntemplate = "{self.root}/instance/ticket.md"').pack("p").files,
                         {"template": "# Mine\n"})

    def test_a_missing_file_fails_the_load_with_the_key_named(self):
        self.rejects('[pack.p]\ntemplate = "nope.md"', "home.toml: pack.p.template: ", "nope.md")
        self.rejects('[pack.p]\ntemplate = 3', "pack.p.template: ", "path")

    def test_the_check_hook_names_the_key(self):
        self.rejects('[pack.p]\nsize = "big"', "home.toml: pack.p.size: must be a whole number")

    def test_what_a_pack_file_may_not_say(self):
        for old, new, field in (('check = "check_config"', 'check = "nope"', "settings.check"),
                                ('files = ["template"]', 'files = "template"', "settings.files"),
                                ('reader = "w"', 'reader = "nobody"', "settings.roles.reader"),
                                ('check = "check_config"', 'chekc = "x"', "settings.chekc"),
                                ("templates/own.md", "templates/gone.md", "config.template")):
            with self.subTest(field=field):
                self.write("p/pack.toml", PACK.replace(old, new))
                self.rejects("", os.path.join("p", "pack.toml") + f": {field}: ")

    def test_an_agent_that_is_off_leaves_the_model_to_the_next_one(self):
        reg = self.load('agents_off = ["claude"]\n[pack.p.models]\nreader = "cheap"')
        self.assertEqual(self.model(reg, "w", "reader"), ("cheap", ["--y", "-c", "model=cheap"]))


if __name__ == "__main__":
    unittest.main()
