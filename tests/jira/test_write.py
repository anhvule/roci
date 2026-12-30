"""What the Jira pack writes beside plain creates and comments: an issue changed in place, text with headings,
and a create that is tried again. The same fake Jira as `test_jira_pack.py`; no network."""

import json
import re
import socket
import unittest
import urllib.error

from .test_jira_pack import CONF, SITE, FakeJira, JiraCase, Reply

TICKET = """# 01: Share a basket

**What to build:** a link that `anyone` can open.
See [the design](https://design.example/a), 2 * 3 * 4 and snake_case_name.

- first
  - inside
  - and `**not bold**`
- second

1. one
2. two

## Done when

- [ ] it works
- [x] it is **tested**

```toml
# not a heading
a = 1
```

---

**Blocked by:** None
"""


def markdown(node, depth=0):
    """An Atlassian Document as Markdown: what a tool that reads the issue back shows."""
    kind, inner = node["type"], node.get("content") or []
    if kind == "text":
        t = node["text"]
        for m in node.get("marks") or []:
            t = {"strong": f"**{t}**", "code": f"`{t}`"}.get(m["type"]) or f"[{t}]({m['attrs']['href']})"
        return t
    if kind == "hardBreak":
        return "\n"
    if kind in ("bulletList", "orderedList"):
        start = (node.get("attrs") or {}).get("order", 1)
        rows = []
        for i, item in enumerate(inner):
            head, *rest = item["content"]
            mark = "- " if kind == "bulletList" else f"{start + i}. "
            rows.append("  " * depth + mark + markdown(head))
            rows += [markdown(r, depth + 1) for r in rest]
        return "\n".join(rows)
    text = "".join(markdown(n) for n in inner) if kind != "doc" else "\n\n".join(markdown(n) for n in inner) + "\n"
    if kind == "heading":
        return "#" * node["attrs"]["level"] + " " + text
    if kind == "codeBlock":
        return f"```{(node.get('attrs') or {}).get('language', '')}\n{text}\n```"
    return "---" if kind == "rule" else text


class Jira(FakeJira):
    """Also takes a GET, and answers `replies` in order; `asked` holds the method and path of each call."""

    def __init__(self):
        super().__init__()
        self.asked, self.sent = [], []

    def __call__(self, req, timeout):
        self.asked.append(f"{req.get_method()} {req.full_url.removeprefix(SITE + '/rest/api/3/')}")
        self.sent.append(json.loads(req.data) if req.data else None)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        if r[0] >= 400:
            self.replies.insert(0, r)
            req.data = req.data or b"{}"
            return super().__call__(req, timeout)
        reply = Reply(r[0], r[1])
        if r[1] is None:
            reply._body = b""
        return reply


class WriteCase(JiraCase):
    conf = CONF.replace('"jira.comment"]', '"jira.comment", "jira.update"]')

    def setUp(self):
        super().setUp()
        self.jira = Jira()
        self.effects.ctx._opener = self.jira


