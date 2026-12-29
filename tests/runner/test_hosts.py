"""Agent host checks (login, pinned model), the core watch both ways, and machine routing."""

import json
import os
import subprocess
import unittest
import unittest.mock

from roci.config import parse_config
from roci.runner import for_machine
from roci.runner import hosts as H
from roci.runner.alert import NoToken, make_tell
from roci.runner.client import ApiClient, ClientError, StoreClient
from roci.runner.runner import TELL_RETRY_S, Runner, _Held
from roci.runner.watch import RunnerWatch

from ..api._util import ServerCase
from ..engine._util import job_flow, registry, sim_for
from ._util import RunnerCase

TOKEN = "123456:" + "Zq" * 18


class FakeHosts:
    def __init__(self):
        self.logged = {"claude": True, "codex": True}
        self.missing = set()
        self.calls = []

    def login(self, host):
        self.calls.append(("login", host))
        return self.logged.get(host)

    def missing_model(self, host, model):
        self.calls.append(("model", host, model))
        return model in self.missing if host in ("codex", "codex_cache") else None


class Parsers(unittest.TestCase):
    def test_login(self):
        self.assertTrue(H.parse_login("claude", 0, '{"loggedIn": true}'))
        self.assertFalse(H.parse_login("claude", 1, '{"loggedIn": false}'))
        self.assertIsNone(H.parse_login("claude", 0, "not json"))
        self.assertTrue(H.parse_login("codex", 0, "Logged in using ChatGPT"))
        self.assertFalse(H.parse_login("codex", 1, "", "Not logged in"))
        self.assertIsNone(H.parse_login("codex", 1, "", "Error loading configuration"))
        self.assertIsNone(H.parse_login("codex", None, ""))
        self.assertTrue(H.parse_login("agy", 0, "gemini-4-neon-high\tGemini 4 Neon (High)"))
        self.assertFalse(H.parse_login("agy", 1, "Error: Please sign in to view available models."))
        self.assertFalse(H.parse_login("agy", 1, "", "Please sign in"))
        self.assertIsNone(H.parse_login("agy", 1, "", "network timeout"))
        self.assertIsNone(H.parse_login("agy", None, ""))

    def test_pinned_model(self):
        self.assertEqual(H.pinned_model("codex", ["-c", "model=gpt-6.2-sol", "-c", "model_reasoning_effort=high"]),
                         "gpt-6.2-sol")
        self.assertEqual(H.pinned_model("codex", ["-m", "gpt-x"]), "gpt-x")
        self.assertEqual(H.pinned_model("claude", ["--model", "claude-opus-5-5", "--effort", "medium"]),
                         "claude-opus-5-5")
        self.assertIsNone(H.pinned_model("claude", ["model=x"]))
        self.assertIsNone(H.pinned_model("codex", ["-c", "check_for_update_on_startup=false"]))

    def test_model_missing(self):
        cache = {"client_version": "0.171.0", "models": [{"slug": "a"}, {"slug": "b"}]}
        self.assertFalse(H.model_missing("a", cache, "codex-cli 0.171.0"))
        self.assertTrue(H.model_missing("z", cache, "codex-cli 0.171.0"))
        self.assertIsNone(H.model_missing("z", cache, "codex-cli 0.172.0"), "another version's list")
        self.assertIsNone(H.model_missing("z", {"client_version": "0.171.0", "models": []}, "codex-cli 0.171.0"))
        self.assertIsNone(H.model_missing("z", None, "codex-cli 0.171.0"))

    def test_probe_runs_inside_the_hc_core(self):
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            out = {"auth": '{"loggedIn": true}', "login": "", "--version": "codex-cli 0.171.0"}[argv[4]]
            return subprocess.CompletedProcess(argv, 1 if argv[4] == "login" else 0, out,
                                               "Not logged in" if argv[4] == "login" else "")

        p = H.HostProbe(prefix=("hc", "exec", "--"), run=run,
                        read_text=lambda path: json.dumps({"client_version": "0.171.0", "models": [{"slug": "a"}]}))
        self.assertTrue(p.login("claude"))
        self.assertFalse(p.login("codex"))
        self.assertTrue(p.missing_model("codex", "z"))
        self.assertIsNone(p.missing_model("claude", "z"))
        self.assertEqual(calls, [["hc", "exec", "--", "claude", "auth", "status", "--json"],
                                 ["hc", "exec", "--", "codex", "login", "status"],
                                 ["hc", "exec", "--", "codex", "--version"]])

    def test_probe_for_config(self):
        p = H.probe_for(parse_config('[runner]\nbackends = ["hc"]\nhc = { bin = "/x/hc" }\n'))
        self.assertEqual(p.prefix, ["/x/hc", "exec", "--"])
        self.assertEqual(H.probe_for(parse_config('[runner]\nbackends = ["headless"]\n')).prefix, [])
        self.assertIsNone(H.probe_for(parse_config('[runner]\nbackends = ["fake"]\n')))


