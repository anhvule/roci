#!/usr/bin/env python3
"""The stub agent of the rehearsal: the program the pack's workers start in place of an agent.

It reads the job env the runner sets (`ROCI_JOB`, `ROCI_TOKEN`, `ROCI_URL`), prints one line that
says what it found, and follows the script its first message names (`Follow the script <file>`): a
JSON list of steps, one after the other.

    ["ask", "--text", "Ship it?", "--option", "yes:Yes"]    run the real `roci ask ...`
    ["result", "--ok", "--summary", "done"]                  run the real `roci result ...`
    ["wait"]                 rest until a line was typed into its terminal
    ["dialog", "Overwrite?"] show a dialog and wait for a key: Enter, Esc or Ctrl+C closes it

Then it stays at rest: it reads what is typed and does nothing with it, until its input ends or it
is stopped. Without a script it rests at once. A `wait` belongs after an `ask`: an agent that rests
with nothing asked and no result gets a nudge from the runner.

What it did is its record, one line each, on its terminal (`stub: <line>`) and, with a script, in
`<file>.record`:

    ready job=J-1 url=http://127.0.0.1:7624 token=set     (the token itself is never printed)
    roci ask: asked Q-1; the answer will be typed into this session
    typed Owner chose yes: Yes
    dialog Overwrite?
    key y
    roci result failed (1): roci: ...

It also says how it is (`hc report working | idle | blocked`), as an agent's hooks do under hc; the
tmux backend does not look at that. Its terminal is in one mode for its whole life: a key arrives
at once and as it is, with no echo, so nothing typed is lost or changed between two steps.

Without one of the three variables it prints `stub: not in a job: no <names>` and exits 2.
Standard library only.
"""

import json
import os
import subprocess
import sys

try:
    import termios
except ImportError:                 # no terminal modes here: its input is read as it comes
    termios = None

JOB_ENV = ("ROCI_JOB", "ROCI_TOKEN", "ROCI_URL")
FOLLOW = "Follow the script "
KEYS = {"\r": "enter", "\n": "enter", "\x1b": "esc", "\x03": "ctrl-c"}


class Stub:
    def __init__(self, env, stdin, out, script=None):
        self.env, self.stdin, self.out, self.script = env, stdin, out, script

    def say(self, line: str) -> None:
        # the record first: a line that a test sees on the screen is in it
        if self.script:
            with open(self.script + ".record", "a", encoding="utf-8") as f:
                f.write(line + "\n")
        print(f"stub: {line}", file=self.out, flush=True)

    def report(self, status: str) -> None:
        if self.env.get("TMUX_PANE"):
            p = subprocess.run(["hc", "report", status], stdin=subprocess.DEVNULL, capture_output=True, text=True)
            if p.returncode != 0:
                self.say(f"hc report {status} failed: {p.stderr.strip()}")

    def key(self) -> str:
        """The next character typed; empty when the input has ended."""
        c = self.stdin.read(1)
        return c.decode("utf-8", "replace") if isinstance(c, bytes) else c

    def typed(self) -> bool:
        """Read one line and record it. False when the input has ended, or on Ctrl+C."""
        line = ""
        while True:
            c = self.key()
            if c in ("", "\x03"):
                return False
            if c in "\r\n":
                self.say(f"typed {line}")
                return True
            line += c

    def dialog(self, text: str) -> None:
        self.say(f"dialog {text}")
        self.report("blocked")
        while True:
            c = self.key()
            if not c:
                return
            self.say(f"key {KEYS.get(c, c)}")
            if c in KEYS:
                return

    def roci(self, *args: str) -> None:
        p = subprocess.run(["roci", *args], stdin=subprocess.DEVNULL, capture_output=True, text=True)
        said = " ".join((p.stdout if p.returncode == 0 else p.stderr or p.stdout).split())
        self.say(f"roci {args[0]}{'' if p.returncode == 0 else f' failed ({p.returncode})'}: {said}")

    def run(self) -> None:
        steps = []
        if self.script:
            with open(self.script, encoding="utf-8") as f:
                steps = json.load(f)
        for name, *args in steps:
            self.report("idle" if name == "wait" else "working")
            if name == "wait":
                self.typed()
            elif name == "dialog":
                self.dialog(*args)
            else:
                self.roci(name, *args)
        self.report("idle")
        while self.typed():
            self.report("working")
            self.report("idle")


def one_mode(fd: int) -> None:
    """Each key at once and as it is: no lines, no echo, no signals, Enter stays a carriage return."""
    mode = termios.tcgetattr(fd)
    mode[0] &= ~(termios.ICRNL | termios.INLCR | termios.IGNCR | termios.IXON)
    mode[3] &= ~(termios.ICANON | termios.ECHO | termios.ISIG | termios.IEXTEN)
    mode[6][termios.VMIN], mode[6][termios.VTIME] = 1, 0
    termios.tcsetattr(fd, termios.TCSANOW, mode)        # NOW: nothing typed before is thrown away


def main(argv=None, env=None, stdin=None, out=None) -> int:
    argv = sys.argv if argv is None else argv
    env = os.environ if env is None else env
    out = sys.stdout if out is None else out
    missing = [k for k in JOB_ENV if not env.get(k)]
    if missing:
        print(f"stub: not in a job: no {' '.join(missing)}", file=out, flush=True)
        return 2
    first = argv[-1].splitlines()[0] if len(argv) > 1 and argv[-1] else ""
    script = first[len(FOLLOW):].strip() if first.startswith(FOLLOW) else None
    if stdin is None:
        if termios is not None and os.isatty(0):
            one_mode(0)
        stdin = open(0, "rb", buffering=0, closefd=False)       # unbuffered: nothing is read ahead
    stub = Stub(env, stdin, out, script)
    stub.say(f"ready job={env['ROCI_JOB']} url={env['ROCI_URL']} token=set")
    try:
        stub.run()
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
