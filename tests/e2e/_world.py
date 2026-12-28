"""One process: the real daemon (core loop, question router, effects, API, Telegram on the
ConsoleBot, agents on a fake claude), a real runner on the fake backend over HTTP, and a pack that
builds tickets: the dev pack of the home this core sits in, or the rehearsal pack
(tests/rehearsal/pack) when there is none. The pack is copied to a temp folder where its triggers
are removed (no `gh`, no Linear) and two workers are switched live on the fake backend: one build
worker and the answerer. The real pack and instance files are never changed.

Sessions are played by the test: it reads the job env (`ROCI_JOB`, `ROCI_TOKEN`, `ROCI_URL`) from
the fake terminal and runs the real `roci ask` / `roci result` commands with it.
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import shutil
import socket
import tempfile
import threading
import time

from roci.backends.fake import FakeBackend
from roci.backends.headless import HeadlessResult
from roci.cli import main as cli_main
from roci.config import parse_config
from roci.daemon import Daemon
from roci.model import Event
from roci.packs import load_packs
from roci.runner.client import ApiClient
from roci.runner.runner import Runner
from roci.runner.session_ids import SessionIds

E2E = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.dirname(os.path.dirname(E2E))
ROCI = os.path.dirname(CORE)
CORE_PACK = os.path.join(CORE, "packs", "core")
DEV_PACK = os.path.join(ROCI, "packs", "dev")
REHEARSAL_PACK = os.path.join(CORE, "tests", "rehearsal", "pack")
USER_ID = 4242
SERVICES = ("roci.api", "roci.telegram.service", "roci.agents")
TIMEOUT_S = 15


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class FakeClaude:
    """The headless backend of agent turns: every manager turn returns a note (no answer)."""

    def __init__(self):
        self.calls = []
        self.lock = threading.Lock()

    def run(self, argv, *, cwd=None, env=None, timeout=None, input=None):
        with self.lock:
            self.calls.append(input)
        out = {"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 0.01,
               "result": "", "structured_output": {
                   "reason": "no settled source answers this",
                   "actions": [{"type": "note", "text": "No doc settles this; the owner decides."}]}}
        return HeadlessResult(0, json.dumps(out), "", 5)


def _set(text: str, key: str, value: str) -> str:
    pat = re.compile(rf"^{key}\s*=.*$", re.M)
    line = f"{key} = {value}"
    return pat.sub(line, text, count=1) if pat.search(text) else line + "\n" + text


def prepare_pack(root: str, work: str) -> tuple[str, str, str, str]:
    """Copy the dev pack (without one, the rehearsal pack), drop its triggers, switch one build
    worker (of the dev pack: a north worker) and the answerer live on the fake backend. Returns
    (pack dir, build worker, answerer worker, a ticket prefix the pack routes to that build
    worker)."""
    dev = os.path.isdir(DEV_PACK)
    name = "dev" if dev else "rehearsal"
    dst = os.path.join(root, name)
    shutil.copytree(DEV_PACK if dev else REHEARSAL_PACK, dst, ignore=shutil.ignore_patterns("tests", "__pycache__"))
    ptoml = os.path.join(dst, "pack.toml")
    with open(ptoml, encoding="utf-8") as f:
        text = f.read()
    text = re.sub(r"\[\[trigger\]\]\n(?:(?!\[\[|\[config\]).*\n)*", "", text)
    with open(ptoml, "w", encoding="utf-8") as f:
        f.write(text)
    reg = load_packs([CORE_PACK, dst], import_adapters=True)
    pack = reg.pack(name)
    routed = [(p, w) for p, w in pack.hooks.ROUTE_BY_PREFIX.items()
              if reg.worker(w) and (not dev or str(reg.worker(w).adapter).endswith("NorthAdapter"))]
    # a Claude worker when there is one: its lost session resumes by id (Codex restarts fresh)
    prefix, build = sorted(routed, key=lambda pw: reg.worker(pw[1]).host != "claude")[0]
    answerer = pack.answerer
    for name in (build, answerer):
        path = os.path.join(dst, "workers", f"{name}.toml")
        with open(path, encoding="utf-8") as f:
            w = f.read()
        w = _set(_set(_set(w, "live", "true"), "backend", '"fake"'), "cwd", json.dumps(work))
        with open(path, "w", encoding="utf-8") as f:
            f.write(w)
    return dst, build, answerer, prefix


class World:
    def __init__(self, test):
        self.test = test
        self.tmp = tempfile.mkdtemp(prefix="roci-e2e-")
        test.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.work = os.path.join(self.tmp, "work")
        os.makedirs(self.work)
        self.pack, self.build_worker, self.answerer, prefix = prepare_pack(self.tmp, self.work)
        self.ticket = f"{prefix}-901"
        self.state = os.path.join(self.tmp, "state")
        self.port = free_port()
        self.cfg = parse_config(
            f'machine = "test"\nstate_dir = "{self.state}"\n[api]\nport = {self.port}\n'
            f'[packs]\npaths = ["{CORE_PACK}", "{self.pack}"]\n'
            f'[telegram]\nuser_id = {USER_ID}\n[effects]\nlive = ["telegram.send"]\n'
            '[owner]\nactor = "pat"\nname = "Pat"\n[agents]\nclaude_bin = "/nonexistent/claude"\n')
        self.url = f"http://127.0.0.1:{self.port}"
        self.backend = FakeBackend("test")
        self.claude = FakeClaude()
        self.logs = []
        self.daemon = None
        self.runner = None
        self.start_daemon()
        self.start_runner()
        test.addCleanup(self.stop)

    # --- processes -----------------------------------------------------------------------

    def start_daemon(self):
        log = logging.getLogger("roci-e2e")
        log.propagate = False
        if not log.handlers:
            log.addHandler(logging.NullHandler())
        d = Daemon(self.cfg, service_modules=SERVICES, factories=[], log=log,
                   secret_fn=lambda name, env_var=None: None, loop_interval_s=1)
        d.start()
        agents = next(s for s in d.services if hasattr(s, "turns"))
        agents.turns.backend = self.claude
        self.daemon = d
        self.tg = next(s for s in d.services if hasattr(s, "bot"))
        assert self.tg.console

    def stop_daemon(self):
        if self.daemon is not None:
            self.daemon.stop()
            self.daemon = None

    def start_runner(self):
        reg = load_packs(self.cfg.pack_paths, import_adapters=True)
        self.runner = Runner(ApiClient(self.url), reg, {"fake": self.backend}, machine="test",
                             config=self.cfg, api_url=self.url, state_dir=self.state,
                             log=self.logs.append,
                             session_ids=SessionIds(codex_db=os.path.join(self.tmp, "codex.sqlite")))
        self.runner.start()

    def stop(self):
        self.stop_daemon()

    @property
    def store(self):
        return self.daemon.store

    # --- waiting -------------------------------------------------------------------------

    def until(self, fn, what, timeout=TIMEOUT_S):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                self.runner.tick()
            except Exception as e:     # noqa: BLE001 — the test reports it if the wait fails
                self.logs.append(f"tick: {e}")
            v = fn()
            if v:
                return v
            time.sleep(0.05)
        self.test.fail(f"timed out waiting for {what}\nrunner log:\n" + "\n".join(self.logs[-30:]))

    # --- the owner and the outside -------------------------------------------------------

    def hand_over(self, ticket: str) -> str:
        rc, out, err = self.cli({}, "build", ticket)
        assert rc == 0, (out, err)
        self.ticket_facts(ticket)
        return out.split()[-1]

    def ticket_facts(self, ticket: str, blocked_by=()) -> None:
        """What the (removed) ticket trigger would report: the pack's gate waits for these facts."""
        self.store.record(Event("linear.ticket.changed", {
            "ticket": ticket, "title": ticket, "state": "Todo", "state_type": "unstarted",
            "blocked_by": list(blocked_by)}, source="trigger:linear", key=f"e2e:ticket:{ticket}"))
        self.daemon.loop.wake()

    def tap(self, question: str, option: str) -> None:
        row = self.until(lambda: self._row(question, "question"), f"the question message for {question}")
        idx = next(i for i, b in enumerate(row["buttons"]) if b["option"] == option)
        self.tg.bot.feed({"update_id": 900 + row["id"], "callback_query": {
            "id": f"cb{row['id']}", "from": {"id": USER_ID},
            "message": {"message_id": row["msg_id"], "chat": {"id": USER_ID, "type": "private"}},
            "data": f"t:{row['id']}:{idx}"}})

    def _row(self, ref: str, kind: str):
        r = self.store.conn.execute("SELECT id FROM tg_sent WHERE ref = ? AND kind = ?", (ref, kind)).fetchone()
        return self.tg.row(r[0]) if r else None

    def pr_merged(self, url: str, repo: str, number: int) -> None:
        self.store.record(Event("github.pr.merged", {"repo": repo, "number": number, "url": url},
                                source="trigger:github", key=f"github.pr.merged:{repo}#{number}"))
        self.daemon.loop.wake()

    # --- sessions, played by the test ----------------------------------------------------

    def cli(self, env, *argv):
        out, err = io.StringIO(), io.StringIO()
        rc = cli_main(list(argv), env={"ROCI_URL": self.url, **env}, out=out, err=err)
        return rc, out.getvalue(), err.getvalue()

    def terminal(self, job: str):
        for t in self.backend.terminals.values():
            if t.labels.get("roci.job") == job:
                return t
        return None

    def session_cli(self, job: str, *argv):
        t = self.terminal(job)
        assert t is not None, f"no terminal for {job}"
        rc, out, err = self.cli({k: t.env[k] for k in ("ROCI_JOB", "ROCI_TOKEN", "ROCI_URL")}, *argv)
        assert rc == 0, (argv, out, err)
        return out

    def ask(self, job: str, text: str, *options) -> str:
        args = ["ask", "--text", text, "--tag", "risk"]
        for o in options:
            args += ["--option", o]
        out = self.session_cli(job, *args)
        qid = out.split()[1].rstrip(";")
        self.backend.set_status(self.terminal(job).name, "idle")
        return qid

    def job_of(self, goal: str, step: str, worker: str | None = None, state=None):
        for j in self.store.list_jobs(goal=goal, step=step):
            if (worker is None or j["worker"] == worker) and (state is None or j["state"] in state):
                return j
        return None

    def started(self, goal: str, step: str, worker: str | None = None) -> dict:
        def ok():
            j = self.job_of(goal, step, worker, ("running",))
            return j if j and self.terminal(j["id"]) else None
        return self.until(ok, f"a running {step} job of {goal}")

    def starts(self, job: str) -> int:
        return sum(1 for c in self.backend.calls if c[0] == "start" and c[1].labels.get("roci.job") == job)
