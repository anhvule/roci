"""The bug report in the tracker: the evidence that goes along, the tracker's project, type, team, labels and priority,
a comment on the issue a bug came from, an open bug report that covers the bug, and a second request after a failed one.
No tracker is asked: its effects are requested and their answers are fed in."""

import unittest

from roci.engine.core import goal_created_event
from roci.engine.sim import Simulator
from roci.packs import LoadError

from .test_bug_pack import CODE, CORE_PACK, FOUND, JIRA, PACK, REPORT, SHOP, UNTIL, load

STORE = "/state/packs/bug/store/bug-g1"
CRASH, SHOT = STORE + "/evidence/crash.md", "/work/shot.png"
EVIDENCE = {"files": [CRASH, SHOT], "unchecked": [SHOT], "held": []}
TRACKER = SHOP + ('[pack.bug.tracker]\nproject = "ABC"\ntype = "Bug"\nteam = "Shop"\nlabels = ["crash", "from-roci"]\n'
                  '[pack.bug.tracker.priorities]\nP1 = "Highest"\nP2 = "High"\n')
SITE = "https://t.example/browse/"
MADE = {"created": [{"ref": "bug", "ticket": "ABC-9", "url": SITE + "ABC-9"}]}
SAID = {"comment": SITE + "ABC-7?focusedCommentId=77"}
WORDS = f"{REPORT['title']}\n\n{REPORT['text']}"


class ConfigTest(unittest.TestCase):
    def test_the_tracker_takes_a_team_labels_and_priorities(self):
        self.assertEqual(load(TRACKER).pack("bug").config["tracker"], {
            "project": "ABC", "type": "Bug", "team": "Shop", "labels": ["crash", "from-roci"], "priorities": {"P1": "Highest", "P2": "High"}})

    def test_a_wrong_value_fails_the_load_with_the_key_named(self):
        for text, key in (("team = 3", "tracker.team"), ('team = " "', "tracker.team"), ('labels = "crash"', "tracker.labels"),
                          ('labels = ["two words"]', "tracker.labels"), ("labels = [3]", "tracker.labels"),
                          ('priorities = ["High"]', "tracker.priorities"), ('priorities = { P5 = "Low" }', "tracker.priorities.P5"),
                          ('priorities = { p1 = "High" }', "tracker.priorities.p1"), ("priorities = { P1 = 1 }", "tracker.priorities.P1"),
                          ('priorities = { P1 = "" }', "tracker.priorities.P1"), ('assignee = "me"', "tracker.assignee")):
            with self.subTest(text), self.assertRaises(LoadError) as cm:
                load(f"[pack.bug.tracker]\n{text}\n")
            self.assertIn(f"home.toml: pack.bug.{key}: ", str(cm.exception))


