"""`POST /v1/goals/{id}/terminal`: who gets a window, and what everyone else is told. No window opens here."""

import json
import urllib.error
import urllib.request
from unittest import mock

from roci.config import parse_config
from roci.model import Event

from ._util import ServerCase

SID = "889fde6a-0fc7-43ca-9e43-514fc0a42c98"
ON = '[board]\nopen_terminal = true\n[runner]\nbackends = ["headless", "tmux"]\n'


class TerminalRoute(ServerCase):
    def setUp(self):
        super().setUp()
        self.srv.api.config = parse_config(ON)
        self.opened = []
        for name, value in (("supported", lambda: True),
                            ("open_window", lambda command, path: self.opened.append(command))):
            p = mock.patch("roci.terminal." + name, value)
            p.start()
            self.addCleanup(p.stop)
        self.drive_to_jobs()
        self.gid = self.store.get_job("J-1")["goal"]

    def session(self, backend="headless", machine="test", status="done", finish=True):
        self.store.record(Event("session.started", {
            "job": "J-1", "attempt": 1, "machine": machine, "backend": backend, "terminal_name": "g2-x-j1",
            "agent_host": "claude", "agent_session": SID, "cwd": "/tmp", "status": status}, job="J-1", source="runner:test"))
        if finish:
            self.store.record(Event("job.cancelled", {"reason": "test"}, job="J-1", source="cli"))

    def post(self, **headers):
        req = urllib.request.Request(f"{self.srv.url}/v1/goals/{self.gid}/terminal", b'{"via": "board"}',
                                     {"Content-Type": "application/json", **headers})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.load(e)["error"]["message"]

    def detail(self):
        return self.c.get(f"/v1/goals/{self.gid}")["terminal"]

    def test_a_window_opens_with_the_conversation_and_nothing_is_stored(self):
        self.session()
        before = self.store.last_seq()
        self.assertEqual((self.detail()["how"], self.detail()["opens"]), ("resume", True))
        self.assertEqual(self.post()[0], 200)
        self.assertEqual(self.post(Origin=self.srv.url)[0], 200)
        self.assertEqual(self.opened, [f"cd /tmp && claude --resume {SID}"] * 2)
        after = self.store.last_seq()
        self.assertEqual(after, before)

    def test_only_a_caller_on_this_machine_gets_a_window(self):
        self.session()
        for headers in ({"Host": "mac.example.ts.net"}, {"X-Forwarded-For": "100.64.0.2"},
                        {"Tailscale-User-Login": "x"}, {"Origin": "https://example.invalid"}):
            status, why = self.post(**headers)
            self.assertEqual(status, 409, headers)
            self.assertIn("another device", why)
        self.assertEqual(self.opened, [])

    def test_off_unless_the_config_says_so(self):
        self.session()
        self.srv.api.config = parse_config(ON.replace("true", "false"))
        d = self.detail()
        self.assertEqual((d["opens"], d["command"]), (False, f"cd /tmp && claude --resume {SID}"))
        self.assertIn("open_terminal = true", d["why_not"])
        self.assertEqual(self.post()[0], 409)
        self.assertEqual(self.opened, [])

    def test_a_session_on_another_machine(self):
        self.session(machine="mini")
        self.assertIn("is on mini", self.post()[1])
        self.assertEqual(self.opened, [])

    def test_a_tmux_session_is_looked_for_first(self):
        self.session("tmux", finish=False, status="working")
        with mock.patch("roci.terminal.tmux_has", return_value=True):
            self.assertEqual(self.post()[0], 200)
        self.assertEqual(self.opened, ["tmux -L roci attach-session -t =g2-x-j1"])
        with mock.patch("roci.terminal.tmux_has", return_value=False):
            self.assertEqual(self.post(), (409, "J-1 has no terminal open now."))
        self.assertEqual(len(self.opened), 1)

    def test_a_job_token_opens_nothing(self):
        self.session()
        self.assertEqual(self.post(Authorization="Bearer x")[0], 403)
        self.assertEqual(self.opened, [])
