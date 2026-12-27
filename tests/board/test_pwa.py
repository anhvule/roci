"""The board as an installable app: manifest, icons, service worker, the saved copy shown when
the core is unreachable, and the phone layout.

The tailnet serves the board under a path prefix (`tailscale serve` maps `/roci/` to the core),
so the browser tests also run behind a small prefix-stripping proxy that answers 502 when the
core is down, as the tailnet proxy does."""

import http.client
import http.server
import json
import struct
import threading
import unittest
from unittest import mock

from roci import board

from ._cdp import Browser, find_chrome
from ._util import BoardCase
from .test_browser import OVERFLOW, READY, view_name
from .test_static import get

CHROME = find_chrome()
PREFIX = "/roci"
HOP = {"connection", "keep-alive", "transfer-encoding", "proxy-connection", "upgrade"}


def png_size(body: bytes):
    assert body[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", body[16:24])


class Unit(unittest.TestCase):
    def test_manifest_is_relative_and_lists_icons_that_exist(self):
        m = json.loads(board.read("manifest.webmanifest"))
        for key in ("id", "start_url", "scope"):
            self.assertTrue(m[key].startswith("./"), key)
        self.assertEqual(m["display"], "standalone")
        purposes = set()
        for icon in m["icons"]:
            self.assertIn(icon["src"], board.FILES)
            purposes.add(icon["purpose"])
            if icon["type"] == "image/png":
                w, h = png_size(board.read(icon["src"]))
                self.assertEqual(f"{w}x{h}", icon["sizes"], icon["src"])
        self.assertEqual(purposes, {"any", "maskable"})
        self.assertEqual(png_size(board.read("apple-touch-icon.png")), (180, 180))

    def test_sw_carries_a_version_that_follows_the_files_and_the_owner(self):
        api = mock.Mock(owner_actor="tester")
        body = board.handle(api, mock.Mock(path="/sw.js")).raw.decode()
        self.assertNotIn("{{version}}", body)
        before = board.version("tester")
        self.assertIn(f'const VERSION = "{before}"', body)
        self.assertNotEqual(before, board.version("other"))
        real = board.read
        with mock.patch.object(board, "read", lambda n: real(n) + (b"x" if n == "app.js" else b"")):
            self.assertNotEqual(board.version("tester"), before)
        self.assertEqual(board.version("tester"), before)

    def test_sw_leaves_the_api_and_itself_to_the_network(self):
        sw = board.read("sw.js").decode()
        self.assertIn('rel.startsWith("v1/")', sw)
        self.assertIn('rel === "sw.js"', sw)
        self.assertIn('req.method !== "GET"', sw)
        self.assertIn("skipWaiting", sw)
        self.assertIn("caches.delete", sw)

    def test_page_has_the_home_screen_tags(self):
        html = board.page("tester").decode()
        for needle in ('rel="manifest"', 'rel="apple-touch-icon"', "viewport-fit=cover",
                       'name="apple-mobile-web-app-capable"', 'name="theme-color" content="#0f1b2d" media="(prefers-color-scheme: light)"',
                       'name="theme-color" content="#0f1b2d" media="(prefers-color-scheme: dark)"'):
            self.assertIn(needle, html)

    def test_the_window_frame_has_one_color_everywhere(self):
        # The installed app's title bar (theme-color), the splash (manifest) and the page's own
        # frame (`--chrome` in the style sheet) are one navy, in light and in dark.
        m = json.loads(board.manifest(board.brand(None)))
        self.assertEqual((m["theme_color"], m["background_color"]), ("#0f1b2d", "#0f1b2d"))
        css = board.read("style.css").decode()
        self.assertEqual(css.count("--chrome: #0f1b2d;"), 2)


class _Proxy(http.server.BaseHTTPRequestHandler):
    """`/roci/<path>` -> the core's `/<path>`, streamed; 502 when the core does not answer."""
    backend_port = 0

    def log_message(self, *a):
        pass

    def _go(self, method):
        if not (self.path == PREFIX or self.path.startswith(PREFIX + "/")):
            self.send_error(404)
            return
        path = self.path[len(PREFIX):] or "/"
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else None
        try:
            conn = http.client.HTTPConnection("127.0.0.1", self.server.backend_port, timeout=30)
            conn.request(method, path, body=body,
                         headers={k: v for k, v in self.headers.items() if k.lower() not in HOP | {"host"}})
            r = conn.getresponse()
        except OSError:
            self.send_response(502)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(r.status)
        for k, v in r.getheaders():
            if k.lower() not in HOP:
                self.send_header(k, v)
        self.end_headers()
        try:
            while True:
                chunk = r.read1(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except OSError:
            pass
        finally:
            conn.close()

    def do_GET(self):
        self._go("GET")

    def do_POST(self):
        self._go("POST")


class StoppedCore(BoardCase):
    def test_a_stopped_core_does_not_answer_on_a_kept_open_connection(self):
        # The offline tests below need this: a browser reuses its open connections, so a server
        # that still answers on them looks live to the board.
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=5)
        self.addCleanup(conn.close)
        conn.request("GET", "/v1/health")
        r = conn.getresponse()
        r.read()
        self.assertEqual(r.status, 200)
        self.assertIsNotNone(conn.sock, "the connection must still be open for this test to mean anything")
        conn.auto_open = 0              # never reconnect: only the open connection may be used
        self.srv.stop()
        with self.assertRaises((ConnectionError, http.client.HTTPException)):
            conn.request("GET", "/v1/health")
            conn.getresponse()


@unittest.skipUnless(CHROME, "no Chrome found (or ROCI_SKIP_BROWSER is set)")
class AppInBrowser(BoardCase):
    @classmethod
    def setUpClass(cls):
        cls.browser = Browser(CHROME)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()

    def setUp(self):
        super().setUp()
        self.s = self.scene()
        self.page = None
        self.proxy = None

    def tearDown(self):
        if self.page is not None:
            try:
                self.page.close()
            except Exception:
                pass
        if self.proxy is not None:
            self.proxy.shutdown()
            self.proxy.server_close()
        super().tearDown()

    def start_proxy(self):
        self.proxy = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Proxy)
        self.proxy.daemon_threads = True
        self.proxy.backend_port = self.srv.port
        threading.Thread(target=self.proxy.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self.proxy.server_address[1]}{PREFIX}"

    def open(self, url, view="now", width=1200, height=900, mobile=False):
        self.page = self.browser.new_page(width, height, mobile)
        self.page.goto(url)
        self.page.wait_for(READY % json.dumps(view))
        return self.page

    def cdp(self, method, params=None):
        return self.browser.send(method, params or {}, session=self.page.session)

    def wait_controlled(self):
        self.page.wait_for("navigator.serviceWorker && !!navigator.serviceWorker.controller", timeout=15)

    def snap_has(self, path):
        return self.page.eval(f"!!(JSON.parse(localStorage.getItem('roci.snap.v1') || '{{}}')[{json.dumps(path)}])")

    def reload(self, view="now"):
        self.cdp("Page.reload", {})
        self.page.wait_for(READY % json.dumps(view), timeout=15)

    # --- installable under the tailnet's path prefix ---------------------------------------

    def test_installable_under_a_path_prefix(self):
        base = self.start_proxy()
        self.open(base + "#now")        # no trailing slash: the page adds it
        self.assertEqual(self.page.eval("location.pathname"), PREFIX + "/")
        self.wait_controlled()
        scope = self.page.eval("navigator.serviceWorker.getRegistration().then(r => r.scope)")
        self.assertTrue(scope.endswith(PREFIX + "/"), scope)
        man = self.cdp("Page.getAppManifest")
        self.assertTrue(man["url"].endswith(PREFIX + "/manifest.webmanifest"), man["url"])
        self.assertEqual(man.get("errors"), [])
        parsed = man.get("manifest") or {}
        if parsed:
            self.assertTrue(parsed["scope"].endswith(PREFIX + "/"), parsed["scope"])
            self.assertTrue(parsed["startUrl"].endswith(PREFIX + "/#now"), parsed["startUrl"])
        errs = self.cdp("Page.getInstallabilityErrors").get("installabilityErrors", [])
        self.assertEqual(errs, [])
        self.assertEqual(self.page.errors(), [])

    def test_behind_the_prefix_a_down_core_shows_the_saved_copy_marked_offline(self):
        base = self.start_proxy()
        self.open(base + "/#now")
        self.wait_controlled()
        self.page.wait_for("document.getElementById('conn').dataset.state === 'live'")
        self.page.wait_for("!!(JSON.parse(localStorage.getItem('roci.snap.v1') || '{}')['v1/now'])", timeout=5)
        port = self.srv.port
        self.srv.stop()                 # the proxy now answers 502, as the tailnet does
        self.reload()
        self.page.wait_for("!document.getElementById('stale').hidden", timeout=10)
        self.assertIn("not live", self.page.eval("document.getElementById('stale').textContent"))
        self.assertTrue(self.page.eval(f"!!document.querySelector('[data-question=\"{self.s['q3']}\"]')"))
        self.assertTrue(self.page.eval("[...document.querySelectorAll('#view button')].every(b => b.disabled)"))
        self.page.wait_for("document.getElementById('conn').dataset.state === 'offline'", timeout=10)
        self.srv = self.start_server(port)
        self.page.wait_for("document.getElementById('conn').dataset.state === 'live'", timeout=15)
        self.page.wait_for("document.getElementById('stale').hidden && "
                           "[...document.querySelectorAll('#view button')].some(b => !b.disabled)", timeout=10)

    # --- direct, as at http://127.0.0.1:7624/ ----------------------------------------------

    def test_a_stopped_core_still_opens_the_app_from_the_cache(self):
        self.open(self.srv.url + "/#now")
        self.wait_controlled()
        self.page.wait_for("document.getElementById('conn').dataset.state === 'live'")
        self.page.wait_for("!!(JSON.parse(localStorage.getItem('roci.snap.v1') || '{}')['v1/now'])", timeout=5)
        self.srv.stop()                 # connection refused: only the service worker can answer
        self.reload()
        self.page.wait_for("!document.getElementById('stale').hidden", timeout=10)
        self.assertEqual(self.page.eval("document.body.dataset.stale"), "1")
        self.go_offline_view("events")
        self.assertEqual([e for e in self.page.errors() if "Failed to load resource" not in e], [])

    def test_a_core_dropping_mid_session_marks_the_open_view(self):
        self.open(self.srv.url + "/#now")
        self.page.wait_for("document.getElementById('conn').dataset.state === 'live'")
        self.assertTrue(self.page.eval("document.getElementById('stale').hidden"))
        port = self.srv.port
        self.srv.stop()
        self.page.wait_for("!document.getElementById('stale').hidden && "
                           "[...document.querySelectorAll('#view button')].every(b => b.disabled)", timeout=10)
        self.srv = self.start_server(port)
        self.page.wait_for("document.getElementById('stale').hidden && "
                           "[...document.querySelectorAll('#view button')].some(b => !b.disabled)", timeout=15)

    def test_paged_event_urls_are_never_saved(self):
        self.open(self.srv.url + "/#workers", view="workers")
        self.page.wait_for("!!(JSON.parse(localStorage.getItem('roci.snap.v1') || '{}')['v1/workers'])", timeout=5)
        keys = self.page.eval("Object.keys(JSON.parse(localStorage.getItem('roci.snap.v1') || '{}'))")
        self.assertEqual([k for k in keys if "after=" in k or "before=" in k], [], keys)

    def go_offline_view(self, view):
        # A view never opened while connected says it has no saved copy, instead of failing.
        self.page.wait_for("document.getElementById('conn').dataset.state === 'offline'", timeout=20)
        self.page.eval(f"location.hash = {json.dumps(view)}; 1")
        self.page.wait_for(f"document.body.dataset.view === {json.dumps(view + ':error')}", timeout=10)
        self.assertIn("no saved copy", self.page.eval("document.getElementById('view').textContent"))

    def test_returning_from_the_background_reopens_the_stream(self):
        self.open(self.srv.url + "/#now")
        self.page.wait_for("document.getElementById('conn').dataset.state === 'live'")
        self.page.eval("""(() => { const real = window.fetch; window.__urls = [];
          window.fetch = (u, o) => { window.__urls.push(String(u)); return real(u, o); }; return 1; })()""")
        self.page.eval("document.dispatchEvent(new Event('visibilitychange')); 1")
        self.page.wait_for("window.__urls.some(u => u.startsWith('v1/stream')) && "
                           "window.__urls.some(u => u.startsWith('v1/health')) && "
                           "window.__urls.some(u => u.startsWith('v1/now'))", timeout=10)
        self.page.wait_for("document.getElementById('conn').dataset.state === 'live'")

    def test_sw_update_shows_reload_button_instead_of_yanking_the_page(self):
        self.open(self.srv.url + "/#now")
        self.wait_controlled()
        self.page.eval("window.__alive = 1; 1")
        self.assertTrue(self.page.eval("document.getElementById('update').hidden"))
        self.page.eval("navigator.serviceWorker.dispatchEvent(new Event('controllerchange')); 1")
        self.page.wait_for("!document.getElementById('update').hidden", timeout=5)
        self.assertEqual(self.page.eval("window.__alive"), 1)
        self.assertEqual(self.page.errors(), [])

    # --- phone -----------------------------------------------------------------------------

    def test_phone_bottom_nav_big_targets_and_one_tap_answer(self):
        s = self.s
        self.open(self.srv.url + "/#now", width=390, height=844, mobile=True)
        nav = json.loads(self.page.eval("""JSON.stringify((() => {
          const n = document.getElementById('nav'), r = n.getBoundingClientRect();
          return {pos: getComputedStyle(n).position, bottom: r.bottom, ih: innerHeight,
                  heights: [...n.querySelectorAll('a')].map(a => a.getBoundingClientRect().height)};
        })())"""))
        self.assertEqual(nav["pos"], "fixed")
        self.assertAlmostEqual(nav["bottom"], nav["ih"], delta=1)
        self.assertEqual(len(nav["heights"]), 7)
        self.assertTrue(all(x >= 44 for x in nav["heights"]), nav)
        self.assertEqual(self.page.eval("document.getElementById('badge').textContent"), "2")
        self.assertIn("2", self.page.eval("document.querySelector('[data-sum=needs]').textContent"))
        h = self.page.eval(f"document.querySelector('[data-answer=\"{s['q3']}\"]').getBoundingClientRect().height")
        self.assertGreaterEqual(h, 44)
        self.page.eval(f'document.querySelector(\'[data-answer="{s["q3"]}"][data-option="yes"]\').click(); 1')
        self.page.wait_for(f'!document.querySelector(\'[data-col=needs] [data-question="{s["q3"]}"]\')')
        q = self.store.get_question(s["q3"])
        self.assertEqual((q["state"], q["answered_by"], q["source"]), ("answered", "you", "board"))
        self.page.wait_for("document.getElementById('badge').textContent === '1'")
        self.assertIn("Answer sent", self.page.eval("document.getElementById('toast').textContent"))
        self.assertEqual(self.page.errors(), [])

    def test_phone_dark_mode_every_view_fits(self):
        s = self.s
        self.open(self.srv.url + "/#now", width=390, height=844, mobile=True)
        self.cdp("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-color-scheme", "value": "dark"}]})
        self.assertEqual(self.page.eval("getComputedStyle(document.body).backgroundColor"), "rgb(7, 13, 24)")
        for view in ("now", "goal-" + s["g_run"], "workflows", "workflow-sample-flow", "history", "decisions", "events", "workers"):
            self.page.eval(f"location.hash = {json.dumps(view)}; 1")
            self.page.wait_for(READY % json.dumps(view_name(view)))
            got = json.loads(self.page.eval(OVERFLOW))
            self.assertEqual(got["bad"], [], view)
        self.assertEqual(self.page.errors(), [])

    def test_workers_say_what_not_live_means(self):
        self.open(self.srv.url + "/#now")
        self.page.eval("""(() => { const real = window.fetch;
          window.fetch = async (u, o) => {
            const r = await real(u, o);
            if (!String(u).startsWith('v1/workers') && !String(u).startsWith('v1/jobs')) return r;
            const d = await r.json();
            (d.workers || []).forEach(w => { w.live = false; });
            if (d.jobs) d.jobs = d.jobs.filter(j => j.state === 'ready');
            return new Response(JSON.stringify(d), {status: r.status, headers: r.headers});
          }; return 1; })()""")
        self.page.eval("location.hash = 'workers'; 1")
        self.page.wait_for(READY % json.dumps("workers"))
        note = self.page.eval("document.querySelector('[data-not-live-note]').textContent")
        self.assertIn("starts no session", note)
        card = self.page.eval("document.querySelector('[data-harness=sample-worker]').textContent")
        self.assertIn("Off duty", card)
        self.assertIn("Roci starts no session for it", card)
