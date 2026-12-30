"""What a release review, a bug list and the tracker hand to each other in the bug pack: the band of a review as the
priority of a bug report, a comment for a bug that got worse, and the bug reports of a list made as those of one
investigation. No agent runs and no crash source or tracker is asked: jobs, answers and taps are scripted."""

import unittest

from roci.engine.core import goal_created_event
from roci.engine.sim import Simulator

from .test_bug_list import ListTest, entry, found
from .test_bug_pack import CODE as BUILD
from .test_bug_pack import CORE_PACK, JIRA, PACK, UNTIL, load
from .test_review import CODE, NO_MARKS, SHOP, bug, numbers

TRACKER = '[pack.bug.tracker]\nproject = "ABC"\ntype = "Bug"\n'
MAPPED = TRACKER + 'team = "Shop"\nlabels = ["crash", "from-roci"]\n[pack.bug.tracker.priorities]\nP1 = "Highest"\nP3 = "Medium"\n'
FOUND = {"title": "Search hangs up", "verdict": "fix", "crash": True, "confidence": "high", "what": "w", "affected": "", "steps": "1. Tap.",
         "observation": "o", "cause": "- c [a.py:1]", "tried": "", "do": "", "intended": ""}
REPORT = {"title": "Search hangs up", "text": "**Reproduction:** not verified"}
CRASH, SHOT = "/state/packs/bug/store/bug-g2/evidence/crash.md", "/work/shot.png"
EVIDENCE = {"files": [CRASH, SHOT], "unchecked": [SHOT], "held": [{"file": "evidence/issue.md", "why": "it holds what looks like an identifier of a user"}]}
SEARCH, CHECKOUT = "Search hangs up", "Checkout closes"


def hooks():
    return load().pack("bug").hooks


class Reviews(unittest.TestCase):
    """The simulator with the pack: reviews of the release 4.2.0, and the investigations they start."""

    def start(self, text=SHOP + TRACKER, packs=(CORE_PACK, PACK, JIRA)):
        self.sim = Simulator(load(text, packs=packs))
        self.addCleanup(self.sim.store.close)

    def review(self, bugs, marks=None, title="Release 4.2.0", release="4.2.0"):
        """One more review: locate, fetch, judge (when there is something to judge) and write. Its goal."""
        goal = self.sim.start_goal("release-review", title=title, inputs={"repo": "shop", "release": release})
        self.report(CODE, goal)
        if self.report(numbers(bugs), goal) == "judge":
            self.report({**NO_MARKS, **(marks or {})}, goal)
        self.assertEqual(self.step(goal), "write")
        self.report(goal=goal)
        return goal

    def step(self, goal="G-1"):
        return self.sim.goal(goal)["step"]

    def state(self, goal="G-1"):
        return self.sim.goal(goal)["state"]

    def facts(self, goal="G-1"):
        return self.sim.goal(goal)["facts"]

    def report(self, data=None, goal="G-1"):
        """The newest job of a goal reports."""
        job = self.sim.store.list_jobs(goal=goal)[-1]["id"]
        for t, b in (("job.leased", {"runner": "r", "until": UNTIL}), ("job.started", {"session": "S-1"}),
                     ("job.result", {"verdict": "ok", "summary": "s", "outputs": [{"name": "data", "data": data or {}}]})):
            self.sim.feed({"type": t, "job": job, "body": b})
        return self.step(goal)

    def questions(self, goal="G-1", state="open"):
        return [q for q in self.sim.store.list_questions(goal=goal) if q["state"] == state]

    def card(self, goal="G-1"):
        """The open card of a goal: the one that holds it, not the Stop button under a message."""
        return [q for q in self.questions(goal) if ":stop:" not in (q.get("key") or "")][-1]

    def keep(self, goal="G-1", *kept):
        """Answer the card of a review: the named bugs are investigated (`b1`), the others left."""
        q = self.card(goal)
        picked = {p["id"]: {"option": "keep" if p["id"] in kept else "leave"} for p in q["questions"]}
        self.sim.feed({"type": "question.answered", "question": q["id"], "actor": "you", "body": {"by": "you", "answers": picked}})
        return self.step(goal)

    def tap(self, option, goal):
        self.sim.feed({"type": "question.answered", "question": self.card(goal)["id"], "actor": "you",
                       "body": {"by": "you", "option": option, "answer": option}})
        return self.step(goal)

    def children(self, goal="G-1"):
        return self.sim.store.list_goals(parent=goal)

    def diagnosed(self, goal, evidence=None, **diagnosis):
        """An investigation's analyst and its checker report: it waits at its card."""
        self.assertEqual(self.report(goal=goal), "check")
        return self.report({"diagnosis": {**FOUND, **diagnosis}, "report": REPORT, **({"evidence": evidence} if evidence else {})}, goal)

    def effects(self, kind, goal="G-1"):
        return [e for e in self.sim.store.goal_view(goal, []).effects if e["kind"] == kind]

    def send(self, effect, result=None, **more):
        self.sim.feed({"type": "effect.approved", "actor": "you", "body": {"effect": effect["id"], "via": "board"}})
        self.sim.feed({"type": "effect.sent", "actor": "core", "body": {"effect": effect["id"], "result": result or {}, **more}})

    def reported(self, key="ABC-12", first=(bug("a", 120, title=CHECKOUT), bug("b", 60, title=SEARCH)), kept="b2"):
        """A first review whose kept bug was investigated and has its bug report in the tracker. The investigation."""
        self.review(first)
        self.keep("G-1", kept)
        (child,) = self.children()
        self.assertEqual(self.diagnosed(child["id"]), "card")
        self.tap("create", child["id"])
        self.send(self.effects("jira.create", child["id"])[-1], {"created": [{"ref": "bug", "ticket": key, "url": f"https://t.example/browse/{key}"}]})
        self.assertEqual((self.state(child["id"]), self.state("G-1")), ("done", "done"))
        return child["id"]

    def worse(self, new=130):
        """The first review gave the search bug P2 and it has ABC-12. A later review finds it at P1. The later review."""
        self.reported()
        return self.review([bug("a", 125, title=CHECKOUT), bug("b", 110, title=SEARCH), bug("d", new, title="A new one")],
                           title="Release 4.2.0, a day later")


