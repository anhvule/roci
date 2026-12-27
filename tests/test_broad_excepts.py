"""A broad except must log what it caught (README-dev, "Broad excepts").

`Rule` reads the source of the whole package, so a new silent handler fails here. `Handlers` makes
handlers fail and checks both halves: the log has the exception's type and message, and the code
goes on as it did before.
"""

import ast
import contextlib
import importlib
import io
import logging
import os
import re
import tempfile
import types
import unittest
from unittest import mock

from roci.agents import frontdoor, manager
from roci.agents.service import AgentService
from roci.api import app
from roci.cli import doctor
from roci.config import parse_config
from roci.daemon import Daemon
from roci.engine import core, talk
from roci.packs import load_packs
from roci.runner import alert, hosts
from roci.runtime import ctx, effects, loop, questions, restart
from roci.store import Store
from roci.telegram import service as telegram

from .runner._util import RunnerCase

CORE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NS = types.SimpleNamespace
evaluate = importlib.import_module("roci.engine.evaluate")     # the package has a function of that name
cli = importlib.import_module("roci.cli.main")                # here too
T0 = "2026-01-01T00:00:00Z"

# --- the rule ------------------------------------------------------------------------------------

LOGGER = re.compile(r"(^|\.)_?log(\.\w+)?$")                # self.log(…), log.warning(…), _log.debug(…)
HELPERS = {"_log_once", "_sleep_error", "_lost", "_failed"}    # package methods that log what they get
# Handlers whose error reaches the user or a log by another way than a log call inside them.
ELSEWHERE = {
    ("roci/engine/sim.py", "run_test"): "the failure is a line of the test's result",
    ("roci/runner/runner.py", "_collect_hosts"): "_apply_hosts or _apply_preflight logs the returned text",
    ("roci/runner/runner.py", "go"): "_drain_preflight logs the stored text",
    ("roci/runtime/ctx.py", "filter"): "it runs inside a log call, and adds the error to that line",
}


def is_broad(t) -> bool:
    if isinstance(t, ast.Tuple):
        return any(is_broad(x) for x in t.elts)
    return t is None or isinstance(t, ast.Name) and t.id in ("Exception", "BaseException")


def logs_error(h: ast.ExceptHandler) -> bool:
    """Does a log call in the handler get both the exception's type and its message?"""
    nodes = [n for stmt in h.body for n in ast.walk(stmt)]
    texts = {}
    for n in nodes:
        if isinstance(n, ast.Assign):
            for t in n.targets:
                texts[ast.unparse(t)] = n.value

    def parts(node, seen=()):
        found = set()
        if ast.unparse(node) in texts and ast.unparse(node) not in seen:
            found |= parts(texts[ast.unparse(node)], (*seen, ast.unparse(node)))
        if isinstance(node, ast.Call) and ast.unparse(node) == f"type({h.name})":
            return {"type"}
        if isinstance(node, ast.Name) and node.id == h.name:
            return {"message"}
        for child in ast.iter_child_nodes(node):
            found |= parts(child, seen)
        return found

    for n in nodes:
        if not isinstance(n, ast.Call):
            continue
        name = ast.unparse(n.func)
        helper = name.rsplit(".", 1)[-1] in HELPERS
        if not helper and not LOGGER.search(name):
            continue
        if name.endswith(".exception"):
            return True
        args = [*n.args, *(k.value for k in n.keywords)]
        if helper and any(isinstance(a, ast.Name) and a.id == h.name for a in args):
            return True
        if set().union(*(parts(a) for a in args)) == {"type", "message"}:
            return True
    return False


