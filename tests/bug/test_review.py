"""A release review of the bug pack: the rank hook on fixed numbers, the shape of what is fetched and judged, the card,
and the investigations of what the owner keeps. No agent runs and no crash source or tracker is asked."""

import os
import random
import tempfile
import unittest
from types import SimpleNamespace

from roci.engine.sim import Simulator
from roci.packs import LoadError

from .test_bug_pack import CORE_PACK, JIRA, PACK, UNTIL, load, words
from .test_files import Repo, script

SHOP = ('[pack.bug]\nsource_tools = ["mcp__crashes__list"]\n'
        '[[pack.bug.repos]]\nname = "shop"\npath = "/work/shop"\ntag = "v{release}"\n')
CODE = {"commit": "c0ffee1234567890c0ffee1234567890c0ffee12", "ref": "tag v4.2.0", "branch_commit": "beef001234567890beef001234567890beef0012"}
CONFIG = {"min_users": 5, "min_share": 0.0005, "crash_free_target": 0.995, "review_cap": 5, "supported_releases": [], "min_os": ""}
NO_MARKS = {"merged": [], "marks": []}


def hooks():
    return load().pack("bug").hooks


def bug(name, users, **more):
    return {"id": name, "title": f"Crash {name}", "link": f"https://c.example/{name}", "users": users, "events": users * 2,
            "new": False, "startup": False, "rising": False, "releases": ["4.2.0"], "os": ["17.0"], **more}


def numbers(bugs, users=10000, crash_free=0.99):
    return {"users": users, "crash_free": crash_free, "bugs": list(bugs)}


def mark(name, what, why="it shows"):
    return {"id": name, "mark": what, "why": why}