class BandTest(Reviews):
    """A review's band reaches the tracker."""

    def to_child_card(self, text):
        self.start(SHOP + text)
        self.review([bug("a", 120, title=CHECKOUT), bug("b", 60, title=SEARCH)])
        self.keep("G-1", "b1", "b2")
        first, second = (g["id"] for g in self.children())
        self.diagnosed(first)
        self.diagnosed(second)
        return first, second

    def ticket(self, goal):
        self.tap("create", goal)
        return self.effects("jira.create", goal)[-1]["payload"]["tickets"][0]

    def test_the_band_a_review_gave_is_the_priority_of_the_bug_report(self):
        first, _ = self.to_child_card(MAPPED)
        self.assertEqual(self.sim.goal(first)["inputs"]["band"], "P1")
        self.assertIn("Priority: Highest (band P1).", self.card(first)["text"])
        row = self.ticket(first)
        self.assertEqual((row["priority"], row["description"], row["team"], row["labels"]),
                         ("Highest", REPORT["text"], "Shop", ["crash", "from-roci"]))

    def test_a_band_the_table_leaves_out_is_the_first_line_of_the_text(self):
        _, second = self.to_child_card(MAPPED)
        self.assertEqual(self.sim.goal(second)["inputs"]["band"], "P2")
        self.assertNotIn("Priority:", self.card(second)["text"])
        row = self.ticket(second)
        self.assertEqual((row["description"], "priority" in row), (f"**Band:** P2\n\n{REPORT['text']}", False))

    def test_without_a_table_every_band_is_a_line(self):
        first, second = self.to_child_card(TRACKER)
        self.assertEqual([self.ticket(g)["description"].partition("\n")[0] for g in (first, second)], ["**Band:** P1", "**Band:** P2"])


