"""`roci doctor` on fakes: hc, Keychain, Telegram, the API, the tailnet route, trigger cursors."""

import json
import os
import shutil
import tempfile
import unittest

from roci.cli import doctor
from roci.config import parse_config
from roci.store import Store

TOKEN = "123456:" + "Zq" * 18

STATUS = """https://box.example.ts.net (tailnet only)
|-- /files proxy http://127.0.0.1:8780
|-- /roci   proxy http://127.0.0.1:7624

https://box.example.ts.net:8443 (tailnet only)
|-- / proxy http://127.0.0.1:8796
"""


class FakeRun:
    def __init__(self, logged_in=True, env="PATH=/bin\nHOME=/h\n", hc_code=0, ts=STATUS, ts_code=0,
                 codex_in=True, codex_version="codex-cli 0.171.0"):
        self.logged_in, self.env, self.hc_code, self.ts, self.ts_code = logged_in, env, hc_code, ts, ts_code
        self.codex_in, self.codex_version = codex_in, codex_version
        self.calls = []

    def __call__(self, argv, timeout=60):
        self.calls.append(list(argv))
        if argv[0] == "tailscale":
            return self.ts_code, self.ts
        if argv[-1] == "--json":
            return 0, json.dumps({"loggedIn": self.logged_in})
        if argv[-2:] == ["login", "status"]:
            return (0, "Logged in using ChatGPT\n") if self.codex_in else (1, "")
        if argv[-1] == "--version":
            return 0, self.codex_version
        return self.hc_code, self.env


class FakeClient:
    url = "http://127.0.0.1:7624"

    def __init__(self, health=None, error=None):
        self.health, self.error = health, error

    def get(self, path):
        if self.error:
            raise RuntimeError(self.error)
        return self.health


class Pack:
    def __init__(self, name, triggers):
        self.name, self.triggers = name, triggers


class Worker:
    def __init__(self, name, host, args, live=True):
        self.name, self.host, self.args, self.live = name, host, args, live


class Registry:
    packs = {"dev": Pack("dev", [{"name": "linear"}, {"name": "github"}]), "core": Pack("core", [])}
    workers = {"cx": Worker("cx", "codex", ["-c", "model=gpt-x", "-c", "model_reasoning_effort=high"]),
               "off": Worker("off", "codex", ["-c", "model=gpt-old"], live=False),
               "cl": Worker("cl", "claude", ["--model", "claude-x"])}


MODELS = json.dumps({"client_version": "0.171.0", "models": [{"slug": "gpt-x"}, {"slug": "gpt-y"}]})


def health(**kw):
    h = {"ok": True, "last_seq": 42, "paused": [], "core_started": {"ts": "2026-11-22T10:00:00Z"},
         "runners": {"m5": "2026-11-22T10:01:00Z"},
         "cursors": [{"name": "trigger:dev:linear", "last_poll": "2026-11-22T10:00:30Z", "fails": 0},
                     {"name": "trigger:dev:github", "last_poll": "2026-11-22T10:00:40Z", "fails": 0},
                     {"name": "telegram:updates", "last_poll": None, "fails": 0}]}
    h.update(kw)
    return h


class DoctorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="roci-doctor-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        Store.open(os.path.join(self.tmp, "roci.db")).close()
        self.cfg = parse_config(f'state_dir = "{self.tmp}"\n[telegram]\nuser_id = 42\n'
                                '[runner]\nbackends = ["hc", "headless"]\n')

    def doc(self, *, run=None, client=None, secret=lambda name: TOKEN, live=False, getme=None,
            models=MODELS):
        self.getme_calls = []

        def _getme(token, uid):
            self.getme_calls.append(uid)
            return {"is_bot": True, "username": "roci_test_bot"}

        return doctor.run_doctor(self.cfg, live=live, client=client or FakeClient(health()),
                                 run=run or FakeRun(), secret=secret, getme=getme or _getme,
                                 registry_loader=lambda paths: Registry(),
                                 read_text=lambda path: models)

    def text(self, rep):
        return "\n".join(rep.lines)

    def test_all_green(self):
        rep = self.doc()
        self.assertEqual(rep.failed, 0, self.text(rep))
        t = self.text(rep)
        for line in ("ok   python 3.11+", "ok   database", "ok   packs: core, dev", "ok   hc core: healthy",
                     "ok   hc core env: clean", "ok   claude login: Claude logged in",
                     "ok   codex login: Codex logged in", "ok   codex model gpt-x: in this Codex's model list", "ok   telegram token: Keychain item roci-telegram readable",
                     "ok   api: http://127.0.0.1:7624, last event #42",
                     "ok   tailnet route: https://box.example.ts.net/roci", "ok   core started",
                     "ok   trigger:dev:linear: last poll 2026-11-22T10:00:30Z", "ok   trigger:dev:github"):
            self.assertIn(line, t)
        self.assertIn("note telegram getMe skipped", t)
        self.assertEqual(self.getme_calls, [])
        self.assertNotIn(TOKEN, t)

    def test_hc_calls_are_read_only(self):
        run = FakeRun()
        self.doc(run=run)
        hc = [c for c in run.calls if c[0] == "hc"]
        self.assertEqual(hc, [["hc", "exec", "--", "env"],
                              ["hc", "exec", "--", "claude", "auth", "status", "--json"],
                              ["hc", "exec", "--", "codex", "login", "status"],
                              ["hc", "exec", "--", "codex", "--version"]])
        self.assertIn(["tailscale", "serve", "status"], run.calls)

    def test_live_calls_getme_and_never_prints_the_token(self):
        rep = self.doc(live=True)
        self.assertEqual(self.getme_calls, [42])
        self.assertIn("ok   telegram getMe: @roci_test_bot", self.text(rep))

        def boom(token, uid):
            raise RuntimeError(f"failed https://api.telegram.org/bot{token}/getMe")
        rep = self.doc(live=True, getme=boom)
        self.assertIn("FAIL telegram getMe", self.text(rep))
        self.assertNotIn(TOKEN, self.text(rep))

    def test_failures(self):
        cases = [
            (dict(run=FakeRun(logged_in=False)), "FAIL claude login: Claude is not logged in inside the hc core: "
                                                 "run `claude auth login`"),
            (dict(run=FakeRun(codex_in=False)), "FAIL codex login: Codex is not logged in inside the hc core: "
                                                "run `codex login`"),
            (dict(models=MODELS.replace("gpt-x", "gpt-z")), "FAIL codex model gpt-x: not in this Codex's model list"),
            (dict(run=FakeRun(hc_code=127)), "FAIL hc core: hc is not installed"),
            (dict(run=FakeRun(hc_code=1)), "FAIL hc core: not reachable"),
            (dict(run=FakeRun(env="PATH=/bin\nCLAUDE_CODE_X=1\nHERDR_ENV=1\n")), "FAIL hc core env: has CLAUDE_CODE_X, HERDR_ENV"),
            (dict(secret=lambda name: None), "FAIL telegram token: Keychain item roci-telegram not readable"),
            (dict(client=FakeClient(error="cannot reach Roci")), "FAIL api: cannot reach Roci"),
            (dict(run=FakeRun(ts=STATUS.replace("7624", "7625"))), "FAIL tailnet route: no tailscale serve path"),
            (dict(run=FakeRun(ts_code=1)), "FAIL tailnet route: tailscale serve status failed"),
            (dict(client=FakeClient(health(core_started=None))), "FAIL core started"),
            (dict(client=FakeClient(health(cursors=[{"name": "trigger:dev:linear", "last_poll": "x", "fails": 3,
                                                     "last_error": "HTTP 401"}]))),
             "FAIL trigger:dev:linear: 3 failures in a row"),
            (dict(client=FakeClient(health(cursors=[]))), "FAIL trigger:dev:github: never polled"),
        ]
        for kw, want in cases:
            rep = self.doc(**kw)
            self.assertIn(want, self.text(rep), kw)
            self.assertGreater(rep.failed, 0, kw)

    def test_model_list_of_another_codex_version_proves_nothing(self):
        rep = self.doc(run=FakeRun(codex_version="codex-cli 0.172.0"), models=MODELS.replace("gpt-x", "gpt-z"))
        self.assertEqual(rep.failed, 0, self.text(rep))
        self.assertIn("ok   codex model gpt-x: cannot be checked", self.text(rep))
        self.assertNotIn("gpt-old", self.text(rep), "a worker that is not live is not checked")

    def test_checks_follow_the_agent_registry(self):
        """A worker that runs on both agents: each agent's login is checked, and its Codex args'
        pinned model; an agent no live worker uses is not checked."""
        from roci.model import Pack
        from roci.packs import check_registry, parse_worker
        p = Pack(name="core", version="1", path="/virtual/core")
        for d in ({"name": "duo", "backend": "fake", "live": True, "agents": ["claude", "codex"],
                   "args": {"claude": ["--model", "claude-x"], "codex": ["-c", "model=gpt-y"]}},):
            p.workers[d["name"]] = parse_worker(d, "/v/duo.toml", "core")
        reg = check_registry([p])
        run = FakeRun()
        rep = doctor.run_doctor(self.cfg, client=FakeClient(health()), run=run, secret=lambda n: TOKEN,
                                registry_loader=lambda paths: reg, read_text=lambda path: MODELS)
        t = self.text(rep)
        self.assertIn("ok   claude login: Claude logged in", t)
        self.assertIn("ok   codex login: Codex logged in", t)
        self.assertIn("ok   codex model gpt-y: in this Codex's model list", t)
        q = check_registry([Pack(name="core", version="1", path="/virtual/core")])
        rep = doctor.run_doctor(self.cfg, client=FakeClient(health()), run=FakeRun(), secret=lambda n: TOKEN,
                                registry_loader=lambda paths: q, read_text=lambda path: MODELS)
        self.assertNotIn("login", self.text(rep), "no live worker runs on an agent")

    def test_missing_database_and_bad_packs(self):
        os.remove(os.path.join(self.tmp, "roci.db"))

        def bad(paths):
            raise ValueError("pack.toml: name missing")
        rep = doctor.run_doctor(self.cfg, client=FakeClient(health()), run=FakeRun(), secret=lambda n: TOKEN,
                                registry_loader=bad)
        t = self.text(rep)
        self.assertIn("FAIL database: no database", t)
        self.assertIn("FAIL packs: pack.toml: name missing", t)

    def test_no_hc_backend_skips_hc_and_no_user_id_skips_the_token(self):
        self.cfg = parse_config(f'state_dir = "{self.tmp}"\n[runner]\nbackends = ["headless"]\n')
        run = FakeRun()
        rep = self.doc(run=run, secret=lambda n: self.fail("token read without a user id"))
        self.assertFalse([c for c in run.calls if c[0] == "hc"])
        self.assertIn("note telegram: no [telegram] user_id", self.text(rep))

    def test_python_too_old(self):
        rep = doctor.run_doctor(self.cfg, client=FakeClient(health()), run=FakeRun(), secret=lambda n: TOKEN,
                                registry_loader=lambda p: Registry(), python=(3, 10, 4))
        self.assertIn("FAIL python 3.11+: 3.10.4", self.text(rep))

    def test_serve_routes_parse(self):
        self.assertEqual(doctor.serve_routes(STATUS), [
            ("https://box.example.ts.net/files", "http://127.0.0.1:8780"),
            ("https://box.example.ts.net/roci", "http://127.0.0.1:7624"),
            ("https://box.example.ts.net:8443", "http://127.0.0.1:8796")])
        self.assertIsNone(doctor.board_route("No serve config\n", 7624))
        self.assertEqual(doctor.board_route("https://h.ts.net (tailnet only)\n|-- / proxy http://localhost:7624\n",
                                            7624), "https://h.ts.net")