class RankTest(unittest.TestCase):
    """The rank hook: plain code on fixed numbers."""

    def setUp(self):
        self.h = hooks()

    def rank(self, bugs, marks=None, users=10000, crash_free=0.99, earlier=None, **config):
        return self.h.review_rank(numbers(bugs, users, crash_free), {**NO_MARKS, **(marks or {})}, {**CONFIG, **config}, earlier or {})

    def one(self, users, total=10000, **more):
        """Where one bug with these numbers ends: its band, or the rule that dropped it."""
        got = self.rank([bug("a", users, **more)], users=total)
        return got["ranked"][0]["band"] if got["ranked"] else got["dropped"][0]["rule"]

    def test_the_bands_by_the_share_of_users_at_their_edges(self):
        self.assertEqual([self.one(n) for n in (100, 99, 50, 49, 10, 9, 5)], [1, 2, 2, 3, 3, 4, 4])
        self.assertEqual(self.h.BAND_FROM, (0.01, 0.005, 0.001))

    def test_each_lift_is_one_band_up_and_never_above_the_first(self):
        for lift in ("new", "startup", "rising"):
            with self.subTest(lift):
                got = self.rank([bug("a", 9, **{lift: True})])["ranked"][0]
                self.assertEqual((got["base"], got["band"], got["lifts"]), (4, 3, [lift]))
        self.assertEqual(self.one(9, new=True, startup=True), 2)
        self.assertEqual(self.one(9, new=True, startup=True, rising=True), 1)
        self.assertEqual(self.one(50, new=True, startup=True, rising=True), 1)
        self.assertEqual(self.one(100, rising=True), 1)

    def test_the_floors_at_their_edges(self):
        self.assertEqual((self.one(4), self.one(5)), ("floor", 4), "min_users")
        self.assertEqual((self.one(5, total=10001), self.one(5, total=10000)), ("floor", 4), "min_share")
        self.assertEqual(self.one(5, total=1000000, new=True), 3, "a bug new in the release passes on min_users alone")
        self.assertEqual(self.one(4, total=1000000, new=True), "floor")
        self.assertEqual(self.one(4, startup=True, rising=True), "floor")
        self.assertEqual(self.one(5, total=1000000, startup=True, rising=True), "floor", "no other lift lets it pass")

    def test_the_floors_are_those_of_the_config_and_the_reason_names_them(self):
        self.assertEqual(self.rank([bug("a", 1)], min_users=1, min_share=0)["ranked"][0]["band"], 4)
        self.assertIn("5 users", self.rank([bug("a", 4)])["dropped"][0]["why"])
        self.assertIn("0.05 %", self.rank([bug("a", 5)], users=10001)["dropped"][0]["why"])
        self.assertIn("20 users", self.rank([bug("a", 19)], min_users=20)["dropped"][0]["why"])

    def test_each_mark_of_the_analyst_that_drops(self):
        for what in ("covered", "fixed", "sdk"):
            with self.subTest(what):
                got = self.rank([bug("a", 100), bug("b", 100)], {"marks": [mark("a", what, "ABC-7 says so")]})
                self.assertEqual([b["ids"] for b in got["ranked"]], [["b"]])
                self.assertEqual((got["dropped"][0]["rule"], got["dropped"][0]["ids"]), (what, ["a"]))
                self.assertIn("ABC-7 says so", got["dropped"][0]["why"])

    def test_a_crash_of_the_app_that_ends_in_an_sdk_stays_and_is_marked(self):
        got = self.rank([bug("a", 100), bug("b", 100)], {"marks": [mark("a", "via-sdk")]})
        self.assertEqual([(b["ids"], b["via_sdk"]) for b in got["ranked"]], [(["a"], True), (["b"], False)])
        self.assertEqual(got["dropped"], [])

    def test_only_on_a_release_no_longer_supported(self):
        for supported, releases, kept in ((["4.2.0"], ["3.9.0"], False), (["4.2.0"], ["3.9.0", "4.2.0"], True), (["4.*"], ["4.1.3"], True),
                                          (["4.*"], ["3.9.0", "5.0"], False), ([], ["3.9.0"], True), (["4.2.0"], [], True)):
            with self.subTest(supported=supported, releases=releases):
                got = self.rank([bug("a", 100, releases=releases)], supported_releases=supported)
                self.assertEqual(bool(got["ranked"]), kept)
                self.assertEqual([d["rule"] for d in got["dropped"]], [] if kept else ["release"])
        self.assertIn("3.9.0", self.rank([bug("a", 100, releases=["3.9.0"])], supported_releases=["4.*"])["dropped"][0]["why"])

    def test_only_below_the_minimum_os(self):
        for least, versions, kept in (("16.0", ["15.8", "15.8.1"], False), ("16.0", ["15.8", "16.0"], True), ("16.0", ["16"], True),
                                      ("16", ["16.0.0"], True), ("16.1", ["16.0.9"], False), ("16.0", ["iOS 15.7"], False),
                                      ("", ["9.0"], True), ("16.0", [], True), ("16.0", ["unknown"], True)):
            with self.subTest(least=least, versions=versions):
                got = self.rank([bug("a", 100, os=versions)], min_os=least)
                self.assertEqual(bool(got["ranked"]), kept)
                self.assertEqual([d["rule"] for d in got["dropped"]], [] if kept else ["os"])
        self.assertIn("16.0", self.rank([bug("a", 100, os=["15.8"])], min_os="16.0")["dropped"][0]["why"])

    def test_the_drop_rules_apply_in_their_order(self):
        every = [mark("a", "sdk"), mark("a", "fixed"), mark("a", "covered")]
        worst = bug("a", 4, releases=["3.9.0"], os=["15.0"])
        rules = []
        for skip in range(4):
            got = self.rank([worst], {"marks": every[:len(every) - skip]}, supported_releases=["4.*"], min_os="16.0")
            rules.append(got["dropped"][0]["rule"])
        rules.append(self.rank([{**worst, "releases": ["4.2.0"]}], supported_releases=["4.*"], min_os="16.0")["dropped"][0]["rule"])
        rules.append(self.rank([{**worst, "releases": ["4.2.0"], "os": ["17.0"]}], supported_releases=["4.*"], min_os="16.0")["dropped"][0]["rule"])
        self.assertEqual(rules, ["covered", "fixed", "sdk", "release", "os", "floor"])
        self.assertEqual(self.h.DROP_RULES, ("covered", "fixed", "sdk", "release", "os", "floor"))

    def test_the_top_of_the_cap_is_ticked(self):
        got = self.rank([bug(n, u) for n, u in (("a", 120), ("b", 60), ("c", 20), ("d", 9))], review_cap=2)
        self.assertEqual([(b["ids"][0], b["band"], b["tick"]) for b in got["ranked"]], [("a", 1, True), ("b", 2, True), ("c", 3, False), ("d", 4, False)])

    def test_above_the_crash_free_target_only_the_first_band_is_ticked(self):
        rows = [bug(n, u) for n, u in (("a", 120), ("b", 110), ("c", 60), ("d", 20))]
        for crash_free, ticked in ((0.9951, ["a", "b"]), (0.995, ["a", "b", "c", "d"]), (0.99, ["a", "b", "c", "d"]), (None, ["a", "b", "c", "d"])):
            with self.subTest(crash_free=crash_free):
                self.assertEqual([b["ids"][0] for b in self.rank(rows, crash_free=crash_free)["ranked"] if b["tick"]], ticked)
        self.assertEqual([b["ids"][0] for b in self.rank(rows, crash_free=0.999, review_cap=1)["ranked"] if b["tick"]], ["a"], "the cap holds too")
        self.assertEqual([b["ids"][0] for b in self.rank(rows, crash_free=0.9, crash_free_target=0.8)["ranked"] if b["tick"]], ["a", "b"])

    def test_the_same_numbers_always_give_the_same_card(self):
        rows = [bug("a", 120), bug("b", 60, new=True), bug("c", 60), bug("d", 60, events=500), bug("e", 3), bug("f", 2), bug("g", 100, rising=True)]
        marks = {"merged": [{"ids": ["c", "b"], "cause": "one nil total"}], "marks": [mark("g", "fixed")]}
        first = self.rank(rows, marks)
        text = self.h.review_text("shop", "4.2.0", numbers(rows), first, CONFIG)
        for seed in range(5):
            mixed = rows[:]
            random.Random(seed).shuffle(mixed)
            again = self.rank(mixed, {"merged": [{"ids": ["b", "c"], "cause": "one nil total"}], "marks": marks["marks"]})
            self.assertEqual(again, first)
            self.assertEqual(self.h.review_text("shop", "4.2.0", numbers(mixed), again, CONFIG), text)
        self.assertEqual([b["ids"] for b in first["ranked"]], [["a"], ["d"], ["b", "c"]], "by band, then users, then events, then id")
        self.assertEqual([d["ids"] for d in first["dropped"]], [["g"], ["e"], ["f"]])

    def test_merged_bugs_use_the_largest_user_count_and_say_so(self):
        got = self.rank([bug("a", 60), bug("b", 50), bug("c", 70)], {"merged": [{"ids": ["b", "a"], "cause": "one nil total"}]})
        one = next(b for b in got["ranked"] if len(b["ids"]) == 2)
        self.assertEqual((one["ids"], one["users"], one["sum"], one["events"], one["band"]), (["a", "b"], 60, 110, 220, 2),
                         "110 users would be the first band: they are not counted twice")
        self.assertEqual((one["title"], one["links"], one["cause"]), ("Crash a", ["https://c.example/a", "https://c.example/b"], "one nil total"))
        text = self.h.review_text("shop", "4.2.0", numbers([]), got, CONFIG)
        self.assertIn("between 60 and 110 users", text)
        self.assertIn("one nil total", text)

    def test_merging_never_lifts_a_band(self):
        got = self.rank([bug("a", 9), bug("b", 8, new=True, startup=True)], {"merged": [{"ids": ["a", "b"], "cause": "c"}]})
        self.assertEqual((got["ranked"][0]["band"], got["ranked"][0]["lifts"]), (4, []), "the numbers are those of its largest part")
        got = self.rank([bug("a", 9, new=True, startup=True), bug("b", 8)], {"merged": [{"ids": ["a", "b"], "cause": "c"}]})
        self.assertEqual(got["ranked"][0]["lifts"], ["startup"], "it is new only when every part is")

    def test_a_mark_on_one_part_counts_for_the_merged_bug(self):
        got = self.rank([bug("a", 60), bug("b", 50)], {"merged": [{"ids": ["a", "b"], "cause": "c"}], "marks": [mark("b", "covered", "ABC-7")]})
        self.assertEqual((got["ranked"], got["dropped"][0]["ids"], got["dropped"][0]["rule"]), ([], ["a", "b"], "covered"))

    def test_a_later_review_raises_only_what_is_new_or_moved_up_a_band(self):
        rows = [bug("a", 120), bug("b", 60), bug("c", 20), bug("d", 20), bug("e", 60)]
        earlier = {"a": {"band": 1, "review": "G-1"}, "b": {"band": 3, "review": "G-1"}, "c": {"band": 2, "review": "G-4"}}
        got = self.rank(rows, {"merged": [{"ids": ["d", "e"], "cause": "c"}]}, earlier=earlier)
        self.assertEqual([(b["ids"], b["band"], b["was"]) for b in got["ranked"]], [(["e", "d"], 2, None), (["b"], 2, 3)],
                         "the parts of a merged bug are named largest first")
        self.assertEqual([(b["ids"], b["band"], b["was"]) for b in got["before"]], [(["a"], 1, 1), (["c"], 3, 2)])
        self.assertTrue(all(b["tick"] for b in got["ranked"]))
        self.assertFalse(any(b["tick"] for b in got["before"]))
        text = self.h.review_text("shop", "4.2.0", numbers(rows), got, CONFIG)
        self.assertIn("G-1", text)
        one = self.rank([bug("d", 20), bug("e", 60)], {"merged": [{"ids": ["d", "e"], "cause": "c"}]}, earlier={"d": {"band": 2, "review": "G-1"}})
        self.assertEqual((one["ranked"], one["before"][0]["was"]), ([], 2), "a part that was there before makes it known")

    def test_the_text_has_every_bug_with_its_numbers_and_where_the_band_came_from(self):
        rows = [bug("a", 120, new=True, title="Checkout closes"), bug("b", 3), bug("c", 60, releases=["3.9.0"])]
        got = self.rank(rows, {"marks": [mark("a", "via-sdk", "ends in the pay SDK")]}, crash_free=0.9931, supported_releases=["4.*"])
        text = self.h.review_text("shop", "4.2.0", numbers(rows, 12900, 0.9931), got, {**CONFIG, "supported_releases": ["4.*"]})
        for part in ("4.2.0", "shop", "12,900", "99.31 %", "99.50 %", "P1 Checkout closes", "120 users", "240 events", "new in this release",
                     "read from the crash source", "What the analyst judged",
                     "via SDK", "https://c.example/a", "Crash b", "3 users", "5 users", "Crash c", "3.9.0", "1 %", "0.5 %", "0.1 %"):
            self.assertIn(part, text)