class WorseTest(Reviews):
    """A bug that got worse and has its bug report gets a comment there, and no second investigation."""

    def setUp(self):
        self.start()

    def comment(self, goal="G-3"):
        (e,) = self.effects("jira.comment", goal)
        return e

    def test_an_investigation_of_a_review_names_its_crashes_and_the_release(self):
        self.review([bug("a", 120, new=True), bug("b", 60)], {"merged": [{"ids": ["a", "b"], "cause": "one nil total"}]})
        self.keep("G-1", "b1")
        (g,) = self.children()
        self.assertEqual((g["inputs"]["crashes"], g["links"]), (["a", "b"], {"review": "bug-review:shop:4.2.0"}))

    def test_it_gets_one_comment_on_its_bug_report_with_the_new_numbers_behind_a_tap(self):
        later = self.worse()
        self.assertEqual((later, self.step(later), self.state(later)), ("G-3", "comment", "waiting_you"))
        e = self.comment()
        self.assertEqual((e["state"], e["payload"]["ticket"], sorted(e["payload"])), ("waiting_tap", "ABC-12", ["text", "ticket"]))
        for part in (SEARCH, "110 users (1.1 %), 220 events", "P1", "It was P2 in G-1", "4.2.0", "shop", "G-3"):
            self.assertIn(part, e["payload"]["text"])
        self.assertEqual(self.effects("jira.create", later), [])
        self.sim.advance(60)
        self.sim.feed({"type": "tick"})
        self.assertEqual((self.step(later), len(self.effects("jira.comment", later))), ("comment", 1), "it waits for the tap, and asks once")
        self.assertNotIn("commented", self.facts(later))

    def test_no_second_investigation_starts_for_it(self):
        later = self.worse()
        self.send(self.comment(), {"comment": "https://t.example/browse/ABC-12?focusedCommentId=5"})
        self.assertEqual(self.step(later), "card")
        q = self.card(later)
        self.assertEqual([p["text"].split(":")[0] for p in q["questions"]], ["P1 A new one"])
        self.assertEqual(self.keep(later, "b1"), "fanout")
        self.assertEqual([g["title"] for g in self.children(later)], ["A new one"])

    def test_the_card_says_which_bug_got_worse_and_where_the_comment_is(self):
        later = self.worse()
        text = self.facts(later)["card"]
        for part in ("3 crashes of it were read", "Worse than in an earlier review, with a bug report already (1)", "after your tap",
                     f"P1 {SEARCH}: 110 users (1.1 %), 220 events", "It was P2 in G-1", "Its bug report is ABC-12, of G-2"):
            self.assertIn(part, text)
        self.assertLess(text.index("Ranked (1)"), text.index("Worse than"))
        self.assertLess(text.index("Worse than"), text.index("As in an earlier review"))
        self.assertEqual(self.sim.store.list_jobs(goal=later)[-1]["inputs"]["text"], text, "review.md has it too")
        self.send(self.comment(), {"comment": "https://t.example/browse/ABC-12?focusedCommentId=5"})
        self.assertIn("The comment is on ABC-12: https://t.example/browse/ABC-12?focusedCommentId=5", self.card(later)["text"])
        self.assertEqual(self.facts(later)["commented"], {"b": {"key": "ABC-12", "comment": "https://t.example/browse/ABC-12?focusedCommentId=5"}})

    def test_a_declined_tap_posts_nothing_and_the_review_goes_on(self):
        later = self.worse()
        self.sim.feed({"type": "effect.declined", "actor": "you", "body": {"effect": self.comment()["id"], "via": "board"}})
        self.assertEqual(self.step(later), "card")
        self.assertIn("You declined the comment on ABC-12.", self.card(later)["text"])
        self.assertEqual(len(self.card(later)["questions"]), 1)
        self.assertEqual(len(self.effects("jira.comment", later)), 1)

    def test_what_the_tracker_refuses_is_said_and_the_review_goes_on(self):
        later = self.worse()
        e = self.comment()
        self.sim.feed({"type": "effect.approved", "actor": "you", "body": {"effect": e["id"], "via": "board"}})
        self.sim.feed({"type": "effect.failed", "actor": "core", "body": {"effect": e["id"], "error": "Jira answered 404: no such issue",
                                                                         "attempt": 1, "retryable": False}})
        self.assertEqual(self.step(later), "card")
        self.assertIn("The tracker refused the comment on ABC-12: Jira answered 404: no such issue", self.card(later)["text"])
        self.assertEqual(len(self.effects("jira.comment", later)), 1, "it is not asked for a second time")

    def test_a_dry_run_says_that_nothing_was_posted(self):
        later = self.worse()
        self.send(self.comment(), {"would": {}}, dry_run=True)
        self.assertIn("Nothing was posted on ABC-12: jira.comment is not in [effects] live.", self.card(later)["text"])

    def test_with_no_other_bug_the_review_ends_after_the_comment(self):
        self.reported()
        later = self.review([bug("b", 110, title=SEARCH)], title="Release 4.2.0, a day later")
        self.assertEqual(self.step(later), "comment")
        self.send(self.comment(), {"comment": "https://t.example/browse/ABC-12?focusedCommentId=5"})
        self.assertEqual((self.step(later), self.state(later)), ("end.done", "done"))
        for part in ("Worse than in an earlier review", "The comment is on ABC-12", "There is none to investigate."):
            self.assertIn(part, self.facts(later)["progress"])
        self.assertEqual(self.questions(later, "answered") + self.questions(later), [])

    def test_the_ticks_of_the_other_bugs_count_without_it(self):
        self.start(SHOP.replace("[pack.bug]", "[pack.bug]\nreview_cap = 1") + TRACKER)
        later = self.worse(new=100)
        self.send(self.comment(), {"comment": "https://t.example/x"})
        (part,) = self.card(later)["questions"]
        self.assertEqual([o["id"] for o in part["options"] if o.get("recommended")], ["keep"], "the cap is not used up by the one that got worse")

    def test_a_third_review_does_not_comment_on_the_same_band_again(self):
        later = self.worse()
        self.send(self.comment(), {"comment": "https://t.example/x"})
        self.assertEqual(self.facts(later)["seen"]["b"], {"band": 1, "users": 110})
        third = self.review([bug("b", 115, title=SEARCH)], title="Release 4.2.0, two days later")
        self.assertEqual((self.step(third), self.effects("jira.comment", third)), ("end.done", []))
        self.assertIn("As in an earlier review, and not raised again (1)", self.facts(third)["progress"])

    def test_a_band_that_is_not_better_gets_no_comment(self):
        self.reported()
        later = self.review([bug("a", 125, title=CHECKOUT), bug("b", 70, title=SEARCH)], title="Release 4.2.0, a day later")
        self.assertEqual((self.step(later), self.effects("jira.comment", later)), ("end.done", []))
        self.assertNotIn("Worse than", self.facts(later)["progress"])
        self.assertEqual(self.facts(later)["review"]["worse"], [])

    def test_a_bug_without_a_bug_report_is_asked_about_as_before(self):
        self.review([bug("a", 120, title=CHECKOUT), bug("b", 60, title=SEARCH)])
        self.keep("G-1", "b2")
        (child,) = self.children()
        self.diagnosed(child["id"])
        self.tap("drop", child["id"])
        self.assertEqual(self.state("G-1"), "done")
        later = self.review([bug("b", 110, title=SEARCH)], title="Release 4.2.0, a day later")
        self.assertEqual((self.step(later), self.effects("jira.comment", later)), ("card", []))
        self.assertEqual([p["text"].split(":")[0] for p in self.card(later)["questions"]], [f"P1 {SEARCH}"])

    def test_another_release_has_no_bug_report_to_comment_on(self):
        self.reported()
        later = self.review([bug("b", 110, title=SEARCH)], title="Release 4.3.0", release="4.3.0")
        self.assertEqual((self.step(later), self.effects("jira.comment", later)), ("card", []))

    def test_an_investigation_from_before_names_no_crash_and_is_not_taken_for_one(self):
        """An investigation that an older core started has no input `crashes` and no link: the review asks as it did."""
        self.review([bug("a", 120, title=CHECKOUT), bug("b", 60, title=SEARCH)])
        self.keep("G-1")
        self.sim.feed(goal_created_event(self.sim.registry, "bug-investigation", SEARCH, source="test", actor="you", step="diagnose",
                                         inputs={"repo": "shop", "release": "4.2.0", "crash": "https://c.example/b", "band": "P2", "review": "G-1"},
                                         facts={"code": CODE, "bug": {"key": "ABC-12", "url": "https://t.example/browse/ABC-12"}}))
        later = self.review([bug("b", 110, title=SEARCH)], title="Release 4.2.0, a day later")
        self.assertEqual((self.step(later), self.effects("jira.comment", later)), ("card", []))

    def test_the_analysts_mark_that_this_bug_report_covers_it_does_not_drop_it(self):
        self.reported()
        covered = {"marks": [{"id": "b", "mark": "covered", "why": "ABC-12 is open"}, {"id": "a", "mark": "covered", "why": "ABC-3 is open"}]}
        later = self.review([bug("a", 300, title=CHECKOUT), bug("b", 110, title=SEARCH)], covered, title="Release 4.2.0, a day later")
        self.assertEqual((self.step(later), self.comment(later)["payload"]["ticket"]), ("comment", "ABC-12"))
        dropped = self.facts(later)["review"]["dropped"]
        self.assertEqual([(b["ids"], b["rule"]) for b in dropped], [(["a"], "covered")], "a bug with another open bug report is dropped as before")

    def test_another_mark_on_a_crash_that_has_its_bug_report_counts_as_before(self):
        self.reported()
        marks = {"marks": [{"id": "b", "mark": "covered", "why": "ABC-12 is open"}, {"id": "b", "mark": "fixed", "why": "search.py:4 on main"}]}
        later = self.review([bug("b", 110, title=SEARCH)], marks, title="Release 4.2.0, a day later")
        self.assertEqual((self.step(later), self.effects("jira.comment", later)), ("end.done", []))
        self.assertEqual([(b["ids"], b["rule"]) for b in self.facts(later)["review"]["dropped"]], [(["b"], "fixed")])

    def test_a_merged_bug_whose_crashes_have_two_bug_reports_takes_that_of_the_largest(self):
        for users, key in (((80, 110), "ABC-40"), ((110, 80), "ABC-12")):
            with self.subTest(users=users):
                self.start()
                self.reported()
                self.sim.feed(goal_created_event(self.sim.registry, "bug-investigation", "Search closes", source="test", actor="you", step="diagnose",
                                                 inputs={"repo": "shop", "release": "4.2.0", "crash": "x", "crashes": ["e"]},
                                                 links={"review": "bug-review:shop:4.2.0"},
                                                 facts={"code": CODE, "bug": {"key": "ABC-40", "url": "https://t.example/browse/ABC-40"}}))
                later = self.review([bug("b", users[0], title=SEARCH), bug("e", users[1], title="Search closes")],
                                    {"merged": [{"ids": ["b", "e"], "cause": "one empty word"}]}, title="Release 4.2.0, a day later")
                self.assertEqual(self.comment(later)["payload"]["ticket"], key)

    def test_a_merged_bug_takes_the_bug_report_of_any_of_its_crashes(self):
        self.reported()
        later = self.review([bug("b", 80, title=SEARCH), bug("e", 110, title="Search closes")],
                            {"merged": [{"ids": ["e", "b"], "cause": "one empty word"}]}, title="Release 4.2.0, a day later")
        self.assertEqual((self.step(later), self.comment(later)["payload"]["ticket"]), ("comment", "ABC-12"))
        self.assertIn("between 110 and 190 users", self.comment(later)["payload"]["text"])

    def test_the_newest_bug_report_of_a_crash_is_the_one(self):
        self.reported()
        self.sim.feed(goal_created_event(self.sim.registry, "bug-investigation", SEARCH, source="test", actor="you", step="diagnose",
                                         inputs={"repo": "shop", "release": "4.2.0", "crash": "x", "crashes": ["b"]},
                                         links={"review": "bug-review:shop:4.2.0"},
                                         facts={"code": CODE, "bug": {"key": "ABC-40", "url": "https://t.example/browse/ABC-40"}}))
        later = self.review([bug("b", 110, title=SEARCH)], title="Release 4.2.0, a day later")
        self.assertEqual(self.comment(later)["payload"]["ticket"], "ABC-40")

    def test_a_bug_that_no_review_ranked_before_is_asked_about_though_it_has_a_bug_report(self):
        self.reported()
        self.sim.feed(goal_created_event(self.sim.registry, "bug-investigation", "A new one", source="test", actor="you", step="diagnose",
                                         inputs={"repo": "shop", "release": "4.2.0", "crash": "x", "crashes": ["d", ["b"]]},
                                         links={"review": "bug-review:shop:4.2.0"},
                                         facts={"code": CODE, "bug": {"key": "ABC-40", "url": "https://t.example/browse/ABC-40"}}))
        later = self.review([bug("d", 130, title="A new one")], title="Release 4.2.0, a day later")
        self.assertEqual((self.step(later), self.effects("jira.comment", later)), ("card", []), "nothing says that it got worse")
        self.assertEqual(self.facts(later)["review"]["worse"], [])

    def test_an_investigation_that_names_its_crashes_in_no_list_is_passed_over(self):
        self.reported()
        self.sim.feed(goal_created_event(self.sim.registry, "bug-investigation", SEARCH, source="test", actor="you", step="diagnose",
                                         inputs={"repo": "shop", "release": "4.2.0", "crash": "x", "crashes": "b"},
                                         links={"review": "bug-review:shop:4.2.0"},
                                         facts={"code": CODE, "bug": {"key": "ABC-40", "url": "https://t.example/browse/ABC-40"}}))
        later = self.review([bug("b", 110, title=SEARCH)], title="Release 4.2.0, a day later")
        self.assertEqual(self.comment(later)["payload"]["ticket"], "ABC-12")

    def test_without_the_trackers_pack_the_card_says_so_and_nothing_is_requested(self):
        self.start(packs=(CORE_PACK, PACK))
        self.review([bug("a", 120, title=CHECKOUT), bug("b", 60, title=SEARCH)])
        self.keep("G-1")
        self.sim.feed(goal_created_event(self.sim.registry, "bug-investigation", SEARCH, source="test", actor="you", step="diagnose",
                                         inputs={"repo": "shop", "release": "4.2.0", "crash": "https://c.example/b", "crashes": ["b"]},
                                         links={"review": "bug-review:shop:4.2.0"},
                                         facts={"code": CODE, "bug": {"key": "ABC-12", "url": "https://t.example/browse/ABC-12"}}))
        later = self.review([bug("b", 110, title=SEARCH), bug("d", 130, title="A new one")], title="Release 4.2.0, a day later")
        self.assertEqual(self.step(later), "card")
        self.assertEqual([e["kind"] for e in self.sim.store.goal_view(later, []).effects], [])
        text = self.card(later)["text"]
        for part in ("Worse than in an earlier review, with a bug report already (1)", "No tracker is connected, so no comment is posted",
                     "Its bug report is ABC-12"):
            self.assertIn(part, text)
        self.assertNotIn("after your tap", text)
        self.assertEqual([p["text"].split(":")[0] for p in self.card(later)["questions"]], ["P1 A new one"], "and no second investigation")