def silent(source: str, path: str) -> list:
    """`path:line` of every broad except that neither raises nor logs."""
    out = []

    def visit(node, func):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            func = node.name
        if isinstance(node, ast.Call) and ast.unparse(node.func).endswith("suppress") and any(map(is_broad, node.args)):
            out.append(f"{path}:{node.lineno}")
        if isinstance(node, ast.ExceptHandler) and is_broad(node.type):
            # The CLI has no log: its handlers hand the error to a call that shows it.
            shown = path.startswith("roci/cli/") and node.name and any(
                isinstance(a, ast.Name) and a.id == node.name
                for stmt in node.body for n in ast.walk(stmt) if isinstance(n, ast.Call) for a in ast.walk(n))
            if not (isinstance(node.body[-1], ast.Raise) or logs_error(node) or shown or (path, func) in ELSEWHERE):
                out.append(f"{path}:{node.lineno}")
        for child in ast.iter_child_nodes(node):
            visit(child, func)

    visit(ast.parse(source), "")
    return out


class Rule(unittest.TestCase):
    def test_every_broad_except_in_the_package_logs(self):
        found, seen = [], 0
        for folder, _, names in os.walk(os.path.join(CORE, "roci")):
            for name in sorted(names):
                if name.endswith(".py"):
                    path = os.path.join(folder, name)
                    with open(path, encoding="utf-8") as f:
                        source = f.read()
                    seen += source.count("except Exception")
                    found += silent(source, os.path.relpath(path, CORE).replace(os.sep, "/"))
        self.assertGreater(seen, 100)
        self.assertEqual(found, [], "a broad except must log the exception's type and message")

    def test_the_rule_sees_a_lost_error(self):
        for body in ("pass", "return None", "x = None", "log.warning('failed')", "log.warning('%s', e)",
                     "log.warning(type(e).__name__)", "store.kv_set('k', f'{type(e).__name__}: {e}')",
                     "if strict:\n        raise\n    return []"):
            for kind in ("Exception", "BaseException", "(ValueError, Exception)"):
                src = f"try:\n    f()\nexcept {kind} as e:\n    {body}\n"
                self.assertEqual(silent(src, "roci/x.py"), ["roci/x.py:3"], src)
        self.assertEqual(silent("try:\n    f()\nexcept:\n    pass\n", "roci/x.py"), ["roci/x.py:3"])
        self.assertEqual(silent("with contextlib.suppress(Exception):\n    f()\n", "roci/x.py"), ["roci/x.py:1"])
        self.assertEqual(silent("try:\n    f()\nexcept Exception:\n    pass\n", "roci/cli/x.py"), ["roci/cli/x.py:3"])

    def test_the_rule_accepts_a_logged_or_raised_error(self):
        for body in ("log.exception('failed')", "self.log(f'x: {type(e).__name__}: {e}')", "raise",
                     "msg = f'{type(e).__name__}: {e}'\n    log.warning('%s', msg)", "self._log_once('x', e)"):
            src = f"try:\n    f()\nexcept Exception as e:\n    {body}\n"
            self.assertEqual(silent(src, "roci/x.py"), [], src)


# --- the handlers --------------------------------------------------------------------------------

def boom(*a, **kw):
    raise RuntimeError("boom")


class Broken:
    """Every method of it fails."""
    def __getattr__(self, name):
        return boom