class HostGate(RunnerCase):
    def setUp(self):
        super().setUp()
        self.hosts = FakeHosts()
        self.runner.hosts = self.hosts

    def paused(self, scope):
        return [e for e in self.store.events(type="core.paused") if e.body.get("scope") == scope]

    def resumed(self, scope):
        return [e for e in self.store.events(type="core.resumed") if e.body.get("scope") == scope]

    def test_codex_logged_out_waits_and_claude_goes_on(self):
        self.hosts.logged["codex"] = False
        g = self.goal()
        jc = self.job(g, worker="codexy")
        ja = self.job(g, worker="agent")
        self.runner.start()
        self.assertEqual(self.store.get_job(ja)["state"], "running")
        job = self.store.get_job(jc)
        self.assertEqual(job["state"], "ready")
        self.assertEqual(job["progress"], "waiting: Codex is logged out on m1 (run codex login)")
        p = self.paused("runner:m1:codex")
        self.assertEqual(len(p), 1)
        self.assertIn("Run `codex login` on m1", p[0].body["text"])
        for _ in range(4):
            self.tick(31)
        self.assertEqual(len(self.paused("runner:m1:codex")), 1, "one message per episode")
        self.assertEqual(len(self.store.events(job=jc, type="job.progress")), 1)
        self.assertEqual([e.seq for e in self.store.events(type="core.paused")], [p[0].seq],
                         "nothing else paused")
        self.hosts.logged["codex"] = True
        self.tick(31)
        self.assertEqual(len(self.resumed("runner:m1:codex")), 1)
        self.assertEqual(self.store.get_job(jc)["state"], "running")
        self.tick(31)
        self.assertEqual(len(self.resumed("runner:m1:codex")), 1)

    def test_claude_logged_out_codex_goes_on(self):
        self.hosts.logged["claude"] = False
        g = self.goal()
        ja = self.job(g, worker="agent")
        jc = self.job(g, worker="codexy")
        self.runner.start()
        self.assertEqual(self.store.get_job(jc)["state"], "running")
        self.assertEqual(self.store.get_job(ja)["state"], "ready")
        self.assertIn("claude auth login", self.paused("runner:m1:claude")[0].body["text"])

    def test_unclear_answer_carries_on(self):
        self.hosts.logged["codex"] = None
        g = self.goal()
        jc = self.job(g, worker="codexy")
        self.runner.start()
        self.assertEqual(self.store.get_job(jc)["state"], "running")
        self.assertEqual(self.store.events(type="core.paused"), [])

    def test_unclear_answer_keeps_an_open_episode(self):
        self.hosts.logged["codex"] = False
        g = self.goal()
        jc = self.job(g, worker="codexy")
        self.runner.start()
        self.hosts.logged["codex"] = None          # the check timed out
        self.tick(31)
        self.assertEqual(self.resumed("runner:m1:codex"), [])
        self.assertEqual(self.store.get_job(jc)["state"], "ready")
        self.hosts.logged["codex"] = True
        self.tick(31)
        self.assertEqual(len(self.resumed("runner:m1:codex")), 1)
        self.assertEqual(self.store.get_job(jc)["state"], "running")

    def test_unclear_model_answer_keeps_an_open_episode(self):
        self.hosts.missing = {"test"}
        g = self.goal()
        jc = self.job(g, worker="codexy")
        self.runner.start()
        real = self.hosts.missing_model
        self.hosts.missing_model = lambda host, model: None
        self.tick(31)
        self.assertEqual(self.resumed("runner:m1:codex:model"), [])
        self.assertEqual(self.store.get_job(jc)["state"], "ready")
        self.hosts.missing_model = real
        self.hosts.missing = set()
        self.tick(31)
        self.assertEqual(len(self.resumed("runner:m1:codex:model")), 1)

    def test_missing_model_blocks_its_workers(self):
        self.hosts.missing = {"test"}
        g = self.goal()
        jc = self.job(g, worker="codexy")
        self.runner.start()
        self.assertEqual(self.store.get_job(jc)["state"], "ready")
        self.assertEqual(self.store.get_job(jc)["progress"], "waiting: Codex on m1 cannot use test")
        p = self.paused("runner:m1:codex:model")
        self.assertEqual(len(p), 1)
        self.assertIn("cannot use test", p[0].body["text"])
        self.assertIn("codexy", p[0].body["text"])
        self.hosts.missing = set()
        self.tick(31)
        self.assertEqual(len(self.resumed("runner:m1:codex:model")), 1)
        self.assertEqual(self.store.get_job(jc)["state"], "running")

    def test_no_resume_while_logged_out(self):
        g, j, s = self.started()
        self.hosts.logged["claude"] = False
        self.backend.lose(s["terminal_name"])
        self.tick(31)
        self.assertEqual(self.store.events(job=j, type="session.resumed"), [])
        self.assertIn("logged out", self.store.get_job(j)["progress"])
        self.hosts.logged["claude"] = True
        self.tick(31)
        self.assertEqual(len(self.store.events(job=j, type="session.resumed")), 1)

    def test_leased_job_waits_when_its_host_logs_out_before_the_start(self):
        g = self.goal()
        j = self.job(g, worker="codexy")
        self.runner.check_preflight(force=True)
        self.client.lease(runner="m1", machine="m1", workers=["codexy"], capacity={"codexy": 1},
                          reclaim=[], now=self.clock())
        self.runner.held[j] = _Held()
        self.hosts.logged["codex"] = False
        self.tick(31)
        job = self.store.get_job(j)
        self.assertEqual(job["state"], "leased")
        self.assertIn("logged out", job["progress"])
        self.assertEqual(self.backend.terminals, {})

    def test_restart_in_an_episode_tells_nothing_new_and_closes_it_after_login(self):
        self.hosts.logged["codex"] = False
        g = self.goal()
        jc = self.job(g, worker="codexy")
        self.runner.start()
        self.assertEqual(len(self.paused("runner:m1:codex")), 1)
        again = Runner(self.client, self.registry, {"fake": self.backend}, machine="m1", state_dir=self.tmp,
                       clock=self.clock, log=self.logs.append, hosts=self.hosts)
        self.clock.advance(5)
        again.start()
        self.assertEqual(len(self.paused("runner:m1:codex")), 1)
        self.hosts.logged["codex"] = True
        self.clock.advance(31)
        again.tick()
        self.assertEqual(len(self.resumed("runner:m1:codex")), 1)
        self.assertEqual(self.store.get_job(jc)["state"], "running")

    def test_stale_scope_from_before_a_restart_is_closed(self):
        self.record("core.paused", {"scope": "runner:m1:codex", "reason": "x"})
        self.record("core.paused", {"scope": "runner:m1:silent", "reason": "x"})
        self.runner.start()
        self.assertEqual(len(self.resumed("runner:m1:codex")), 1)
        self.assertEqual(self.resumed("runner:m1:silent"), [], "the core's watch closes that one")

    def no_scopes(self, error=None):
        """The core does not answer which scopes are paused. Returns the calls it got, and what ends that."""
        real, asked = self.client.paused_scopes, []

        def paused_scopes():
            asked.append(1)
            raise error or ClientError("timed out")

        self.client.paused_scopes = paused_scopes
        return asked, lambda: setattr(self.client, "paused_scopes", real)

    def test_a_stale_scope_is_closed_also_when_the_core_did_not_answer_at_the_start(self):
        for error in (ClientError("timed out"), ClientError("502 bad gateway", 502), ValueError("not json")):
            with self.case(error=str(error)):
                scopes = ("runner:m1", "runner:m1:codex", "runner:m1:codex:model")
                others = ("runner:m1:silent", "runner:m2", "all")
                for scope in scopes + others:
                    self.record("core.paused", {"scope": scope, "reason": "x"})
                _, mend = self.no_scopes(error)
                self.runner.start()
                self.tick(31)
                mend()
                for _ in range(3):
                    self.tick(31)
                self.assertEqual([len(self.resumed(s)) for s in scopes], [1, 1, 1], self.logs)
                self.assertEqual([len(self.resumed(s)) for s in others], [0, 0, 0], self.logs)

    def test_a_scope_read_late_stays_open_while_its_check_is_unclear(self):
        for scope in ("runner:m1:codex", "runner:m1:codex:model"):
            with self.case(scope=scope):
                self.record("core.paused", {"scope": scope, "reason": "x"})
                clear = self.hosts.missing_model
                if scope.endswith(":model"):
                    self.hosts.missing_model = lambda host, model: None
                else:
                    self.hosts.logged["codex"] = None
                self.job(self.goal(), worker="codexy")
                _, mend = self.no_scopes()
                self.runner.start()
                mend()
                for _ in range(3):
                    self.tick(31)
                self.assertEqual(self.resumed(scope), [], self.logs)
                self.hosts.missing_model, self.hosts.logged["codex"] = clear, True
                self.tick(31)
                self.assertEqual(len(self.resumed(scope)), 1, self.logs)

    def test_the_scopes_are_asked_for_on_each_pass_until_they_were_read(self):
        asked, mend = self.no_scopes()
        self.runner.start()
        before = len(asked)
        for _ in range(5):
            self.tick(5)
        self.assertEqual(len(asked) - before, 5)
        self.assertEqual(len([line for line in self.logs if "timed out" in line]), 1, self.logs)
        mend()
        self.tick(5)
        asked, _ = self.no_scopes()
        self.tick(5)
        self.assertEqual(asked, [])

    def test_worker_cwd_missing_on_this_machine_waits(self):
        w = self.registry.worker("codexy")
        w.cwd = "/nowhere/repo"
        self.addCleanup(setattr, w, "cwd", None)
        g = self.goal()
        j = self.job(g, worker="codexy")
        self.runner.start()
        self.assertEqual(self.store.get_job(j)["state"], "ready")
        self.assertEqual(self.store.get_job(j)["progress"], "waiting: /nowhere/repo is not on m1")


