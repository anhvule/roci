"""The built-in Jira pack against a fake Jira: real store, trigger runner and effect worker, no network."""

import base64
import io
import json
import os
import socket
import unittest
import urllib.error

from roci.model import Event
from roci.packs import load_packs
from roci.runtime.ctx import Ctx
from roci.runtime.effects import EffectWorker
from roci.runtime.triggers import TriggerRunner
from roci.store import Store

from ..runtime._util import CORE, CORE_PACK, Clock, config

PACK = os.path.join(CORE, "packs", "jira")
SITE = "https://acme.atlassian.net"
TOKEN = "jira-token-value"
CONF = f'[effects]\nlive = ["jira.create", "jira.comment"]\n[pack.jira]\nsite = "{SITE}/"\nemail = "bot@example.test"\n'


def issue(key, state="To Do", cat="new", **fields):
    return {"key": key, "fields": {
        "summary": f"Title {key}", "status": {"name": state, "statusCategory": {"key": cat}},
        "resolution": None, "assignee": None, "project": {"key": key.split("-")[0]}, "issuelinks": [],
        "updated": "2026-01-01T00:00:00.000+0000", **fields}}


def blocked_by(key, state="To Do", cat="new", wording="is blocked by"):
    return {"type": {"name": "Blocks", "inward": wording, "outward": "blocks"},
            "inwardIssue": {"key": key, "fields": {"status": {"name": state, "statusCategory": {"key": cat}}}}}


class Reply:
    def __init__(self, status, body):
        self.status, self.headers, self._body = status, {}, json.dumps(body).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class FakeJira:
    """Answers bulkfetch from `issues`; `replies` (status + body, or an exception) go first."""

    def __init__(self):
        self.issues, self.moved, self.replies, self.calls = {}, {}, [], []

    def __call__(self, req, timeout):
        body = json.loads(req.data)
        self.calls.append((req.full_url, body, dict(req.header_items())))
        if self.replies:
            r = self.replies.pop(0)
            if isinstance(r, Exception):
                raise r
            status, data = r
            if status >= 400:
                raise urllib.error.HTTPError(req.full_url, status, "x", {}, io.BytesIO(json.dumps(data).encode()))
            return Reply(status, data)
        keys = [self.moved.get(k, k) for k in body["issueIdsOrKeys"]]
        return Reply(200, {"issues": [self.issues[k] for k in keys if k in self.issues], "issueErrors": []})


class JiraCase(unittest.TestCase):
    conf = CONF

    def setUp(self):
        self.jira, self.clock, self.store = FakeJira(), Clock(), Store.open(":memory:")
        self.addCleanup(self.store.close)
        self.reg = load_packs([CORE_PACK, PACK], import_adapters=True)
        self.secrets = {"roci-jira": TOKEN}
        cfg = config(self.conf)
        ctx = Ctx(cfg, self.store, clock=self.clock, opener=self.jira, secret_fn=self.secrets.get)
        self.triggers = TriggerRunner(self.store, self.reg, ctx, clock=self.clock)
        self.effects = EffectWorker(self.store, self.reg, cfg, ctx, clock=self.clock)

    def goal(self, **links):
        return self.store.record(Event("goal.created", {"kind": "k", "workflow": "w", "step": "a", "links": links})).goal

    def poll(self):
        """One poll that must not fail. Returns the bodies of the new events."""
        after = self.store.last_seq()
        self.triggers.poll(self.triggers.slots[0])
        self.assertEqual(self.cursor()["last_error"] or "", "")
        return [e.body for e in self.store.events(after=after, type="jira.issue.changed")]

    def cursor(self):
        return self.store.cursor_get("trigger:jira:jira")

    def facts(self, gid, link="ticket"):
        return self.store.get_goal(gid)["facts"].get(link)

    def effect(self, kind, payload):
        eid = self.store.record(Event("effect.requested", {"kind": kind, "payload": payload, "policy": "auto"},
                                      goal=self.goal())).body["effect"]
        self.effects.process()
        return self.store.get_effect(eid)

    def last_failure(self):
        return self.store.events(type="effect.failed")[-1].body


