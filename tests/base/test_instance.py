"""Two instances apart (`[instance] name`), the machine-local config selector, `[packs] agents_off`,
and the `job.machine` / `goal.machine` events the move tool uses."""

import os
import tempfile
import unittest

from roci import instance
from roci.config import ConfigError, default_config_path, load_config, parse_config
from roci.model import Pack
from roci.packs import parse_worker, registry_without
from roci.runner import naming
from roci.store import Store

from ..store._util import ev, make_goal, make_job


class InstanceNamesTest(unittest.TestCase):
    def tearDown(self):
        instance.use(None)

    def test_the_default_keeps_every_name_the_first_install_used(self):
        instance.use(None)
        self.assertEqual(instance.label(), "1")
        self.assertEqual(instance.selector(), {"roci": "1"})
        self.assertEqual(naming.space_id({"id": "G-12"}, "per_goal", "dev"), "roci-g12")
        self.assertEqual(naming.space_id({"id": "G-12"}, "shared", "dev"), "roci-dev")
        self.assertEqual(naming.space_id({"id": "G-12"}, "builds", "dev"), "roci-builds")
        self.assertEqual(naming.session_name("G-12", "ios-north", "J-3"), "g12-ios-north-j3")
        self.assertEqual(naming.worker_labels(goal="G-1", job="J-1", worker="w", pack="p", space=None,
                                              tab=None)["roci"], "1")
        self.assertEqual(instance.system_terminal("runner", "macbook"), "roci-runner-macbook")
        self.assertEqual(instance.system_terminal("core"), "roci-core")

    def test_a_named_instance_never_shares_a_name_label_or_space(self):
        instance.use("home")
        self.assertEqual(instance.selector(), {"roci": "home"})
        self.assertFalse(instance.owns({"roci": "1"}))
        self.assertTrue(instance.owns({"roci": "home"}))
        self.assertEqual(naming.space_id({"id": "G-12"}, "per_goal", "dev"), "home-g12")
        self.assertEqual(naming.space_id({"id": "G-12"}, "shared", "core"), "home-core")
        self.assertEqual(naming.session_name("G-12", "ios-north", "J-3"), "home-g12-ios-north-j3")
        self.assertLessEqual(len(naming.session_name("G-12345", "a-very-long-worker-name", "J-99999", 3)), 32)
        self.assertEqual(naming.system_labels()["roci"], "home")
        self.assertEqual(instance.system_terminal("runner", "m5"), "home-runner-m5")
        self.assertEqual(instance.display(), "Home")

    def test_a_named_instances_goal_space_is_its_own(self):
        instance.use("home")
        st = Store.open(":memory:")
        self.addCleanup(st.close)
        st.record(ev("goal.created", {"kind": "k", "pack": "p", "workflow": "wf", "title": "t", "inputs": {},
                                      "space": "@own"}))
        self.assertEqual(st.get_goal("G-1")["space"], "home-g1")

    def test_bad_names_are_refused(self):
        for bad in ("", "R", "roci-2", "1abc", "a" * 13):
            with self.assertRaises(ValueError):
                instance.use(bad) if bad else instance.use("Bad")
        with self.assertRaises(ConfigError):
            parse_config('[instance]\nname = "Roci 2"\n')


