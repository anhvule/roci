// Roci board service worker. It caches the app shell (page, script, style, icons) so the app
// opens at once, even when the Mac is unreachable. It never touches `v1/` (the API and the live
// stream): those always go to the network, and the page itself marks any saved copy it shows.
//
// The core fills in VERSION with a hash of the board's files, so any change to the board is a
// new worker with a new cache; the old cache is deleted when the new worker takes over.
"use strict";
const VERSION = "{{version}}";
// Per instance: two boards on one origin must not delete each other's cache.
const PREFIX = "roci-shell-";
const CACHE = PREFIX + VERSION;
const SHELL = ["./", "app.js", "style.css", "manifest.webmanifest", "icon.svg", "icon-192.png",
               "icon-512.png", "icon-maskable-512.png", "apple-touch-icon.png"];
const SCOPE = new URL(self.registration.scope).pathname;

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE)
    .then((c) => c.addAll(SHELL.map((u) => new Request(u, { cache: "reload" }))))
    .then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys()
    .then((keys) => Promise.all(keys.filter((k) => k.startsWith(PREFIX) && k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener("message", (e) => {
  if (e.data === "version" && e.source) e.source.postMessage({ version: VERSION });
});

self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin || !url.pathname.startsWith(SCOPE)) return;
  const rel = url.pathname.slice(SCOPE.length);
  if (rel.startsWith("v1/") || rel === "sw.js") return;
  if (req.mode === "navigate") {
    if (rel !== "" && rel !== "index.html") return;
    e.respondWith(fromCache("./", req));
    return;
  }
  if (SHELL.includes(rel)) e.respondWith(fromCache(rel, req));
});

// Cache first: the cached shell always matches this worker's version. The network is the
// fallback for a shell file the install could not store.
async function fromCache(key, req) {
  const c = await caches.open(CACHE);
  const hit = await c.match(key);
  if (hit) return hit;
  const r = await fetch(req);
  if (r.ok) c.put(key, r.clone());
  return r;
}
