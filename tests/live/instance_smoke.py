"""Smoke check of a running instance, for example after an update. RUN BY HAND, on the machine the
core runs on; the rehearsal runs it too (`tests/rehearsal/test_instance_smoke.py`).

    python3 tests/live/instance_smoke.py --config <instance toml> [--paused <pack>]...
        [--doctor-may-fail <check>]... [--tell]

One line per check: `ok`, `FAIL`, or `note` for what it cannot know or does not judge. Exit 0 when
no check failed, 1 when one did, 2 when the config cannot be read.

- core, runner: a `roci serve` and a `roci runner` process of this config run on this machine.
- core commit, runner commit: each was started from the commit now in `core/` (the `commit` it
  stored when it started, `roci/commit.py`). "unknown" when `core/` is a plain copy. `core/` is the
  one beside the config's folder, else the checkout this script is in.
- doctor: `roci doctor` has no failed check but those named with `--doctor-may-fail` (the whole name
  of the check, as `roci doctor` prints it: "tailnet route"); such a failure is a note.
- api: it answers on the configured address.
- paused packs: exactly those named with `--paused`; with none named it only lists them.
- errors: no `core:error:*` key is set. The key of a goal that is over (done or dropped) is a note:
  the core never removes it.
- core log, runner log: no traceback since that process started.

It only reads: the process list, the config, the packs, the logs, the API (GET) and the database
(opened read-only). It starts no goal and no job and spends no agent quota. With `--tell` it also
sends the owner one message through the instance's own Telegram: passed, or what failed. The token
is read where the instance reads it, and never printed.
"""

import argparse
import contextlib
import glob
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import time

if __name__ == "__main__":
    sys.dont_write_bytecode = True      # it writes nothing, also no __pycache__ in core/ or the packs

CORE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, CORE)

from roci import commit, ids  # noqa: E402
from roci.cli.client import Client  # noqa: E402
from roci.cli.doctor import Report  # noqa: E402
from roci.cli.main import main as roci  # noqa: E402
from roci.config import ConfigError, load_config  # noqa: E402
from roci.model import GOAL_FINAL  # noqa: E402
from roci.packs import load_packs  # noqa: E402
from roci.runtime.ctx import Scrubber  # noqa: E402
from roci.secrets import secret  # noqa: E402
from roci.telegram.bot import TelegramError  # noqa: E402
from roci.telegram.service import make_bot  # noqa: E402

START_SLACK_S = 5           # a start stored this long before the process began is an earlier one's
TRACEBACK = "Traceback (most recent call last)"
# `<python> [-flags] <path>/roci serve|runner …`: not the tmux or hc call that has it as arguments
COMMAND = re.compile(r"^\S*python\S*(?: -\S+)* ((?:(?:(?! -).)*/)?roci) (serve|runner)(?= |$)(.*)$", re.I)
# `2026-12-28 23:07:02,123 …` (core, local time) or `2026-12-28T23:07:02Z …` (runner)
LOG_TIME = re.compile(r"^(\d{4}-\d\d-\d\d)([ T])(\d\d:\d\d:\d\d)(?:,\d+|Z) ?")


# --- processes -------------------------------------------------------------------------------

def processes() -> list:
    """`[(pid, start time, command line)]` of every process on this machine."""
    p = subprocess.run(["ps", "-ewwo", "pid=,lstart=,args="], capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, timeout=15, env={**os.environ, "LC_ALL": "C"})
    out = []
    for line in p.stdout.splitlines():
        parts = line.split(None, 6)         # pid, "Mon Dec 28 23:07:02 2026", command line
        if len(parts) == 7:
            began = time.mktime(time.strptime(" ".join(parts[1:6]), "%a %b %d %H:%M:%S %Y"))
            out.append((int(parts[0]), began, parts[6].strip()))
    return out


def folder_of(pid: int) -> str:
    """The working folder of a process, for a relative path in its command line; "" if unknown."""
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        pass
    try:
        p = subprocess.run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"], capture_output=True,
                           text=True, stdin=subprocess.DEVNULL, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return ""
    return next((ln[1:] for ln in p.stdout.splitlines() if ln.startswith("n")), "")


def option(args: str, name: str) -> str | None:
    m = re.search(rf"(?:^| )--{name}[ =](.+?)(?= --| -v\b|$)", args)
    return m.group(1) if m else None


