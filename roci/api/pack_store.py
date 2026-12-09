"""Generic pack-scoped document store under `<state_dir>/packs/<pack>/store/<namespace>/`.

Each pack owns its own isolated namespace tree so work and personal packs never mix state and
can be exported or migrated cleanly between instances. Core stays generic: it stores content-
addressed files with a per-namespace `.manifest.json` (revision, sha256, size, mtime, updated,
by) and never assumes what a pack's files mean.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
from typing import Iterable

from .. import ids
from . import files

MAX_FILE_BYTES = 10 * 1024 * 1024
_PART_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
MANIFEST_NAME = ".manifest.json"


class StoreError(ValueError):
    pass


class ConflictError(StoreError):
    pass


def safe_part(value: str, label: str = "name") -> str:
    if not isinstance(value, str) or not _PART_RE.match(value) or ".." in value:
        raise StoreError(f"bad {label} {value!r} (letters, digits, '.', '_' or '-', max 80 chars)")
    return value


class PackStore:
    """Thread-safe file & manifest store scoped by `(pack, namespace)`."""

    def __init__(self, state_dir: str, *, max_bytes: int = MAX_FILE_BYTES):
        self.root = os.path.join(os.path.abspath(os.path.expanduser(state_dir)), "packs")
        self.max_bytes = max_bytes
        self._lock = threading.Lock()
        self._ns_locks: dict[tuple[str, str], threading.Lock] = {}

    def _lock_for(self, pack: str, ns: str) -> threading.Lock:
        key = (pack, ns)
        with self._lock:
            lk = self._ns_locks.get(key)
            if lk is None:
                lk = threading.Lock()
                self._ns_locks[key] = lk
            return lk

    def pack_store_dir(self, pack: str) -> str:
        p = safe_part(pack, "pack")
        return os.path.join(self.root, p, "store")

    def ns_dir(self, pack: str, ns: str) -> str:
        return os.path.join(self.pack_store_dir(pack), safe_part(ns, "namespace"))

    def file_path(self, pack: str, ns: str, name: str) -> str:
        try:
            rel = files.safe_name(name)
        except files.BadName as e:
            raise StoreError(str(e)) from None
        if rel == MANIFEST_NAME or rel.startswith(MANIFEST_NAME + "/"):
            raise StoreError(f"{MANIFEST_NAME} is reserved")
        base = os.path.realpath(self.ns_dir(pack, ns))
        path = os.path.realpath(os.path.join(base, *rel.split("/")))
        if os.path.commonpath([base, path]) != base or path == base:
            raise StoreError("the file name leaves the namespace folder")
        return path

    def _manifest_path(self, pack: str, ns: str) -> str:
        return os.path.join(self.ns_dir(pack, ns), MANIFEST_NAME)

    def _read_manifest_unlocked(self, pack: str, ns: str) -> dict | None:
        mp = self._manifest_path(pack, ns)
        if not os.path.isfile(mp):
            return None
        try:
            with open(mp, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        data.setdefault("pack", pack)
        data.setdefault("namespace", ns)
        data.setdefault("revision", 0)
        data.setdefault("files", {})
        return data

    def _write_manifest_unlocked(self, pack: str, ns: str, data: dict) -> None:
        nd = self.ns_dir(pack, ns)
        os.makedirs(nd, exist_ok=True)
        mp = self._manifest_path(pack, ns)
        fd, tmp = tempfile.mkstemp(dir=nd, prefix=".manifest.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, sort_keys=True, indent=2)
                f.write("\n")
            os.replace(tmp, mp)
            tmp = None
        finally:
            if tmp and os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    # --- reads ---------------------------------------------------------------------------

    def list_namespaces(self, pack: str) -> list[dict]:
        base = self.pack_store_dir(pack)
        if not os.path.isdir(base):
            return []
        out = []
        for entry in sorted(os.listdir(base)):
            if entry.startswith(".") or not os.path.isdir(os.path.join(base, entry)):
                continue
            try:
                safe_part(entry, "namespace")
            except StoreError:
                continue
            m = self.manifest(pack, entry)
            if m is None:
                continue
            fmap = m.get("files") or {}
            out.append({
                "namespace": entry,
                "revision": int(m.get("revision") or 0),
                "updated": m.get("updated"),
                "file_count": len(fmap),
                "total_bytes": sum(int(v.get("size") or 0) for v in fmap.values() if isinstance(v, dict)),
            })
        out.sort(key=lambda x: (x.get("updated") or "", x["namespace"]), reverse=True)
        return out

    def manifest(self, pack: str, ns: str) -> dict | None:
        p = safe_part(pack, "pack")
        n = safe_part(ns, "namespace")
        with self._lock_for(p, n):
            return self._read_manifest_unlocked(p, n)

    def get_file(self, pack: str, ns: str, name: str) -> tuple[str, dict] | None:
        p = safe_part(pack, "pack")
        n = safe_part(ns, "namespace")
        rel = files.safe_name(name)
        with self._lock_for(p, n):
            path = self.file_path(p, n, rel)
            if not os.path.isfile(path):
                return None
            m = self._read_manifest_unlocked(p, n) or {}
            meta = dict((m.get("files") or {}).get(rel) or {})
            if "size" not in meta:
                try:
                    st = os.stat(path)
                    meta["size"] = st.st_size
                    meta.setdefault("mtime", st.st_mtime)
                except OSError:
                    pass
            return path, meta

    # --- writes --------------------------------------------------------------------------

    def put_file(self, pack: str, ns: str, name: str, *, body: bytes | None = None,
                 rfile=None, length: int | None = None, mtime: float | None = None,
                 by: str | None = None, expected_sha256: str | None = None,
                 now: str | None = None) -> dict:
        p = safe_part(pack, "pack")
        n = safe_part(ns, "namespace")
        try:
            rel = files.safe_name(name)
        except files.BadName as e:
            raise StoreError(str(e)) from None
        if length is None:
            if body is None:
                raise StoreError("content length is required")
            length = len(body)
        if length > self.max_bytes:
            raise StoreError(f"a file is at most {self.max_bytes} bytes")
        ts = now or ids.utc_now()
        with self._lock_for(p, n):
            path = self.file_path(p, n, rel)
            m = self._read_manifest_unlocked(p, n) or {
                "pack": p, "namespace": n, "revision": 0, "updated": ts, "files": {}
            }
            cur = (m.get("files") or {}).get(rel)
            if expected_sha256 is not None:
                have = cur.get("sha256") if isinstance(cur, dict) else ""
                if have != expected_sha256:
                    raise ConflictError(f"{rel} changed (expected {expected_sha256 or 'absent'}, have {have or 'absent'})")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            h = hashlib.sha256()
            left = length
            tmp = None
            try:
                fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path),
                                           prefix="." + os.path.basename(path) + ".", suffix=".part")
                with os.fdopen(fd, "wb") as f:
                    if rfile is None:
                        data = (body or b"")[:left]
                        f.write(data)
                        h.update(data)
                        left -= len(data)
                    else:
                        while left > 0:
                            chunk = rfile.read(min(65536, left))
                            if not chunk:
                                break
                            f.write(chunk)
                            h.update(chunk)
                            left -= len(chunk)
                if left:
                    raise StoreError("the upload ended early")
                if os.path.isdir(path):
                    raise ConflictError(f"{rel} is a folder, not a file")
                os.replace(tmp, path)
                tmp = None
                if mtime is not None:
                    try:
                        os.utime(path, (mtime, mtime))
                    except OSError:
                        pass
            finally:
                if tmp and os.path.exists(tmp):
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
            digest = h.hexdigest()
            unchanged = isinstance(cur, dict) and cur.get("sha256") == digest and cur.get("size") == length
            if not unchanged:
                m["revision"] = int(m.get("revision") or 0) + 1
                m["updated"] = ts
            fmeta = {
                "sha256": digest,
                "size": length,
                "mtime": float(mtime) if mtime is not None else os.path.getmtime(path),
                "updated": ts,
            }
            if by:
                fmeta["by"] = str(by)
            m.setdefault("files", {})[rel] = fmeta
            self._write_manifest_unlocked(p, n, m)
            return {"pack": p, "namespace": n, "name": rel, "revision": m["revision"],
                    "unchanged": unchanged, **fmeta}

    def delete_file(self, pack: str, ns: str, name: str, *, now: str | None = None) -> dict | None:
        p = safe_part(pack, "pack")
        n = safe_part(ns, "namespace")
        try:
            rel = files.safe_name(name)
        except files.BadName as e:
            raise StoreError(str(e)) from None
        ts = now or ids.utc_now()
        with self._lock_for(p, n):
            m = self._read_manifest_unlocked(p, n)
            if m is None:
                return None
            path = self.file_path(p, n, rel)
            existed = rel in (m.get("files") or {}) or os.path.isfile(path)
            if not existed:
                return None
            if os.path.isfile(path):
                try:
                    os.remove(path)
                except OSError:
                    pass
            (m.get("files") or {}).pop(rel, None)
            m["revision"] = int(m.get("revision") or 0) + 1
            m["updated"] = ts
            self._write_manifest_unlocked(p, n, m)
            return {"pack": p, "namespace": n, "name": rel, "deleted": True, "revision": m["revision"]}

    def import_files(self, pack: str, ns: str, entries: Iterable[tuple[str, bytes, float | None]],
                     *, by: str | None = None, now: str | None = None) -> dict | None:
        """Bulk-import `(rel_name, bytes, mtime)` pairs into `(pack, ns)`; returns manifest or None."""
        ts = now or ids.utc_now()
        count = 0
        for rel, data, mtime in entries:
            self.put_file(pack, ns, rel, body=data, length=len(data), mtime=mtime, by=by, now=ts)
            count += 1
        return self.manifest(pack, ns) if count else None