class TriggerTest(JiraCase):
    def test_no_linked_issue_makes_no_call(self):
        self.goal(pr="https://github.com/o/r/pull/1", ticket="abc-1", other="G-12")
        self.assertEqual(self.poll(), [])
        self.assertEqual(self.jira.calls, [])

    def test_first_poll_fills_the_facts_by_key_and_by_url(self):
        self.jira.issues["ABC-1"] = issue("ABC-1", "In Review", "indeterminate",
                                          assignee={"displayName": "Sam"}, issuelinks=[blocked_by("ABC-9")])
        a, b = self.goal(ticket="ABC-1"), self.goal(issue=f"{SITE}/browse/ABC-1")
        [body] = self.poll()
        self.assertEqual({k: v for k, v in body.items() if k != "_goals"}, {
            "ticket": "ABC-1", "url": f"{SITE}/browse/ABC-1", "title": "Title ABC-1", "state": "In Review",
            "state_type": "started", "team": "ABC", "assignee": "Sam", "blocked_by": ["ABC-9"],
            "blockers": [{"ticket": "ABC-9", "state": "To Do", "state_type": "unstarted"}]})
        self.assertEqual(self.facts(a)["state"], "In Review")
        self.assertEqual(self.facts(b, "issue")["title"], "Title ABC-1")
        url, sent, headers = self.jira.calls[0]
        self.assertEqual(url, f"{SITE}/rest/api/3/issue/bulkfetch")
        self.assertEqual(sent["issueIdsOrKeys"], ["ABC-1"])
        self.assertEqual(headers["Authorization"],
                         "Basic " + base64.b64encode(f"bot@example.test:{TOKEN}".encode()).decode())

    def test_only_a_visible_change_sends_an_event(self):
        g = self.goal(ticket="ABC-1")
        self.jira.issues["ABC-1"] = issue("ABC-1", issuelinks=[blocked_by("ABC-9")])
        self.assertEqual(len(self.poll()), 1)
        self.jira.issues["ABC-1"]["fields"]["updated"] = "2026-01-02T00:00:00.000+0000"      # a comment
        self.assertEqual(self.poll(), [])
        self.jira.issues["ABC-1"] = issue("ABC-1", "Done", "done")
        [body] = self.poll()
        self.assertEqual((body["was"], body["state"], body["state_type"]), ("To Do", "Done", "completed"))
        self.assertEqual(self.facts(g)["blocked_by"], [])                                    # cleared, not kept

    def test_going_back_to_an_old_state_is_a_new_event(self):
        g = self.goal(ticket="ABC-1")
        for cat, name in (("new", "To Do"), ("done", "Done"), ("new", "To Do"), ("done", "Done")):
            self.jira.issues["ABC-1"] = issue("ABC-1", name, cat)       # `updated` stays the same
            self.assertEqual(len(self.poll()), 1, name)
            self.assertEqual(self.facts(g)["state"], name)

    def test_a_blocker_that_finishes_is_a_change(self):
        g = self.goal(ticket="ABC-1")
        self.jira.issues["ABC-1"] = issue("ABC-1", issuelinks=[blocked_by("ABC-9")])
        self.poll()
        self.jira.issues["ABC-1"] = issue("ABC-1", issuelinks=[blocked_by("ABC-9", "Done", "done")])
        [body] = self.poll()
        self.assertNotIn("was", body)
        self.assertEqual(self.facts(g)["blockers"][0]["state_type"], "completed")

    def test_link_direction_and_wording(self):
        blocks = {"type": {"inward": "is blocked by", "outward": "blocks"}, "outwardIssue": {"key": "ABC-8"}}
        self.goal(ticket="ABC-1")
        self.jira.issues["ABC-1"] = issue("ABC-1", issuelinks=[blocks, blocked_by("ABC-7", wording="relates to")])
        self.assertEqual(self.poll()[0]["blocked_by"], [])

    def test_done_without_the_work_is_canceled(self):
        self.goal(ticket="ABC-1")
        self.jira.issues["ABC-1"] = issue("ABC-1", "Done", "done", resolution={"name": "Won't Do"})
        self.assertEqual(self.poll()[0]["state_type"], "canceled")

    def test_a_goal_that_links_a_known_issue_later_gets_facts_once(self):
        self.jira.issues["ABC-1"] = issue("ABC-1")
        first = self.goal(ticket="ABC-1")
        self.poll()
        second = self.goal(ticket="ABC-1")
        self.assertEqual(len(self.poll()), 1)
        self.assertEqual(self.facts(second)["state"], "To Do")
        self.assertEqual(self.poll(), [])
        # and when nobody watched the issue in between
        for g in (first, second):
            self.store.append(Event("goal.state", {"state": "done"}, goal=g))
        self.poll()
        third = self.goal(ticket="ABC-1")
        self.poll()
        self.assertEqual(self.facts(third)["state"], "To Do")

    def test_a_lost_cursor_repeats_nothing(self):
        self.goal(ticket="ABC-1")
        self.jira.issues["ABC-1"] = issue("ABC-1")
        self.poll()
        self.store.cursor_set("trigger:jira:jira", "")
        self.assertEqual(self.cursor()["value"], "")
        self.assertEqual(self.poll(), [])

    def test_unknown_issue_is_skipped_and_a_hidden_one_is_compared_on_return(self):
        self.goal(ticket="ABC-1", other="ABC-404")
        self.jira.issues["ABC-1"] = issue("ABC-1")
        self.assertEqual([b["ticket"] for b in self.poll()], ["ABC-1"])
        hidden = self.jira.issues.pop("ABC-1")
        late = self.goal(ticket="ABC-1")
        self.assertEqual(self.poll(), [])
        self.jira.issues["ABC-1"] = hidden
        self.assertEqual(len(self.poll()), 1)
        self.assertEqual(self.facts(late)["state"], "To Do")

    def test_a_moved_issue_still_reaches_the_goal_with_the_old_key(self):
        g = self.goal(ticket="ABC-1", other="ABC-2")
        self.jira.moved["ABC-1"] = "XYZ-5"
        self.jira.issues.update({"XYZ-5": issue("XYZ-5"), "ABC-2": issue("ABC-2")})
        self.assertEqual(len(self.poll()), 2)
        self.assertEqual((self.facts(g)["ticket"], self.facts(g)["title"]), ("ABC-1", "Title XYZ-5"))

    def test_more_than_100_issues_take_more_calls(self):
        for n in range(1, 102):
            self.goal(ticket=f"ABC-{n}")
            self.jira.issues[f"ABC-{n}"] = issue(f"ABC-{n}")
        self.assertEqual(len(self.poll()), 101)
        self.assertEqual([len(c[1]["issueIdsOrKeys"]) for c in self.jira.calls], [100, 1])

    def test_a_refused_call_is_a_failure_that_keeps_the_cursor_and_hides_the_token(self):
        self.goal(ticket="ABC-1")
        self.jira.issues["ABC-1"] = issue("ABC-1")
        self.poll()
        before = self.cursor()["value"]
        self.jira.replies = [(401, {"errorMessages": [f"bad {TOKEN}"]})]
        self.triggers.poll(self.triggers.slots[0])
        row = self.cursor()
        self.assertEqual((row["fails"], row["value"]), (1, before))
        self.assertIn("Jira answered 401", row["last_error"])
        self.assertNotIn(TOKEN, row["last_error"])

    def test_a_missing_token_says_which_item(self):
        self.goal(ticket="ABC-1")
        self.secrets.clear()
        self.triggers.poll(self.triggers.slots[0])
        self.assertIn("'roci-jira'", self.cursor()["last_error"])