class Flow(unittest.TestCase):
    gid = "G-1"

    def start(self, text=SHOP, packs=(CORE_PACK, PACK, JIRA), parent=None, **inputs):
        self.sim = Simulator(load(text, packs=packs))
        self.addCleanup(self.sim.store.close)
        self.n = 0
        if not {"issue", "description"} & set(inputs):
            inputs.setdefault("crash", "https://c.example/1")
        self.sim.store.record(goal_created_event(self.sim.registry, "bug-investigation", "Checkout", inputs={"repo": "shop", "release": "4.2.0", **inputs},
                                                 parent=parent, source="test", actor="you", ts=self.sim.now, workflow="bug-investigation"))
        self.sim.step()

    def report(self, data=None):
        self.n += 1
        for t, b in (("job.leased", {"runner": "r", "until": UNTIL}), ("job.started", {"session": "S-1"}),
                     ("job.result", {"verdict": "ok", "summary": "s", "outputs": [{"name": "data", "data": data or {}}]})):
            self.sim.feed({"type": t, "job": f"J-{self.n}", "body": b})
        return self.goal()["step"]

    def to_card(self, text=SHOP, evidence=EVIDENCE, found=None, **start):
        self.start(text, **start)
        self.report(CODE)
        self.report()
        return self.report({"diagnosis": {**FOUND, **(found or {})}, "report": REPORT, **({} if evidence is None else {"evidence": evidence})})

    def goal(self):
        return self.sim.goal(self.gid)

    def facts(self):
        return self.goal()["facts"]

    def questions(self, state="open"):
        return [q for q in self.sim.store.list_questions(goal=self.gid) if q["state"] == state]

    def card(self):
        return self.questions()[-1]

    def options(self):
        return [o["id"] for o in self.card()["options"]]

    def tap(self, option=None, text=None):
        self.sim.feed({"type": "question.answered", "question": self.card()["id"], "actor": "you",
                       "body": {"by": "you", **({"option": option} if option else {}), "answer": option or text}})
        return self.goal()["step"]

    def jobs(self, step):
        return [j for j in self.sim.store.list_jobs(goal=self.gid) if j["step"] == step]

    def effects(self, kind):
        return [e for e in self.sim.store.goal_view(self.gid, []).effects if e["kind"] == kind]

    def asked(self, kind):
        """The payload of the newest request of a kind."""
        return self.effects(kind)[-1]["payload"]

    def answer(self, kind, type_, **body):
        e = self.effects(kind)[-1]["id"]
        self.sim.feed({"type": "effect.approved", "actor": "you", "body": {"effect": e, "via": "board"}})
        self.sim.feed({"type": type_, "actor": "core", "body": {"effect": e, **body}})
        return self.goal()["step"]


class CreateTest(Flow):
    def test_it_has_the_project_type_team_and_labels_of_the_config_and_the_priority_of_its_band(self):
        self.to_card(TRACKER, band="P2")
        self.assertIn("Priority: High (band P2).", self.card()["text"])
        self.tap("create")
        self.assertEqual(self.asked("jira.create"), {"tickets": [{
            "ref": "bug", "project": "ABC", "type": "Bug", "team": "Shop", "labels": ["crash", "from-roci"], "priority": "High",
            "title": REPORT["title"], "description": REPORT["text"], "format": "markdown", "attachments": [CRASH, SHOT]}]})

    def test_it_is_assigned_to_nobody(self):
        self.to_card(TRACKER, band="P1")
        self.tap("create")
        self.assertNotIn("assignee", self.asked("jira.create")["tickets"][0])
        self.assertEqual(self.asked("jira.create")["tickets"][0]["priority"], "Highest")

    def test_without_priorities_the_field_is_left_alone_and_the_band_is_a_line_of_the_text(self):
        for text, band in ((SHOP, "P3"), (TRACKER, "P3"), (SHOP, " p3 ")):
            with self.subTest(text=text, band=band):
                self.to_card(text, band=band)
                self.assertIn(f"**Band:** P3\n\n{REPORT['text']}", self.card()["text"], "the card shows what will be created")
                self.assertNotIn("Priority:", self.card()["text"])
                self.tap("create")
                row = self.asked("jira.create")["tickets"][0]
                self.assertEqual((row["description"], "priority" in row), (f"**Band:** P3\n\n{REPORT['text']}", False))

    def test_without_a_band_there_is_neither(self):
        for band in ({}, {"band": ""}, {"band": "urgent"}, {"band": 2}):
            with self.subTest(band=band):
                self.to_card(TRACKER, **band)
                self.assertNotIn("Band", self.card()["text"])
                self.tap("create")
                row = self.asked("jira.create")["tickets"][0]
                self.assertEqual((row["description"], "priority" in row), (REPORT["text"], False))

    def test_a_tracker_without_them_gets_no_team_and_no_labels(self):
        self.to_card(SHOP + '[pack.bug.tracker]\nproject = "ABC"\n')
        self.tap("create")
        self.assertEqual(sorted(self.asked("jira.create")["tickets"][0]), ["attachments", "description", "format", "project", "ref", "title"])