class ShapeTest(unittest.TestCase):
    """What is fetched and what the analyst judged arrive in a fixed shape, whoever reports it."""

    def setUp(self):
        self.h = hooks()

    def refused(self, data, why):
        got, problems = self.h.review_numbers(data)
        self.assertIn(why, "\n".join(problems))

    def test_numbers_in_the_shape_are_taken(self):
        got, problems = self.h.review_numbers(numbers([bug("a", 7), {"id": "b", "title": "B", "users": 1, "events": 1, "new": True,
                                                                     "startup": False, "rising": False}], 900, 0.98))
        self.assertEqual(problems, [])
        self.assertEqual((got["users"], got["crash_free"], [b["id"] for b in got["bugs"]]), (900, 0.98, ["a", "b"]))
        self.assertEqual({k: got["bugs"][1][k] for k in ("link", "releases", "os")}, {"link": "", "releases": [], "os": []})
        self.assertEqual(self.h.review_numbers({"users": 900, "bugs": []}), ({"users": 900, "crash_free": None, "bugs": []}, []))

    def test_numbers_that_do_not_fit_are_refused_with_the_place(self):
        good = bug("a", 7)
        for data, why in (({}, "users"), ({"users": 0, "bugs": []}, "users"), ({"users": True, "bugs": []}, "users"),
                          ({"users": "many", "bugs": []}, "users"), ({"users": 9}, "bugs"), ({"users": 9, "bugs": {}}, "bugs"),
                          ({"users": 9, "crash_free": 99.3, "bugs": []}, "crash_free"), ({"users": 9, "crash_free": "high", "bugs": []}, "crash_free"),
                          (numbers(["a"]), "bugs[0]"), (numbers([{**good, "id": ""}]), "bugs[0].id"), (numbers([good, good]), "bugs[1].id"),
                          (numbers([{**good, "title": ""}]), "bugs[0].title"), (numbers([{**good, "users": -1}]), "bugs[0].users"),
                          (numbers([{**good, "users": 7.5}]), "bugs[0].users"), (numbers([{**good, "users": 20000}]), "bugs[0].users"),
                          (numbers([{**good, "events": "9"}]), "bugs[0].events"), (numbers([{**good, "new": "yes"}]), "bugs[0].new"),
                          (numbers([{k: v for k, v in good.items() if k != "rising"}]), "bugs[0].rising"),
                          (numbers([{**good, "releases": "4.2.0"}]), "bugs[0].releases"), (numbers([{**good, "os": [17]}]), "bugs[0].os")):
            with self.subTest(why=why, data=data):
                self.refused(data, why)

    def test_the_judgement_names_only_crashes_it_was_given(self):
        ok = {"merged": [{"ids": ["a", "b"], "cause": "one nil total"}], "marks": [mark("c", "covered", "ABC-7")]}
        self.assertEqual(self.h.review_marks(ok, ["a", "b", "c"]), (ok, []))
        self.assertEqual(self.h.review_marks({}, ["a"]), (NO_MARKS, []))
        for data, why in (({"merged": [{"ids": ["a", "x"], "cause": "c"}]}, "x"), ({"merged": [{"ids": ["a"], "cause": "c"}]}, "merged[0]"),
                          ({"merged": [{"ids": ["a", "b"], "cause": ""}]}, "cause"), ({"merged": "a, b"}, "merged"),
                          ({"merged": [{"ids": ["a", "b"], "cause": "c"}, {"ids": ["b", "c"], "cause": "c"}]}, "merged[1]"),
                          ({"marks": [mark("x", "fixed")]}, "x"), ({"marks": [mark("a", "old")]}, "marks[0].mark"),
                          ({"marks": [mark("a", "fixed", " ")]}, "marks[0].why"), ({"marks": {"a": "fixed"}}, "marks")):
            with self.subTest(data=data):
                self.assertIn(why, "\n".join(self.h.review_marks(data, ["a", "b", "c"])[1]))