class DoneSessions(RunnerCase):
    def test_status_of_a_done_jobs_session_is_reported_after_its_goal_ended(self):
        g, j, s = self.started()
        self.record("job.result", {"verdict": "ok", "summary": "done"}, job=j)
        self.record("goal.state", {"state": "done", "reason": "x"}, goal=g)
        self.backend.set_status(s["terminal_name"], "idle", turn=1)
        self.tick(5)
        n = len(self.store.events(job=j, type="session.status"))
        self.assertEqual(self.store.get_session(s["id"])["turn"], 1)
        self.tick(5)
        self.tick(5)
        self.assertEqual(len(self.store.events(job=j, type="session.status")), n, "changes only")
        self.backend.set_status(s["terminal_name"], "working", turn=2)   # the owner typed in it
        self.tick(5)
        self.assertEqual(self.store.get_session(s["id"])["turn"], 2)
        self.assertEqual(len(self.store.events(job=j, type="session.status")), n + 1)
        calls = len(self.backend.calls)
        self.tick(5)
        self.assertFalse([c for c in self.backend.calls[calls:] if c[0] == "info"],
                         "one listing per pass, no info call per finished session")


class Heartbeat(RunnerCase):
    def test_heartbeat_with_no_job_held(self):
        calls = []
        real = self.client.heartbeat

        def spy(**kw):
            calls.append(kw["jobs"])
            return real(**kw)
        self.client.heartbeat = spy
        self.runner.start()
        self.tick(31)
        self.assertEqual(calls[:2], [[], []])


