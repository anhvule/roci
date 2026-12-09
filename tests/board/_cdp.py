"""A minimal headless Chrome driver over the DevTools pipe (`--remote-debugging-pipe`).

No websocket and no third-party package: Chrome reads JSON commands from fd 3 and writes
replies and events to fd 4, each message ending in a NUL byte. Tests skip when no Chrome is
installed (`find_chrome()` returns None) or `ROCI_SKIP_BROWSER` is set.
"""

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time

CANDIDATES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser",
)

# Quiet, private, no prompts: no Keychain access, no background requests to other hosts.
FLAGS = (
    "--headless=new", "--remote-debugging-pipe", "--no-first-run", "--no-default-browser-check",
    "--disable-gpu", "--disable-extensions", "--disable-background-networking", "--disable-sync",
    "--disable-component-update", "--disable-domain-reliability", "--disable-breakpad",
    "--disable-client-side-phishing-detection", "--no-pings", "--use-mock-keychain",
    "--password-store=basic", "--disable-features=Translate,OptimizationHints,MediaRouter",
    "--metrics-recording-only", "--mute-audio",
)


def find_chrome():
    if os.environ.get("ROCI_SKIP_BROWSER"):
        return None
    for p in CANDIDATES:
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


class CdpError(Exception):
    pass


class Browser:
    def __init__(self, chrome: str):
        self.profile = tempfile.mkdtemp(prefix="roci-board-chrome-")
        to_chrome_r, self._w = os.pipe()
        self._r, from_chrome_w = os.pipe()

        def fds():
            a, b = os.dup(to_chrome_r), os.dup(from_chrome_w)
            os.dup2(a, 3)
            os.dup2(b, 4)

        self.proc = subprocess.Popen(
            [chrome, *FLAGS, f"--user-data-dir={self.profile}", "about:blank"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            preexec_fn=fds, close_fds=False)
        os.close(to_chrome_r)
        os.close(from_chrome_w)
        self._id = 0
        self._lock = threading.Lock()
        self._cond = threading.Condition()
        self._replies: dict = {}
        self.events: list = []
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self):
        buf = b""
        while True:
            try:
                chunk = os.read(self._r, 65536)
            except OSError:
                chunk = b""
            if not chunk:
                with self._cond:
                    self._replies["closed"] = True
                    self._cond.notify_all()
                return
            buf += chunk
            while b"\0" in buf:
                raw, buf = buf.split(b"\0", 1)
                msg = json.loads(raw.decode("utf-8"))
                with self._cond:
                    if "id" in msg:
                        self._replies[msg["id"]] = msg
                    else:
                        self.events.append(msg)
                    self._cond.notify_all()

    def send(self, method: str, params=None, session=None, timeout=15.0) -> dict:
        with self._lock:
            self._id += 1
            mid = self._id
        msg = {"id": mid, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        os.write(self._w, json.dumps(msg).encode("utf-8") + b"\0")
        end = time.monotonic() + timeout
        with self._cond:
            while mid not in self._replies:
                if self._replies.get("closed"):
                    raise CdpError("chrome exited")
                left = end - time.monotonic()
                if left <= 0:
                    raise CdpError(f"no reply to {method}")
                self._cond.wait(left)
            reply = self._replies.pop(mid)
        if "error" in reply:
            raise CdpError(f"{method}: {reply['error']}")
        return reply.get("result", {})

    def new_page(self, width=1200, height=900, mobile=False) -> "Page":
        target = self.send("Target.createTarget", {"url": "about:blank"})["targetId"]
        session = self.send("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
        page = Page(self, session, target)
        for m in ("Runtime.enable", "Page.enable", "Log.enable"):
            self.send(m, session=session)
        self.send("Emulation.setDeviceMetricsOverride",
                  {"width": width, "height": height, "deviceScaleFactor": 2 if mobile else 1,
                   "mobile": mobile}, session=session)
        return page

    def close(self):
        try:
            self.send("Browser.close", timeout=5)
        except Exception:
            pass
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
        for fd in (self._w, self._r):
            try:
                os.close(fd)
            except OSError:
                pass
        shutil.rmtree(self.profile, ignore_errors=True)


class Page:
    def __init__(self, browser: Browser, session: str, target: str):
        self.b, self.session, self.target = browser, session, target

    def goto(self, url: str):
        self.b.send("Page.navigate", {"url": url}, session=self.session)

    def close(self):
        self.b.send("Target.closeTarget", {"targetId": self.target})

    def eval(self, expr: str):
        r = self.b.send("Runtime.evaluate", {"expression": expr, "returnByValue": True,
                                             "awaitPromise": True}, session=self.session)
        if "exceptionDetails" in r:
            raise CdpError(f"evaluate failed: {r['exceptionDetails'].get('text')} in {expr!r}")
        return r.get("result", {}).get("value")

    def wait_for(self, expr: str, timeout=10.0, interval=0.1):
        end = time.monotonic() + timeout
        last = None
        while time.monotonic() < end:
            try:
                last = self.eval(expr)
            except CdpError:
                last = None
            if last:
                return last
            time.sleep(interval)
        raise AssertionError(f"timed out after {timeout}s waiting for {expr!r} (last {last!r})")

    def screenshot(self, path: str, full: bool = True) -> None:
        """A PNG of the page (the whole scroll height when `full`)."""
        import base64
        r = self.b.send("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": full}, session=self.session)
        with open(path, "wb") as f:
            f.write(base64.b64decode(r["data"]))

    def errors(self) -> list:
        """Uncaught exceptions and console.error calls of this page so far."""
        out = []
        for ev in list(self.b.events):
            if ev.get("sessionId") != self.session:
                continue
            m, p = ev.get("method"), ev.get("params", {})
            if m == "Runtime.exceptionThrown":
                d = p.get("exceptionDetails", {})
                out.append("exception: " + str((d.get("exception") or {}).get("description") or d.get("text")))
            elif m == "Runtime.consoleAPICalled" and p.get("type") in ("error", "assert"):
                out.append("console.error: " + " ".join(str(a.get("value", a.get("description")))
                                                        for a in p.get("args", [])))
        return out