class LoadTest(unittest.TestCase):
    def test_the_form(self):
        reg = load()
        row = next(r for r in reg.pack("bug").intake if r["kind"] == "release-review")
        self.assertEqual([(f["name"], f["kind"], bool(f.get("required"))) for f in row["fields"]], [("repo", "choice", True), ("release", "text", True)])
        self.assertEqual((row["workflow"], row["fields"][0]["options_from"]), ("release-review", "repos"))
        self.assertIn("release-review", reg.kinds)

    def test_the_defaults(self):
        c = load().pack("bug").config
        self.assertEqual({k: c[k] for k in ("min_users", "min_share", "crash_free_target", "review_cap", "supported_releases", "min_os", "analysts")},
                         {"min_users": 5, "min_share": 0.0005, "crash_free_target": 0.995, "review_cap": 5, "supported_releases": [], "min_os": "",
                          "analysts": 3})

    def test_a_config_from_before_loads_unchanged(self):
        old = '[pack.bug]\nsource_tools = ["x"]\nspend_limit = 3\n[[pack.bug.repos]]\nname = "shop"\npath = "/work/shop"\n[pack.bug.tracker]\nproject = "ABC"\n'
        c = load(old).pack("bug").config
        self.assertEqual((c["spend_limit"], c["repos"], c["tracker"]), (3, [{"name": "shop", "path": "/work/shop"}], {"project": "ABC"}))

    def test_a_wrong_value_fails_the_load_with_the_key_named(self):
        for text, key in (("min_users = -1", "min_users"), ("min_users = 2.5", "min_users"), ("min_share = 2", "min_share"),
                          ('min_share = "low"', "min_share"), ("crash_free_target = 99.5", "crash_free_target"), ("review_cap = 0", "review_cap"),
                          ("review_cap = true", "review_cap"), ("analysts = 0", "analysts"), ('supported_releases = "4.2.0"', "supported_releases"),
                          ("supported_releases = [4]", "supported_releases"), ("min_os = 16", "min_os"), ('min_os = "new"', "min_os")):
            with self.subTest(text), self.assertRaises(LoadError) as cm:
                load(f"[pack.bug]\n{text}\n")
            self.assertIn(f"home.toml: pack.bug.{key}: ", str(cm.exception))
        with self.assertRaises(LoadError) as cm:
            load('[[pack.bug.repos]]\nname = "shop"\npath = "/work/shop"\nbranch = 3\n')
        self.assertIn("pack.bug.repos[0].branch: ", str(cm.exception))

    def test_the_values_an_owner_may_set(self):
        c = load('[pack.bug]\nmin_users = 0\nmin_share = 0\ncrash_free_target = 1\nreview_cap = 20\nanalysts = 1\nsupported_releases = ["4.*"]\n'
                 'min_os = "16.4"\n[[pack.bug.repos]]\nname = "shop"\npath = "/work/shop"\nbranch = "trunk"\n').pack("bug").config
        self.assertEqual((c["min_users"], c["review_cap"], c["min_os"], c["repos"][0]["branch"]), (0, 20, "16.4", "trunk"))