class ProjectsTest(JiraCase):
    conf = CONF + 'projects = ["ABC"]\napi = "https://api.atlassian.com/ex/jira/cloud-1"\n'

    def test_projects_limit_what_is_asked_and_api_replaces_only_the_base(self):
        self.goal(ticket="ABC-1", other="XYZ-1")
        self.jira.issues["ABC-1"] = issue("ABC-1")
        [body] = self.poll()
        self.assertEqual(body["url"], f"{SITE}/browse/ABC-1")
        self.assertEqual(self.jira.calls[0][0], "https://api.atlassian.com/ex/jira/cloud-1/rest/api/3/issue/bulkfetch")
        self.assertEqual(self.jira.calls[0][1]["issueIdsOrKeys"], ["ABC-1"])


class NotSetUpTest(JiraCase):
    conf = '[pack.jira]\nsite = "http://acme.atlassian.net"\n'

    def test_a_plain_http_site_is_refused_before_any_call(self):
        self.goal(ticket="ABC-1")
        self.triggers.poll(self.triggers.slots[0])
        self.assertIn("site", self.cursor()["last_error"])
        self.assertEqual(self.jira.calls, [])

    def test_effects_are_dry_runs_until_live(self):
        e = self.effect("jira.create", {"project": "ABC", "title": "T"})
        self.assertEqual((e["state"], e["result"]["dry_run"]), ("sent", True))
        self.assertEqual(self.jira.calls, [])