class ConfigSelectorTest(unittest.TestCase):
    def tearDown(self):
        instance.use(None)

    def test_env_then_selector_file_then_default(self):
        with tempfile.TemporaryDirectory() as d:
            sel = os.path.join(d, "instance")
            cfg = os.path.join(d, "mine.toml")
            with open(cfg, "w") as f:
                f.write('machine = "macbook"\n[instance]\nname = "home"\n[api]\nport = 7700\n')
            self.assertTrue(default_config_path({"ROCI_INSTANCE_FILE": sel}).endswith("instance/roci.toml"))
            with open(sel, "w") as f:
                f.write("# which Roci this Mac runs\n" + cfg + "\n")
            self.assertEqual(default_config_path({"ROCI_INSTANCE_FILE": sel}), cfg)
            self.assertEqual(default_config_path({"ROCI_INSTANCE_FILE": sel, "ROCI_CONFIG": "/x/y.toml"}),
                             "/x/y.toml")
            with open(sel, "w") as f:
                f.write("instance/roci.macbook.toml\n")
            self.assertTrue(default_config_path({"ROCI_INSTANCE_FILE": sel}).endswith(
                os.path.join("instance", "roci.macbook.toml")))
            c = load_config(cfg)
            self.assertEqual((c.machine, c.instance_name, c.api_port), ("macbook", "home", 7700))
            self.assertEqual(instance.name(), "home")       # loading the file sets the process's instance



class AgentsOffTest(unittest.TestCase):
    def registry(self, off=(), allow=None):
        p = Pack(name="t", version="1", path="/virtual/t")
        for d in ({"name": "fix", "backend": "fake", "agents": ["agy", "claude", "codex"], "aliases": ["fix-agy"],
                   "args": {"agy": ["-m", "g"], "claude": ["--model", "c"], "codex": ["-c", "x"]}, "live": True},
                  {"name": "only-agy", "backend": "fake", "agents": ["agy"], "args": {"agy": []}, "live": True}):
            w = parse_worker(d, f"/virtual/t/workers/{d['name']}.toml", "t")
            p.workers[w.name] = w
        return registry_without([p], off, agents_allow=allow)

    def test_without_agents_off_nothing_changes(self):
        reg = self.registry()
        self.assertEqual(reg.worker("fix").agents, ["agy", "claude", "codex"])
        self.assertEqual(reg.pick_agent("fix-agy"), ("agy", None))

    def test_an_agent_off_leaves_every_worker_and_alias(self):
        reg = self.registry(["agy"])
        self.assertNotIn("agy", reg.agents)
        fix = reg.worker("fix")
        self.assertEqual((fix.agents, fix.host), (["claude", "codex"], "claude"))
        self.assertEqual(reg.pick_agent("fix-agy"), ("claude", None))      # the alias falls back
        self.assertEqual(reg.pick_agent("fix", {"agent": "agy"})[0], None)  # refused, not queued forever
        self.assertFalse(reg.worker("only-agy").live)

    def test_agents_allow_exempts_only_named_workers(self):
        from roci.packs import agent_disabled, agents_allow, agents_fully_off
        reg = self.registry(["agy"], allow={"agy": ["only-agy"]})
        self.assertIn("agy", reg.agents)
        self.assertEqual(reg.worker("fix").agents, ["claude", "codex"])
        self.assertEqual(reg.pick_agent("fix", {"agent": "agy"})[0], None)
        self.assertTrue(reg.worker("only-agy").live)
        self.assertEqual(reg.worker("only-agy").agents, ["agy"])
        cfg = parse_config('[packs]\nagents_off = ["agy"]\nagents_allow = { agy = ["only-agy"] }\n')
        self.assertEqual(agents_allow(cfg), {"agy": ["only-agy"]})
        self.assertEqual(agents_fully_off(cfg), [])
        self.assertTrue(agent_disabled(cfg, "agy", "fix"))
        self.assertFalse(agent_disabled(cfg, "agy", "only-agy"))
        self.assertTrue(agent_disabled(cfg, "agy"))