class EvidenceTest(Flow):
    def test_the_card_says_what_goes_along_and_what_does_not(self):
        held = [{"file": "evidence/issue.md", "why": "it holds what looks like an identifier of a user"}, {"file": "/work/none.png", "why": "there is no file"}]
        self.to_card(evidence={**EVIDENCE, "held": held})
        text = self.card()["text"]
        for line in ("Attached: crash.md, shot.png.", "Not checked for identifiers of users, because it is no text: shot.png.",
                     "Not attached: evidence/issue.md (it holds what looks like an identifier of a user); /work/none.png (there is no file)."):
            self.assertIn(line, text)
        self.assertLess(text.index(REPORT["text"]), text.index("Attached:"))
        self.tap("create")
        self.assertEqual(self.asked("jira.create")["tickets"][0]["attachments"], [CRASH, SHOT])

    def test_without_evidence_nothing_is_attached(self):
        for evidence in ({"files": [], "unchecked": [], "held": []}, None):
            with self.subTest(evidence=evidence):
                self.to_card(evidence=evidence)
                self.assertNotIn("ttached", self.card()["text"])
                self.tap("create")
                self.assertNotIn("attachments", self.asked("jira.create")["tickets"][0])

    def test_without_a_tracker_the_card_names_no_file(self):
        self.to_card(packs=(CORE_PACK, PACK))
        self.assertNotIn("ttached", self.card()["text"])

    def test_the_script_is_given_the_files_of_the_form(self):
        self.to_card(attachments="/work/a.png\n/work/b.txt")
        self.assertEqual(self.jobs("check")[-1]["inputs"]["attachments"], "/work/a.png\n/work/b.txt")
        self.tap(text="Shorter.")
        self.report()
        self.assertEqual(self.jobs("check-report")[-1]["inputs"]["attachments"], "/work/a.png\n/work/b.txt")

    def test_a_changed_report_goes_with_the_evidence_as_it_is_then(self):
        self.to_card()
        self.tap(text="Shorter.")
        self.report()
        self.assertEqual(self.report({"report": REPORT, "evidence": {"files": [CRASH], "unchecked": [], "held": []}}), "card")
        self.assertIn("Attached: crash.md.", self.card()["text"])
        self.tap("create")
        self.assertEqual(self.asked("jira.create")["tickets"][0]["attachments"], [CRASH])


class CommentTest(Flow):
    def test_an_issue_of_the_form_gets_a_comment_with_the_evidence_and_no_new_issue(self):
        for issue in ("ABC-7", " abc-7 ", SITE + "ABC-7?focusedCommentId=3", "https://QA-2.example/browse/ABC-7", "It is ABC-7, see QA."):
            with self.subTest(issue=issue):
                self.assertEqual(self.to_card(TRACKER, issue=issue, band="P2"), "card")
                self.assertEqual(self.options(), ["comment", "drop"])
                self.assertIn("a comment on ABC-7", self.card()["text"])
                self.assertEqual(self.tap("comment"), "publish")
                self.assertEqual(self.asked("jira.comment"), {"ticket": "ABC-7", "text": f"{REPORT['title']}\n\n**Band:** P2\n\n{REPORT['text']}",
                                                             "attachments": [CRASH, SHOT]})
                self.answer("jira.comment", "effect.sent", result=SAID)
                self.assertEqual((self.goal()["state"], self.facts()["comment"]), ("done", SAID["comment"]))
                self.assertIn("ABC-7", self.facts()["progress"])
                self.assertEqual(self.goal()["links"].get("comment"), SAID["comment"])
                self.assertEqual((self.effects("jira.create"), self.effects("jira.update")), ([], []), "no issue is made, and no field of that one changed")

    def test_an_issue_whose_key_cannot_be_read_gets_a_bug_report(self):
        self.to_card(issue="the one about checkout")
        self.assertEqual(self.options(), ["create", "drop"])

    def test_a_declined_comment_leads_back_to_the_card(self):
        self.to_card(issue="ABC-7")
        self.tap("comment")
        e = self.effects("jira.comment")[-1]["id"]
        self.sim.feed({"type": "effect.declined", "actor": "you", "body": {"effect": e, "via": "board"}})
        self.assertEqual((self.goal()["step"], self.options()), ("card", ["comment", "drop"]))
        self.assertIn("You declined it, so nothing was posted.", self.card()["text"])

    def test_a_dry_run_says_that_nothing_was_posted(self):
        self.to_card(issue="ABC-7")
        self.tap("comment")
        self.answer("jira.comment", "effect.sent", result={"would": {}}, dry_run=True)
        self.assertEqual(self.goal()["state"], "done")
        self.assertIn("jira.comment is not in [effects] live", self.facts()["progress"])
        self.assertNotIn("comment", self.facts())

    def test_without_the_tracker_the_report_stays_a_document(self):
        self.to_card(packs=(CORE_PACK, PACK), issue="ABC-7")
        self.assertEqual(self.options(), ["keep", "drop"])
        self.tap("keep")
        self.assertEqual(self.goal()["state"], "done")


