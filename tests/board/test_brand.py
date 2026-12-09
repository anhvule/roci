"""Per-instance board branding (`[board]`, § 15): two instances on one host install as two apps."""

import json
import os
import re
import shutil
import tempfile
import unittest
from unittest import mock

from roci import board, instance
from roci.config import ConfigError, load_config

FIX = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "fixtures", "instances"))
TACHI = os.path.join(FIX, "tachi.toml")
ICONS = os.path.join(FIX, "tachi-icons")



def get(api, path):
    return board.handle(api, mock.Mock(path=path)).raw


class Brand(unittest.TestCase):
    def tearDown(self):
        instance.use(None)

    def test_default_instance_keeps_the_roci_app(self):
        instance.use(None)
        api = mock.Mock(owner_actor="me", config=None)
        b = board.brand(api)
        self.assertEqual((b["name"], b["theme"], b["instance"]), ("Roci", board.DEFAULT_COLOR, "roci"))
        self.assertEqual(json.loads(get(api, "/manifest.webmanifest"))["name"], "Roci")
        self.assertIn('const PREFIX = "roci-shell-"', get(api, "/sw.js").decode())
        self.assertEqual(get(api, "/icon-192.png"), board.read("icon-192.png"))

    def test_tachi_has_its_own_name_colors_icons_cache_and_storage(self):
        cfg = load_config(TACHI)
        api = mock.Mock(owner_actor="me", config=cfg)
        m = json.loads(get(api, "/manifest.webmanifest"))
        self.assertEqual((m["name"], m["short_name"], m["theme_color"]), ("Tachi", "Tachi", "#151832"))
        self.assertIn("Tachi", m["description"])
        html = get(api, "/").decode()
        for needle in ("<title>Tachi</title>", '<meta name="roci-name" content="Tachi">',
                       '<meta name="roci-instance" content="tachi">', 'content="#151832"', "<span>Tachi</span>"):
            self.assertIn(needle, html)
        self.assertNotIn("{{", html)
        self.assertNotIn("Roci", html)
        self.assertIn('const PREFIX = "tachi-shell-"', get(api, "/sw.js").decode())
        icons = ICONS
        for name in board.ICONS:
            with open(os.path.join(icons, name), "rb") as f:
                self.assertEqual(get(api, "/" + name), f.read(), name)
            self.assertNotEqual(get(api, "/" + name), board.read(name), name)

    def test_static_files_read_as_roci_under_an_older_core(self):
        # An older core only fills {{owner}} and {{version}}: the files alone must be the Roci app.
        html = board.read("index.html").decode()
        self.assertNotRegex(html.replace("{{owner}}", ""), r"\{\{")
        for plain, _ in board.PAGE_BRAND:
            self.assertIn(plain, html)
        self.assertIn(board.SW_PREFIX, board.read("sw.js").decode())

    def test_brand_changes_the_worker_version(self):
        instance.use(None)
        roci = board.version("me", board.brand(mock.Mock(config=None)))
        tachi = board.version("me", board.brand(mock.Mock(config=load_config(TACHI))))
        self.assertNotEqual(roci, tachi)

    def test_missing_icon_falls_back_and_name_is_escaped(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        with open(os.path.join(tmp, "icon.svg"), "wb") as f:
            f.write(b"<svg/>")
        b = {"name": 'A"<b>', "description": "d", "theme": "#000000", "icons": tmp, "instance": "x"}
        self.assertEqual(board.asset("icon.svg", b), b"<svg/>")
        self.assertEqual(board.asset("icon-192.png", b), board.read("icon-192.png"))
        self.assertNotIn('A"<b>', board.page("me", b).decode())

    def test_bad_board_values_are_refused(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        for body in ('[board]\ntheme_color = "red"\n', '[board]\nname = ""\n',
                     '[board]\nname = "' + "x" * 25 + '"\n', 'board = 3\n'):
            p = os.path.join(tmp, "c.toml")
            with open(p, "w") as f:
                f.write(body)
            with self.assertRaises(ConfigError, msg=body):
                load_config(p)

    def test_app_text_uses_the_instance_name(self):
        js = board.read("app.js").decode()
        lit = re.compile(r'"(?:[^"\\]|\\.)*"')
        for line in js.splitlines():
            if line.lstrip().startswith("//") or "const NAME =" in line:
                continue
            for s in lit.findall(line):
                self.assertIsNone(re.search(r"\bRoci\b", s[1:-1]), line.strip())
        self.assertNotRegex(js, r'"roci\.[a-z]')


if __name__ == "__main__":
    unittest.main()