class FailingClient:
    fail_since = None


class CoreWatch(unittest.TestCase):
    def setUp(self):
        from ._util import Clock
        self.clock = Clock()
        self.told = []
        self.ok = True
        self.client = FailingClient()

        def tell(text):
            self.told.append(text)
            return self.ok
        self.r = Runner(self.client, registry(job_flow()), {}, machine="mb", clock=self.clock, tell=tell,
                        core_down_s=600, api_url="https://box.example/roci")

    def test_one_message_down_one_back(self):
        self.client.fail_since = self.clock()
        self.r.watch_core()
        self.clock.advance(599)
        self.r.watch_core()
        self.assertEqual(self.told, [])
        self.clock.advance(2)
        self.r.watch_core()
        self.assertEqual(len(self.told), 1)
        self.assertIn("The runner on mb cannot reach Roci's core", self.told[0])
        self.assertIn("for 10 minutes", self.told[0])
        self.assertIn("https://box.example/roci", self.told[0])
        for _ in range(5):
            self.clock.advance(600)
            self.r.watch_core()
        self.assertEqual(len(self.told), 1)
        self.client.fail_since = None
        self.r.watch_core()
        self.r.watch_core()
        self.assertEqual(len(self.told), 2)
        self.assertIn("The runner on mb reaches Roci's core again", self.told[1])

    def test_short_outage_says_nothing(self):
        self.client.fail_since = self.clock()
        self.clock.advance(300)
        self.r.watch_core()
        self.client.fail_since = None
        self.r.watch_core()
        self.assertEqual(self.told, [])

    def test_failed_send_is_tried_again_later(self):
        self.ok = False
        self.client.fail_since = self.clock()
        self.clock.advance(601)
        self.r.watch_core()
        self.r.watch_core()
        self.assertEqual(len(self.told), 1, "no retry before TELL_RETRY_S")
        self.ok = True
        self.clock.advance(TELL_RETRY_S)
        self.r.watch_core()
        self.r.watch_core()
        self.assertEqual(len(self.told), 2)

    def test_api_client_tracks_failures(self):
        import urllib.error
        from ._util import Clock
        clock = Clock()
        state = {"mode": "down"}

        class Resp:
            def __init__(self, body):
                self.body = body

            def read(self):
                return self.body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def opener(req, timeout):
            if state["mode"] == "down":
                raise urllib.error.URLError("connection refused")
            if state["mode"] == "502":
                raise urllib.error.HTTPError(req.full_url, 502, "bad gateway", {}, None)
            if state["mode"] == "409":
                raise urllib.error.HTTPError(req.full_url, 409, "conflict", {}, None)
            return Resp(b'{"paused": ["runner:mb:codex", "all"]}')

        c = ApiClient("https://box.example/roci/", opener=opener, clock=clock)
        with self.assertRaises(ClientError):
            c.list_jobs()
        t0 = c.fail_since
        self.assertEqual(t0, clock())
        clock.advance(30)
        state["mode"] = "502"
        with self.assertRaises(ClientError):
            c.heartbeat(runner="mb", machine="mb", jobs=[], now=clock())
        self.assertEqual(c.fail_since, t0, "a 502 from the proxy counts as down, from the first failure")
        state["mode"] = "409"
        c.append({"type": "x", "body": {}})
        self.assertIsNone(c.fail_since, "any answer below 500 is the core answering")
        state["mode"] = "up"
        self.assertEqual(c.paused_scopes(), ["runner:mb:codex", "all"])


