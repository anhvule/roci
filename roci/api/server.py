"""The socket layer: a threaded `http.server` around `Api` (CONTRACTS § 15).

    srv = ApiServer(store, registry, results_dir=cfg.results_dir, port=cfg.api_port,
                    on_append=core_wakeup).start()      # serves in a background thread
    srv.url                                             # "http://127.0.0.1:7624"
    srv.stop()

It binds to `127.0.0.1` only (published on the tailnet with `tailscale serve`); any other
host is refused. `/v1/stream` is Server-Sent Events: each event is `id: <seq>`, `event:
<type>`, `data: <envelope JSON>`; a client resumes with the `Last-Event-ID` header.
"""

from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .. import ids
from .app import Api, Request, Response

log = logging.getLogger("roci.api")

BIND_HOST = "127.0.0.1"
LOOPBACK_NAMES = ("127.0.0.1", "localhost")
KEEPALIVE_S = 15.0
POLL_S = 0.5
STOP_POLL_S = 0.2       # how often the serving thread looks for a stop


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64
    api: Api

    def handle_error(self, request, client_address):
        import sys
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return      # the client went away
        super().handle_error(request, client_address)


class _Handler(BaseHTTPRequestHandler):
    server_version = "roci"
    protocol_version = "HTTP/1.1"
    timeout = 30.0

    def log_message(self, fmt, *args):      # request lines would carry nothing useful; stay quiet
        pass

    def _request(self, method: str) -> Request:
        parts = urlsplit(self.path)
        query = {k: v[-1] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
        headers = {k.lower(): v for k, v in self.headers.items()}
        length = headers.get("content-length")
        try:
            length = int(length) if length is not None else None
        except ValueError:
            length = None
        req = Request(method=method, path=parts.path, query=query, headers=headers, length=length)
        if method == "PUT":
            req.rfile = self.rfile
        elif length:
            req.body = self.rfile.read(min(length, 2 * 1024 * 1024 + 1))
        return req

    def _dispatch(self, method: str) -> None:
        api = self.server.api
        req = None
        try:
            req = self._request(method)
            resp = api.handle(req)
        except Exception as e:      # never leak a traceback to the client
            log.exception("API %s %s failed", method, getattr(req, "path", self.path))
            resp = Response(500, {"error": {"kind": "internal", "message": type(e).__name__}})
        if resp.stream is not None:
            return self._stream(api, resp.stream)
        if resp.file is not None:
            return self._send_file(resp)
        if resp.raw is not None:
            body = resp.raw
        else:
            body = json.dumps(resp.data, sort_keys=True).encode("utf-8")
        self.send_response(resp.status)
        self.send_header("Content-Type", resp.ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for hk, hv in (resp.headers or {}).items():
            self.send_header(str(hk), str(hv))
        unread = method == "PUT" or (req is not None and (req.length or 0) > len(req.body))
        if unread and resp.status >= 400:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if method != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def _send_file(self, resp: Response) -> None:
        try:
            f = open(resp.file, "rb")
        except OSError:
            body = b'{"error": {"kind": "not_found", "message": "file is gone"}}'
            self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        with f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(0)
            self.send_response(200)
            self.send_header("Content-Type", resp.ctype)
            self.send_header("Content-Length", str(size))
            for hk, hv in (resp.headers or {}).items():
                self.send_header(str(hk), str(hv))
            self.end_headers()
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)

    def _stream(self, api: Api, spec: dict) -> None:
        self.close_connection = True
        try:
            self.request.settimeout(None)
        except OSError:
            pass
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        after = spec["after"]
        idle = 0.0
        try:
            self.wfile.write(b"retry: 2000\n\n")
            self.wfile.flush()
            while not api.stopping:
                evs = api.stream_events(spec, after)
                for e in evs:
                    data = json.dumps(e.to_dict(), sort_keys=True)
                    self.wfile.write(f"id: {e.seq}\nevent: {e.type}\ndata: {data}\n\n".encode("utf-8"))
                    after = e.seq
                if evs:
                    self.wfile.flush()
                    idle = 0.0
                    continue
                api.wait(POLL_S)
                idle += POLL_S
                if idle >= KEEPALIVE_S:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    idle = 0.0
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return


class ApiServer:
    def __init__(self, store, registry=None, *, results_dir: str, host: str = BIND_HOST,
                 port: int = 7624, machine: str = "local", clock=ids.utc_now, on_append=None,
                 board=None, lease_s: int | None = None, owner_actor: str | None = None,
                 owner_name: str | None = None, machines=None, state_dir: str | None = None,
                 config=None, quota_probe=None, stop_poll_s: float = STOP_POLL_S):
        if host not in LOOPBACK_NAMES:
            raise ValueError(f"the API binds to {BIND_HOST} only (got {host!r}); publish it with "
                             "tailscale serve")
        self.httpd = _Server((BIND_HOST, port), _Handler)
        self.port = self.httpd.server_address[1]
        self.url = f"http://{BIND_HOST}:{self.port}"
        kw = {k: v for k, v in (("lease_s", lease_s), ("owner_actor", owner_actor),
                                ("owner_name", owner_name), ("machines", machines),
                                ("state_dir", state_dir), ("config", config),
                                ("quota_probe", quota_probe)) if v is not None}
        self.api = Api(store, registry, results_dir=results_dir, base_url=self.url, machine=machine,
                       clock=clock, on_append=on_append, board=board, **kw)
        self.httpd.api = self.api
        self.stop_poll_s = stop_poll_s      # `stop()` waits up to this long; the tests pass a short one
        self._thread: threading.Thread | None = None

    @property
    def host(self) -> str:
        return self.httpd.server_address[0]

    def start(self) -> "ApiServer":
        self._thread = threading.Thread(target=self.httpd.serve_forever, name="roci-api",
                                        kwargs={"poll_interval": self.stop_poll_s}, daemon=True)
        self._thread.start()
        return self

    def serve_forever(self) -> None:
        self.httpd.serve_forever(poll_interval=0.5)

    def stop(self) -> None:
        self.api.stop()
        self.httpd.shutdown()
        self.httpd.server_close()
        if self._thread:
            self._thread.join(timeout=5)


def serve(store, registry, config, **kw) -> ApiServer:
    """Start the API for an instance config (`api_host`, `api_port`, `results_dir`, `machine`,
    `owner_actor`, `owner_name`)."""
    kw.setdefault("owner_actor", config.owner_actor)
    kw.setdefault("owner_name", config.owner_name)
    kw.setdefault("state_dir", config.state_dir)
    kw.setdefault("config", config)
    if "quota_probe" not in kw:
        # the core asks this machine's agent CLIs for their live limits on a board refresh
        from ..runner.hosts import probe_for
        kw["quota_probe"] = probe_for(config)
    from ..config import machine_names
    kw.setdefault("machines", machine_names(config))
    return ApiServer(store, registry, results_dir=config.results_dir, host=config.api_host,
                     port=config.api_port, machine=config.machine, **kw).start()