class CoveredTest(Flow):
    def test_the_analyst_is_told_to_name_an_open_bug_report_that_covers_it(self):
        self.start()
        self.report(CODE)
        self.assertIn("**Covered by:**", self.jobs("diagnose")[-1]["inputs"]["shape"])

    def test_started_by_hand_the_card_asks_and_a_comment_on_that_report_is_one_answer(self):
        for answer, kind in (("comment", "jira.comment"), ("create", "jira.create")):
            with self.subTest(answer):
                self.assertEqual(self.to_card(found={"covered": "ABC-9"}), "card")
                self.assertEqual(self.options(), ["create", "comment", "drop"])
                self.assertIn("ABC-9, an open bug report, covers this bug.", self.card()["text"])
                self.tap(answer)
                self.assertEqual([e["kind"] for e in self.effects("jira.comment") + self.effects("jira.create")], [kind])
        self.assertEqual(self.asked("jira.create")["tickets"][0]["title"], REPORT["title"])

    def test_the_comment_goes_to_the_report_that_covers_it(self):
        self.to_card(found={"covered": SITE + "ABC-9"})
        self.tap("comment")
        self.assertEqual(self.asked("jira.comment"), {"ticket": "ABC-9", "text": WORDS, "attachments": [CRASH, SHOT]})

    def test_one_whose_key_cannot_be_read_is_named_and_nothing_more(self):
        self.to_card(found={"covered": "the one about checkout"})
        self.assertEqual(self.options(), ["create", "drop"])
        self.assertIn("the one about checkout", self.card()["text"])

    def test_started_by_another_goal_nothing_is_created_and_nobody_is_asked(self):
        self.assertEqual(self.to_card(found={"covered": "ABC-9"}, parent="G-7", band="P2"), "end.done")
        self.assertEqual((self.goal()["state"], self.questions()), ("done", []))
        self.assertEqual(self.effects("jira.create") + self.effects("jira.comment"), [])
        self.assertIn("ABC-9", self.facts()["progress"])
        self.assertIn("nothing was created", self.facts()["progress"])

    def test_started_by_another_goal_with_none_it_gets_its_card(self):
        self.assertEqual(self.to_card(parent="G-7", band="P2"), "card")
        self.assertEqual(self.options(), ["create", "drop"])

    def test_the_issue_of_the_form_is_not_what_covers_it(self):
        self.to_card(issue="ABC-7", found={"covered": "ABC-7"})
        self.assertEqual(self.options(), ["comment", "drop"])
        self.assertNotIn("covers this bug", self.card()["text"])

    def test_a_bug_from_an_issue_that_another_report_covers_is_still_a_comment_on_its_own_issue(self):
        self.to_card(issue="ABC-7", found={"covered": "ABC-9"})
        self.assertEqual(self.options(), ["comment", "drop"])
        self.assertIn("ABC-9, an open bug report, covers this bug.", self.card()["text"])
        self.tap("comment")
        self.assertEqual(self.asked("jira.comment")["ticket"], "ABC-7")

    def test_a_verdict_without_a_card_ends_as_before(self):
        self.assertEqual(self.to_card(found={"verdict": "not-code", "do": "- Set the tax table.", "covered": "ABC-9"}), "end.done")
        self.assertIn("- Set the tax table.", self.facts()["progress"])