class StartDuringAnOutage(unittest.TestCase):
    def test_keeps_trying_and_watches_the_core(self):
        import threading
        from roci.runner import _start

        class R:
            tick_s = 0
            tries = 0
            watched = 0

            def start(self):
                R.tries += 1
                if R.tries < 3:
                    raise ClientError("GET /v1/jobs: connection refused")

            def watch_core(self):
                R.watched += 1

        logs = []
        self.assertTrue(_start(R(), threading.Event(), logs.append))
        self.assertEqual((R.tries, R.watched), (3, 2))
        R.tries = 0
        self.assertFalse(_start(R(), threading.Event(), logs.append, once=True))

    def test_a_refusal_from_the_core_ends_it(self):
        import threading
        from roci.runner import _start

        class R:
            tick_s = 0

            def start(self):
                raise ClientError("POST /v1/events: 400 bad", 400)

            def watch_core(self):
                raise AssertionError("not an outage")

        self.assertFalse(_start(R(), threading.Event(), lambda m: None))


class Tell(unittest.TestCase):
    def test_no_user_id_no_tell(self):
        self.assertIsNone(make_tell(parse_config("")))

    def test_sends_scrubbed_to_the_owner_only(self):
        sent = []

        class Bot:
            def __init__(self, token, uid, scrub):
                self.uid, self.scrub = uid, scrub

            def send(self, text, quiet=False):
                sent.append((self.uid, self.scrub(text), quiet))
                return 1

        cfg = parse_config("[telegram]\nuser_id = 42\n")
        tell = make_tell(cfg, secret=lambda item: TOKEN if item == "roci-telegram" else None,
                         bot_factory=Bot)
        self.assertTrue(tell(f"core down; token {TOKEN} leaked?"))
        self.assertEqual(sent[0][0], 42)
        self.assertNotIn(TOKEN, sent[0][1])
        self.assertFalse(sent[0][2], "no [telegram] quiet: not silent")
        with self.assertRaises(NoToken):
            make_tell(cfg, secret=lambda item: None, bot_factory=Bot)("x")

    def test_quiet_hours_send_silently(self):
        sent = []

        class Bot:
            def __init__(self, token, uid, scrub):
                pass

            def send(self, text, quiet=False):
                sent.append(quiet)

        cfg = parse_config('[telegram]\nuser_id = 42\nquiet = "23:00-07:30"\n[schedule]\ntz = "UTC"\n')
        at = {"t": "2026-11-22T02:00:00Z"}
        tell = make_tell(cfg, secret=lambda item: TOKEN, bot_factory=Bot, clock=lambda: at["t"])
        tell("x")
        at["t"] = "2026-11-22T12:00:00Z"
        tell("y")
        self.assertEqual(sent, [True, False])

    def test_error_never_carries_the_token(self):
        class Bot:
            def __init__(self, token, uid, scrub):
                self.token = token

            def send(self, text, quiet=False):
                raise OSError(f"https://api.telegram.org/bot{self.token}/sendMessage failed")

        tell = make_tell(parse_config("[telegram]\nuser_id = 42\n"), secret=lambda item: TOKEN, bot_factory=Bot)
        with self.assertRaises(RuntimeError) as cm:
            tell("x")
        self.assertNotIn(TOKEN, str(cm.exception))