class PackCheckTest(unittest.TestCase):
    """`[doctor] check` of a pack: what `roci doctor` asks the pack itself."""

    def lines(self, body, table='[doctor]\ncheck = "adapters.own.check"\n'):
        root = self.enterContext(tempfile.TemporaryDirectory())
        os.makedirs(os.path.join(root, "p", "adapters"))
        with open(os.path.join(root, "p", "pack.toml"), "w") as f:
            f.write('name = "p"\n' + table + "[config]\nsize = 3\n")
        with open(os.path.join(root, "p", "adapters", "own.py"), "w") as f:
            f.write(body)
        cfg = parse_config(f'state_dir = "{root}"\n[packs]\npaths = ["{root}/p"]\n[runner]\nbackends = ["headless"]\n[pack.p]\nsize = 4\n')
        return doctor.run_doctor(cfg, client=FakeClient(error="down"), run=FakeRun()).lines

    def test_what_it_says(self):
        for body, line in (("def check(config):\n    return []\n", "ok   pack p"),
                           ("def check(config):\n    return [f\"size is {config['size']}\", 'b']\n", "FAIL pack p: size is 4; b"),
                           ("def check(config):\n    return config['gone']\n", "FAIL pack p: its check failed: KeyError: 'gone'")):
            with self.subTest(line):
                self.assertIn(line, self.lines(body))

    def test_one_that_takes_a_second_argument_gets_the_names_of_the_loaded_packs(self):
        for head in ("def check(config, packs):", "def check(config, packs=()):"):
            with self.subTest(head):
                self.assertIn("FAIL pack p: ['p'] 4", self.lines(head + "\n    return [f\"{sorted(packs)} {config['size']}\"]\n"))

    def test_a_pack_without_one_has_no_line(self):
        self.assertEqual([x for x in self.lines("", table="") if "pack p" in x], [])

    def test_one_that_is_not_there_fails_the_load(self):
        for table in ('[doctor]\ncheck = "adapters.own.gone"\n', '[doctor]\ncheck = "adapters.gone.check"\n', "[doctor]\ncheck = 3\n",
                      '[doctor]\nchek = "adapters.own.check"\n', "doctor = 3\n"):
            with self.subTest(table):
                self.assertTrue(any(x.startswith("FAIL packs: ") for x in self.lines("def check(config):\n    return []\n", table)))


if __name__ == "__main__":
    unittest.main()
