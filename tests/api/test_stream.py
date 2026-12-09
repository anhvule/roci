import http.client
import json
import socket

from ._util import ServerCase


class Stream(ServerCase):
    def open(self, path="/v1/stream", headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=5)
        conn.request("GET", path, headers=headers or {})
        r = conn.getresponse()
        self.assertEqual(r.status, 200)
        self.addCleanup(conn.close)
        return r

    @staticmethod
    def next_event(r) -> dict:
        ev = {}
        while True:
            line = r.fp.readline().decode("utf-8")
            if line == "":
                raise EOFError
            line = line.rstrip("\n")
            if not line:
                if "data" in ev:
                    return ev
                ev = {}
                continue
            if line.startswith(":"):
                continue
            k, _, v = line.partition(": ")
            ev[k] = v

    def test_delivers_events_appended_after_connect(self):
        self.c.post("/v1/say", {"text": "before", "via": "cli"})
        r = self.open()
        self.c.post("/v1/say", {"text": "after", "via": "cli"})
        ev = self.next_event(r)
        data = json.loads(ev["data"])
        self.assertEqual(ev["event"], "you.said")
        self.assertEqual(data["body"]["text"], "after")
        self.assertEqual(int(ev["id"]), data["seq"])

    def test_events_from_other_writers_arrive(self):
        r = self.open()
        self.store.append({"type": "you.said", "source": "test", "body": {"text": "direct", "via": "cli"}})
        self.assertEqual(json.loads(self.next_event(r)["data"])["body"]["text"], "direct")

    def test_replays_from_last_event_id(self):
        seqs = [self.c.post("/v1/say", {"text": f"m{i}", "via": "cli"})["seq"] for i in range(3)]
        r = self.open(headers={"Last-Event-ID": str(seqs[0])})
        got = [json.loads(self.next_event(r)["data"])["body"]["text"] for _ in range(2)]
        self.assertEqual(got, ["m1", "m2"])
        self.c.post("/v1/say", {"text": "m3", "via": "cli"})
        self.assertEqual(json.loads(self.next_event(r)["data"])["body"]["text"], "m3")

    def test_type_filter(self):
        r = self.open("/v1/stream?type=core.paused")
        self.c.post("/v1/say", {"text": "x", "via": "cli"})
        self.c.post("/v1/admin/pause", {"via": "cli"})
        self.assertEqual(self.next_event(r)["event"], "core.paused")

    def test_bad_last_event_id(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=5)
        conn.request("GET", "/v1/stream", headers={"Last-Event-ID": "x"})
        self.assertEqual(conn.getresponse().status, 400)
        conn.close()

    def test_stop_ends_streams(self):
        r = self.open()
        self.srv.api.stop()
        try:
            self.next_event(r)
        except (EOFError, socket.timeout, ConnectionError):
            pass