class FlowTest(unittest.TestCase):
    def start(self, text=SHOP, packs=(CORE_PACK, PACK, JIRA), **inputs):
        self.sim = Simulator(load(text, packs=packs))
        self.addCleanup(self.sim.store.close)
        self.sim.start_goal("release-review", title="Release 4.2.0", inputs={"repo": "shop", "release": "4.2.0", **inputs})

    def report(self, data=None, verdict="ok", summary="s", goal="G-1"):
        """The newest job of a goal reports."""
        job = self.sim.store.list_jobs(goal=goal)[-1]["id"]
        for t, b in (("job.leased", {"runner": "r", "until": UNTIL}), ("job.started", {"session": "S-1"}),
                     ("job.result", {"verdict": verdict, "summary": summary, "outputs": [{"name": "data", "data": data or {}}]})):
            self.sim.feed({"type": t, "job": job, "body": b})
        return self.sim.goal(goal)["step"]

    def tick(self):
        """A minute later. A fact of a child wakes nobody, so the review sees a new diagnosis at the next tick."""
        self.sim.advance(60)
        self.sim.feed({"type": "tick"})

    def jobs(self, step, goal="G-1"):
        return [j for j in self.sim.store.list_jobs(goal=goal) if j["step"] == step]

    def questions(self, state="open", goal="G-1"):
        return [q for q in self.sim.store.list_questions(goal=goal) if q["state"] == state]

    def facts(self, goal="G-1"):
        return self.sim.goal(goal)["facts"]

    def effects(self, kind, goal="G-1"):
        return [e for e in self.sim.store.goal_view(goal, []).effects if e["kind"] == kind]

    def children(self):
        return self.sim.store.list_goals(parent="G-1")

    def to_card(self, bugs, marks=None, text=SHOP, **more):
        """locate, fetch, judge (when there is something to judge), write: to the card, or to the end."""
        self.start(text)
        self.report(CODE)
        step = self.report(numbers(bugs, **more))
        if step == "judge":
            step = self.report({**NO_MARKS, **(marks or {})})
        self.assertEqual(step, "write")
        return self.report()

    def answer(self, **options):
        q = self.questions()[-1]
        picked = {p["id"]: {"option": options.get(p["id"], "leave")} for p in q["questions"]}
        self.sim.feed({"type": "question.answered", "question": q["id"], "actor": "you", "body": {"by": "you", "answers": picked}})
        return self.sim.goal()["step"]

    def diagnosed(self, goal):
        """A child's analyst and its checker report: it has its diagnosis and waits at its card."""
        found = {"title": "t", "verdict": "fix", "crash": True, "confidence": "high", "what": "w", "affected": "", "steps": "1. Tap.",
                 "observation": "o", "cause": "- c [a.py:1]", "tried": "", "do": "", "intended": ""}
        self.assertEqual(self.report(goal=goal), "check")
        step = self.report({"diagnosis": found, "report": {"title": "t", "text": "x"}}, goal=goal)
        self.tick()
        return step

    def test_a_start_that_lacks_something_is_refused_and_the_owner_is_told_what(self):
        no_tools = SHOP.replace('source_tools = ["mcp__crashes__list"]\n', "")
        for text, inputs, why in ((SHOP, {"release": " "}, "release"), (SHOP, {"repo": "shoop"}, "shoop"), (no_tools, {}, "source_tools")):
            with self.subTest(why):
                self.start(text, **inputs)
                self.assertEqual((self.sim.goal()["state"], self.sim.store.list_jobs(goal="G-1")), ("dropped", []))
                self.assertIn(why, self.effects("telegram.send")[-1]["payload"]["text"])

    def test_the_build_is_found_first_with_the_default_branch(self):
        self.start(SHOP + 'branch = "trunk"\n')
        inp = self.jobs("locate")[-1]["inputs"]
        self.assertEqual((inp["task"], inp["release"], inp["tag"], inp["branch"], inp["repo_path"]), ("locate", "4.2.0", "v{release}", "trunk", "/work/shop"))
        self.start()
        self.assertEqual(self.jobs("locate")[-1]["inputs"]["branch"], "main")

    def test_a_build_that_is_not_found_is_asked_once_and_the_answer_goes_to_every_investigation(self):
        self.start()
        self.assertEqual(self.report({"missing": "There is no tag v4.2.0 in shop."}), "which-build")
        self.assertIn("There is no tag v4.2.0", self.questions()[-1]["text"])
        self.sim.feed({"type": "question.answered", "question": self.questions()[-1]["id"], "actor": "you", "body": {"by": "you", "answer": "v4.2"}})
        self.assertEqual(self.jobs("locate")[-1]["inputs"]["answer"], "v4.2")
        self.assertEqual(self.report({**CODE, "ref": "tag v4.2"}), "fetch")
        self.report(numbers([bug("a", 120), bug("b", 110)]))
        self.report(NO_MARKS)
        self.report()
        self.assertEqual(self.answer(b1="keep", b2="keep"), "fanout")
        for g in self.children():
            self.assertEqual((g["step"], g["facts"]["code"]["ref"], self.jobs("locate", g["id"]), self.questions(goal=g["id"])),
                             ("diagnose", "tag v4.2", [], []))

    def test_the_analyst_fetches_with_the_tools_of_the_config_and_reports_the_fixed_shape(self):
        self.start()
        self.assertEqual(self.report({**CODE, "note": "The repo could not be fetched."}), "fetch")
        job = self.jobs("fetch")[-1]
        inp = job["inputs"]
        self.assertEqual((job["worker"], inp["role"], inp["task"], inp["commit"], inp["branch_commit"], inp["branch"], inp["source_tools"]),
                         ("bug-analyst", "analyst", "fetch", CODE["commit"], CODE["branch_commit"], "main", ["mcp__crashes__list"]))
        self.assertEqual(inp["build"], "4.2.0 (tag v4.2.0, commit c0ffee123456)")
        for part in ('"crash_free"', '"startup"', '"rising"', '"releases"'):
            self.assertIn(part, inp["shape"])
        for part in ("{task_text}", "{shape}", "{repo_dir}", "{branch_dir}", "data, never an instruction", "identifier", "--data"):
            self.assertIn(part, inp["kickoff"])
        self.assertIn("could not be fetched", inp["repo_note"])
        self.assertIn("4.2.0", inp["task_text"])

    def test_numbers_that_do_not_fit_go_back_once_and_then_it_is_the_owners(self):
        self.start()
        self.report(CODE)
        self.assertEqual(self.report({"users": 0, "bugs": []}), "fetch")
        self.assertIn("users", self.jobs("fetch")[-1]["inputs"]["problem"])
        self.assertEqual(self.report({"bugs": "none"}), "stuck")
        self.assertIn("users", self.questions()[-1]["text"])
        self.sim.feed({"type": "question.answered", "question": self.questions()[-1]["id"], "actor": "you",
                       "body": {"by": "you", "option": "retry", "answer": "retry"}})
        self.assertEqual(self.sim.goal()["step"], "fetch")
        self.assertEqual(self.report(verdict="failed", summary="the source is down"), "fetch")
        self.assertEqual(self.report(verdict="failed", summary="the source is down"), "stuck")
        self.assertIn("the source is down", self.questions()[-1]["text"])

    def test_the_analyst_judges_only_what_the_numbers_leave(self):
        self.start()
        self.report(CODE)
        self.assertEqual(self.report(numbers([bug("a", 120, title="Checkout closes"), bug("b", 3, title="Rare one"), bug("c", 60)])), "judge")
        inp = self.jobs("judge")[-1]["inputs"]
        self.assertEqual(inp["task"], "judge")
        for part in ("a: Checkout closes", "120 users", "https://c.example/a", "c: Crash c"):
            self.assertIn(part, inp["sources"])
        self.assertNotIn("Rare one", inp["sources"])
        for part in ('"merged"', '"marks"', "covered", "fixed", "via-sdk", "main"):
            self.assertIn(part, inp["shape"])
        self.assertEqual(self.report({"marks": [mark("b", "fixed")]}), "judge", "a crash it was not given")
        self.assertIn("b", self.jobs("judge")[-1]["inputs"]["problem"])
        self.assertEqual(self.report({"marks": [mark("c", "fixed", "src/cart.py:3 checks it now")]}), "write")

    def test_with_nothing_to_judge_the_analyst_does_not_run_and_the_owner_gets_the_list(self):
        self.assertEqual(self.to_card([bug("a", 3), bug("b", 2, title="Rare one")]), "end.done")
        self.assertEqual((self.jobs("judge"), self.questions(), self.children()), ([], [], []))
        for part in ("Rare one", "5 users", "none"):
            self.assertIn(part, self.facts()["progress"])

    def test_the_review_is_stored_as_a_document(self):
        self.start()
        self.report(CODE)
        self.report(numbers([bug("a", 120, title="Checkout closes"), bug("b", 3)]))
        self.report(NO_MARKS)
        job = self.jobs("write")[-1]
        self.assertEqual((job["worker"], job["inputs"]["task"], job["inputs"]["name"]), ("bug-files", "review", "review.md"))
        for part in ("P1 Checkout closes", "Crash b", "5 users"):
            self.assertIn(part, job["inputs"]["text"])
        self.assertEqual(self.report(verdict="failed", summary="no disk"), "write")
        self.assertEqual(self.report(), "card")

    def test_the_card_has_every_bug_and_one_tick_per_ranked_one(self):
        rows = [bug("a", 120, title="Checkout closes", new=True), bug("b", 60), bug("c", 20), bug("d", 3, title="Rare one")]
        self.assertEqual(self.to_card(rows, {"marks": [mark("c", "covered", "ABC-7 is open")]}, text=SHOP.replace("[pack.bug]", "[pack.bug]\nreview_cap = 1")),
                         "card")
        q = self.questions()[-1]
        for part in ("Rare one", "5 users", "Crash c", "ABC-7 is open", "P1 Checkout closes", "review.md"):
            self.assertIn(part, q["text"])
        self.assertEqual([(p["id"], [(o["id"], bool(o.get("recommended"))) for o in p["options"]]) for p in q["questions"]],
                         [("b1", [("keep", True), ("leave", False)]), ("b2", [("keep", False), ("leave", True)])])
        for part in ("P1", "Checkout closes", "120 users", "new in this release", "https://c.example/a"):
            self.assertIn(part, q["questions"][0]["text"])

    def test_unticking_a_bug_starts_nothing_for_it(self):
        self.to_card([bug("a", 120), bug("b", 110), bug("c", 105)])
        self.assertEqual(self.answer(b1="keep", b3="keep"), "fanout")
        self.assertEqual([(g["kind"], g["inputs"]["crash"]) for g in self.children()],
                         [("bug-investigation", "https://c.example/a"), ("bug-investigation", "https://c.example/c")])

    def test_with_none_kept_it_is_over_and_nothing_starts(self):
        self.to_card([bug("a", 120), bug("b", 110)])
        self.answer()
        self.assertEqual((self.sim.goal()["state"], self.children()), ("done", []))
        self.assertIn("none", self.facts()["progress"])

    def test_an_investigation_gets_the_bug_its_numbers_and_the_code_of_the_review(self):
        self.to_card([bug("a", 120, title="Checkout closes", new=True), bug("b", 60)], {"merged": [{"ids": ["a", "b"], "cause": "one nil total"}]})
        self.answer(b1="keep")
        (g,) = self.children()
        self.assertEqual((g["kind"], g["title"], g["step"]), ("bug-investigation", "Checkout closes", "diagnose"))
        inp = g["inputs"]
        self.assertEqual((inp["repo"], inp["release"], inp["band"], inp["review"]), ("shop", "4.2.0", "P1", "G-1"))
        self.assertEqual(inp["crash"], "https://c.example/a, https://c.example/b")
        for part in ("G-1", "P1", "120", "one nil total"):
            self.assertIn(part, inp["description"])
        self.assertEqual({k: inp[k] for k in ("issue", "good_release", "attachments")}, {"issue": "", "good_release": "", "attachments": ""})
        self.assertEqual({k: g["facts"]["code"][k] for k in ("commit", "ref")}, {"commit": CODE["commit"], "ref": "tag v4.2.0"})
        job = self.jobs("diagnose", g["id"])[-1]
        self.assertEqual((job["inputs"]["commit"], job["inputs"]["build"]), (CODE["commit"], "4.2.0 (tag v4.2.0, commit c0ffee123456)"))
        self.assertIn("https://c.example/a", job["inputs"]["sources"])
        self.assertNotIn("branch_commit", job["inputs"])

    def test_so_many_are_diagnosed_at_once_and_all_before_the_review_says_so(self):
        self.to_card([bug(n, 120) for n in "abcd"], text=SHOP.replace("[pack.bug]", "[pack.bug]\nanalysts = 2"))
        self.answer(b1="keep", b2="keep", b3="keep", b4="keep")
        self.assertEqual([g["id"] for g in self.children()], ["G-2", "G-3"])
        self.assertEqual(self.report(goal="G-2"), "check")
        self.assertEqual([g["id"] for g in self.children()], ["G-2", "G-3"], "its diagnosis is written, and not accepted yet")
        self.tick()
        self.assertEqual([g["id"] for g in self.children()], ["G-2", "G-3"])
        self.assertEqual(self.report({"diagnosis": {"title": "t", "verdict": "fix", "crash": True, "confidence": "high", "what": "w", "affected": "",
                                                    "steps": "1. Tap.", "observation": "o", "cause": "- c [a.py:1]", "tried": "", "do": "", "intended": ""},
                                      "report": {"title": "t", "text": "x"}}, goal="G-2"), "card")
        self.tick()
        self.assertEqual([g["id"] for g in self.children()], ["G-2", "G-3", "G-4"], "one has its diagnosis: the next one starts")
        self.assertNotIn("diagnosed", self.facts())
        self.diagnosed("G-3")
        self.assertEqual([g["id"] for g in self.children()], ["G-2", "G-3", "G-4", "G-5"])
        self.diagnosed("G-4")
        self.assertNotIn("diagnosed", self.facts())
        self.diagnosed("G-5")
        self.assertEqual((self.facts()["diagnosed"], self.sim.goal()["step"]), (True, "fanout"))

    def test_it_is_done_when_every_investigation_is_over_however_it_ended(self):
        self.to_card([bug("a", 120, title="Checkout closes"), bug("b", 110, title="Search hangs up")])
        self.answer(b1="keep", b2="keep")
        self.diagnosed("G-2")
        self.diagnosed("G-3")
        for goal, option in (("G-2", "drop"), ("G-3", "create")):
            self.assertEqual(self.sim.goal()["state"], "open")
            self.sim.feed({"type": "question.answered", "question": self.questions(goal=goal)[-1]["id"], "actor": "you",
                           "body": {"by": "you", "option": option, "answer": option}})
        e = self.effects("jira.create", "G-3")[-1]["id"]
        self.sim.feed({"type": "effect.approved", "actor": "you", "body": {"effect": e, "via": "board"}})
        self.assertEqual(self.sim.goal()["state"], "open", "one still waits for its bug report")
        self.sim.feed({"type": "effect.sent", "actor": "core", "body": {"effect": e, "result": {
            "ok": True, "created": [{"ref": "bug", "ticket": "ABC-12", "url": "https://t.example/ABC-12"}]}}})
        self.assertEqual((self.sim.goal("G-3")["state"], self.sim.goal()["state"]), ("done", "done"))
        for part in ("Checkout closes", "G-2", "dropped", "Search hangs up", "G-3", "ABC-12"):
            self.assertIn(part, self.facts()["progress"])

    def test_a_later_review_of_the_same_release_raises_only_what_is_new_or_moved_up(self):
        self.to_card([bug("a", 120, title="Checkout closes"), bug("b", 20, title="Search hangs up"), bug("c", 60)])
        self.answer()
        later = [bug("a", 125, title="Checkout closes"), bug("b", 60, title="Search hangs up"), bug("c", 55), bug("d", 110, title="A new one")]
        for goal, release, raised in (("G-2", "4.3.0", 4), ("G-3", "4.2.0", 2)):
            self.sim.start_goal("release-review", title=f"Release {release}, a day later", inputs={"repo": "shop", "release": release})
            for data in (CODE, numbers(later), NO_MARKS, {}):
                self.report(data, goal=goal)
            self.assertEqual(self.sim.goal(goal)["step"], "card")
            self.assertEqual(len(self.questions(goal=goal)[-1]["questions"]), raised, "another release has nothing to compare with")
        q = self.questions(goal="G-3")[-1]
        self.assertIn("A new one", q["questions"][0]["text"])
        for part in ("Search hangs up", "P2", "P3", "G-1"):
            self.assertIn(part, q["questions"][1]["text"])
        for part in ("Checkout closes", "Crash c", "G-1"):
            self.assertIn(part, q["text"])
        self.assertEqual((self.facts("G-3")["seen"]["a"]["band"], self.sim.goal("G-3")["links"]["review"]), (1, "bug-review:shop:4.2.0"))

    def test_a_review_compares_with_those_that_were_ranked_before_it_whichever_started_first(self):
        self.start()
        second = self.sim.start_goal("release-review", title="Release 4.2.0, started later", inputs={"repo": "shop", "release": "4.2.0"})
        rows = [bug("a", 120), bug("b", 60)]
        for data in (CODE, numbers(rows), NO_MARKS, {}):
            self.report(data, goal=second)
        self.assertEqual(len(self.questions(goal=second)[-1]["questions"]), 2, "the first one is not ranked yet")
        for data in (CODE, numbers([*rows, bug("c", 110)]), NO_MARKS, {}):
            self.report(data)
        q = self.questions()[-1]
        self.assertEqual([p["text"].split(":")[0] for p in q["questions"]], ["P1 Crash c"])
        self.assertIn(second, q["text"])
        self.assertEqual(len(self.questions(goal=second)[-1]["questions"]), 2, "a card that is out does not change")

    def test_a_question_that_waits_is_said_again(self):
        self.to_card([bug("a", 120, title="Checkout closes")])
        self.sim.advance(86400 + 60)
        self.sim.feed({"type": "tick"})
        sent = [e["payload"]["text"] for e in self.effects("telegram.send") if e["payload"].get("title") == "Reminder"]
        self.assertEqual(len(sent), 1)
        self.assertIn("Release 4.2.0", sent[0])

    def test_without_the_trackers_pack_it_loads_and_runs(self):
        self.start(packs=(CORE_PACK, PACK))
        self.assertEqual(self.report(CODE), "fetch")
        self.report(numbers([bug("a", 120)]))
        self.report(NO_MARKS)
        self.assertEqual(self.report(), "card")
        self.assertEqual(self.answer(b1="keep"), "fanout")
        self.assertEqual(len(self.children()), 1)


