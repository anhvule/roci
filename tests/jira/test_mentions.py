"""Jira mentions: the trigger against a fake Jira, the goal it starts, and what the reader may do."""

import json
import unittest

from roci.engine.core import Core
from roci.engine.sim import format_results, run_pack_tests
from roci.packs import load_class
from roci.runner.naming import agent_argv
from roci.runner.native import render_text
from roci.runtime.on_event import OnEvent

from ..runtime._util import CORE_PACK
from .test_jira_pack import CONF, PACK, SITE, FakeJira, JiraCase, Reply

ME = "acc-owner"


def comment(cid, *nodes, author="acc-sam", created="2026-01-01T00:05:00.000+0000"):
    return {"id": cid, "created": created, "author": {"accountId": author, "displayName": "Sam"},
            "body": {"type": "doc", "version": 1, "content": [{"type": "paragraph", "content": list(nodes)}]}}


def at(account=ME, name="@Owner"):
    return {"type": "mention", "attrs": {"id": account, "text": name}}


def text(t):
    return {"type": "text", "text": t}


class FakeSite(FakeJira):
    """Also answers `myself`, `search/jql` (two issues a page) and an issue's comments."""

    def __init__(self):
        super().__init__()
        self.updated, self.comments = {}, {}

    def __call__(self, req, timeout):
        path = req.full_url.split("/rest/api/3/", 1)[1]
        if path == "issue/bulkfetch" or self.replies:
            return super().__call__(req, timeout)
        body = json.loads(req.data) if req.data else None
        self.calls.append((path, body, req.get_method()))
        if path == "myself":
            return Reply(200, {"accountId": ME})
        if path == "search/jql":
            n = int(body.get("nextPageToken") or 0)
            rows = [{"key": k, "fields": {"summary": f"Title {k}", "updated": u}} for k, u in self.updated.items()]
            more = {"nextPageToken": str(n + 2)} if n + 2 < len(rows) else {}
            return Reply(200, {"issues": rows[n:n + 2], **more})
        return Reply(200, {"comments": self.comments.get(path.split("/")[1], [])})

    def paths(self):
        return [c[0].split("?")[0] for c in self.calls]


class MentionCase(JiraCase):
    conf = CONF + "mentions = true\n"

    def setUp(self):
        super().setUp()
        self.site = FakeSite()
        self.triggers.ctx._opener = self.site
        [self.slot] = [s for s in self.triggers.slots if s.name == "jira-mentions"]
        self.minute = 0

    def look(self, minutes=2):
        """One poll, `minutes` later. Returns the new mention bodies."""
        self.minute += minutes
        self.clock.now = f"2026-01-01T00:{self.minute:02d}:00Z"
        after = self.store.last_seq()
        self.triggers.poll(self.slot)
        return [e.body for e in self.store.events(after=after, type="jira.mention")]

    def error(self):
        return self.store.cursor_get(self.slot.cursor)["last_error"] or ""

    def say(self, key, *comments, updated="u1"):
        self.site.updated[key] = updated
        self.site.comments[key] = list(comments)


class MentionTriggerTest(MentionCase):
    def test_a_new_mention_is_one_event(self):
        self.assertEqual(self.look(0), [])
        self.say("ABC-7", comment("10", at(), text(" is this in"), {"type": "hardBreak"}, text("the next release?")),
                 comment("11", text("no mention, Owner")), comment("12", at("acc-kim", "@Kim")))
        [body] = self.look(6)
        self.assertEqual(body, {
            "ticket": "ABC-7", "url": f"{SITE}/browse/ABC-7?focusedCommentId=10", "comment": "10",
            "title": "Title ABC-7", "author": "Sam", "text_excerpt": "@Owner is this in\nthe next release?"})
        self.assertEqual(self.look(), [])
        self.assertEqual(self.error(), "")

    def test_a_mention_inside_a_list_is_found(self):
        self.look(0)
        c = comment("10")
        c["body"]["content"] = [{"type": "bulletList", "content": [{"type": "listItem", "content": [
            {"type": "paragraph", "content": [text("ask "), at()]}]}]}]
        self.say("ABC-7", c)
        self.assertEqual(self.look(6)[0]["text_excerpt"], "ask @Owner")

    def test_old_mentions_and_my_own_comments_start_nothing(self):
        self.look(5)
        self.say("ABC-7", comment("9", at(), created="2026-01-01T00:04:59.000+0000"), comment("10", at(), author=ME))
        self.assertEqual(self.look(), [])
        self.assertEqual(self.error(), "")

    def test_a_mention_added_by_a_later_edit_is_found(self):
        self.look(0)
        self.say("ABC-7", comment("10", text("hm")))
        self.assertEqual(self.look(6), [])
        self.say("ABC-7", comment("10", text("hm "), at()), updated="u2")
        self.assertEqual(len(self.look()), 1)

    def test_comments_are_read_once_per_change_and_every_page_is_read(self):
        self.look(0)
        for n in range(1, 6):
            self.say(f"ABC-{n}", comment(str(n), at()))
        self.assertEqual(len(self.look(6)), 5)
        self.assertEqual(self.site.paths().count("search/jql"), 1 + 3)
        before = len(self.site.calls)
        self.look()
        self.assertEqual(set(self.site.paths()[before:]), {"search/jql"})
        self.assertEqual(self.site.paths().count("myself"), 1)

    def test_the_search_covers_the_time_since_the_last_good_poll(self):
        self.look(0)
        self.site.replies = [(503, {}), (503, {})]
        self.look(10)
        self.look(10)
        self.assertIn("503", self.error())
        self.look(10)
        self.assertEqual(self.site.calls[-1][1]["jql"], "updated >= -40m ORDER BY updated ASC")

    def test_switched_off_it_calls_nothing_and_forgets(self):
        self.look(0)
        self.triggers.ctx.config.raw["pack"]["jira"]["mentions"] = False
        n = len(self.site.calls)
        self.assertEqual(self.look(), [])
        self.assertEqual(len(self.site.calls), n)
        self.assertEqual(self.store.cursor_get(self.slot.cursor)["value"], "")

    def test_off_by_default(self):
        self.assertIs(self.reg.pack("jira").raw["config"]["mentions"], False)

    def test_too_many_changes_is_an_error_not_a_gap(self):
        self.look(0)
        for n in range(1, 50):
            self.say(f"ABC-{n}")
        self.look()
        self.assertIn("set `projects`", self.error())


