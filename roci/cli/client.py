"""A small JSON client for the Roci API (standard library `urllib`, no proxy)."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from urllib.parse import quote, urlencode

DEFAULT_URL = "http://127.0.0.1:7624"


class ClientError(Exception):
    def __init__(self, message: str, status: int | None = None, kind: str | None = None):
        super().__init__(message)
        self.message, self.status, self.kind = message, status, kind


class Client:
    def __init__(self, url: str | None = None, token: str | None = None, timeout: float = 15.0):
        self.url = (url or DEFAULT_URL).rstrip("/")
        self.token = token
        self.timeout = timeout
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _send(self, method: str, path: str, data: bytes | None = None, ctype: str | None = None,
              query: dict | None = None, headers: dict | None = None) -> tuple[int, bytes, dict]:
        url = self.url + path
        if query:
            q = {k: v for k, v in query.items() if v not in (None, "")}
            if q:
                url += "?" + urlencode(q)
        req = urllib.request.Request(url, data=data, method=method)
        if ctype:
            req.add_header("Content-Type", ctype)
        if self.token:
            req.add_header("Authorization", "Bearer " + self.token)
        for hk, hv in (headers or {}).items():
            req.add_header(str(hk), str(hv))
        try:
            with self._opener.open(req, timeout=self.timeout) as r:
                return r.status, r.read(), {k.lower(): v for k, v in r.headers.items()}
        except urllib.error.HTTPError as e:
            try:
                raw = e.read()
            finally:
                e.close()
            try:
                err = json.loads(raw.decode("utf-8")).get("error") or {}
            except (ValueError, UnicodeDecodeError, AttributeError):
                err = {}
            raise ClientError(err.get("message") or f"HTTP {e.code}", e.code, err.get("kind")) from None
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
            reason = getattr(e, "reason", e)
            raise ClientError(f"cannot reach Roci at {self.url} ({reason}); is `roci serve` running?") from None

    def request(self, method: str, path: str, body: dict | None = None, query: dict | None = None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        _, raw, _ = self._send(method, path, data, "application/json" if data is not None else None, query)
        return json.loads(raw.decode("utf-8")) if raw else None

    def get(self, path: str, **query):
        return self.request("GET", path, query=query)

    def post(self, path: str, body: dict | None = None):
        return self.request("POST", path, body or {})

    def put_file(self, job: str, name: str, data: bytes):
        _, raw, _ = self._send("PUT", f"/v1/jobs/{job}/files/{quote(name)}", data, "application/octet-stream")
        return json.loads(raw.decode("utf-8"))

    def get_file(self, job: str, name: str) -> bytes:
        return self._send("GET", f"/v1/jobs/{job}/files/{quote(name)}")[1]

    def pack_store_list(self, pack: str) -> list:
        r = self.get(f"/v1/packs/{quote(pack)}/store")
        return r.get("namespaces") or [] if isinstance(r, dict) else []

    def pack_store_manifest(self, pack: str, ns: str) -> dict | None:
        try:
            r = self.get(f"/v1/packs/{quote(pack)}/store/{quote(ns)}")
            return r if isinstance(r, dict) else None
        except ClientError as e:
            if e.status == 404:
                return None
            raise

    def pack_store_get(self, pack: str, ns: str, name: str) -> tuple[bytes, dict] | None:
        try:
            _, data, hdrs = self._send("GET", f"/v1/packs/{quote(pack)}/store/{quote(ns)}/files/{quote(name)}")
        except ClientError as e:
            if e.status == 404:
                return None
            raise
        meta = {}
        if hdrs.get("x-roci-sha256"):
            meta["sha256"] = hdrs["x-roci-sha256"]
        if hdrs.get("x-roci-mtime"):
            try:
                meta["mtime"] = float(hdrs["x-roci-mtime"])
            except ValueError:
                pass
        return data, meta

    def pack_store_put(self, pack: str, ns: str, name: str, data: bytes, *,
                       mtime: float | None = None, by: str | None = None,
                       expected_sha256: str | None = None) -> dict:
        hdrs = {"Content-Length": str(len(data))}
        if mtime is not None:
            hdrs["X-Roci-Mtime"] = str(mtime)
        if by:
            hdrs["X-Roci-By"] = str(by)
        if expected_sha256 is not None:
            hdrs["X-Roci-Expected-Sha256"] = str(expected_sha256)
        _, raw, _ = self._send("PUT", f"/v1/packs/{quote(pack)}/store/{quote(ns)}/files/{quote(name)}",
                               data, "application/octet-stream", headers=hdrs)
        return json.loads(raw.decode("utf-8")) if raw else {}
