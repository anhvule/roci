"""How the runner reads and writes core state.

The runner never opens the database in production: it writes through the HTTP API (CONTRACTS
§ 2, § 15) with `ApiClient`. `StoreClient` does the same work directly on a `Store`; tests use
it, and so can a runner that lives inside the core process. Both give the runner plain dicts.

`GET /v1/jobs/{id}` gives the job with its sessions, unsent inbox and questions (T2). One route
the runner needs is beyond § 15 and proposed in the T3 report: `POST /v1/runner/manager`
`{goal, job, reason, key}` to ask for a manager turn. Until the API has it, `request_manager`
raises `ClientError` 404 and the runner falls back to a question (see `Runner._ask_manager`).
Goal-wide dialog questions use `GET /v1/questions`. Dialog history reads all event pages.
"""

from __future__ import annotations

import json
import secrets as _secrets
import urllib.error
import urllib.parse
import urllib.request

from .. import ids
from ..api import pack_store as _pack_store
from ..config import AUTO_MACHINE
from ..model import JOB_HOLDS_LEASE, AgentTurn, Event

LEASE_S = 90


class ClientError(Exception):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


class StoreClient:
    def __init__(self, store, *, mint=None, lease_s: int = LEASE_S, default_machine: str | None = None,
                 state_dir: str | None = None):
        self.store = store
        self._mint_fn = mint
        self.lease_s = lease_s
        # a job with no machine runs on this one (the core's); None: on any runner
        self.default_machine = default_machine
        self._pack_store = _pack_store.PackStore(state_dir) if state_dir else None

    def _mint(self, job: dict, runner: str, machine: str, now: str) -> str:
        """A job token: the given `mint(job)`, else the API's own tokens (T2), else a random one."""
        if self._mint_fn is not None:
            return self._mint_fn(job)
        try:
            from ..api import tokens
        except ImportError:
            return _secrets.token_urlsafe(32)
        return tokens.mint(self.store, job, runner, machine, now)

    # --- writes ------------------------------------------------------------------

    def append(self, event: dict) -> dict:
        return self.store.record(event).to_dict()

    def lease(self, *, runner: str, machine: str, workers: list, capacity: dict, reclaim: list,
              now: str, talk: bool = False, agents: dict | None = None,
              capabilities: dict | None = None) -> list:
        """As the API's lease: a goal that is done or dropped leases nothing, a parked one only its
        talk jobs; a talk job leases only with `talk` and is not counted against `capacity`.
        `agents` = `{worker: [agents it may start]}` narrows those workers' jobs to those agents
        (the job's agent: `job_agent(job)`, set to `registry.job_agent` like `canonical`)."""
        until = ids.add_seconds(now, self.lease_s)
        if isinstance(capabilities, dict):
            self.store.kv_set(f"api:caps:{machine}", json.dumps({**capabilities, "machine": machine, "ts": now}, sort_keys=True))
        out = []
        for jid in reclaim or []:
            j = self.store.get_job(jid)
            if j and j["state"] in JOB_HOLDS_LEASE and j["lease_owner"] == runner:
                self.store.record(Event("job.leased", {"runner": runner, "machine": machine, "until": until},
                                        source=f"runner:{machine}", job=jid, ts=now))
                out.append({**self.store.get_job(jid), "token": self._mint(j, runner, machine, now)})
        free = {w: int(capacity.get(w, 0)) for w in workers}
        for j in self.store.list_jobs(state="ready"):
            w = getattr(self, "canonical", lambda n: n)(j["worker"])    # set to registry.canonical for aliases
            jm = j["machine"]
            is_auto = jm == AUTO_MACHINE
            home = None if is_auto else (jm or self.default_machine)
            is_talk = j.get("mode") == "talk"
            if w not in free or (home and home != machine) or (is_talk and not talk):
                continue
            if not is_talk and free.get(w, 0) <= 0:
                continue
            g = self.store.get_goal(j["goal"]) or {}
            if g.get("state") in ("done", "dropped") or (g.get("state") == "parked" and not is_talk):
                continue
            jagent = getattr(self, "job_agent", lambda job: job.get("agent"))(j)
            chosen_agent = jagent
            if jagent == "auto":
                cand = (agents or {}).get(w) or []
                chosen_agent = cand[0] if cand else None
            elif agents and w in agents and jagent not in agents[w]:
                continue
            lbody = {"runner": runner, "machine": machine, "until": until}
            if chosen_agent and chosen_agent != "auto":
                lbody["agent"] = chosen_agent
            ev = self.store.record(Event("job.leased", lbody,
                                         source=f"runner:{machine}", job=j["id"], ts=now,
                                         key=f"{j['id']}:a{j['attempt']}:leased:{runner}"))
            if ev.rejected:
                continue
            got = self.store.get_job(j["id"])
            if got["lease_owner"] != runner or got["state"] != "leased":
                continue
            if not is_talk:
                free[w] -= 1
            out.append({**got, "token": self._mint(got, runner, machine, now)})
        return out

    def heartbeat(self, *, runner: str, machine: str, jobs: list, now: str,
                  capabilities: dict | None = None) -> None:
        until = ids.add_seconds(now, self.lease_s)
        if isinstance(capabilities, dict):
            self.store.kv_set(f"api:caps:{machine}", json.dumps({**capabilities, "machine": machine, "ts": now}, sort_keys=True))
        for jid in jobs:
            j = self.store.get_job(jid)
            if j and j["state"] in JOB_HOLDS_LEASE and j["lease_owner"] == runner:
                self.store.record(Event("job.leased", {"runner": runner, "machine": machine, "until": until},
                                        source=f"runner:{machine}", job=jid, ts=now))

    def request_manager(self, *, goal: str, job: str | None, reason: str, key: str, now: str) -> bool:
        from ..engine.core import apply
        done = apply(self.store, [AgentTurn(key=key, agent="manager", goal=goal, reason=reason)], now)
        return bool(done)

    # --- reads -------------------------------------------------------------------

    def get_job(self, jid: str):
        return self.store.get_job(jid)

    def get_goal(self, gid: str):
        return self.store.get_goal(gid)

    def list_jobs(self, state=None) -> list:
        return self.store.list_jobs(state=state)

    def sessions(self, jid: str) -> list:
        return self.store.list_sessions(job=jid, open_only=True)

    def all_sessions(self, jid: str) -> list:
        """Every session of the job, closed ones too (an asleep session is closed)."""
        return self.store.list_sessions(job=jid)

    def inbox(self, jid: str) -> list:
        return self.store.inbox(job=jid, unsent_only=True)

    def questions(self, jid: str | None = None, state=None, *, goal=None) -> list:
        return self.store.list_questions(job=jid, goal=goal, state=state)

    def events(self, *, goal=None, type=None, after=None, all_pages=False) -> list:
        return [e.to_dict() for e in self.store.events(after=int(after or 0), goal=goal, type=type)]

    def effects(self, gid: str) -> list:
        return self.store.list_effects(goal=gid)

    def paused_scopes(self) -> list:
        return [k[len("fold:paused:"):] for k in self.store.kv_keys("fold:paused:")]

    # --- pack store (local, when state_dir is set) ------------------------------

    def pack_store_list(self, pack: str) -> list:
        return self._pack_store.list_namespaces(pack) if self._pack_store else []

    def pack_store_manifest(self, pack: str, ns: str) -> dict | None:
        return self._pack_store.manifest(pack, ns) if self._pack_store else None

    def pack_store_get(self, pack: str, ns: str, name: str) -> tuple[bytes, dict] | None:
        if not self._pack_store:
            return None
        hit = self._pack_store.get_file(pack, ns, name)
        if hit is None:
            return None
        path, meta = hit
        with open(path, "rb") as f:
            return f.read(), meta

    def pack_store_put(self, pack: str, ns: str, name: str, data: bytes, *,
                       mtime: float | None = None, by: str | None = None,
                       expected_sha256: str | None = None) -> dict | None:
        if not self._pack_store:
            return None
        return self._pack_store.put_file(pack, ns, name, body=data, length=len(data),
                                         mtime=mtime, by=by, expected_sha256=expected_sha256)