class Machines(RunnerCase):
    """A job with `machine` runs only on that machine's runner; no machine = the core's machine."""

    machine = "m1"

    def test_runner_on_another_machine_leases_only_its_jobs(self):
        g = self.goal()
        j_home = self.job(g, worker="codexy")
        j_mb = self.record("job.created", {"step": "build", "worker": "codexy", "mode": "run",
                                           "inputs": {"ticket": "X-2"}, "attempt": 1, "machine": "mb"},
                           goal=g).job
        home = StoreClient(self.store, mint=lambda j: f"tok-{j['id']}", default_machine="m1")
        self.runner.client = home
        mb = Runner(home, self.registry, {"fake": self.backend}, machine="mb", default_machine="m1",
                    state_dir=self.tmp, clock=self.clock, log=self.logs.append)
        mb.start()
        self.assertEqual(self.store.get_job(j_mb)["state"], "running")
        self.assertEqual(self.store.get_job(j_mb)["lease_owner"], "mb")
        self.assertEqual(self.store.get_job(j_home)["state"], "ready", "no machine: the core's, not mb")
        self.runner.start()
        self.assertEqual(self.store.get_job(j_home)["lease_owner"], "m1")
        s = self.store.session_for_job(j_mb)
        self.assertEqual(s["machine"], "mb")

    def test_goal_machine_input_places_its_jobs(self):
        sim, gid = sim_for(self, registry(job_flow()), inputs={"machine": "macbook"})
        self.assertEqual(sim.store.get_job("J-1")["machine"], "macbook")
        sim2, _ = sim_for(self, registry(job_flow()), inputs={"t": "x"})
        self.assertIsNone(sim2.store.get_job("J-1")["machine"])

    def test_for_machine_takes_its_table(self):
        cfg = parse_config('machine = "m5"\n[runner]\nbackends = ["hc", "headless"]\n'
                           '[machines.macbook]\nurl = "https://box.example/roci"\n'
                           'app_host = { bin = "~/.local/bin/herdr-app" }\n'
                           '[app_host]\nssh = "macbook"\nbin = "/x/herdr-app"\n')
        mb, home = for_machine(cfg, "macbook")
        self.assertEqual((mb.machine, home), ("macbook", "m5"))
        self.assertEqual(mb.runner["url"], "https://box.example/roci")
        self.assertNotIn("ssh", mb.app_host, "the window is local on the MacBook")
        self.assertEqual(mb.app_host["bin"], os.path.expanduser("~/.local/bin/herdr-app"))
        self.assertEqual(cfg.machine, "m5", "the loaded config is not changed")
        with self.assertRaises(ValueError) as cm:
            for_machine(cfg, "nope")
        self.assertIn("unknown machine 'nope' (known: m5, macbook;", str(cm.exception))
        same, home = for_machine(cfg, None)
        self.assertIs(same, cfg)
        self.assertEqual(home, "m5")