class AgainTest(Flow):
    """A request that failed after it had made something: the next one says what is there."""

    def fail(self, kind, error, result=None):
        return self.answer(kind, "effect.failed", error=error, attempt=1, retryable=False, **({"result": result} if result else {}))

    def test_a_bug_report_whose_file_failed_is_not_created_twice(self):
        self.to_card(TRACKER, band="P2")
        self.tap("create")
        first, left = self.asked("jira.create"), {**MADE, "not_attached": [{"ticket": "ABC-9", "file": SHOT}]}
        self.assertEqual(self.fail("jira.create", f"already created: bug = ABC-9; not attached: {SHOT} to ABC-9 (too large)", left), "stuck")
        text = self.card()["text"]
        self.assertIn("ABC-9 is created, but not every file is attached", text)
        self.assertIn("too large", text)
        self.assertEqual((self.facts()["bug"], self.goal()["links"].get("bug_report")), ({"key": "ABC-9", "url": SITE + "ABC-9"}, SITE + "ABC-9"))
        self.assertEqual(self.tap("retry"), "publish")
        self.assertEqual(len(self.effects("jira.create")), 2)
        self.assertEqual(self.asked("jira.create"), {**first, **left})
        self.answer("jira.create", "effect.sent", result=MADE)
        self.assertEqual((self.goal()["state"], self.facts()["bug"]["key"]), ("done", "ABC-9"))

    def test_a_refused_one_is_asked_again_as_it_was(self):
        self.to_card()
        self.tap("create")
        first = self.asked("jira.create")
        self.assertEqual(self.fail("jira.create", "HTTP 400: no such project"), "stuck")
        self.assertIn("the bug report was not created", self.card()["text"])
        self.assertNotIn("bug", self.facts())
        self.tap("retry")
        self.assertEqual(self.asked("jira.create"), first)

    def test_a_comment_whose_file_failed_is_not_posted_twice(self):
        self.to_card(issue="ABC-7")
        self.tap("comment")
        first, left = self.asked("jira.comment"), {**SAID, "not_attached": [{"ticket": "ABC-7", "file": CRASH}]}
        self.assertEqual(self.fail("jira.comment", f"the comment is there: {SAID['comment']}; not attached: {CRASH} to ABC-7 (403)", left), "stuck")
        self.assertIn("the comment is posted, but not every file is attached", self.card()["text"])
        self.assertEqual(self.facts()["comment"], SAID["comment"])
        self.tap("retry")
        self.assertEqual(self.asked("jira.comment"), {**first, **left})
        self.answer("jira.comment", "effect.sent", result=SAID)
        self.assertEqual(self.goal()["state"], "done")

    def test_a_declined_second_request_keeps_what_is_there(self):
        self.to_card(found={"covered": "ABC-4"})
        self.tap("create")
        left = {**MADE, "not_attached": [{"ticket": "ABC-9", "file": SHOT}]}
        self.fail("jira.create", "not attached", left)
        self.tap("retry")
        e = self.effects("jira.create")[-1]["id"]
        self.sim.feed({"type": "effect.declined", "actor": "you", "body": {"effect": e, "via": "board"}})
        self.assertEqual(self.goal()["step"], "card")
        self.tap("create")
        self.assertEqual(self.asked("jira.create")["created"], MADE["created"], "a third request does not create it again either")
        e = self.effects("jira.create")[-1]["id"]
        self.sim.feed({"type": "effect.declined", "actor": "you", "body": {"effect": e, "via": "board"}})
        self.tap("comment")
        self.assertEqual(sorted(self.asked("jira.comment")), ["attachments", "text", "ticket"], "what a create made is nothing a comment carries")


if __name__ == "__main__":
    unittest.main()
