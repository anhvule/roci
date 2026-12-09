"""The board (CONTRACTS § 15, `GET /`): static files the API serves, an installable web app.

`handle(api, request)` is the hook `roci.api.app.Api` calls for every `GET` outside `/v1/`. It
returns a `Response` for the board's files and None for anything else (the API answers 404).
All data comes from the § 15 routes; the page reads them with relative URLs, so it also works
behind a `tailscale serve` path prefix. The manifest, icons and service worker use relative URLs
too, so the app's scope is wherever the board is served (`/` or `/roci/`).

Every response keeps the API's `Cache-Control: no-store`: the service worker (`sw.js`) is the
board's only cache, and the browser re-reads `sw.js` itself on each check, so a changed file
always reaches the phone.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

FILES = {
    "index.html": "text/html; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "style.css": "text/css; charset=utf-8",
    "sw.js": "text/javascript; charset=utf-8",
    "manifest.webmanifest": "application/manifest+json; charset=utf-8",
    "icon.svg": "image/svg+xml",
    "icon-192.png": "image/png",
    "icon-512.png": "image/png",
    "icon-maskable-512.png": "image/png",
    "apple-touch-icon.png": "image/png",
}
TEXT = tuple(n for n, t in FILES.items() if t.startswith("text/") or "json" in t or "svg" in t)
ICONS = ("icon.svg", "icon-192.png", "icon-512.png", "icon-maskable-512.png", "apple-touch-icon.png")
OWNER_MARK = "{{owner}}"
VERSION_MARK = "{{version}}"
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
DEFAULT_COLOR = "#0f1b2d"


def read(name: str) -> bytes:
    with open(os.path.join(STATIC, name), "rb") as f:
        return f.read()


def brand(api) -> dict:
    """How this instance's board looks on a phone (`[board]` of the instance config, § 15):

        [board]
        name        = "Tachi"             # app name, page title, every "Roci" in the text
        description = "…"                 # the install sheet's line
        theme_color = "#0f1b2d"           # status bar and splash
        icons       = "../assets/tachi"   # folder with any of ICONS, relative to the config file

    Every key is optional. The name defaults to the instance's display name ("Roci" for the
    default instance, "Tachi" for `[instance] name = "tachi"`); a missing icon file falls back
    to the built-in Roci one. Two instances on one host then install as two different apps."""
    from .. import instance

    cfg = getattr(api, "config", None)
    sec = cfg.section("board") if cfg is not None and hasattr(cfg, "section") else {}
    sec = sec if isinstance(sec, dict) else {}
    name = sec.get("name") if isinstance(sec.get("name"), str) and sec.get("name").strip() else instance.display()
    desc = sec.get("description")
    if not (isinstance(desc, str) and desc.strip()):
        desc = f"What {name} is running and what waits on you."
    color = sec.get("theme_color") if isinstance(sec.get("theme_color"), str) and COLOR_RE.match(sec.get("theme_color")) else DEFAULT_COLOR
    icons = None
    if isinstance(sec.get("icons"), str) and sec.get("icons").strip():
        base = os.path.dirname(os.path.abspath(cfg.path)) if getattr(cfg, "path", None) else os.getcwd()
        icons = os.path.normpath(os.path.join(base, os.path.expanduser(sec["icons"])))
    return {"name": name.strip(), "description": desc.strip(), "theme": color,
            "icons": icons, "instance": instance.name()}


def asset(name: str, b: dict) -> bytes:
    """An icon from the instance's folder when it has one, else the built-in file."""
    if name in ICONS and b.get("icons"):
        path = os.path.join(b["icons"], name)
        if os.path.isfile(path):
            with open(path, "rb") as f:
                return f.read()
    return read(name)


# The static files carry the default brand as plain text, so they still read right when an older
# core serves them; `page` swaps these exact snippets for the instance's brand.
PAGE_BRAND = (('<meta name="roci-name" content="Roci">', '<meta name="roci-name" content="{name}">'),
              ('<meta name="roci-instance" content="roci">', '<meta name="roci-instance" content="{instance}">'),
              ('<meta name="apple-mobile-web-app-title" content="Roci">', '<meta name="apple-mobile-web-app-title" content="{name}">'),
              ("<title>Roci</title>", "<title>{name}</title>"),
              ("<span>Roci</span>", "<span>{name}</span>"),
              ('content="#0f1b2d"', 'content="{theme}"'))
SW_PREFIX = 'const PREFIX = "roci-shell-";'


def page(owner_actor: str, b: dict | None = None) -> bytes:
    """`index.html` with the owner's actor and the brand filled in: the Decisions view leaves
    out the owner's own answers, and only this page knows who the owner is."""
    b = b or brand(None)
    esc = {k: html.escape(b[k], quote=True) for k in ("name", "instance", "theme")}
    text = read("index.html").decode("utf-8").replace(OWNER_MARK, html.escape(owner_actor or "owner", quote=True))
    for plain, branded in PAGE_BRAND:
        text = text.replace(plain, branded.format(**esc))
    return text.encode("utf-8")


def manifest(b: dict) -> bytes:
    m = json.loads(read("manifest.webmanifest"))
    m.update(name=b["name"], short_name=b["name"], description=b["description"],
             theme_color=b["theme"], background_color=b["theme"])
    return (json.dumps(m, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def body(name: str, owner_actor: str, b: dict) -> bytes:
    if name == "index.html":
        return page(owner_actor, b)
    if name == "manifest.webmanifest":
        return manifest(b)
    if name == "sw.js":
        text = read(name).decode("utf-8").replace(SW_PREFIX, f'const PREFIX = "{b["instance"]}-shell-";')
        return text.replace(VERSION_MARK, version(owner_actor, b)).encode("utf-8")
    return asset(name, b)


def version(owner_actor: str, b: dict | None = None) -> str:
    """A hash of every file the service worker caches, as served (owner and brand baked in).
    It names the worker's cache, so any change to the board makes a new `sw.js` and the phone
    swaps the whole cached shell at once; nobody bumps a number by hand."""
    b = b or brand(None)
    h = hashlib.sha256((owner_actor or "").encode("utf-8"))
    for name in sorted(FILES):
        if name != "sw.js":
            h.update(name.encode("utf-8") + b"\0" + body(name, owner_actor, b) + b"\0")
    return h.hexdigest()[:16]


def handle(api, req):
    from ..api.app import Response

    name = req.path.rsplit("/", 1)[-1] or "index.html"
    if name not in FILES or req.path not in ("/", "/" + name):
        return None
    owner = getattr(api, "owner_actor", "owner")
    return Response(200, raw=body(name, owner, brand(api)), ctype=FILES[name])