class TextTest(unittest.TestCase):
    """The plain code of it, on fixed inputs."""

    def setUp(self):
        self.h = hooks()
        self.config = {"min_users": 5, "min_share": 0.0005, "crash_free_target": 0.995, "review_cap": 5, "supported_releases": [], "min_os": ""}

    def test_a_review_that_was_ranked_before_this_reads_as_it_did(self):
        got = self.h.review_rank(numbers([bug("a", 120), bug("b", 3)]), NO_MARKS, self.config, {})
        self.assertNotIn("worse", got, "the rank itself knows no bug report")
        text = self.h.review_text("shop", "4.2.0", numbers([bug("a", 120), bug("b", 3)]), got, self.config)
        self.assertIn("2 crashes of it were read", text)
        self.assertNotIn("Worse than", text)

    def test_the_part_of_the_card_for_what_got_worse(self):
        got = self.h.review_rank(numbers([bug("a", 120), bug("b", 60)]), NO_MARKS, self.config, {"b": {"band": 3, "review": "G-1"}})
        (b,) = [x for x in got["ranked"] if x["ids"] == ["b"]]
        result = {**got, "ranked": [x for x in got["ranked"] if x is not b], "worse": [{**b, "report": {"key": "ABC-12", "url": "u", "goal": "G-2"}}]}
        for tracker, said in ((True, "A comment with the new numbers goes there, after your tap."), (False, "No tracker is connected, so no comment is posted.")):
            text = self.h.review_text("shop", "4.2.0", numbers([bug("a", 120), bug("b", 60)]), result, self.config, tracker)
            self.assertIn(f"Worse than in an earlier review, with a bug report already (1). {said} No second investigation starts.\n"
                          "- P2 Crash b: 60 users (0.6 %), 120 events. P2 by its share. It was P3 in G-1. https://c.example/b "
                          "Its bug report is ABC-12, of G-2.", text)
            self.assertIn("2 crashes of it were read", text)


