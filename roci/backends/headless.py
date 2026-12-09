"""Run one command to completion and return its output (`claude -p …`).

Used for agent turns (T7) and for headless workers. `run()` is the whole job for an agent turn.
The session interface on top of it starts the command in the background and reports `working`
until it exits, then `done` (exit 0) or `error`. A headless session takes no typed input.
Environment values go to the child through `env=`, never on its command line.
"""

from __future__ import annotations

import os
import subprocess
import threading
import time
from dataclasses import dataclass, field

from .base import BackendError, SessionBackend, SessionInfo, SessionRef, SessionSpec


@dataclass
class HeadlessResult:
    code: int | None
    stdout: str
    stderr: str
    latency_ms: int
    timed_out: bool = False
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.code == 0 and not self.timed_out and self.error is None


@dataclass
class _Job:
    spec: SessionSpec
    proc: subprocess.Popen | None = None
    result: HeadlessResult | None = None
    thread: threading.Thread | None = None
    labels: dict = field(default_factory=dict)


class HeadlessBackend(SessionBackend):
    name = "headless"

    def __init__(self, machine: str = "local", *, run=subprocess.run, popen=subprocess.Popen,
                 timeout: int = 300, clock=time.monotonic):
        self.machine = machine
        self._run_fn = run
        self._popen = popen
        self.timeout = timeout
        self._clock = clock
        self._jobs: dict[str, _Job] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _env(env: dict | None) -> dict | None:
        if not env:
            return None
        merged = dict(os.environ)
        merged.update({k: str(v) for k, v in env.items()})
        return merged

    def run(self, argv: list, *, cwd: str | None = None, env: dict | None = None,
            timeout: int | None = None, input: str | None = None) -> HeadlessResult:
        """One command to completion. Never raises for the command's own failure."""
        t0 = self._clock()
        limit = timeout or self.timeout
        try:
            p = self._run_fn(list(argv), cwd=cwd, env=self._env(env), capture_output=True, text=True,
                             timeout=limit, input=input,
                             **({} if input is not None else {"stdin": subprocess.DEVNULL}))
        except subprocess.TimeoutExpired as e:
            out = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
            return HeadlessResult(None, out, "", int((self._clock() - t0) * 1000), timed_out=True,
                                  error=f"timed out after {limit} s")
        except OSError as e:
            return HeadlessResult(None, "", "", int((self._clock() - t0) * 1000),
                                  error=f"{argv[0] if argv else '?'}: {e.strerror or e}")
        return HeadlessResult(p.returncode, p.stdout or "", p.stderr or "",
                              int((self._clock() - t0) * 1000))

    # --- the session interface -------------------------------------------------------

    def start(self, spec: SessionSpec) -> SessionRef:
        with self._lock:
            if spec.name in self._jobs and self._jobs[spec.name].result is None:
                raise BackendError(f"headless session {spec.name} is running", "name_taken")
        msg_args = ([spec.prompt_flag, spec.first_message] if spec.prompt_flag else [spec.first_message]) if spec.first_message else []
        argv = list(spec.argv) + msg_args
        try:
            proc = self._popen(argv, cwd=spec.cwd, env=self._env(spec.env), stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True)
        except OSError as e:
            raise BackendError(f"{argv[0] if argv else '?'}: {e.strerror or e}", "spawn") from None
        job = _Job(spec=spec, proc=proc, labels=dict(spec.labels))
        job.thread = threading.Thread(target=self._wait, args=(job,), daemon=True)
        with self._lock:
            self._jobs[spec.name] = job
        job.thread.start()
        return SessionRef(self.name, self.machine, spec.name, spec.name)

    def _wait(self, job: _Job) -> None:
        t0 = self._clock()
        try:
            out, err = job.proc.communicate(timeout=self.timeout)
            job.result = HeadlessResult(job.proc.returncode, out or "", err or "",
                                        int((self._clock() - t0) * 1000))
        except subprocess.TimeoutExpired:
            job.proc.kill()
            out, err = job.proc.communicate()
            job.result = HeadlessResult(None, out or "", err or "", int((self._clock() - t0) * 1000),
                                        timed_out=True, error=f"timed out after {self.timeout} s")

    def wait(self, ref: SessionRef, timeout: float | None = None) -> HeadlessResult | None:
        job = self._jobs.get(ref.terminal_name)
        if job and job.thread:
            job.thread.join(timeout)
        return job.result if job else None

    def info(self, ref: SessionRef) -> SessionInfo:
        job = self._jobs.get(ref.terminal_name)
        if job is None:
            return SessionInfo(status="gone")
        if job.result is None:
            return SessionInfo(status="working", alive=True, agent=True, exists=True,
                               address=ref.terminal_name, name=ref.terminal_name, labels=job.labels)
        status = "done" if job.result.ok else "error"
        return SessionInfo(status=status, alive=False, agent=False, exists=True,
                           address=ref.terminal_name, name=ref.terminal_name, labels=job.labels)

    def send(self, ref: SessionRef, text: str, only_if: str | None = None) -> int:
        raise BackendError("a headless session takes no input", "unsupported")

    def send_line(self, ref: SessionRef, argv: list, env: dict) -> int:
        raise BackendError("a headless session takes no input", "unsupported")

    def read(self, ref: SessionRef, lines: int = 0) -> str:
        job = self._jobs.get(ref.terminal_name)
        if job is None or job.result is None:
            return ""
        out = job.result.stdout or ""
        if job.result.stderr and (not out.strip() or not job.result.ok):
            out = (out + "\n" + job.result.stderr).strip() if out.strip() else job.result.stderr
        return "\n".join(out.splitlines()[-lines:]) if lines else out

    def interrupt(self, ref: SessionRef) -> None:
        job = self._jobs.get(ref.terminal_name)
        if job and job.proc and job.proc.poll() is None:
            job.proc.terminate()

    def stop(self, ref: SessionRef) -> None:
        self.interrupt(ref)
        with self._lock:
            self._jobs.pop(ref.terminal_name, None)

    def list(self, labels: dict) -> list:
        return [SessionRef(self.name, self.machine, n, n) for n, j in self._jobs.items()
                if all(j.labels.get(k) == v for k, v in (labels or {}).items())]
