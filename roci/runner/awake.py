"""Keep a Mac from idle sleep while the runner has work in progress (`[runner] keep_awake`).

Holds `caffeinate -i -w <runner pid>`, so the assertion also ends if the runner dies. It stops idle
sleep only: closing the lid or choosing Sleep still sleeps. Does nothing off macOS."""

from __future__ import annotations

import os
import subprocess
import sys

COMMAND = ("caffeinate", "-i", "-w")


class Awake:
    def __init__(self, *, log=None, popen=subprocess.Popen, platform: str = sys.platform,
                 pid: int | None = None):
        self.log = log or (lambda msg: None)
        self.popen = popen
        self.enabled = platform == "darwin"
        self.pid = os.getpid() if pid is None else pid
        self.proc = None

    def set(self, busy: bool) -> None:
        if not busy:
            return self.stop()
        if not self.enabled or (self.proc is not None and self.proc.poll() is None):
            return
        try:
            self.proc = self.popen([*COMMAND, str(self.pid)], stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            self.enabled = False        # say it once; no caffeinate here
            self.log(f"keep awake: cannot run caffeinate: {e}")
            return
        self.log("keep awake: on, work in progress")

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired) as e:
            self.log(f"keep awake: caffeinate did not stop: {e}")
            return
        self.log("keep awake: off")