class ListAsOneTest(ListTest):
    """The reports of a bug list are made as those of one investigation."""

    TWO = [entry(1), entry(2, "The total is wrong")]

    def to_reports_with(self, entries, text=SHOP + TRACKER, evidence=EVIDENCE, **diagnoses):
        """Every entry ticked and investigated, each with the evidence the script found."""
        self.to_card(entries, text=text)
        self.answer()
        for c in self.children():
            n = c["inputs"]["description"].partition("entry ")[2].partition(".")[0]
            d = found(title=c["title"], **diagnoses.get(f"b{n}", {}))
            self.report(BUILD, c["id"])
            self.report(goal=c["id"])
            self.report({"diagnosis": d, "report": {"title": d["title"], "text": "**Reproduction:** not verified"},
                         **({"evidence": {**evidence, "files": [p.replace("g2", c["id"].lower().replace("-", "")) for p in evidence["files"]]}}
                            if evidence else {})}, c["id"])
            if self.step(c["id"]) == "agree":
                self.tap("agree", c["id"])
        return self.step()

    def summary(self):
        return self.jobs("summary")[-1]["inputs"]["text"]

    def test_its_tickets_carry_the_team_the_labels_and_the_evidence_and_no_priority(self):
        self.assertEqual(self.to_reports_with(self.TWO, SHOP + MAPPED), "reports")
        self.answer()
        (e,) = self.effects("jira.create")
        self.assertEqual(e["payload"], {"tickets": [
            {"ref": "b1", "project": "ABC", "type": "Bug", "team": "Shop", "labels": ["crash", "from-roci"], "title": "Checkout closes the app",
             "description": "**Reproduction:** not verified", "format": "markdown", "attachments": [CRASH, SHOT]},
            {"ref": "b2", "project": "ABC", "type": "Bug", "team": "Shop", "labels": ["crash", "from-roci"], "title": "The total is wrong",
             "description": "**Reproduction:** not verified", "format": "markdown",
             "attachments": [CRASH.replace("g2", "g3"), SHOT]}]})

    def test_a_tracker_without_them_gets_neither_and_no_evidence_means_no_attachments(self):
        self.to_reports_with(self.TWO, evidence=None)
        self.answer()
        (e,) = self.effects("jira.create")
        self.assertEqual([sorted(t) for t in e["payload"]["tickets"]], [["description", "format", "project", "ref", "title", "type"]] * 2)

    def test_the_card_says_what_goes_along_with_each_and_what_does_not(self):
        self.to_reports_with(self.TWO[:1])
        text = self.parts()["b1"]["text"]
        for line in ("Attached: crash.md, shot.png.", "Not checked for identifiers of users, because it is no text: shot.png.",
                     "Not attached: evidence/issue.md (it holds what looks like an identifier of a user)."):
            self.assertIn(line, text)
        self.assertLess(text.index("**Reproduction:** not verified"), text.index("Attached:"))
        self.assertNotIn("Priority", text)

    def test_its_comment_is_that_of_one_investigation(self):
        """The same bug, once as an investigation with the issue in its form and once as the entry of a list that links the issue."""
        self.start(SHOP + MAPPED, title="Checkout")
        one = self.sim.start_goal("bug-investigation", title="Checkout", inputs={
            "repo": "shop", "release": "4.2.0", "crash": "", "issue": "ABC-7", "description": "", "good_release": "", "attachments": ""})
        d = found()
        report = {"title": d["title"], "text": "**Reproduction:** not verified"}
        self.report(BUILD, one)
        self.report(goal=one)
        self.report({"diagnosis": d, "report": report, "evidence": EVIDENCE}, one)
        self.tap("agree", one)
        self.tap("comment", one)
        (alone,) = self.effects("jira.comment", one)
        self.to_reports_with([entry(1, issue="https://t.example/browse/ABC-7")], SHOP + MAPPED)
        self.answer()
        (listed,) = self.effects("jira.comment")
        self.assertEqual(listed["payload"], alone["payload"])
        self.assertEqual(listed["payload"], {"ticket": "ABC-7", "text": "Checkout closes the app\n\n**Reproduction:** not verified", "attachments": [CRASH, SHOT]})
        self.assertEqual(self.effects("jira.create"), [])

    def test_a_file_the_tracker_did_not_take_is_named_in_the_summary(self):
        self.to_reports_with(self.TWO)
        self.answer()
        (e,) = self.effects("jira.create")
        made = {"created": [{"ref": "b1", "ticket": "ABC-9", "url": "https://t.example/browse/ABC-9"},
                            {"ref": "b2", "ticket": "ABC-10", "url": "https://t.example/browse/ABC-10"}],
                "not_attached": [{"ticket": "ABC-9", "file": SHOT}]}
        self.sim.feed({"type": "effect.approved", "actor": "you", "body": {"effect": e["id"], "via": "board"}})
        self.sim.feed({"type": "effect.failed", "actor": "core", "body": {
            "effect": e["id"], "error": "already created: b1 = ABC-9, b2 = ABC-10; not attached: /work/shot.png to ABC-9 (Jira answered 413: too large)",
            "attempt": 1, "retryable": False, "result": made}})
        self.assertEqual(self.step(), "summary", "both issues are there: nothing is created a second time")
        self.assertEqual(self.summary().splitlines()[2:], [
            "1. Checkout closes the app: fix. ABC-9 https://t.example/browse/ABC-9 Not attached: shot.png.",
            "2. The total is wrong: fix. ABC-10 https://t.example/browse/ABC-10"])

    def test_a_file_that_did_not_go_with_a_comment_is_named_too(self):
        self.to_reports_with([entry(1, issue="ABC-7")])
        self.answer()
        (e,) = self.effects("jira.comment")
        self.sim.feed({"type": "effect.approved", "actor": "you", "body": {"effect": e["id"], "via": "board"}})
        self.sim.feed({"type": "effect.failed", "actor": "core", "body": {
            "effect": e["id"], "error": "the comment is there; not attached: /work/shot.png to ABC-7 (Jira answered 413: too large)", "attempt": 1,
            "retryable": False, "result": {"comment": "https://t.example/browse/ABC-7?focusedCommentId=5", "not_attached": [{"ticket": "ABC-7", "file": SHOT}]}}})
        self.assertEqual(self.step(), "summary")
        self.assertEqual(self.summary().splitlines()[2:], [
            "1. Checkout closes the app: fix. A comment on ABC-7: https://t.example/browse/ABC-7?focusedCommentId=5 Not attached: shot.png."])

    def test_a_file_is_named_only_with_the_comment_it_belongs_to(self):
        """Two bugs whose messages link the same issue: each gets its comment, and one of them loses a file."""
        self.to_reports_with([entry(1, issue="ABC-7"), entry(2, "The total is wrong", issue="ABC-7")])
        self.answer()
        first, second = self.effects("jira.comment")
        self.send(first, {"comment": "https://t.example/browse/ABC-7?focusedCommentId=5"})
        self.sim.feed({"type": "effect.approved", "actor": "you", "body": {"effect": second["id"], "via": "board"}})
        self.sim.feed({"type": "effect.failed", "actor": "core", "body": {
            "effect": second["id"], "error": "the comment is there; not attached: /work/shot.png to ABC-7", "attempt": 1, "retryable": False,
            "result": {"comment": "https://t.example/browse/ABC-7?focusedCommentId=6", "not_attached": [{"ticket": "ABC-7", "file": SHOT}, "x", {"ticket": "ABC-7"}]}}})
        self.assertEqual(self.summary().splitlines()[2:], [
            "1. Checkout closes the app: fix. A comment on ABC-7: https://t.example/browse/ABC-7?focusedCommentId=5",
            "2. The total is wrong: fix. A comment on ABC-7: https://t.example/browse/ABC-7?focusedCommentId=6 Not attached: shot.png."])

    def test_a_report_that_an_open_bug_report_covers_is_on_the_card_and_not_ticked(self):
        """As one investigation with a parent creates nothing by itself for such a bug, the list does not either."""
        self.assertEqual(self.to_reports_with(self.TWO, b2={"covered": "ABC-3"}), "reports")
        self.assertEqual(self.ticked(), {"b1": "create", "b2": "skip"})
        self.assertIn("ABC-3, an open bug report, covers this bug.", self.parts()["b2"]["text"])
        self.assertNotIn("covers", self.parts()["b1"]["text"])
        self.answer()
        (e,) = self.effects("jira.create")
        self.assertEqual([t["ref"] for t in e["payload"]["tickets"]], ["b1"])

    def test_the_issue_its_message_links_does_not_count_as_covering_it(self):
        self.to_reports_with([entry(1, issue="ABC-7")], b1={"covered": "abc-7"})
        self.assertEqual(self.ticked(), {"b1": "create"})
        self.assertNotIn("covers", self.parts()["b1"]["text"])

