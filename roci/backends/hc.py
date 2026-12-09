"""The hc (herdr-core) session backend, following the ten hc rules of CONTRACTS § 11.

Every hc call is one argv list, never a shell line. Status comes from `hc get --json`
(`status.state`), with a screen check for Codex folder trust before it reports a status.
Changes come from `hc events --label roci=1`. `--force` is never passed to `hc send`.
A terminal without a `roci.job` or `roci.role` label is never killed or removed. The hc core is
never stopped or restarted from here. `rename_tab` names a single-job Herdr tab and can require its old title.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import threading
import time
from dataclasses import replace

from .. import instance
from .base import (GONE, SHELLS, BackendError, SessionBackend, SessionInfo, SessionRef,
                   SessionSpec, drop_env_file, env_wrap, ours, program_name)

NAME_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
TRUST_SCREEN = re.compile(r"trust this folder|do you trust the files|trust the files in this folder",
                          re.I)
# Claude's trust menu opens with "❯ No, exit" selected: Enter alone quits Claude. Enter is
# pressed only once the pointer sits on "Yes, I trust" (seen live 2026-11-22, Claude Code 2.1.330)
TRUST_MENU = "Yes, I trust"
TRUST_YES_SELECTED = re.compile(r"[❯>]\s*(?:\d+\.\s*)?Yes, I trust")
TRUST_NO_SELECTED = re.compile(r"[❯>]\s*(?:\d+\.\s*)?No, exit")
CODEX_TRUST_SCREEN = ("Trust this folder?", "Trust and continue", "Open restricted")
AGENT_PROGRAMS = ("claude", "codex", "agy")
AGENT_STATUSES = ("working", "idle", "blocked", "error", "done")
# `hc send` holds a send up to 60 s while a person has an unfinished draft in the terminal; our
# wait must outlast it, or we report a failure for text hc then delivers (and type it twice)
SEND_TIMEOUT_S = 120


def _labels(raw) -> dict:
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items()}
    if isinstance(raw, list):
        out = {}
        for item in raw:
            if isinstance(item, str) and "=" in item:
                k, v = item.split("=", 1)
                out[k] = v
        return out
    return {}


def _error_kind(text: str) -> str:
    try:
        err = json.loads(text).get("error") or {}
        if isinstance(err, dict) and err.get("kind"):
            return str(err["kind"])
    except (ValueError, AttributeError):
        pass
    m = re.search(r'"kind"\s*:\s*"([a-z_]+)"', text or "")
    return m.group(1) if m else "error"


def _foreground_program(raw: dict) -> str:
    fg = raw.get("foreground") if isinstance(raw.get("foreground"), dict) else {}
    return program_name(fg.get("command") or fg.get("program") or fg.get("name")
                        or fg.get("argv") or fg.get("process") or "")


def parse_info(raw: dict) -> SessionInfo:
    """`hc get --json` (or one `hc ls --json` row) -> SessionInfo."""
    if not isinstance(raw, dict) or not raw:
        return GONE
    st = raw.get("status")
    word = st.get("state") if isinstance(st, dict) else st
    turn = raw.get("turn")
    turn = turn if isinstance(turn, int) else 0
    fm = raw.get("first_message")
    sent = fm.get("sent") if isinstance(fm, dict) and "sent" in fm else None
    base = dict(turn=turn, exists=True, address=str(raw.get("address") or ""),
                name=str(raw.get("name") or ""), labels=_labels(raw.get("labels")),
                first_message_sent=sent, raw=raw)
    if raw.get("state") == "finished":
        return SessionInfo(status="done", alive=False, agent=False, **base)
    if word in AGENT_STATUSES:
        return SessionInfo(status=word, alive=True, agent=True, **base)
    prog = _foreground_program(raw)
    if prog in SHELLS:
        # status clears when the root shell is back in the foreground: the agent is gone
        return SessionInfo(status="done", alive=True, agent=False, **base)
    if prog:
        # a program other than the shell runs but reports no status yet (an agent starting or
        # resuming): it is there; recovery must not type into it
        return SessionInfo(status="working", alive=True, agent=True, **base)
    # `hc get --json` seen live (tests/live/hc_smoke.py, 2026-11-22) has `status`, `reported`,
    # `turn`, `keep`, `argv` and no `foreground`. Status clears when the root shell is back, so a
    # program that has reported, or had turns, and now reports nothing is taken for a kept shell
    # (a resumed agent looks the same until its first report; recovery waits for it).
    kept = bool(raw.get("reported") is True or raw.get("recovered") or raw.get("kept_shell"))
    if kept or turn > 0:
        return SessionInfo(status="done", alive=True, agent=False, **base)
    return SessionInfo(status="working", alive=True, agent=True, **base)


class _Watch:
    def __init__(self, proc, on_change, log):
        self.proc = proc
        self.thread = threading.Thread(target=self._read, args=(on_change, log), daemon=True)
        self.thread.start()

    def _read(self, on_change, log):
        try:
            self._lines(on_change, log)
        finally:
            try:
                self.proc.stdout.close()
            except (OSError, ValueError):
                pass

    def _lines(self, on_change, log):
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            try:
                on_change(ev if isinstance(ev, dict) else {"raw": ev})
            except Exception as e:  # noqa: BLE001 — a bad callback must not end the feed
                log(f"hc events: callback failed: {type(e).__name__}: {e}")

    def alive(self) -> bool:
        return self.proc.poll() is None

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()


class HcBackend(SessionBackend):
    name = "hc"

    def __init__(self, machine: str = "local", *, hc_bin: str = "hc", run=subprocess.run,
                 popen=subprocess.Popen, app_host: dict | None = None, env_dir: str | None = None,
                 log=None, timeout: int = 60, send_timeout: int = SEND_TIMEOUT_S,
                 sleep=time.sleep, clock=time.monotonic, trust_wait_s: float = 30,
                 menu_wait_s: float = 10, poll_s: float = 1.0, key_settle_s: float = 1.5,
                 trust_downs: int = 5):
        self.machine = machine
        self.bin = hc_bin
        self._run_fn = run
        self._popen = popen
        self.app_host = dict(app_host or {})
        self.env_dir = env_dir
        self.log = log or (lambda msg: None)
        self.timeout = timeout
        self.send_timeout = send_timeout
        self._sleep = sleep
        self._clock = clock
        self.trust_wait_s = trust_wait_s
        self.menu_wait_s = menu_wait_s
        self.poll_s = poll_s
        self.key_settle_s = key_settle_s
        self.trust_downs = trust_downs

    # --- plumbing ----------------------------------------------------------------

    def _run(self, argv: list, timeout: int | None = None):
        try:
            p = self._run_fn(argv, capture_output=True, text=True, timeout=timeout or self.timeout,
                             stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise BackendError(f"{argv[0]} {argv[1] if len(argv) > 1 else ''} timed out",
                               "timeout") from None
        except OSError as e:
            raise BackendError(f"{argv[0]}: {e.strerror or e}", "spawn") from None
        return p.returncode, p.stdout or "", p.stderr or ""

    def _hc(self, sub: str, *args, timeout: int | None = None) -> dict:
        rc, out, err = self._run([self.bin, sub, "--json", *args], timeout)
        if rc != 0:
            text = (err or out).strip()
            raise BackendError(f"hc {sub}: {text[:300]}", _error_kind(text))
        try:
            v = json.loads(out) if out.strip() else {}
        except ValueError:
            return {}
        return v if isinstance(v, dict) else {"value": v}

    # --- interface ---------------------------------------------------------------

    def start(self, spec: SessionSpec) -> SessionRef:
        if not NAME_RE.match(spec.name or ""):
            raise BackendError(f"bad terminal name {spec.name!r} (1-32 of a-z 0-9 - _)", "bad_name")
        labels = dict(spec.labels)
        if spec.space and "herdr.space" not in labels:
            labels["herdr.space"] = spec.space
        if spec.tab and "herdr.tab" not in labels:
            labels["herdr.tab"] = spec.tab
        args = ["--bg", "--no-parent", "--no-notify"]
        if spec.keep:
            args.append("--keep")
        args += ["--name", spec.name, "--cwd", spec.cwd]
        for k, v in labels.items():
            args += ["--label", f"{k}={v}"]
        argv = env_wrap(spec.argv, spec.env, self.env_dir)
        args += ["--", *argv]
        if spec.first_message:
            if spec.prompt_flag:
                args.append(spec.prompt_flag)
            args.append(spec.first_message)
        try:
            res = self._hc("run", *args, timeout=120)
        except BackendError:
            drop_env_file(argv)
            raise
        ref = SessionRef(self.name, self.machine, spec.name, str(res.get("address") or spec.name))
        if program_name(spec.argv) in AGENT_PROGRAMS:
            # a positional first message runs by itself once the folder is trusted: never resent
            self._start_handshake(ref)
        if spec.first_message:
            fm = res.get("first_message")
            sent = fm.get("sent") if isinstance(fm, dict) else None
            if sent is None:
                sent = self.info(ref).first_message_sent
            if sent is False:
                self._first_message_again(ref, spec.first_message)
        return ref

    def _start_handshake(self, ref: SessionRef) -> None:
        """Follow `hc get` for a short while after start; clear a trust dialog if one blocks."""
        deadline = self._clock() + self.trust_wait_s
        while True:
            try:
                raw = self._hc("get", ref.target)
            except BackendError as e:
                self.log(f"{ref.terminal_name}: start check: {e}")
                return
            if not raw or raw.get("state") == "finished":
                return
            st = raw.get("status") if isinstance(raw.get("status"), dict) else {}
            state = st.get("state") or (raw.get("status") if isinstance(raw.get("status"), str) else None)
            if state == "blocked":
                if TRUST_SCREEN.search(str(st.get("msg") or "")) or TRUST_SCREEN.search(self.read(ref, 0)):
                    self._clear_trust(ref)
                else:
                    self.log(f"{ref.terminal_name}: blocked at start: {st.get('msg') or '?'}")
                return
            if state in AGENT_STATUSES:
                return
            if self._clock() >= deadline:
                self.log(f"{ref.terminal_name}: no status {self.trust_wait_s:g} s after start")
                return
            self._sleep(self.poll_s)

    def _clear_trust(self, ref: SessionRef) -> bool:
        """Move the trust menu to "Yes, I trust" with Down, then Enter. Keys sent the moment the
        dialog shows are sometimes dropped, so each Down is checked on screen. Enter is never
        pressed unless Yes is selected; otherwise the dialog stays blocked for the owner (§ 11)."""
        deadline = self._clock() + self.menu_wait_s
        screen = self.read(ref, 0)
        while TRUST_MENU not in screen:
            if self._clock() >= deadline:
                self.log(f"{ref.terminal_name}: trust menu never showed; left blocked")
                return False
            self._sleep(self.poll_s)
            screen = self.read(ref, 0)
        downs = 0
        while True:
            if TRUST_YES_SELECTED.search(screen) and not TRUST_NO_SELECTED.search(screen):
                self.log(f"{ref.terminal_name}: trusting the folder")
                self._hc("keys", ref.target, "enter")
                return True
            if downs >= self.trust_downs:
                self.log(f"{ref.terminal_name}: trust menu never reached Yes after {downs} Down; "
                         "left blocked")
                return False
            self._hc("keys", ref.target, "down")
            downs += 1
            self._sleep(self.key_settle_s)
            screen = self.read(ref, 0)

    def _first_message_again(self, ref: SessionRef, text: str) -> None:
        """hc rule 2: read first, clear a trust dialog, then send once. Never resend blind."""
        screen = self.read(ref, 0)
        if TRUST_SCREEN.search(screen):
            self.log(f"{ref.terminal_name}: clearing a trust dialog")
            if not self._clear_trust(ref):
                return
            try:
                self._hc("wait", ref.target, "--timeout", "60", timeout=90)
            except BackendError as e:
                self.log(f"{ref.terminal_name}: wait after the trust dialog: {e}")
            screen = self.read(ref, 0)
        if text[:40] and text[:40] in screen:
            self.log(f"{ref.terminal_name}: first message sits in the input box; pressing Enter")
            self._hc("keys", ref.target, "enter")
            return
        self.log(f"{ref.terminal_name}: first message was not sent; sending it once")
        self.send(ref, text)

    def info(self, ref: SessionRef) -> SessionInfo:
        for target in dict.fromkeys(t for t in (ref.terminal_address, ref.terminal_name) if t):
            try:
                info = parse_info(self._hc("get", target))
            except BackendError as e:
                if e.kind not in ("not_found", "needs_target"):
                    raise
                continue
            # Recheck on every pre-report read, including jobs attached before this runner started.
            screen_ref = replace(ref, terminal_address=info.address or target)
            if self._codex_trust_pending(screen_ref, info):
                return replace(info, status="blocked")
            return info
        return GONE

    def _codex_trust_pending(self, ref: SessionRef, info: SessionInfo) -> bool:
        raw = info.raw
        if (info.status != "working" or info.turn or raw.get("status") or not ours(info.labels)
                or (info.name and ref.terminal_name and info.name != ref.terminal_name)
                or (_foreground_program(raw) or program_name(raw.get("argv"))) != "codex"):
            return False
        try:
            screen = self.read(ref, 0)
        except BackendError:
            return False              # the terminal can disappear between get and read
        return all(part in screen for part in CODEX_TRUST_SCREEN)

    def send(self, ref: SessionRef, text: str, only_if: str | None = None) -> int:
        res = self._hc("send", *(["--if", only_if] if only_if else []), "--", ref.target, text,
                       timeout=self.send_timeout)
        turn = res.get("turn")
        return turn if isinstance(turn, int) else self.info(ref).turn

    def keys(self, ref: SessionRef, keys: list, only_if: str | None = None, kind: str | None = None) -> None:
        if only_if or kind:
            info = self.info(ref)
            if only_if and info.status != only_if:
                raise BackendError(f"{ref.target} is not {only_if}", "status_mismatch")
            # hc says what a blocked agent waits on (`status.kind`: question, permission, …)
            st = (info.raw or {}).get("status") if isinstance(info.raw, dict) else None
            seen = st.get("kind") if isinstance(st, dict) else None
            if kind and seen and seen != kind:
                raise BackendError(f"{ref.target} waits on {seen}, not {kind}", "status_mismatch")
        self._hc("keys", ref.target, *[str(k) for k in keys])

    def read(self, ref: SessionRef, lines: int = 0) -> str:
        rc, out, err = self._run([self.bin, "read", "--lines", str(int(lines)), ref.target])
        if rc != 0:
            raise BackendError(f"hc read: {(err or out).strip()[:300]}", _error_kind(err or out))
        return out

    def interrupt(self, ref: SessionRef) -> None:
        self._hc("interrupt", ref.target)

    def stop(self, ref: SessionRef) -> None:
        try:
            raw = self._hc("get", ref.target)
        except BackendError as e:
            if e.kind == "not_found":
                return
            raise
        info = parse_info(raw)
        if not ours(info.labels):
            raise BackendError(f"{ref.target} carries no roci.job or roci.role label; left alone",
                               "refused")
        target = info.address or ref.target
        if info.alive:
            self._hc("kill", target)
        try:
            self._hc("rm", target)
        except BackendError as e:
            if e.kind == "not_found":
                return
            try:
                self._hc("wait", target, "--timeout", "15", timeout=30)
            except BackendError:
                pass
            self._hc("rm", target)

    def _ls(self, labels: dict) -> list:
        args = ["--all"]
        for k, v in (labels or {}).items():
            args += ["--label", f"{k}={v}"]
        rows = self._hc("ls", *args).get("terminals") or []
        return [r for r in rows if isinstance(r, dict)]

    def list(self, labels: dict) -> list:
        return [SessionRef(self.name, self.machine, str(r.get("name") or ""), str(r.get("address") or ""))
                for r in self._ls(labels)]

    def list_info(self, labels: dict) -> list:
        """Every terminal with these labels, with its labels. `hc ls --json` filters by label but
        returns no `labels` (seen live 2026-11-22), so each row is read again with `hc get`; a row
        that cannot be read keeps its listing (no labels: callers treat it as not theirs)."""
        out = []
        for r in self._ls(labels):
            target = r.get("address") or r.get("name")
            raw = None
            if target and not isinstance(r.get("labels"), (dict, list)):
                try:
                    raw = self._hc("get", str(target))
                except BackendError as e:
                    if e.kind != "not_found":
                        self.log(f"hc get {target}: {e}")
                    if e.kind == "not_found":
                        continue
            out.append(parse_info(raw if isinstance(raw, dict) and raw else r))
        return out

    # --- Herdr window (rule 10) --------------------------------------------------

    def _app(self, *args) -> list:
        ssh = self.app_host.get("ssh")
        if not ssh:
            return [self.app_host.get("bin") or "herdr-app", *args]
        remote_bin = self.app_host.get("remote_bin") or self.app_host.get("bin") or "~/.local/bin/herdr-app"
        line = " ".join([remote_bin, *map(shlex.quote, args)])
        return ["ssh", "-o", "BatchMode=yes", ssh, line]   # no ConnectTimeout: with it each call took 10 s on the tailnet (seen 2026-11-22)

    def rename_tab(self, ref: SessionRef, job: str, title: str, *,
                   previous_title: str | None = None) -> None:
        """Give the job's tab a display title even while the agent changes its terminal title."""
        if self.app_host.get("off"):
            raise BackendError("the Herdr window is disabled", "refused")
        info = self.info(ref)
        tab_id = info.labels.get("herdr.tab")
        if (not info.alive or not info.address or not tab_id or not instance.owns(info.labels)
                or info.labels.get("roci.job") != job):
            raise BackendError("this terminal has no Herdr tab for the current job", "refused")
        prefix = f"{self.app_host.get('machine') or self.machine}/" if self.app_host.get("ssh") else ""
        tab_id, address = prefix + tab_id, prefix + info.address
        rc, out, _ = self._run(self._app("ls"), 25)
        if rc != 0:
            raise BackendError("the Herdr window is not reachable")
        spaces = json.loads(out).get("spaces", [])
        tab = next((tab for space in spaces for tab in space["tabs"] if tab["id"] == tab_id), None)
        if tab is None or [t["terminal"] for t in tab["terminals"]] != [address]:
            raise BackendError("this job is not alone in its Herdr tab", "refused")
        if previous_title is not None and tab["name"] != previous_title:
            return
        if tab["name"] != title:
            payload = json.dumps({"id": tab_id, "name": title}, ensure_ascii=False)
            rc, _, _ = self._run(self._app("do", "tab.rename", payload), 25)
            if rc != 0:
                raise BackendError("the Herdr window could not rename this job's tab")

    def place_tab(self, ref: SessionRef, job: str, family) -> None:
        """Move the job's tab right after the last other tab `family(tab_id)` accepts in its
        space (`tab.move`, 1 = first). Nothing to do when there is none or it already sits there."""
        if self.app_host.get("off"):
            return
        info = self.info(ref)
        tab_id = info.labels.get("herdr.tab")
        if not info.alive or not tab_id or info.labels.get("roci.job") != job:
            return
        prefix = f"{self.app_host.get('machine') or self.machine}/" if self.app_host.get("ssh") else ""
        rc, out, _ = self._run(self._app("ls"), 25)
        if rc != 0:
            raise BackendError("the Herdr window is not reachable")
        for space in json.loads(out).get("spaces", []):
            ids = [t["id"] for t in space.get("tabs", [])]
            if prefix + tab_id not in ids:
                continue
            ids.remove(prefix + tab_id)
            me = [t["id"] for t in space["tabs"]].index(prefix + tab_id)
            kin = [i for i, t in enumerate(ids) if family(t[len(prefix):] if prefix else t)]
            if not kin:
                return
            want = kin[-1] + 1                     # 0-based slot right after the last relative
            if want == me:
                return
            payload = json.dumps({"id": prefix + tab_id, "index": want + 1})
            rc, _, _ = self._run(self._app("do", "tab.move", payload), 25)
            if rc != 0:
                raise BackendError("the Herdr window could not move this job's tab")
            return

    def group(self, space_id: str, name: str):
        """Name the space the window shows for `herdr.space=<space_id>`. Never raises.

        The window makes the space itself for the first terminal with that label (there is no
        create call), so this names it once it exists. True: named. False: the space is not there
        yet (not listed, or the rename says "no space"), so the runner asks again shortly. None:
        any other failure (window not reachable, rename refused), logged here; the runner stops."""
        if not space_id or self.app_host.get("off"):
            return True
        want = f"{self.app_host.get('machine') or self.machine}/{space_id}" if self.app_host.get("ssh") \
            else space_id
        try:
            rc, out, err = self._run(self._app("ls"), 25)
            spaces = (json.loads(out) or {}).get("spaces") or [] if rc == 0 else None
            if spaces is None:
                self.log(f"group {space_id}: window not reachable: {(err or out).strip()[:120]}")
                return None
            hit = next((s for s in spaces if isinstance(s, dict) and s.get("id") == want), None)
            if hit is None:
                return False
            if hit.get("name") == name:
                return True
            rc, out, err = self._run(self._app("do", "space.rename", "--id", want, "--name", name), 25)
            if rc == 0:
                return True
            text = (err or out).strip()
            if "no space" in text.lower():
                return False
            self.log(f"group {space_id}: rename failed: {text[:120]}")
            return None
        except (BackendError, ValueError, AttributeError) as e:
            self.log(f"group {space_id}: {e}")
            return None

    # --- preflight (rule 9) and the change feed (rule 5) ---------------------------

    def preflight(self) -> list:
        """The hc core answers and its environment is clean. Each agent host's login and pinned
        model are checked per host by the runner (runner/hosts.py), so a logged-out Codex does
        not stop Claude jobs."""
        try:
            rc, out, err = self._run([self.bin, "exec", "--", "env"], 60)
        except BackendError as e:
            return [f"hc core not reachable: {e}"]
        if rc != 0:
            return ["hc core not reachable (hc exec failed; Roci never restarts it)"]
        names = sorted({ln.split("=", 1)[0] for ln in out.splitlines() if "=" in ln})
        bad = [n for n in names if n.startswith(("CLAUDE_", "HERDR_"))]
        if bad:
            return ["the hc core environment has " + ", ".join(bad)
                    + " (restart it from a clean desktop terminal)"]
        return []

    def watch(self, labels: dict, on_change):
        args = [self.bin, "events", "--json"]
        for k, v in (labels or {}).items():
            args += ["--label", f"{k}={v}"]
        try:
            proc = self._popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               stdin=subprocess.DEVNULL, text=True)
        except OSError as e:
            self.log(f"hc events: {e}")
            return None
        return _Watch(proc, on_change, self.log)