class Handlers(unittest.TestCase):
    @contextlib.contextmanager
    def logged(self, name, level="WARNING", times=1):
        with self.assertLogs(name, level="DEBUG") as cm:
            yield
        lines = [r for r in cm.records if "RuntimeError: boom" in logging.Formatter().format(r)]
        self.assertEqual([r.levelname for r in lines], [level] * times, cm.output)

    def store(self):
        st = Store.open(":memory:")
        self.addCleanup(st.close)
        return st

    def api(self, **kw):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return app.Api(self.store(), kw.pop("registry", None), results_dir=tmp.name, **kw)

    # the API

    def test_api_wake_up_callback(self):
        api = self.api(on_append=boom)
        with self.logged("roci.api", "ERROR"):
            api.notify()

    def test_api_quota_seeding_goes_on_to_the_next_pack(self):
        seeded = []
        packs = {n: NS(name=n, raw={"quotas": {"seed": "a.b"}}) for n in ("bad", "good")}
        reg = NS(packs=packs, load_class=lambda ref, name: boom if name == "bad" else lambda *a: seeded.append(name))
        with self.logged("roci.api", "ERROR"):
            self.api(registry=reg, config=parse_config("[quotas]\nseed_on_start = true\n"))
        self.assertEqual(seeded, ["good"])

    def test_api_pack_store_fallback(self):
        reg = NS(packs={}, pack=lambda n: NS(name=n, raw={"store": {"fallback": "a.b"}}), load_class=boom)
        api = self.api(registry=reg)
        with self.logged("roci.api", "ERROR"):
            self.assertIsNone(api._pack_fallback("p", "ns"))

    def test_api_run_time_is_logged_once_per_job(self):
        api = self.api()
        jobs = [{"id": "J-1", "created": "a", "updated": "b", "state": "done"}]
        with mock.patch.object(app.ids, "seconds_between", boom), self.logged("roci.api"):
            self.assertIsNone(api._goal_usage("G-1", jobs))
            self.assertIsNone(api._goal_usage("G-1", jobs))

    def test_api_inline_quota_probe(self):
        api = self.api(quota_probe=NS(quota=boom))
        with mock.patch.object(api, "_probe_hosts", lambda: [("claude", "claude")]), self.logged("roci.api"):
            r = api.r_quota_refresh(NS(body=b""))
        self.assertEqual((r.status, r.data["refresh"]["failed"]), (200, ["claude"]))

    # route hooks: an error is normal there, so it is a debug line

    def test_route_hooks_log_at_debug(self):
        goal = {"id": "G-1", "workflow": "f", "inputs": {}}
        reg = NS(hooks_for=lambda wf: NS(route=boom), workflow=lambda n: NS(name="f"))
        st = NS(list_jobs=lambda **kw: [], get_goal=lambda gid: goal, goal_view=lambda gid: None)
        with self.logged("roci.api", "DEBUG"):
            self.assertIsNone(app.Api.goal_worker(NS(store=st, registry=reg), "G-1"))
        flow = NS(name="f", start="s", steps={"s": NS(id="s", type="job", mode="run", worker="@route")})
        preview = NS(registry=NS(hooks_for=reg.hooks_for, workflow=lambda n: flow, workflow_for_kind=lambda k: flow))
        with self.logged("roci.api", "DEBUG"):
            self.assertEqual(app.Api._kind_worker(preview, "task", {}), (None, "f"))
        with self.logged("roci.agents", "DEBUG"):
            self.assertIsNone(frontdoor._goal_worker(st, reg, goal))
        with self.logged("roci.engine.talk", "DEBUG"):
            self.assertIsNone(talk.goal_worker(st, reg, goal, []))

    # the agents

    def test_agents_wake_and_resume_text(self):
        with self.logged("roci.agents", "ERROR"):
            AgentService.wake(NS(_wake=boom, log=logging.getLogger("roci.agents")))
        plain = NS(resume_text=lambda job: "plain")
        with mock.patch.object(manager, "NativeAdapter", lambda w, **kw: NS(resume_text=boom) if kw else plain), \
                self.logged("roci.agents"):
            self.assertEqual(manager.resume_text(None, NS(get_goal=None), {"id": "J-1"}), "plain")

    # the engine

    def test_engine_merge_guard(self):
        st = NS(get_goal=lambda gid: {"workflow": "f"}, goal_view=lambda gid: None)
        reg = NS(hooks_for=lambda wf: NS(merge_guard=boom))
        with self.logged("roci.engine.core"):
            self.assertIs(core._merge_guard_passes(st, reg, NS(goal="G-1", kind="k", payload={}, job="J-1")), False)

    def test_engine_talk_passes(self):
        st = self.store()
        c = core.Core(st, NS(), keep_sessions=True)
        for name in ("rehome", "keep"):
            with mock.patch.object(core.talk_apply, name, boom), self.logged("roci.engine.core", "ERROR"):
                self.assertEqual(getattr(c, name)(T0), [])
            self.assertEqual(st.kv_get(f"core:error:{name}"), "RuntimeError: boom")

    def test_engine_goal_error(self):
        st = self.store()
        reg = load_packs([os.path.join(CORE, "packs", "core")])
        gid = st.record(core.goal_created_event(reg, "notify", "b", ts=T0)).goal
        with mock.patch.object(core, "evaluate", boom), self.logged("roci.engine.core", "ERROR"):
            core.Core(st, reg).step(T0)
        self.assertEqual(st.get_goal(gid)["state"], "parked")

    def test_engine_worker_lookup(self):
        ev = NS(v=NS(registry=NS(worker=boom), jobs=[]), gid="G-1")
        with self.logged("roci.engine.evaluate"):
            self.assertIsNone(evaluate._Eval._settle_machine(ev, None, "w"))

    # the core process

    def test_daemon_closes(self):
        log = logging.getLogger("roci.test")
        d = NS(stopping=NS(set=lambda: None), _started=[], _own_store=True, store=Broken(), log=log)
        with self.logged("roci.test", "ERROR"):
            Daemon.stop(d)

    def test_loop_wait_logs_once_until_it_works_again(self):
        lp = loop.CoreLoop(self.store(), None, interval_s=0.03, poll_s=0.01)
        with mock.patch.object(lp, "pending", boom), mock.patch.object(lp, "wait_s", boom), \
                self.logged("roci.loop", "ERROR", times=2):      # one for each of the two
            lp._sleep()
            lp._sleep()
        with mock.patch.object(lp, "pending", lambda: False), mock.patch.object(lp, "wait_s", lambda now: 0.01):
            lp._sleep()
        with mock.patch.object(lp, "pending", boom), self.logged("roci.loop", "ERROR"):
            lp._sleep()

    def test_restart_wait_is_logged_once(self):
        svc = restart.RestartService(self.store(), None, parse_config(""))
        with mock.patch.object(restart.ids, "parse_ts", boom), self.logged("roci.restart"):
            svc._maybe_tell({"at": "x"}, [], "now")
            svc._maybe_tell({"at": "x"}, [], "now")

    def test_restart_errors_have_their_type(self):
        reg = NS(workflow_for_kind=lambda kind: NS(name="f"))
        svc = restart.RestartService(self.store(), reg, parse_config(""), extra=boom, run=boom)
        with mock.patch.object(restart, "blockers", lambda *a: []), self.logged("roci.restart"):
            self.assertEqual(svc.current_blockers(), ["a service could not say whether it is busy"])
        with mock.patch("roci.engine.core.goal_created_event", boom), self.logged("roci.restart"):
            svc._notify("text", key="k", now=T0)
        with mock.patch.object(svc, "_notify"), self.logged("roci.restart", "ERROR"):
            svc._restart({"at": "x"}, T0)
        waits = iter([False, True])
        with mock.patch.object(svc, "check", boom), \
                mock.patch.object(svc, "_stop", NS(wait=lambda s: next(waits)), create=True), \
                self.logged("roci.restart", "ERROR"):
            svc._loop()

    def test_effect_reconcile_and_question_lookup_have_their_type(self):
        w = NS(impl=boom, log=logging.getLogger("roci.effects"), _scrub=str)
        with self.logged("roci.effects"):
            self.assertIs(effects.EffectWorker.reconcile_one(w, {"id": "E-1", "kind": "k"}, "now"), False)
        pack = NS(answerer=None, hooks=NS(lookup=boom))
        reg = NS(pack=lambda n: pack, worker=lambda n: None, workflow_for_kind=lambda k: None)
        st = self.store()
        router = questions.QuestionRouter(st, reg)
        q = {"id": "Q-1", "goal": "G-1", "state": "open", "tags": [], "text": "?", "job": None}
        with mock.patch.object(st, "get_goal", lambda gid: {"id": gid, "pack": "p"}), \
                mock.patch.object(st, "goal_view", lambda gid: None), \
                mock.patch.object(router, "_answer_goal", lambda *a: None), \
                mock.patch.object(questions, "tree_lookup", lambda *a: None), self.logged("roci.questions"):
            self.assertIsNone(router.info(q).lookup)

    def test_a_log_line_with_bad_arguments_says_so(self):
        rec = logging.LogRecord("roci", logging.INFO, "f", 1, "%d jobs", ("x",), None)
        self.assertTrue(ctx.ScrubFilter(ctx.Scrubber()).filter(rec))
        self.assertIn("%d jobs [log arguments not applied: TypeError: ", rec.getMessage())

    def test_a_dropped_store_that_does_not_close(self):
        st = Store(NS(close=boom), "x")
        with self.logged("roci.store"):
            st.__del__()
        st.conn = NS(close=lambda: None)
        st.close()

    # Telegram

    def test_telegram_registry_reads_are_logged_once(self):
        svc = telegram.TelegramService(self.store(), parse_config(""), registry=Broken(), bot=NS())
        with self.logged("roci.telegram", "ERROR", times=3):        # one for each of the three
            for _ in range(2):
                self.assertEqual(svc.goal_commands(), [])
                self.assertIsNone(svc._workflow("f"))
                with mock.patch.object(svc, "_workflow", lambda *a: None):
                    self.assertIs(svc._announced("task"), True)

    def test_telegram_command_that_starts_no_goal(self):
        svc = telegram.TelegramService(self.store(), parse_config(""), registry=Broken(), bot=NS())
        with mock.patch("roci.engine.core.goal_created_event", boom), self.logged("roci.telegram", "ERROR"):
            self.assertEqual(svc._start_goal({"command": "fix", "kind": "task"}, "do it", key="k"),
                             "Not done: boom")

    def test_telegram_describe_has_its_type(self):
        svc = telegram.TelegramService(self.store(), parse_config(""), bot=NS(), describe=boom)
        with self.logged("roci.telegram"):
            self.assertEqual(svc.describe({"id": "E-1"}), {"broken": "boom"})

    def test_telegram_token_error_is_logged_without_the_token(self):
        token = "123456789:AAEexampleexampleexampleexample_abcd"

        def secret(item):
            raise RuntimeError(f"boom {token}")
        with self.assertLogs("roci.telegram") as cm:
            telegram.make_bot(parse_config("[telegram]\nuser_id = 42\n"), secret_fn=secret)
        self.assertIn("RuntimeError: boom [secret]", cm.output[0])
        self.assertNotIn(token, "".join(cm.output))

    # the runner's helpers

    def test_alert_quiet_hours(self):
        sent, logs = [], []
        bot = NS(send=lambda text, quiet: sent.append(quiet))
        tell = alert.make_tell(parse_config("[telegram]\nuser_id = 42\n"), secret=lambda item: "t" * 40,
                               bot_factory=lambda *a: bot, clock=boom, log=logs.append)
        self.assertTrue(tell("x"))
        self.assertEqual(sent, [False])
        self.assertEqual(logs, ["quiet hours not read, sending with sound: RuntimeError: boom"])

    def test_the_runner_gives_its_log_to_the_alert(self):
        from roci import runner
        with mock.patch.object(alert, "make_tell") as make, tempfile.TemporaryDirectory() as tmp:
            cfg = parse_config(f'state_dir = "{tmp}"\n[runner]\nbackends = ["headless"]\nkeep_awake = false\n')
            runner.build(cfg, client=NS(), log=print, hosts=NS())
        self.assertIs(make.call_args.kwargs.get("log"), print)

    def test_session_usage_file(self):
        logs = []
        with mock.patch.object(hosts, "_find_claude_session_file", boom):
            self.assertIsNone(hosts.read_session_usage("claude", "abc-1", log=logs.append))
            self.assertIsNone(hosts.read_session_usage("claude", "abc-1"))
        self.assertEqual(logs, ["claude session abc-1: usage not read: RuntimeError: boom"])

    # the CLI: one line on stderr, stdout as before

    def test_cli_lines_go_to_stderr(self):
        cfg = NS(pack_paths=["x"], section=lambda n: {}, raw={})
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.object(cli, "_config", boom):
            self.assertEqual(cli._default_url({}), cli.DEFAULT_URL)
        with contextlib.redirect_stdout(out), mock.patch("roci.packs.load_packs", boom):
            self.assertIsNone(cli._run_pre_build_hooks({}, None, cfg, err))
            self.assertEqual(cli._ticket_input_hooks(None, cfg, err), [])
        reg = NS(packs={"p": NS(name="p", raw={"build": {"ticket_inputs": "a.b"}})}, load_class=boom)
        with contextlib.redirect_stdout(out), mock.patch("roci.packs.load_packs", lambda *a, **kw: reg):
            client = NS(get=lambda path: {"packs": [{"name": "p"}]})
            self.assertEqual(cli._ticket_input_hooks(client, cfg, err), [])
        lines = err.getvalue().splitlines()
        self.assertEqual(len(lines), 4, lines)
        for line in lines:
            self.assertRegex(line, r"^roci: .+: RuntimeError: boom$")
        self.assertEqual(out.getvalue(), "")

    def test_doctor_keychain_error_goes_to_stderr(self):
        err = io.StringIO()
        cfg = parse_config("[telegram]\nuser_id = 42\n[runner]\nbackends = []\n")
        rep = doctor.run_doctor(cfg, client=Broken(), run=lambda argv, **kw: (1, ""), secret=boom,
                                registry_loader=boom, err=err)
        self.assertEqual(err.getvalue(), "roci doctor: Keychain item roci-telegram not read: RuntimeError: boom\n")
        self.assertTrue(any("telegram token" in x and "not readable" in x for x in rep.lines), rep.lines)