class UpdateTest(WriteCase):
    def test_it_waits_for_a_tap_unless_a_workflow_asks_for_none(self):
        d = self.reg.effect_def("jira.update")
        self.assertEqual((d["policy"], d["may_skip_tap"]), ("tap", True))
        self.assertEqual([k for k, e in self.reg.effects.items() if e.get("may_skip_tap")], ["jira.update"])

    def test_description_and_assignee(self):
        self.jira.replies = [(200, {"accountId": "acc-1"}), (204, None)]
        e = self.effect("jira.update", {"ticket": "ABC-8", "description": "## Now\n\nGo", "format": "markdown", "assignee": "me"})
        self.assertEqual((e["state"], e["result"]["result"]), ("sent", {"updated": f"{SITE}/browse/ABC-8"}))
        self.assertEqual(self.jira.asked, ["GET myself", "PUT issue/ABC-8"])
        fields = self.jira.sent[1]["fields"]
        self.assertEqual(sorted(self.jira.sent[1]), ["fields"], "no status, no transition")
        self.assertEqual(fields["assignee"], {"accountId": "acc-1"})
        self.assertEqual(markdown(fields["description"]), "## Now\n\nGo\n")

    def test_only_what_is_given_is_changed(self):
        self.jira.replies = [(204, None), (204, None)]
        self.effect("jira.update", {"ticket": "ABC-8", "assignee": "712020:ab-c"})
        self.effect("jira.update", {"ticket": "ABC-8", "description": "## plain"})
        self.assertEqual(self.jira.sent[0], {"fields": {"assignee": {"accountId": "712020:ab-c"}}})
        self.assertEqual(self.jira.sent[1]["fields"]["description"]["content"],
                         [{"type": "paragraph", "content": [{"type": "text", "text": "## plain"}]}])

    def test_a_title_and_a_comment(self):
        self.jira.replies = [(204, None), (201, {"id": "77"})]
        e = self.effect("jira.update", {"ticket": "ABC-8", "title": "01: Share", "comment": "Not needed\nany more."})
        self.assertEqual((e["state"], self.jira.asked), ("sent", ["PUT issue/ABC-8", "POST issue/ABC-8/comment"]))
        self.assertEqual(self.jira.sent[0], {"fields": {"summary": "01: Share"}})
        self.assertEqual(markdown(self.jira.sent[1]["body"]).strip(), "Not needed\nany more.")
        self.assertEqual(self.effects.describe(e["id"])["draft"], "Title: 01: Share\n\nComment: Not needed\nany more.")

    def test_a_comment_alone_changes_no_field_and_is_not_sent_twice_when_unsure(self):
        self.jira.replies = [(201, {"id": "77"})]
        self.effect("jira.update", {"ticket": "ABC-8", "comment": "Gone."})
        self.assertEqual(self.jira.asked, ["POST issue/ABC-8/comment"])
        self.jira.replies = [TimeoutError()]
        e = self.effect("jira.update", {"ticket": "ABC-8", "comment": "Gone."})
        self.assertEqual(e["state"], "failed")
        self.assertIn("check Jira", e["result"]["error"])

    def test_a_repeat_does_no_harm_so_it_is_tried_again(self):
        for reply, state in (((429, {}), "pending"), ((503, {}), "pending"), (TimeoutError(), "pending"),
                             (urllib.error.URLError(socket.gaierror()), "pending"), ((400, {}), "failed"), ((404, {}), "failed")):
            with self.subTest(reply=reply):
                self.jira.replies = [reply]
                self.assertEqual(self.effect("jira.update", {"ticket": "ABC-8", "description": "x"})["state"], state)

    def test_a_dry_run_until_it_is_live(self):
        self.effects.config.effects_live = ["jira.create"]
        e = self.effect("jira.update", {"ticket": "ABC-8", "description": "New", "assignee": "me"})
        self.assertEqual((e["state"], e["result"]["dry_run"], self.jira.asked), ("sent", True, []))
        self.assertEqual(e["result"]["result"]["would"], {"target": "Jira ABC-8", "draft": "Assignee: me\n\nNew"})

    def test_a_bad_payload_is_never_sent(self):
        for payload, word in (({"description": "x"}, "ticket"), ({"ticket": "ABC-8"}, "title, description, assignee or comment"),
                              ({"ticket": "ABC-8", "description": " "}, "description"),
                              ({"ticket": "ABC-8", "comment": " "}, "comment"), ({"ticket": "ABC-8", "title": "a\nb"}, "title"),
                              ({"ticket": "ABC-8", "title": "x" * 256}, "title"),
                              ({"ticket": "ABC-8", "assignee": "a b"}, "assignee"),
                              ({"ticket": "ABC-8", "assignee": ""}, "assignee"),
                              ({"ticket": "ABC-8", "description": "x", "format": "html"}, "format")):
            with self.subTest(payload=payload):
                e = self.effect("jira.update", payload)
                self.assertEqual(e["state"], "failed")
                self.assertIn(word, self.effects.describe(e["id"])["broken"])
        self.assertEqual(self.jira.asked, [])