def role_of(command: str, config: str, machine: str, folder=lambda: "") -> str | None:
    """"serve" or "runner" when `command` is that process of the instance config `config`, else
    None. One started without `--config` counts when its core is in the config's home."""
    m = COMMAND.match(command)
    if not m:
        return None
    script, role, args = m.groups()

    def real(path):
        path = os.path.expanduser(path)
        return os.path.realpath(path if os.path.isabs(path) else os.path.join(folder(), path))

    config, given = os.path.realpath(config), option(args, "config")
    if given:
        if real(given) != config:
            return None
    else:
        home = os.path.dirname(os.path.dirname(os.path.dirname(real(script))))
        if not config.startswith(home.rstrip("/") + "/"):
            return None
    if role == "runner" and (option(args, "machine") or machine) != machine:
        return None
    return role


def find(cfg) -> dict:
    """`{"serve": [(pid, start time)], "runner": [...]}` of this instance."""
    found = {"serve": [], "runner": []}
    for pid, began, command in processes():
        role = role_of(command, cfg.path, cfg.machine, lambda pid=pid: folder_of(pid))
        if role:
            found[role].append((pid, began))
    return found


# --- what the instance stored ----------------------------------------------------------------

def stored(cfg) -> dict:
    """`{core, runner, paused, errors, goals}` from the database: the newest start of each process
    (`(time, body)` or None), the paused scopes, the `core:error:*` keys and each goal's state."""
    db = cfg.db_path
    # On a stopped instance's database a read-only connection leaves `-wal` and `-shm` files behind.
    # There nobody writes, so it can be read as a fixed file, which leaves none.
    uri = f"file:{db}?mode=ro" + ("" if os.path.exists(db + "-wal") else "&immutable=1")
    with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=5)) as c:
        def newest(type_, accept):
            rows = c.execute("SELECT ts, body FROM events WHERE type = ? ORDER BY seq DESC", (type_,))
            for ts, raw in rows:
                body = json.loads(raw)
                if accept(body):
                    return ids.parse_ts(ts).timestamp(), body
            return None

        def keys(prefix):
            return {k[len(prefix):]: v for k, v in c.execute(
                "SELECT key, value FROM kv WHERE substr(key, 1, ?) = ? ORDER BY key", (len(prefix), prefix))}

        return {"core": newest("core.started", lambda b: True),
                # the core stores one every 10 minutes too; only the runner's own names the runner
                "runner": newest("runner.online", lambda b: b.get("runner") and b.get("machine") == cfg.machine),
                "paused": list(keys("fold:paused:")), "errors": keys("core:error:"),
                "goals": dict(c.execute("SELECT id, state FROM goals"))}


def core_folder(cfg) -> str:
    beside = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(cfg.path))), "core")
    return beside if os.path.isdir(os.path.join(beside, "roci")) else CORE


def compare_commit(now: str, body: dict | None, stores: bool) -> tuple:
    """`(True | False | None for unknown, text)`: was the process whose start stored `body` started
    from the commit `now`? `stores`: the core in `core/` is one that stores a commit at start."""
    if not now:
        return None, "core/ is not a git checkout"
    if body is None:
        return (False if stores else None), f"it has stored no start; core/ is at {now}"
    was = body.get("commit")
    if was:
        return was == now, f"started from {was}" + ("" if was == now else f", core/ is now at {now}: restart it")
    if "commit" in body:
        return False, f"started when core/ was no git checkout (or git did not run), core/ is now at {now}"
    if stores:
        return False, f"started from an older core that stores no commit, core/ is now at {now}: restart it"
    return None, "this core stores no commit"


# --- logs --------------------------------------------------------------------------------------

def log_time(line: str) -> float | None:
    m = LOG_TIME.match(line)
    if not m:
        return None
    if m.group(2) == "T":
        return ids.parse_ts(f"{m.group(1)}T{m.group(3)}Z").timestamp()
    return time.mktime(time.strptime(f"{m.group(1)} {m.group(3)}", "%Y-%m-%d %H:%M:%S"))