class ApiLeaseByMachine(ServerCase):
    def test_no_machine_is_the_cores_and_a_second_runner_takes_only_its_own(self):
        self.drive_to_jobs()
        self.assertEqual(self.lease(machine="mb", runner="mb")["jobs"], [])
        self.assertIsNotNone(self.store.kv_get("api:machine:mb"), "the call counts as the runner alive")
        got = [j["id"] for j in self.lease()["jobs"]]
        self.assertEqual(sorted(got), ["J-1", "J-2"])

    def test_an_idle_heartbeat_stamps_health(self):
        self.c.post("/v1/runner/heartbeat", {"runner": "mb", "machine": "mb", "jobs": []})
        self.clock.advance(120)              # runner.online is stored once per 10 minutes
        self.c.post("/v1/runner/heartbeat", {"runner": "mb", "machine": "mb", "jobs": []})
        self.assertEqual(self.c.get("/v1/health")["runners"]["mb"], self.clock())


class RunnerMain(unittest.TestCase):
    def test_unknown_machine_or_no_url_refuses_to_start(self):
        import contextlib
        import io
        import tempfile
        from roci.runner import main
        d = tempfile.mkdtemp(prefix="roci-main-")
        cfg = os.path.join(d, "roci.toml")
        with open(cfg, "w") as f:
            f.write(f'machine = "m5"\nstate_dir = "{d}"\n[machines.mb]\nbackends = ["fake"]\n')
        for argv, want in ((["--machine", "nope"], "unknown machine 'nope'"),
                           (["--machine", "mb"], "no core url for mb")):
            err = io.StringIO()
            env = {k: v for k, v in os.environ.items() if k != "ROCI_URL"}
            with contextlib.redirect_stderr(err), unittest.mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(main(["--config", cfg, *argv]), 2)
            self.assertIn(want, err.getvalue())


class Watch(RunnerCase):
    def setUp(self):
        super().setUp()
        cfg = parse_config('machine = "m1"\n[runner]\nsilent_s = 600\n')
        self.woke = []
        self.w = RunnerWatch(self.store, self.registry, cfg, clock=self.clock, wake=lambda: self.woke.append(1))

    def scoped(self, t, scope):
        return [e for e in self.store.events(type=t) if e.body.get("scope") == scope]

    def test_silent_runner_with_a_job_waiting_tells_once_and_closes(self):
        g = self.goal()
        self.record("job.created", {"step": "build", "worker": "codexy", "mode": "run", "inputs": {},
                                    "attempt": 1, "machine": "mb"}, goal=g)
        self.w.check()
        self.clock.advance(599)
        self.assertEqual(self.w.check(), [])
        self.clock.advance(2)
        out = self.w.check()
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].body["scope"], "runner:mb:silent")
        self.assertIn("never", out[0].body["text"])
        self.assertIn("J-1", out[0].body["text"])
        self.assertTrue(self.woke)
        self.clock.advance(600)
        self.assertEqual(self.w.check(), [], "one message per episode")
        self.store.kv_set("api:machine:mb", self.clock())
        self.clock.advance(60)
        self.w.check()
        self.assertEqual(len(self.scoped("core.resumed", "runner:mb:silent")), 1)
        self.assertFalse(self.store.paused("mb"), "the silent scope pauses nothing")

    def test_alive_runner_or_no_need_says_nothing(self):
        g = self.goal()
        self.job(g, worker="sleeper")                     # not live: needs no runner
        self.w.check()
        self.clock.advance(3600)
        self.assertEqual(self.w.check(), [])
        self.job(g, worker="agent")
        self.store.kv_set("api:runner:m1", self.clock())   # a runner from before api:machine
        self.clock.advance(60)
        self.assertEqual(self.w.check(), [])

    def test_core_restart_does_not_close_an_open_episode(self):
        g = self.goal()
        self.job(g, worker="agent")
        self.w.check()
        self.clock.advance(601)
        self.assertEqual(len(self.w.check()), 1)
        w = RunnerWatch(self.store, self.registry, parse_config('machine = "m1"'), clock=self.clock)
        self.clock.advance(60)
        self.assertEqual(w.check(), [], "the runner was not heard: the episode stays open")
        self.store.kv_set("api:machine:m1", self.clock())
        self.clock.advance(1)
        self.assertEqual([e.type for e in w.check()], ["core.resumed"])

    def test_core_restart_gives_grace(self):
        g = self.goal()
        self.job(g, worker="agent")
        self.store.kv_set("api:machine:m1", self.clock())
        self.clock.advance(7200)                           # the core was down two hours
        w = RunnerWatch(self.store, self.registry, parse_config('machine = "m1"'), clock=self.clock)
        self.assertEqual(w.check(), [])
        self.clock.advance(601)
        self.assertEqual(len(w.check()), 1)

    def test_episode_ends_when_nothing_needs_the_runner(self):
        g = self.goal()
        j = self.job(g, worker="agent")
        self.w.check()
        self.clock.advance(601)
        self.assertEqual(len(self.w.check()), 1)
        self.record("job.cancelled", {"reason": "x"}, job=j)
        self.w.check()
        self.assertEqual(len(self.scoped("core.resumed", "runner:m1:silent")), 1)