class BotTokenTest(MentionCase):
    conf = CONF + 'mentions = true\nmention_of = "acc-boss"\nprojects = ["ABC", "XYZ"]\n'

    def test_mention_of_and_projects(self):
        self.look(0)
        self.say("ABC-7", comment("10", at()), comment("11", at("acc-boss", "@Boss")))
        self.assertEqual([b["comment"] for b in self.look(6)], ["11"])
        self.assertIn('AND project in ("ABC", "XYZ")', self.site.calls[-2][1]["jql"])


class MentionGoalTest(MentionCase):
    def test_a_mention_becomes_a_read_job_and_the_goal_gets_the_issue_facts(self):
        from .test_jira_pack import issue
        core = Core(self.store, self.reg)
        on_event = OnEvent(self.store, self.reg, rules=lambda: ["be brief"], clock=self.clock)
        on_event.run(self.clock())
        self.goal(ticket="ABC-7")           # a build goal on the same issue does not hold it back
        self.look(0)
        self.say("ABC-7", comment("10", at(), text(" when?")))
        self.look(6)
        on_event.run(self.clock())
        core.step(self.clock())
        [g] = [g for g in self.store.active_goals() if g["kind"] == "jira-mention"]
        self.assertEqual((g["title"], g["links"]["ticket"]), ("Sam mentioned you in ABC-7", "ABC-7"))
        [job] = self.store.list_jobs(goal=g["id"])
        self.assertEqual(job["worker"], "jira-reader")
        kickoff = render_text(self.reg.worker("jira-reader").kickoff, job, g)
        for part in ("Sam mentioned the owner", "<comment>\n@Owner when?\n</comment>", "be brief", "ABC-7"):
            self.assertIn(part, kickoff)
        self.site.issues["ABC-7"] = issue("ABC-7", "In Progress", "indeterminate")
        self.triggers.poll(self.triggers.slots[0])
        self.assertEqual(self.store.get_goal(g["id"])["facts"]["ticket"]["state"], "In Progress")


class ReaderTest(unittest.TestCase):
    def setUp(self):
        from roci.packs import load_packs
        self.reg = load_packs([CORE_PACK, PACK])

    def test_simulator_tests(self):
        res = run_pack_tests(PACK, extra_packs=[CORE_PACK])
        self.assertEqual(len(res), 4)
        self.assertTrue(all(r.ok for r in res), format_results(res))

    def test_the_reader_can_read_jira_and_nothing_else(self):
        w = self.reg.worker("jira-reader")
        argv = agent_argv(self.reg.agents["claude"], w.args, headless=True)
        flags = dict(a.split("=", 1) for a in argv if a.startswith("--") and "=" in a)
        self.assertEqual(set(flags["--allowedTools"].split(",")), {
            "Bash(roci result:*)", "mcp__atlassian__getAccessibleAtlassianResources",
            "mcp__atlassian__getJiraIssue", "mcp__atlassian__searchJiraIssuesUsingJql"})
        servers = json.loads(flags["--mcp-config"])["mcpServers"]
        self.assertEqual({k: v["type"] for k, v in servers.items()}, {"atlassian": "http"})
        self.assertTrue(servers["atlassian"]["url"].startswith("https://mcp.atlassian.com/"))
        self.assertIn("--strict-mcp-config", argv)
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "dontAsk")

    def test_the_reply_waits_for_a_tap(self):
        self.assertEqual(self.reg.effect_def("jira.comment")["policy"], "tap")
        self.assertEqual(self.reg.workflow_for_kind("jira-mention").steps["reply"].effect, "jira.comment")

    def test_the_mention_class_loads(self):
        self.assertEqual(load_class(self.reg.pack("jira"), "adapters.jira.JiraMentions").name, "jira-mentions")


if __name__ == "__main__":
    unittest.main()