def tracebacks(path: str, since: float) -> list:
    """One text for each entry of the log at `path` (and of its rotated files `.1`, `.2`, …) that
    has a traceback and is not older than `since`: its first line and its last."""
    since = int(since)
    files = [f for f in glob.glob(glob.escape(path) + "*") if re.fullmatch(r"(\.\d+)?", f[len(path):])]
    out, entry, last, hit, new = [], "", "", False, False

    def close():
        if hit and new:
            out.append(f"{entry} ({last})")
    for f in sorted(files, key=os.path.getmtime):
        if os.path.getmtime(f) < since:
            continue
        with open(f, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                at = log_time(line)
                if at is not None:
                    close()
                    entry, last, hit, new = LOG_TIME.sub("", line).strip(), "", False, at >= since
                hit = hit or TRACEBACK in line
                last = line.strip() or last
    close()
    return out


# --- the checks -------------------------------------------------------------------------------

def judge_paused(paused: list, packs, named: list) -> tuple:
    """`(True | False | None when nothing was named, text)`. `packs`: the loaded packs' names, or
    None when they do not load; then every scope counts as a pack. A paused goal, worker or
    machine is listed, not judged; a pause of everything (`all`) counts as a pack."""
    of_packs = [s for s in paused if packs is None or s == "all" or s in packs]
    rest = [s for s in paused if s not in of_packs]
    also = f"; also paused, not judged: {', '.join(rest)}" if rest else ""
    if not named:
        return None, (", ".join(of_packs) or "none") + "; not judged, name them with --paused" + also
    wrong = [f"{p} is not paused" for p in dict.fromkeys(named) if p not in paused]
    wrong += [f"{p} is paused and was not named" for p in of_packs if p not in named]
    return not wrong, "; ".join(wrong) + also if wrong else ", ".join(of_packs or named) + also


def judge_errors(errors: dict, goals: dict) -> tuple:
    """`(errors that count, errors of goals that are over)`, a text for each. `errors`: the
    `core:error:*` keys without that prefix; `goals`: the state of each goal the database knows."""
    bad, over = [], []
    for name, error in errors.items():
        state = goals.get(name)
        if state in GOAL_FINAL:
            over.append(f"core:error:{name} (goal {state}): {error}")
        else:
            bad.append(f"core:error:{name}: {error}")
    return bad, over


def judge_doctor(failures: list, may_fail: list) -> tuple:
    """`(failures that count, failures of the checks named in may_fail)`. `failures`: doctor's
    failed lines, each `<check>: <detail>` or `<check>`."""
    allowed = [f for f in failures if any(f == name or f.startswith(name + ": ") for name in may_fail)]
    return [f for f in failures if f not in allowed], allowed


def clock(t: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))