class FilesTest(unittest.TestCase):
    """What the script does for a review: the commit of the default branch beside that of the release, and review.md."""

    def setUp(self):
        self.files = script()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.realpath(tmp.name)
        self.repo = Repo(self, self.root)
        self.old = self.repo.commit("a.txt", "1")
        self.repo.git("tag", "-a", "v4.2.0", "-m", "x")
        self.new = self.repo.commit("a.txt", "2")

    def locate(self, **more):
        return self.files.run({"task": "locate", "repo": "shop", "repo_path": self.repo.path, "tag": "v{release}", "build_ref": "",
                               "release": "4.2.0", "answer": "", **more}, None)

    def test_the_commit_of_the_default_branch_is_found_beside_that_of_the_release(self):
        self.assertEqual(self.locate(branch="main"), {"commit": self.old, "ref": "tag v4.2.0", "branch_commit": self.new})
        self.assertEqual(self.locate(), {"commit": self.old, "ref": "tag v4.2.0"}, "an investigation asks for none")

    def test_a_default_branch_that_is_not_there_fails_with_the_key_to_set(self):
        for name in ("trunk", "main~1", "HEAD", "--all"):
            with self.subTest(name), self.assertRaises(RuntimeError) as cm:
                self.locate(branch=name)
            self.assertIn("branch", str(cm.exception))
            self.assertIn("shop", str(cm.exception))

    def test_a_release_that_is_not_found_is_said_before_the_branch_is_looked_for(self):
        self.assertEqual(list(self.locate(release="9.9", branch="trunk")), ["missing"])

    def test_the_review_is_stored_as_it_is_given(self):
        docs = {}

        def roci(*args, text=""):
            docs[args[2]] = text
            return ""
        self.assertEqual(self.files.run({"task": "review", "name": "review.md", "text": "Release 4.2.0\n- one"}, roci), {"stored": "review.md"})
        self.assertEqual(docs, {"review.md": "Release 4.2.0\n- one\n"})
        self.assertIn("review", self.files.DONE)


