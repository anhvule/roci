import os
import sqlite3
import subprocess
import tempfile
import unittest

from roci import ids
from roci.config import ConfigError, load_config, parse_config
from roci.model import (Advance, Event, StartJob, command_from_dict, validate_question, validate_result)
from roci.secrets import env_name, redact, secret


class Ids(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(ids.parse_id("G-12"), ("G", 12))
        for bad in ("G-0", "X-1", "G1", "G-", None, 3):
            self.assertIsNone(ids.parse_id(bad))
        self.assertTrue(ids.is_id("J-3", "J"))
        self.assertFalse(ids.is_id("J-3", "G"))

    def test_counters(self):
        c = sqlite3.connect(":memory:")
        c.execute("CREATE TABLE counters(name TEXT PRIMARY KEY, value INTEGER NOT NULL)")
        self.assertEqual([ids.next_id(c, "G") for _ in range(3)], ["G-1", "G-2", "G-3"])
        ids.bump(c, "G-10")
        ids.bump(c, "G-5")
        self.assertEqual(ids.next_id(c, "G"), "G-11")
        self.assertEqual(ids.next_id(c, "J"), "J-1")
        c.close()

    def test_time(self):
        self.assertEqual(ids.add_seconds("2026-01-01T23:59:30Z", 60), "2026-01-02T00:00:30Z")
        self.assertEqual(ids.seconds_between("2026-01-01T00:05:00Z", "2026-01-01T00:00:00Z"), 300)
        self.assertEqual(ids.format_ts(ids.parse_ts("2026-01-01T09:00:00+02:00")), "2026-01-01T07:00:00Z")
        self.assertEqual([ids.parse_duration(d) for d in ("90s", "5m", "2h", "1d")], [90, 300, 7200, 86400])
        with self.assertRaises(ValueError):
            ids.parse_duration("5 minutes")


class Model(unittest.TestCase):
    def test_event_round_trip(self):
        e = Event("job.progress", {"text": "x"}, job="J-1", key="k")
        self.assertEqual(Event.from_dict(e.to_dict()), e)
        with self.assertRaises(ValueError):
            Event.from_dict({"body": {}})

    def test_command_round_trip(self):
        c = StartJob(key="G-1:b:job:1", goal="G-1", step="b", worker="w", inputs={"a": 1})
        d = c.to_dict()
        self.assertEqual(d["type"], "StartJob")
        self.assertEqual(command_from_dict(d), c)
        self.assertEqual(command_from_dict({"type": "Advance", "goal": "G-1", "to": "x"}),
                         Advance(goal="G-1", to="x"))
        with self.assertRaises(ValueError):
            command_from_dict({"type": "Advance", "goal": "G-1", "to": "x", "bogus": 1})
        with self.assertRaises(ValueError):
            command_from_dict({"type": "Nope"})

    def test_shapes(self):
        self.assertEqual(validate_result({"verdict": "ok", "summary": "s"}), [])
        self.assertTrue(validate_result({"verdict": "meh"}))
        self.assertTrue(validate_result({"verdict": "ok", "summary": "x" * 601}))
        self.assertEqual(validate_question({"text": "q", "options": [{"id": "A", "recommended": True}]}), [])
        self.assertTrue(validate_question({"text": "q", "options": [{"id": "A", "recommended": True},
                                                                    {"id": "B", "recommended": True}]}))
        self.assertTrue(validate_question({"text": ""}))


class Config(unittest.TestCase):
    TOML = """
machine = "m5"
state_dir = "~/.roci-test"
[api]
host = "127.0.0.1"
port = 7700
[packs]
paths = ["../core/packs/core", "/abs/pack"]
[telegram]
user_id = 1
quiet = "23:00-07:30"
[effects]
live = ["telegram.send"]
[agents]
model = "m"
[app_host]
bin = "~/bin/x"
[extra]
k = 1
"""

    def test_parse(self):
        cfg = parse_config(self.TOML, "/base/instance")
        self.assertEqual(cfg.machine, "m5")
        self.assertEqual(cfg.state_dir, os.path.expanduser("~/.roci-test"))
        self.assertEqual(cfg.db_path, os.path.join(cfg.state_dir, "roci.db"))
        self.assertEqual(cfg.api_port, 7700)
        self.assertEqual(cfg.pack_paths, ["/base/core/packs/core", "/abs/pack"])
        self.assertEqual(cfg.telegram, {"user_id": 1, "quiet": "23:00-07:30", "keychain": "roci-telegram"})
        self.assertEqual(cfg.effects_live, ["telegram.send"])
        self.assertEqual(cfg.app_host["bin"], os.path.expanduser("~/bin/x"))
        self.assertEqual(cfg.section("extra"), {"k": 1})

    def test_defaults_and_errors(self):
        cfg = parse_config("")
        self.assertEqual((cfg.api_host, cfg.api_port, cfg.effects_live), ("127.0.0.1", 7624, []))
        for bad, field in (('[api]\nport = "x"', "api.port"), ('[effects]\nlive = "all"', "effects.live"),
                           ('[telegram]\nuser_id = "me"', "telegram.user_id"), ("machine = [", "config")):
            with self.assertRaises(ConfigError) as cm:
                parse_config(bad)
            self.assertIn(field, str(cm.exception))

    def test_load_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "roci.toml")
            with open(p, "w") as f:
                f.write('[packs]\npaths = ["packs/a"]\n')
            self.assertEqual(load_config(p).pack_paths, [os.path.join(d, "packs", "a")])
        with self.assertRaises(ConfigError):
            load_config("/nonexistent/roci.toml")


class Secrets(unittest.TestCase):
    def fake_run(self, code, out):
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, code, stdout=out, stderr="")
        return run, calls

    def test_keychain_first(self):
        run, calls = self.fake_run(0, "from-keychain\n")
        v = secret("roci-x", environ={"ROCI_X": "from-env"}, run=run, which=lambda _: "/usr/bin/security")
        self.assertEqual(v, "from-keychain")
        self.assertEqual(calls, [["security", "find-generic-password", "-s", "roci-x", "-w"]])

    def test_env_fallback(self):
        run, _ = self.fake_run(44, "")
        self.assertEqual(secret("roci-x", environ={"ROCI_X": "e"}, run=run, which=lambda _: "/x"), "e")
        self.assertEqual(secret("roci-x", "OTHER", environ={"OTHER": "o"}, run=run, which=lambda _: None), "o")
        self.assertIsNone(secret("roci-x", environ={}, run=run, which=lambda _: None))

    def test_helpers(self):
        self.assertEqual(env_name("roci-telegram"), "ROCI_TELEGRAM_TOKEN")
        self.assertEqual(env_name("roci-linear.key"), "ROCI_LINEAR_KEY")
        run, _ = self.fake_run(44, "")
        self.assertEqual(secret("roci-telegram", environ={"ROCI_TELEGRAM_TOKEN": "t"}, run=run,
                                which=lambda _: None), "t")
        self.assertEqual(redact("token abcd1234 here", ["abcd1234"]), "token [secret] here")


if __name__ == "__main__":
    unittest.main()