class ApiClient:
    """`fail_since` is the time of the first failed call in a row with no answer from the core
    (no connection, or a 5xx from it or the tailnet proxy); None once the core answers again."""

    def __init__(self, base_url: str = "http://127.0.0.1:7624", *, timeout: float = 15,
                 opener=urllib.request.urlopen, clock=ids.utc_now):
        self.base = base_url.rstrip("/")
        self.timeout = timeout
        self._open = opener
        self._clock = clock
        self.fail_since: str | None = None

    def _answered(self, ok: bool) -> None:
        if ok:
            self.fail_since = None
        elif self.fail_since is None:
            self.fail_since = self._clock()

    def _req(self, method: str, path: str, body=None, query: dict | None = None):
        url = self.base + path
        if query:
            q = {k: v for k, v in query.items() if v is not None}
            if q:
                url += "?" + urllib.parse.urlencode(q)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={"Content-Type": "application/json"} if data else {})
        try:
            with self._open(req, timeout=self.timeout) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            self._answered(e.code < 500)
            try:
                detail = e.read()[:300].decode(errors="replace")
            finally:
                e.close()
            if e.code == 404 and method == "GET":
                return None
            raise ClientError(f"{method} {path}: {e.code} {detail}", e.code) from None
        except (urllib.error.URLError, OSError) as e:
            self._answered(False)
            raise ClientError(f"{method} {path}: {e}") from None
        self._answered(True)
        return json.loads(raw) if raw else {}

    @staticmethod
    def _unwrap(resp, name):
        if isinstance(resp, dict) and isinstance(resp.get(name), (dict, list)):
            return resp[name]
        return resp

    def append(self, event: dict) -> dict:
        """The stored event. A refused event (409) comes back like the store gives it: with
        `body._rejected` set, not as an error."""
        try:
            return self._unwrap(self._req("POST", "/v1/events", event), "event")
        except ClientError as e:
            if e.code != 409:
                raise
            return {**event, "body": {**(event.get("body") or {}), "_rejected": str(e)}}

    def lease(self, *, runner, machine, workers, capacity, reclaim, now, talk: bool = False,
              agents=None, capabilities=None) -> list:
        body = {"runner": runner, "machine": machine, "workers": list(workers),
                "capacity": dict(capacity), "reclaim": list(reclaim)}
        if talk:
            body["talk"] = True
        if agents:
            body["agents"] = {w: list(a) for w, a in agents.items()}
        if isinstance(capabilities, dict):
            body["capabilities"] = capabilities
        resp = self._req("POST", "/v1/runner/lease", body)
        jobs = self._unwrap(resp, "jobs")
        return jobs if isinstance(jobs, list) else []

    def heartbeat(self, *, runner, machine, jobs, now, capabilities=None) -> dict | None:
        body = {"runner": runner, "machine": machine, "jobs": list(jobs)}
        if isinstance(capabilities, dict):
            body["capabilities"] = capabilities
        resp = self._req("POST", "/v1/runner/heartbeat", body)
        return resp if isinstance(resp, dict) else None

    def request_manager(self, *, goal, job, reason, key, now) -> bool:
        self._req("POST", "/v1/runner/manager", {"goal": goal, "job": job, "reason": reason,
                                                 "key": key})
        return True

    def _job_detail(self, jid: str) -> dict:
        resp = self._req("GET", f"/v1/jobs/{urllib.parse.quote(jid)}")
        return resp if isinstance(resp, dict) else {}

    def get_job(self, jid: str):
        d = self._job_detail(jid)
        job = self._unwrap(d, "job")
        return job if isinstance(job, dict) and job.get("id") else None

    def get_goal(self, gid: str):
        resp = self._req("GET", f"/v1/goals/{urllib.parse.quote(gid)}")
        g = self._unwrap(resp, "goal") if resp else None
        return g if isinstance(g, dict) and g.get("id") else None

    def list_jobs(self, state=None) -> list:
        jobs = self._unwrap(self._req("GET", "/v1/jobs", query={"state": state}), "jobs")
        return jobs if isinstance(jobs, list) else []

    def sessions(self, jid: str) -> list:
        d = self._job_detail(jid)
        rows = d.get("sessions")
        if rows is None and isinstance(d.get("session"), dict):
            rows = [d["session"]]
        return [s for s in rows or [] if isinstance(s, dict) and not s.get("closed")]

    def all_sessions(self, jid: str) -> list:
        """Every session of the job, closed ones too (an asleep session is closed)."""
        d = self._job_detail(jid)
        rows = d.get("sessions")
        if rows is None and isinstance(d.get("session"), dict):
            rows = [d["session"]]
        return [s for s in rows or [] if isinstance(s, dict)]

    def inbox(self, jid: str) -> list:
        return [i for i in self._job_detail(jid).get("inbox") or [] if not i.get("sent")]

    def questions(self, jid: str | None = None, state=None, *, goal=None) -> list:
        if goal is not None:
            response = self._req("GET", "/v1/questions", query={"goal": goal, "job": jid, "state": state})
            rows = response.get("questions") or []
        else:
            rows = self._job_detail(jid).get("questions") or []
        return [q for q in rows if isinstance(q, dict) and (state is None or q.get("state") == state)]

    def paused_scopes(self) -> list:
        h = self._req("GET", "/v1/health")
        p = h.get("paused") if isinstance(h, dict) else None
        return [x for x in p or [] if isinstance(x, str)]

    def effects(self, gid: str) -> list:
        resp = self._req("GET", f"/v1/goals/{urllib.parse.quote(gid)}")
        rows = resp.get("effects") if isinstance(resp, dict) else None
        return [e for e in rows or [] if isinstance(e, dict)]

    def events(self, *, goal=None, type=None, after=None, all_pages=False) -> list:
        q = {"goal": goal, "type": type}
        if after:
            q["after"] = int(after)
        if all_pages:
            q["limit"] = 200
        events = []
        while True:
            rows = self._unwrap(self._req("GET", "/v1/events", query=q), "events")
            if not isinstance(rows, list):
                return events
            events.extend(rows)
            if not all_pages or len(rows) < q["limit"]:
                return events
            q["after"] = rows[-1]["seq"]

    # --- pack store (HTTP) ------------------------------------------------------

    def pack_store_list(self, pack: str) -> list:
        resp = self._req("GET", f"/v1/packs/{urllib.parse.quote(pack)}/store")
        rows = (resp or {}).get("namespaces") if isinstance(resp, dict) else None
        return rows if isinstance(rows, list) else []

    def pack_store_manifest(self, pack: str, ns: str) -> dict | None:
        resp = self._req("GET", f"/v1/packs/{urllib.parse.quote(pack)}/store/{urllib.parse.quote(ns)}")
        return resp if isinstance(resp, dict) else None

    def pack_store_get(self, pack: str, ns: str, name: str) -> tuple[bytes, dict] | None:
        path = f"/v1/packs/{urllib.parse.quote(pack)}/store/{urllib.parse.quote(ns)}/files/{urllib.parse.quote(name)}"
        req = urllib.request.Request(self.base + path, method="GET")
        try:
            with self._open(req, timeout=self.timeout) as r:
                data = r.read()
                meta = {}
                if r.headers.get("X-Roci-Sha256"):
                    meta["sha256"] = r.headers.get("X-Roci-Sha256")
                if r.headers.get("X-Roci-Mtime"):
                    try:
                        meta["mtime"] = float(r.headers.get("X-Roci-Mtime"))
                    except ValueError:
                        pass
                self._answered(True)
                return data, meta
        except urllib.error.HTTPError as e:
            self._answered(e.code < 500)
            try:
                detail = e.read()[:300].decode(errors="replace")
            finally:
                e.close()
            if e.code == 404:
                return None
            raise ClientError(f"GET {path}: {e.code} {detail}", e.code) from None
        except (urllib.error.URLError, OSError) as e:
            self._answered(False)
            raise ClientError(f"GET {path}: {e}") from None

    def pack_store_put(self, pack: str, ns: str, name: str, data: bytes, *,
                       mtime: float | None = None, by: str | None = None,
                       expected_sha256: str | None = None) -> dict:
        path = f"/v1/packs/{urllib.parse.quote(pack)}/store/{urllib.parse.quote(ns)}/files/{urllib.parse.quote(name)}"
        headers = {"Content-Type": "application/octet-stream", "Content-Length": str(len(data))}
        if mtime is not None:
            headers["X-Roci-Mtime"] = str(mtime)
        if by:
            headers["X-Roci-By"] = str(by)
        if expected_sha256 is not None:
            headers["X-Roci-Expected-Sha256"] = str(expected_sha256)
        req = urllib.request.Request(self.base + path, data=data, method="PUT", headers=headers)
        try:
            with self._open(req, timeout=self.timeout) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            self._answered(e.code < 500)
            try:
                detail = e.read()[:300].decode(errors="replace")
            finally:
                e.close()
            raise ClientError(f"PUT {path}: {e.code} {detail}", e.code) from None
        except (urllib.error.URLError, OSError) as e:
            self._answered(False)
            raise ClientError(f"PUT {path}: {e}") from None
        self._answered(True)
        return json.loads(raw) if raw else {}