class CreateTest(WriteCase):
    def row(self, n, **kw):
        return {"ref": f"0{n}", "project": "ABC", "title": f"0{n}: Part", "parent": "ABC-7", **kw}

    def test_a_ticket_read_back_has_the_same_headings_and_text(self):
        self.jira.replies = [(201, {"key": "ABC-8"})]
        self.effect("jira.create", self.row(1, description=TICKET, format="markdown"))
        doc = self.jira.sent[0]["fields"]["description"]
        self.assertEqual(markdown(doc), TICKET)
        heads = lambda t: re.findall(r"(?m)^#+ .*|^\*\*[^*]+\*\*", t)
        self.assertEqual(heads(markdown(doc)), heads(TICKET))
        self.assertEqual([n["attrs"]["level"] for n in doc["content"] if n["type"] == "heading"], [1, 2])

    def test_without_a_format_nothing_is_converted(self):
        self.jira.replies = [(201, {"key": "ABC-8"})]
        self.effect("jira.create", self.row(1, description="## H\n\n**b**"))
        self.assertEqual([n["type"] for n in self.jira.sent[0]["fields"]["description"]["content"]], ["paragraph"] * 2)
        self.assertEqual(self.effect("jira.create", self.row(1, format="html"))["state"], "failed")

    def test_no_text_node_is_empty(self):
        """Jira refuses a document with one."""
        self.jira.replies = [(201, {"key": "ABC-8"})]
        self.effect("jira.create", self.row(1, format="markdown", description="#\n\n# \n-\n- \n\n```\n```\n\n****\n\n``` \nopen"))
        self.assertNotIn('"text": ""', json.dumps(self.jira.sent[0]))

    def test_a_failure_half_way_hands_over_what_exists(self):
        self.jira.replies = [(201, {"key": "ABC-8"}), (400, {})]
        e = self.effect("jira.create", {"tickets": [self.row(1), self.row(2)]})
        self.assertEqual(e["result"]["result"], {"created": [{"ref": "01", "ticket": "ABC-8", "url": f"{SITE}/browse/ABC-8"}]})
        self.jira.replies = [(400, {})]
        self.assertNotIn("result", self.effect("jira.create", self.row(1))["result"])

    def test_a_retry_takes_what_is_there_already(self):
        self.jira.replies = [(200, {"fields": {"subtasks": [{"key": "ABC-8", "fields": {"summary": "01: Part"}}]}}),
                             (200, {"issues": [{"key": "ABC-9", "fields": {"summary": "02: Part "}}]}), (201, {"key": "ABC-10"})]
        e = self.effect("jira.create", {"find_existing": True, "tickets": [self.row(1), self.row(2), self.row(3)]})
        self.assertEqual([c["ticket"] for c in e["result"]["result"]["created"]], ["ABC-8", "ABC-9", "ABC-10"])
        self.assertEqual(self.jira.asked, ["GET issue/ABC-7?fields=subtasks", "POST search/jql", "POST issue"])
        self.assertIn('parent = "ABC-7"', self.jira.sent[1]["jql"])
        self.assertEqual(self.jira.sent[2]["fields"]["summary"], "03: Part")

    def test_when_jira_cannot_be_looked_at_nothing_is_created(self):
        for reply, state in (((404, {}), "failed"), ((503, {}), "pending"), (TimeoutError(), "pending")):
            with self.subTest(reply=reply):
                self.jira.replies, self.jira.asked = [reply], []
                self.assertEqual(self.effect("jira.create", {"find_existing": True, "tickets": [self.row(1)]})["state"], state)
                self.assertEqual(len(self.jira.asked), 1)
                self.assertNotIn("may have gone through", self.last_failure()["error"])

    def test_without_being_asked_it_does_not_look(self):
        self.jira.replies = [(201, {"key": "ABC-8"})]
        self.effect("jira.create", {"tickets": [self.row(1)]})
        self.assertEqual(self.jira.asked, ["POST issue"])


if __name__ == "__main__":
    unittest.main()