class RunnerHandlers(RunnerCase):
    def boom_lines(self):
        return [x for x in self.logs if "RuntimeError: boom" in x]

    def test_adapter_lookup_is_logged_once_per_worker(self):
        workers = [w.name for w in self.runner._live_workers()]
        self.assertTrue(workers)
        self.runner.adapter = boom
        self.runner._run_adapter_ticks()
        self.runner._run_adapter_ticks()
        self.assertEqual(self.boom_lines(), [f"{n}: adapter not loaded: RuntimeError: boom" for n in workers])

    def test_config_section_is_logged_once(self):
        self.runner.config = NS(section=boom)
        self.assertEqual([self.runner._section("status") for _ in range(2)], [{}, {}])
        self.assertEqual(self.boom_lines(), ["config section status not read: RuntimeError: boom"])

    def test_goal_lookups_for_naming_and_placement(self):
        from roci import instance
        self.runner.client = NS(get_goal=boom)
        self.assertEqual(self.runner._root("G-1"), "G-1")
        self.assertEqual(self.runner._space_name(instance.space("") + "-g7", {"id": "G-1"}, ""), "")
        self.assertEqual(len(self.boom_lines()), 2, self.logs)

    def test_session_usage_is_logged_once(self):
        self.runner.usage_reader = boom
        s = {"agent_session": "abc-1", "agent_host": "claude", "machine": self.machine}
        for _ in range(2):
            self.assertIsNone(self.runner._session_usage({"id": "J-1"}, s))
        self.assertEqual(self.boom_lines(), ["J-1: session usage not read: RuntimeError: boom"])

    def test_the_built_in_usage_reader_gets_the_log(self):
        self.runner.usage_reader = hosts.read_session_usage
        s = {"agent_session": "abc-1", "agent_host": "claude", "machine": self.machine}
        with mock.patch.object(hosts, "_find_claude_session_file", boom):
            self.assertIsNone(self.runner._session_usage({"id": "J-1"}, s))
        self.assertEqual(self.boom_lines(), ["claude session abc-1: usage not read: RuntimeError: boom"])

    def test_a_quota_error_in_an_outdated_preflight(self):
        self.runner._preflight_gen = 2
        text = "claude: quota probe failed: RuntimeError: boom"
        self.runner._apply_preflight({"gen": 1, "problems": [], "hres": {
            "now": self.clock(), "host_results": [{"host": "claude", "quota": ("error", text)}]}})
        self.assertEqual(self.boom_lines(), [text])

    def test_core_watch_send_error_has_its_message(self):
        self.runner.tell = boom
        self.assertIs(self.runner._say("down", "text", self.clock()), False)
        self.assertEqual(self.boom_lines(), ["core watch: Telegram send failed: RuntimeError: boom"])


if __name__ == "__main__":
    unittest.main()