class MoveEventsTest(unittest.TestCase):
    def test_job_machine_moves_the_job_its_lease_and_its_sessions(self):
        st = Store.open(":memory:")
        self.addCleanup(st.close)
        g = make_goal(st)
        j = make_job(st, g)
        st.append(ev("job.leased", {"runner": "m5", "until": "2099-01-01T00:00:00Z", "machine": "m5"}, job=j))
        st.append(ev("session.started", {"session": "S-1", "machine": "m5", "backend": "hc", "terminal_name": "t"},
                     job=j))
        st.append(ev("job.started", {"session": "S-1"}, job=j))
        st.append(ev("job.result", {"verdict": "ok", "summary": "s"}, job=j))
        got = st.record(ev("job.machine", {"machine": "macbook", "was": "m5"}, job=j))
        self.assertIsNone(got.rejected)
        row = st.get_job(j)
        self.assertEqual((row["machine"], row["lease_owner"]), ("macbook", "macbook"))
        self.assertEqual(st.list_sessions(job=j)[0]["machine"], "macbook")
        self.assertTrue(st.record(ev("job.machine", {"machine": "auto", "was": "m5"}, job=j)).rejected)

    def test_goal_machine_changes_only_a_goal_placed_on_the_old_machine(self):
        st = Store.open(":memory:")
        self.addCleanup(st.close)
        g = st.record(ev("goal.created", {"kind": "k", "pack": "p", "workflow": "wf", "title": "t",
                                          "inputs": {"machine": "m5", "ticket": "X-1"}})).goal
        self.assertIsNone(st.record(ev("goal.machine", {"machine": "macbook", "was": "m5"}, goal=g)).rejected)
        self.assertEqual(st.get_goal(g)["inputs"], {"machine": "macbook", "ticket": "X-1"})
        self.assertTrue(st.record(ev("goal.machine", {"machine": "macbook", "was": "m5"}, goal=g)).rejected)


if __name__ == "__main__":
    unittest.main()


class TachiConfigTest(unittest.TestCase):
    """A second instance runs beside the default one on one machine (fixtures/instances/)."""

    def tearDown(self):
        instance.use(None)

    def load(self, name):
        here = os.path.dirname(os.path.abspath(__file__))
        return load_config(os.path.join(here, "..", "fixtures", "instances", name))

    def test_tachi_shares_nothing_with_the_work_instance(self):
        work = self.load("work.toml")
        t = self.load("tachi.toml")
        self.assertEqual(instance.name(), "tachi")
        self.assertEqual((t.machine, t.instance_name), ("m5", "tachi"))
        self.assertNotEqual(t.state_dir, work.state_dir)
        self.assertNotEqual(t.api_port, work.api_port)
        self.assertNotEqual(t.telegram["keychain"], work.telegram["keychain"])
        self.assertTrue(t.telegram["board_url"].endswith("/tachi/"))
        self.assertEqual(t.telegram["user_id"], work.telegram["user_id"])
        self.assertEqual(t.owner_actor, work.owner_actor)
        self.assertEqual(instance.system_terminal("core"), "tachi-core")
        self.assertEqual(instance.system_terminal("runner", "m5"), "tachi-runner-m5")
        self.assertEqual(instance.selector(), {"roci": "tachi"})

    def test_tachi_is_bare(self):
        t = self.load("tachi.toml")
        self.assertEqual([os.path.basename(p) for p in t.pack_paths], ["core", "news-digest"])
        self.assertEqual(t.section("machines"), {})
        self.assertFalse(t.section("pack"))
        self.assertFalse([k for k in t.effects_live if k.split(".")[0] in ("linear", "jira", "github", "slack")])

    def test_doctor_finds_tachi_apart(self):
        from roci.cli.doctor import Report, _instance
        r = Report()
        _instance(r, self.load("tachi.toml"))
        self.assertFalse(r.failed, r.lines)
        self.assertTrue(any("instance apart" in ln and "own state, port and bot" in ln for ln in r.lines), r.lines)

    def test_the_cli_reaches_the_configs_own_port(self):
        from roci.cli.main import _default_url
        here = os.path.dirname(os.path.abspath(__file__))
        path = os.path.normpath(os.path.join(here, "..", "fixtures", "instances", "tachi.toml"))
        self.assertEqual(_default_url({"ROCI_CONFIG": path}), "http://127.0.0.1:7625")
        self.assertEqual(_default_url({"ROCI_CONFIG": path, "ROCI_URL": "http://x:1"}), "http://x:1")
