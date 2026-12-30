"""The priority of a new issue: `jira.create` sets it when a ticket names one, and leaves the field alone when not."""

import unittest

from .test_write import WriteCase


class PriorityTest(WriteCase):
    def row(self, **kw):
        return {"ref": "bug", "project": "ABC", "title": "Crash", **kw}

    def test_a_ticket_that_names_one_is_created_with_it(self):
        self.jira.replies = [(201, {"key": "ABC-8"})]
        e = self.effect("jira.create", self.row(priority="High"))
        self.assertEqual(e["state"], "sent")
        self.assertEqual(self.jira.sent[0]["fields"]["priority"], {"name": "High"})

    def test_without_one_the_field_is_left_alone(self):
        for extra in ({}, {"priority": None}, {"priority": ""}):
            with self.subTest(extra=extra):
                self.jira.replies = [(201, {"key": "ABC-8"})]
                self.assertEqual(self.effect("jira.create", self.row(**extra))["state"], "sent")
                self.assertEqual(sorted(self.jira.sent[-1]["fields"]), ["issuetype", "project", "summary"])

    def test_each_ticket_has_its_own(self):
        self.jira.replies = [(201, {"key": "ABC-8"}), (201, {"key": "ABC-9"})]
        self.effect("jira.create", {"tickets": [self.row(priority="Highest"), self.row(ref="b")]})
        self.assertEqual([f["fields"].get("priority") for f in self.jira.sent], [{"name": "Highest"}, None])

    def test_the_card_names_it(self):
        self.jira.replies = [(201, {"key": "ABC-8"}), (201, {"key": "ABC-9"})]
        with_it = self.effects.describe(self.effect("jira.create", self.row(priority="High", description="It closes."))["id"])
        self.assertEqual((with_it["preview"], with_it["draft"]), ("ABC Task: Crash\nPriority: High", "ABC Task: Crash\nPriority: High\nIt closes."))
        without = self.effects.describe(self.effect("jira.create", self.row(description="It closes."))["id"])
        self.assertEqual((without["preview"], without["draft"]), ("ABC Task: Crash", "ABC Task: Crash\nIt closes."))

    def test_one_that_is_no_name_is_never_sent(self):
        for bad in (3, ["High"], "High\nLow", " ", {"name": "High"}):
            with self.subTest(bad=bad):
                e = self.effect("jira.create", self.row(priority=bad))
                self.assertEqual(e["state"], "failed")
                self.assertIn("priority", self.effects.describe(e["id"])["broken"])
        self.assertEqual(self.jira.asked, [])


if __name__ == "__main__":
    unittest.main()