class EffectTest(JiraCase):
    TWO = {"tickets": [{"ref": "T1", "team": "ABC", "title": "First", "description": "Line 1\nLine 2\n\nNext",
                        "labels": ["roci"], "parent": "ABC-1"},
                       {"ref": "T2", "project": "XYZ", "title": "Second", "type": "Bug"}]}

    def test_both_effects_wait_for_a_tap_by_default(self):
        self.assertEqual({self.reg.effect_def(k)["policy"] for k in ("jira.create", "jira.comment")}, {"tap"})

    def test_create(self):
        self.jira.replies = [(201, {"id": "1", "key": "ABC-8"}), (201, {"id": "2", "key": "XYZ-3"})]
        e = self.effect("jira.create", self.TWO)
        self.assertEqual(e["result"]["result"], {"created": [
            {"ref": "T1", "ticket": "ABC-8", "url": f"{SITE}/browse/ABC-8"},
            {"ref": "T2", "ticket": "XYZ-3", "url": f"{SITE}/browse/XYZ-3"}]})
        url, body, _ = self.jira.calls[0]
        self.assertEqual(url, f"{SITE}/rest/api/3/issue")
        text = lambda t: {"type": "text", "text": t}
        self.assertEqual(body["fields"], {
            "project": {"key": "ABC"}, "issuetype": {"name": "Task"}, "summary": "First", "labels": ["roci"],
            "parent": {"key": "ABC-1"}, "description": {"type": "doc", "version": 1, "content": [
                {"type": "paragraph", "content": [text("Line 1"), {"type": "hardBreak"}, text("Line 2")]},
                {"type": "paragraph", "content": [text("Next")]}]}})
        self.assertEqual(self.jira.calls[1][1]["fields"], {
            "project": {"key": "XYZ"}, "issuetype": {"name": "Bug"}, "summary": "Second"})

    def test_a_failure_half_way_names_what_exists_and_is_not_repeated(self):
        for second in ((429, {}), (400, {"errors": {"issuetype": "Specify a valid issue type"}}),
                       urllib.error.URLError(ConnectionRefusedError())):
            with self.subTest(second=second):
                self.jira.replies = [(201, {"key": "ABC-8"}), second]
                self.assertEqual(self.effect("jira.create", self.TWO)["state"], "failed")
                self.assertIn("already created: T1 = ABC-8", self.last_failure()["error"])

    def test_only_errors_from_before_the_write_are_retried(self):
        one = {"project": "ABC", "title": "T"}
        for reply, state in (((429, {}), "pending"), (urllib.error.URLError(socket.gaierror()), "pending"),
                             (TimeoutError(), "failed"), ((503, {}), "failed"), ((400, {}), "failed")):
            with self.subTest(reply=reply):
                self.jira.replies = [reply]
                e = self.effect("jira.create", one)
                self.assertEqual(e["state"], state)
                sure = "check Jira" not in self.last_failure()["error"]
                self.assertEqual(sure, not isinstance(reply, TimeoutError) and reply != (503, {}))
                # a retryable one stays pending; it waits its turn, so the next case is not disturbed

    def test_comment(self):
        self.jira.replies = [(201, {"id": "10"})]
        e = self.effect("jira.comment", {"ticket": "ABC-7", "text": "PR is up"})
        self.assertEqual(e["result"]["result"], {"comment": f"{SITE}/browse/ABC-7?focusedCommentId=10"})
        self.assertEqual(self.jira.calls[0][0], f"{SITE}/rest/api/3/issue/ABC-7/comment")
        self.assertEqual(self.jira.calls[0][1]["body"]["content"][0]["content"][0]["text"], "PR is up")

    def test_a_bad_payload_is_shown_as_broken_and_never_sent(self):
        for kind, payload, word in (
                ("jira.create", {"title": "T"}, "project"), ("jira.create", {"project": "ABC"}, "title"),
                ("jira.create", {"tickets": []}, "at least one"),
                ("jira.create", {"project": "ABC", "title": "T", "parent": "../x"}, "parent"),
                ("jira.create", {"project": "ABC", "title": "T", "labels": ["two words"]}, "labels"),
                ("jira.comment", {"ticket": "ABC-1/../../x", "text": "hi"}, "ticket"),
                ("jira.comment", {"ticket": "ABC-1", "text": " "}, "text")):
            with self.subTest(payload=payload):
                e = self.effect(kind, payload)
                self.assertEqual(e["state"], "failed")
                self.assertIn(word, self.effects.describe(e["id"])["broken"])
        self.assertEqual(self.jira.calls, [])

    def test_describe_shows_every_ticket(self):
        eid = self.store.record(Event("effect.requested", {"kind": "jira.create", "payload": self.TWO, "policy": "tap"},
                                      goal=self.goal())).body["effect"]
        d = self.effects.describe(eid)
        self.assertEqual((d["target"], d["preview"]), ("Jira: 2 tickets", "ABC Task: First\nXYZ Bug: Second"))
        self.assertIn("Line 2", d["draft"])


if __name__ == "__main__":
    unittest.main()
