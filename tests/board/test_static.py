"""The board's files through the API: served at `/`, relative URLs only, no outside host."""

import http.client
import os
import re
import unittest

from roci import board
from roci.api.app import Api, Request

from ._util import OWNER, BoardCase

# XML namespace names: identifiers, never fetched.
NAMESPACES = {"http://www.w3.org/2000/svg"}
URL = re.compile(r"""(?:[a-z][a-z0-9+.-]*:)?//[^\s"'`)<>]+""", re.I)


def get(srv, path):
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    try:
        conn.request("GET", path)
        r = conn.getresponse()
        return r.status, r.getheader("Content-Type"), r.read()
    finally:
        conn.close()


class Served(BoardCase):
    def test_index_and_assets_through_the_api(self):
        for path, ctype in (("/", "text/html"), ("/index.html", "text/html"),
                            ("/app.js", "text/javascript"), ("/style.css", "text/css")):
            status, got, body = get(self.srv, path)
            self.assertEqual(status, 200, path)
            self.assertTrue(got.startswith(ctype), (path, got))
            self.assertGreater(len(body), 200, path)

    def test_index_carries_the_owner_and_loads_assets_relatively(self):
        html = get(self.srv, "/")[2].decode()
        self.assertIn(f'<meta name="roci-owner" content="{OWNER}">', html)
        self.assertIn('src="app.js"', html)
        self.assertIn('href="style.css"', html)
        self.assertNotIn("{{owner}}", html)

    def test_owner_is_escaped(self):
        api = Api(self.store, self.reg, results_dir=self.tmp, owner_actor='a"><script>')
        html = api.handle(Request("GET", "/")).raw.decode()
        self.assertNotIn('a"><script>', html)
        self.assertIn("a&quot;&gt;&lt;script&gt;", html)

    def test_app_files_have_their_content_types(self):
        for path, ctype in (("/sw.js", "text/javascript"), ("/manifest.webmanifest", "application/manifest+json"),
                            ("/icon.svg", "image/svg+xml"), ("/icon-192.png", "image/png"),
                            ("/icon-512.png", "image/png"), ("/icon-maskable-512.png", "image/png"),
                            ("/apple-touch-icon.png", "image/png")):
            status, got, body = get(self.srv, path)
            self.assertEqual(status, 200, path)
            self.assertTrue(got.startswith(ctype), (path, got))
            self.assertGreater(len(body), 200, path)

    def test_other_paths_are_not_found(self):
        for path in ("/nope", "/static/app.js", "/x/app.js", "/app.js/", "/__init__.py"):
            self.assertEqual(get(self.srv, path)[0], 404, path)

    def test_api_routes_still_win(self):
        status, ctype, _ = get(self.srv, "/v1/health")
        self.assertEqual(status, 200)
        self.assertTrue(ctype.startswith("application/json"))


class NoOutsideHost(unittest.TestCase):
    def files(self):
        for name in board.TEXT:
            with open(os.path.join(board.STATIC, name), encoding="utf-8") as f:
                yield name, f.read()

    def test_no_outside_url_in_any_file(self):
        for name, text in self.files():
            found = {m.group(0).rstrip(".,;") for m in URL.finditer(text)}
            self.assertEqual(found - NAMESPACES, set(), name)

    def test_the_namespace_is_only_used_for_createElementNS(self):
        js = dict(self.files())["app.js"]
        for ns in NAMESPACES:
            for m in re.finditer(re.escape(ns), js):
                line = js[js.rfind("\n", 0, m.start()) + 1: js.find("\n", m.end())]
                self.assertIn("SVGNS", line)
        self.assertNotIn("SVGNS", js.replace("const SVGNS", "").replace("createElementNS(SVGNS", ""))

    def test_requests_use_relative_paths(self):
        js = dict(self.files())["app.js"]
        for q in ('"', "'", "`"):
            self.assertNotIn(q + "/v1/", js)
        self.assertRegex(js, r'"v1/stream')
        for name, text in self.files():
            self.assertNotRegex(text, r"""(src|href|action)\s*=\s*["']/""", name)
            self.assertNotIn("@import", text, name)
            self.assertNotRegex(text, r"url\(\s*['\"]?(?!#)", name)

    def test_no_library_or_remote_loading(self):
        for name, text in self.files():
            for word in ("import(", "importScripts", "WebSocket", "XMLHttpRequest", "<iframe", "eval("):
                self.assertNotIn(word, text, f"{name}: {word}")
        html = dict(self.files())["index.html"]
        self.assertEqual(re.findall(r"<script[^>]*src=\"([^\"]+)\"", html), ["app.js"])
        self.assertEqual(re.findall(r"<link[^>]*href=\"([^\"]+)\"", html),
                         ["manifest.webmanifest", "icon.svg", "apple-touch-icon.png", "style.css"])

    def test_both_themes(self):
        css = dict(self.files())["style.css"]
        self.assertIn("prefers-color-scheme: dark", css)
        html = dict(self.files())["index.html"]
        self.assertIn('name="viewport" content="width=device-width', html)