def check(cfg, named: list, may_fail: list) -> Report:
    r = Report()

    def say(name, verdict, text):
        if verdict is None:
            r.note(f"{name}: {text}")
        else:
            r.check(name, verdict, text)

    found = find(cfg)
    try:
        db = stored(cfg)
        problem = ""
    except (sqlite3.Error, ValueError) as e:
        db, problem = None, f"{cfg.db_path} cannot be read: {e}"

    core = core_folder(cfg)
    now = commit.head(core)
    stores = os.path.exists(os.path.join(core, "roci", "commit.py"))
    parts = (("core", "serve", "rocid.log"), ("runner", "runner", f"runner-{cfg.machine}.log"))
    since = {}
    for name, role, _ in parts:
        r.check(name, bool(found[role]), ", ".join(f"pid {p}, since {clock(t)}" for p, t in found[role])
                or f"no `roci {role}` process of {cfg.path} runs on this machine")
        began = max((t for _, t in found[role]), default=None)
        start = db[name] if db else None
        if start and began is not None and start[0] < began - START_SLACK_S:
            start = None                    # an earlier process stored it
        since[name] = min((t for t in (began, start[0] if start else None) if t is not None), default=None)
        if began is None:
            r.note(f"{name} commit: unknown, it does not run")
        elif db is None:
            r.check(f"{name} commit", False, problem)
        else:
            ok, text = compare_commit(now, start[1] if start else None, stores)
            say(f"{name} commit", ok, text if ok is not None else f"unknown, {text}")

    if os.path.exists(cfg.db_path) and not os.path.exists(cfg.db_path + "-wal"):
        # doctor's own read of a stopped instance's database would leave files (see `stored`)
        r.check("doctor", False, "not run: the core is stopped")
    else:
        out, env = io.StringIO(), {k: v for k, v in os.environ.items() if k != "ROCI_URL"}
        code = roci(["doctor", "--config", cfg.path], env=env, out=out, err=out)
        lines = out.getvalue().splitlines()
        bad, allowed = judge_doctor([ln[5:] for ln in lines if ln.startswith("FAIL ")], may_fail)
        ok = not bad and (code == 0 or bool(allowed))       # it exits 1 for the allowed ones too
        r.check("doctor", ok, "; ".join(bad) or (f"{sum(ln.startswith('ok ') for ln in lines)} checks"
                                                 if ok else f"exit {code}"))
        if allowed:
            r.note(f"doctor may fail: {'; '.join(allowed)}")

    host = cfg.api_host if cfg.api_host not in ("0.0.0.0", "") else "127.0.0.1"
    url = f"http://{host}:{cfg.api_port}"
    try:
        health = Client(url, timeout=5).get("/v1/health")
        r.check("api", health.get("ok") is True, f"{url}, version {health.get('version')}")
    except Exception as e:      # noqa: BLE001 — whatever answers there, it is not the API
        r.check("api", False, f"{url}: {getattr(e, 'message', None) or e}")

    if db is None:
        r.check("paused packs", False, problem)
        r.check("errors", False, problem)
    else:
        try:
            packs = set(load_packs(cfg.pack_paths).packs)
        except Exception:       # noqa: BLE001 — doctor's `packs` line says why
            packs = None
        say("paused packs", *judge_paused(db["paused"], packs, named))
        bad, over = judge_errors(db["errors"], db["goals"])
        r.check("errors", not bad, "; ".join(bad) or "no core:error key" + (" but of ended goals" if over else ""))
        if over:
            r.note(f"errors of ended goals: {'; '.join(over)}")

    for name, _, log in parts:
        path = os.path.join(cfg.logs_dir, log)
        if since[name] is None:
            r.note(f"{name} log: not judged, no start is known")
        elif not os.path.exists(path):
            r.check(f"{name} log", False, f"no {path}")
        else:
            hits = tracebacks(path, since[name])
            r.check(f"{name} log", not hits, f"{len(hits)} with a traceback since {clock(since[name])} in {path}, "
                    f"the last: {hits[-1]}" if hits else f"no traceback since {clock(since[name])}")
    return r


def tell(cfg, rep: Report, scrub) -> None:
    """Send the owner one message: passed, or the failed checks. Adds its own line to `rep`."""
    def read_secret(name):
        value = secret(name)
        scrub.add(value)
        return value

    bot = make_bot(cfg, secret_fn=read_secret, scrub=scrub)
    if getattr(bot, "console", False):
        if cfg.telegram.get("user_id") is not None:
            rep.check("told the owner", False, "the Telegram token cannot be read")
            return
        bot.out = sys.stdout                # an instance with no Telegram: its bot is the console
    bad = [ln[5:] for ln in rep.lines if ln.startswith("FAIL ")]
    head = f"Smoke check of {cfg.instance_name} on {cfg.machine}: "
    text = head + ("failed.\n" + "\n".join(f"- {b[:300]}" for b in bad) if bad else "passed.")
    try:
        bot.send(text)
        rep.check("told the owner", True, "one message")
    except TelegramError as e:
        rep.check("told the owner", False, str(e))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--config", required=True, help="the instance config (instance/<name>.toml)")
    ap.add_argument("--paused", action="append", default=[], metavar="PACK",
                    help="a pack that must be paused (repeat); every other pack must not be")
    ap.add_argument("--doctor-may-fail", action="append", default=[], metavar="CHECK",
                    help='a `roci doctor` check that may fail on this home, e.g. "tailnet route" (repeat)')
    ap.add_argument("--tell", action="store_true", help="also send the owner one Telegram message")
    a = ap.parse_args(argv)
    try:
        cfg = load_config(a.config)
    except ConfigError as e:
        print(f"instance_smoke: {e}", file=sys.stderr)
        return 2
    scrub = Scrubber()
    rep = check(cfg, a.paused, a.doctor_may_fail)
    if a.tell:
        tell(cfg, rep, scrub)
    for line in rep.lines:
        print(scrub(line.replace("\n", " ")))
    print("FAILED" if rep.failed else "PASSED")
    return 1 if rep.failed else 0


if __name__ == "__main__":
    sys.exit(main())