DUO = """name = "duo"
backend = "fake"
agents = ["codex", "claude"]
aliases = ["duo-claude"]
cap = 4
kickoff = "{prefix}build {ticket}"
resume = "{prefix}build {ticket}"
live = true

[args]
codex = ["-c", "model=gpt-x"]
claude = ["--model", "claude-x"]
"""


class OneWorkerTwoAgents(RunnerCase):
    """One worker that runs on both agents: each job starts on its own agent with that agent's
    args and prefix, and a check that fails for one agent holds only that agent's jobs."""

    def setUp(self):
        super().setUp()
        self.hosts = FakeHosts()
        import shutil
        from roci.packs import load_packs
        from ._util import PACK
        pack = os.path.join(self.tmp, "pack")
        shutil.copytree(PACK, pack)
        with open(os.path.join(pack, "workers", "duo.toml"), "w") as f:
            f.write(DUO)
        self.registry = load_packs([pack])
        self.client = StoreClient(self.store, mint=lambda j: f"tok-{j['id']}")
        n = iter(range(1, 10_000))
        self.runner = Runner(self.client, self.registry, {"fake": self.backend}, machine=self.machine,
                             state_dir=self.tmp, clock=self.clock,
                             new_uuid=lambda: f"00000000-0000-4000-8000-{next(n):012d}",
                             log=self.logs.append, workdir_exists=lambda p: os.path.isdir(p),
                             spawn=lambda fn: fn(), sleep=self._nap, mono=lambda: self._mono)
        self.runner.hosts = self.hosts

    def duo_job(self, g, agent=None, worker="duo"):
        body = {"step": "build", "worker": worker, "mode": "run", "inputs": {"ticket": "X-1"}, "attempt": 1}
        if agent:
            body["agent"] = agent
        return self.record("job.created", body, goal=g).job

    def argv(self, j):
        s = self.store.session_for_job(j)
        return s, self.backend.terminals[s["terminal_address"]]

    def test_each_job_starts_on_its_own_agent(self):
        g = self.goal()
        jc, ja, jold = self.duo_job(g, "codex"), self.duo_job(g, "claude"), self.duo_job(g, worker="duo-claude")
        self.runner.start()
        s, t = self.argv(jc)
        self.assertEqual(t.argv, ["codex", "--no-daemon", "-c", "model=gpt-x"])
        self.assertEqual((s["agent_host"], s["agent_session"]), ("codex", None))
        s, t = self.argv(ja)
        self.assertEqual(t.argv[:3], ["claude", "--model", "claude-x"])
        self.assertIn("--session-id", t.argv)
        self.assertEqual(s["agent_host"], "claude")
        s, _ = self.argv(jold)                      # an old job of the alias, no agent: pinned to claude
        self.assertEqual(s["agent_host"], "claude")

    def test_codex_logged_out_holds_only_the_codex_jobs_of_the_worker(self):
        self.hosts.logged["codex"] = False
        g = self.goal()
        jc, ja = self.duo_job(g, "codex"), self.duo_job(g, "claude")
        self.runner.start()
        self.assertEqual(self.store.get_job(ja)["state"], "running")
        self.assertEqual(self.store.get_job(jc)["state"], "ready")
        self.assertEqual(self.store.get_job(jc)["progress"], "waiting: Codex is logged out on m1 (run codex login)")
        self.hosts.logged["codex"] = True
        self.tick(31)
        self.assertEqual(self.store.get_job(jc)["state"], "running")

    def test_a_missing_codex_model_holds_only_the_codex_jobs(self):
        self.hosts.missing = {"gpt-x"}
        g = self.goal()
        jc, ja = self.duo_job(g, "codex"), self.duo_job(g, "claude")
        self.runner.start()
        self.assertEqual(self.store.get_job(ja)["state"], "running")
        self.assertEqual(self.store.get_job(jc)["progress"], "waiting: Codex on m1 cannot use gpt-x")


if __name__ == "__main__":
    unittest.main()