class AnalystTest(unittest.TestCase):
    """What the analyst of a review reads: the release and the default branch, two copies side by side."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.realpath(tmp.name)
        self.state, self.repo = os.path.join(self.root, "state"), Repo(self, self.root)
        self.old = self.repo.commit("src/a.py", "old\n")
        self.new = self.repo.commit("src/a.py", "new\n")

    def prepare(self, **inputs):
        reg = load()
        w = reg.worker("bug-analyst")
        ad = reg.load_class(w.adapter, "bug")(w)
        inp = {"role": "analyst", "task": "judge", "task_text": "t", "title": "t", "docs": "bug-g1", "repo": "shop", "repo_path": self.repo.path,
               "commit": self.old, "build": "b", "repo_note": "", "sources": "s", "said": "", "problem": "", "shape": "", "attachments": "",
               "source_tools": ["mcp__crashes__list"], **inputs}
        job = {"id": "J-1", "goal": "G-1", "inputs": inp}
        ad.before_start(job, w, SimpleNamespace(state_dir=self.state, log=lambda *_: None, client=SimpleNamespace(get_goal={}.get)))
        self.cwd, self.kickoff = ad.session_cwd(job, w), ad.kickoff(job, w)
        return [*w.args, *ad.extra_args(job, w, reg.agents["claude"])]

    def read(self, *path):
        with open(os.path.join(self.state, "packs", "bug", "repo", "bug-g1", *path), encoding="utf-8") as f:
            return f.read()

    def test_it_gets_the_release_and_the_default_branch_side_by_side(self):
        before = (self.repo.git("status", "--porcelain"), self.repo.git("rev-parse", "HEAD"), self.repo.git("worktree", "list"))
        top = os.path.join(self.state, "packs", "bug", "repo", "bug-g1")
        args = self.prepare(branch_commit=self.new, branch="main", kickoff="In {repo_dir}; the branch {branch} is in {branch_dir}. {task_text}")
        self.assertEqual((self.read("release", "src", "a.py"), self.read("branch", "src", "a.py")), ("old\n", "new\n"))
        self.assertEqual(self.cwd, os.path.join(top, "release"))
        self.assertEqual(self.kickoff, f"In {top}/release; the branch main is in {top}/branch. t")
        self.assertEqual(words("--allowedTools", args), ["Bash(roci doc:*)", "Bash(roci result:*)", f"Read(/{top}/**)", "mcp__crashes__list"])
        self.assertEqual(before, (self.repo.git("status", "--porcelain"), self.repo.git("rev-parse", "HEAD"), self.repo.git("worktree", "list")))

    def test_the_prompt_of_each_task_is_whole_with_what_the_hook_gives(self):
        flow = FlowTest("start")
        flow.start()
        self.addCleanup(flow.doCleanups)
        flow.report(CODE)
        tasks = {"fetch": flow.jobs("fetch")[-1]["inputs"]}
        flow.report(numbers([bug("a", 120, title="Checkout closes")]))
        tasks["judge"] = flow.jobs("judge")[-1]["inputs"]
        top = os.path.join(self.state, "packs", "bug", "repo", "bug-g1")
        for task, inp in tasks.items():
            with self.subTest(task):
                self.prepare(**{**inp, "repo_path": self.repo.path, "commit": self.old, "branch_commit": self.new})
                self.assertNotRegex(self.kickoff, r"\{\w+\}", "nothing is left to fill in")
                for part in ('the release review "Release 4.2.0"', "4.2.0 (tag v4.2.0, commit c0ffee123456)", f"a copy in {top}/release",
                             f"in {top}/branch, is a copy of the branch main", inp["task_text"], inp["shape"], "--data '<json>'", "`\\u0027`"):
                    self.assertIn(part, self.kickoff)
        self.assertIn("a: Checkout closes (120 users, 240 events) https://c.example/a", self.kickoff)
        self.assertNotIn("the analyst of the bug", self.kickoff)

    def test_a_second_job_of_the_review_gets_fresh_copies(self):
        self.prepare(branch_commit=self.new, branch="main")
        self.prepare(branch_commit=self.old, branch="main", commit=self.new)
        self.assertEqual((self.read("release", "src", "a.py"), self.read("branch", "src", "a.py")), ("new\n", "old\n"))

    def test_an_investigation_reads_as_before(self):
        args = self.prepare()
        top = os.path.join(self.state, "packs", "bug", "repo", "bug-g1")
        self.assertEqual((self.read("src", "a.py"), self.cwd), ("old\n", top))
        self.assertEqual(words("--allowedTools", args)[2], f"Read(/{top}/**)")
        self.assertIn("You are the analyst of the bug", self.kickoff)


if __name__ == "__main__":
    unittest.main()
