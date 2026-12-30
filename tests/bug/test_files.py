"""The script of the bug pack: from a release or a build to a commit, the checker of a diagnosis, and the bug report
made from it. The repos are throwaway ones, and `roci` is faked."""

import os
import subprocess
import sys
import tempfile
import unittest

from .test_bug_pack import load

BUILD = "4.2.0 (tag v4.2.0, commit c0ffee123456)"
GOOD = """# Checkout closes the app

**Build:** 4.2.0 (tag v4.2.0, commit c0ffee123456)
**Verdict:** fix
**Crash:** yes
**Confidence:** high

## What happens
The app closes at checkout.

## Who is affected
- 1,204 users in 7 days [evidence/crash.md]

## Steps
1. Open an empty basket.
2. Tap Pay.

## Observation
The app closes.

## Cause
- The total is nil when the basket is empty,
  and it is read without a check. [src/cart.py:2]
- All events end in that line. [evidence/crash.md, src/cart.py:1-2]
"""


def script():
    return sys.modules[load().load_class("adapters.files.BugFiles", "bug").__module__]


class CheckTest(unittest.TestCase):
    def setUp(self):
        self.files = script()

    def check(self, text):
        return self.files.check(text, BUILD, {"src/cart.py": 2, "docs/total.md": 9}.get, ["diagnosis.md", "evidence/crash.md"])

    def refused(self, text, *why):
        problems = "\n".join(self.check(text)[1])
        for w in why:
            self.assertIn(w, problems)

    def test_a_diagnosis_in_the_fixed_shape_is_read(self):
        d, problems = self.check(GOOD)
        self.assertEqual(problems, [])
        self.assertEqual({k: d[k] for k in ("title", "verdict", "crash", "confidence", "observation", "steps", "affected", "tried")}, {
            "title": "Checkout closes the app", "verdict": "fix", "crash": True, "confidence": "high", "observation": "The app closes.",
            "steps": "1. Open an empty basket.\n2. Tap Pay.", "affected": "- 1,204 users in 7 days [evidence/crash.md]", "tried": ""})
        self.assertIn("read without a check. [src/cart.py:2]", d["cause"])

    def test_there_is_exactly_one_verdict(self):
        self.refused(GOOD.replace("**Verdict:** fix\n", ""), "no verdict")
        self.refused(GOOD.replace("**Verdict:** fix", "**Verdict:**"), "no verdict")
        self.refused(GOOD.replace("**Verdict:** fix", "**Verdict:** fix\n**Verdict:** elsewhere"), "one verdict")
        self.refused(GOOD.replace("**Verdict:** fix", "**Verdict:** fix or elsewhere"), "one verdict")
        self.refused(GOOD.replace("**Verdict:** fix", "**Verdict:** maybe"), "maybe")

    def test_every_claim_is_cited(self):
        self.refused(GOOD.replace(" [src/cart.py:2]", ""), "The total is nil", "no citation")
        self.refused(GOOD.replace(" in 7 days [evidence/crash.md]", ""), "1,204 users", "no citation")
        self.refused(GOOD.replace("## Cause\n", "## Cause\nIt is the total.\n"), "It is the total.", "line of its own")
        self.refused(GOOD.replace(" [src/cart.py:2]", " [see the code]"), "no citation")
        self.refused(GOOD.replace("[src/cart.py:2]", "[the code](https://x.example/a.py:2)"), "no citation")

    def test_a_citation_leads_to_something(self):
        for cite, why in (("src/gone.py:2", "src/gone.py"), ("src/cart.py:3", "2 lines"), ("src/cart.py:0", "2 lines"),
                          ("src/cart.py:1-9", "2 lines"), ("evidence/none.md", "evidence/none.md"), ("My App/cart.py:2", "My App/cart.py")):
            with self.subTest(cite):
                self.refused(GOOD.replace("[src/cart.py:2]", f"[{cite}]"), why)

    def test_the_build_is_the_one_that_was_read(self):
        self.refused(GOOD.replace("v4.2.0, commit", "v4.1.0, commit"), f"**Build:** {BUILD}")

    def test_what_each_verdict_needs(self):
        for verdict, head in (("not-code", "## What you can do"), ("elsewhere", "## What you can do"),
                              ("cannot-reproduce", "## What was tried"), ("as-designed", "## Why it is intended")):
            with self.subTest(verdict):
                text = GOOD.replace("**Verdict:** fix", f"**Verdict:** {verdict}")
                self.refused(text, head)
                self.assertEqual(self.check(f"{text}\n{head}\n- It says so. [docs/total.md:3]\n")[1], [])
        text = GOOD.replace("**Verdict:** fix", "**Verdict:** as-designed")
        self.refused(text + "\n## Why it is intended\n- It says so.\n", "no citation")

    def test_a_cause_may_be_missing_only_when_it_was_not_found(self):
        text = GOOD[:GOOD.index("## Cause")]
        self.refused(text, "## Cause")
        tried = "\n## What was tried\n- Read each caller.\n"
        self.assertEqual(self.check(text.replace("** fix", "** cannot-reproduce") + tried)[1], [])

    def test_no_steps_is_no_mistake(self):
        for steps in ("", "## Steps\n\n", "## Steps\nNone.\n\n"):
            with self.subTest(steps):
                d, problems = self.check(GOOD.replace(GOOD[GOOD.index("## Steps"):GOOD.index("## Observation")], steps))
                self.assertEqual((problems, d["steps"]), ([], ""))

    def test_what_is_left_out_is_named(self):
        self.refused(GOOD.replace("# Checkout closes the app\n", ""), "first line")
        self.refused(GOOD.replace("**Crash:** yes", "**Crash:** perhaps"), "**Crash:**")
        self.refused(GOOD.replace("**Confidence:** high\n", ""), "**Confidence:**")
        self.refused(GOOD.replace("The app closes.\n", ""), "## Observation")
        self.refused(GOOD.replace("The app closes at checkout.\n", ""), "## What happens")
        self.refused("", "first line", "no verdict")

    def test_capitals_and_code_marks_are_no_reason_to_refuse(self):
        d, problems = self.check(GOOD.replace("** fix", "** `Fix`").replace("** yes", "** Yes").replace("** high", "** High"))
        self.assertEqual((problems, d["verdict"], d["crash"], d["confidence"]), ([], "fix", True, "high"))

    def test_the_name_of_a_picture_or_a_package_is_no_address(self):
        for x in ("icon@2x.png", "lib@4.17.21", "@MainActor"):
            with self.subTest(x):
                self.assertEqual(self.check(GOOD.replace("at checkout.", f"at checkout, by {x}."))[1], [])

    def test_no_identifier_of_a_user(self):
        for x in ("ann@shop.example", "6F9619FF-8B86-D011-B42D-00CF4FC964FF"):
            with self.subTest(x):
                self.refused(GOOD.replace("The app closes at checkout.", f"The app closes for {x}."), "identifier")
        self.assertEqual(self.check(GOOD.replace("at checkout.", "at checkout, see https://c.example/6f9619ff-8b86-d011-b42d-00cf4fc964ff."))[1], [],
                         "the address of a crash is no user")


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.files, self.docs = script(), {"diagnosis.md": GOOD, "evidence/crash.md": "x\n"}
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Repo(self, tmp.name)
        self.commit = self.repo.commit("src/cart.py", "one\ntwo\n")
        self.template = load().pack("bug").files["report_template"]

    def roci(self, *args, text=""):
        if args[1] == "list":
            return "".join(f"{n}  1 KB\n" for n in self.docs)
        if args[1] == "put":
            self.docs[args[2]] = text
        elif args[2] not in self.docs:
            raise RuntimeError(f"no document {args[2]}")
        return self.docs[args[2]]

    def run_check(self, **more):
        return self.files.run({"task": "check", "repo_path": self.repo.path, "commit": self.commit, "build": BUILD, "source": "Crash: https://c.example/1",
                               "report_template": self.template, **more}, self.roci)

    def test_the_report_follows_the_template_and_says_not_verified(self):
        data = self.run_check()
        r = data["report"]
        self.assertEqual((data["diagnosis"]["verdict"], r["title"]), ("fix", "Checkout closes the app"))
        for part in ("not verified", BUILD, "The app closes at checkout.", "1,204 users", "2. Tap Pay.", "[src/cart.py:2]", "https://c.example/1"):
            self.assertIn(part, r["text"])
        self.assertEqual(self.docs["report.md"], f"# {r['title']}\n\n{r['text']}\n")
        self.assertNotIn("What was tried", r["text"], "a heading with nothing under it is left out")
        self.assertNotRegex(r["text"], r"\{\w+\}")

    def test_who_is_affected_is_left_out_without_numbers(self):
        self.docs["diagnosis.md"] = GOOD.replace("## Who is affected\n- 1,204 users in 7 days [evidence/crash.md]\n\n", "")
        self.assertNotIn("affected", self.run_check()["report"]["text"])

    def test_a_template_of_the_home_that_forgets_it_still_says_not_verified(self):
        r = self.run_check(report_template="# Bug: {title}\n\n{cause}\n{unknown}\n")["report"]
        self.assertEqual(r["title"], "Bug: Checkout closes the app")
        self.assertIn("not verified", r["text"].lower())
        self.assertIn("{unknown}", r["text"])

    def test_a_template_without_a_title_line_gets_the_title_of_the_diagnosis(self):
        self.assertEqual(self.run_check(report_template="{cause}\n")["report"]["title"], "Checkout closes the app")

    def test_a_refused_diagnosis_gives_no_report(self):
        self.docs["diagnosis.md"] = GOOD.replace("**Verdict:** fix\n", "").replace("cart.py:2]", "cart.py:7]")
        self.assertEqual(len(self.run_check()["problems"]), 2)
        self.assertNotIn("report.md", self.docs)
        del self.docs["diagnosis.md"]
        self.assertIn("diagnosis.md", self.run_check()["problems"][0])

    def test_the_words_of_the_owner_do_not_take_away_not_verified(self):
        self.docs["report.md"] = "# Only on tablets\n\nIt closes.\n"
        r = self.files.run({"task": "report"}, self.roci)["report"]
        self.assertEqual(r["title"], "Only on tablets")
        self.assertIn("not verified", r["text"].lower())
        self.assertIn("not verified", self.docs["report.md"].lower())

    def test_a_changed_report_is_checked(self):
        for text, why in (("It closes.", "first line"), ("# T\n", "empty"), ("# T\n\nFor ann@shop.example.", "identifier"), ("# " + "x" * 256 + "\n\na", "255")):
            with self.subTest(why):
                self.docs["report.md"] = text
                self.assertIn(why, "\n".join(self.files.run({"task": "report"}, self.roci)["problems"]))


class Repo:
    def __init__(self, test, root):
        self.test, self.path = test, os.path.join(os.path.realpath(root), "shop")
        os.makedirs(self.path)
        for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.test"], ["config", "user.name", "t"],
                     ["config", "commit.gpgsign", "false"], ["config", "tag.gpgsign", "false"]):
            self.git(*args)

    def git(self, *args):
        p = subprocess.run(["git", "-C", self.path, *args], capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.test.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip()

    def commit(self, name, text):
        path = os.path.join(self.path, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        self.git("add", "-A")
        self.git("commit", "-qm", name)
        return self.git("rev-parse", "HEAD")


class LocateTest(unittest.TestCase):
    def setUp(self):
        self.files = script()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.realpath(tmp.name)
        self.repo = Repo(self, self.root)
        self.old = self.repo.commit("a.txt", "1")
        self.repo.git("tag", "-a", "v4.2.0", "-m", "x")
        self.new = self.repo.commit("a.txt", "2")

    def locate(self, release, answer="", **repo):
        return self.files.run({"task": "locate", "repo": "shop", "repo_path": self.repo.path, "tag": "v{release}", "build_ref": "",
                               "release": release, "answer": answer, **repo}, None)

    def test_a_release_a_branch_and_a_commit(self):
        self.assertEqual(self.locate("4.2.0"), {"commit": self.old, "ref": "tag v4.2.0"})
        self.assertEqual(self.locate("main"), {"commit": self.new, "ref": "branch main"})
        self.assertEqual(self.locate(self.old[:9] if not self.old[:9].isdigit() else self.old)["commit"], self.old)
        self.assertEqual(self.locate(self.old), {"commit": self.old, "ref": "commit " + self.old[:12]})

    def test_a_tag_that_is_not_there_is_said_and_no_nearby_one_taken(self):
        for release in ("4.2", "4.2.1", "v4.2.0", "main~1", "--all", "HEAD"):
            with self.subTest(release):
                got = self.locate(release)
                self.assertEqual(list(got), ["missing"])
                self.assertIn("shop", got["missing"])
        self.assertIn("v4.2.1", self.locate("4.2.1")["missing"])

    def test_the_answer_of_the_owner_may_name_the_tag_itself(self):
        self.assertEqual(self.locate("4.2.1", "v4.2.0"), {"commit": self.old, "ref": "tag v4.2.0"})
        self.assertEqual(self.locate("4.2.1", "main")["commit"], self.new)
        self.assertIn("v9", self.locate("4.2.1", "v9")["missing"])

    def test_a_build_number_goes_through_the_command_of_the_repo(self):
        script = os.path.join(self.root, "commit of")
        with open(script, "w", encoding="utf-8") as f:
            f.write(f'#!/bin/sh\n[ "$1" = 4711 ] && echo {self.old}\n[ "$1" = 4712 ] && echo nothing\n[ "$1" = 4713 ] && exit 3\nexit 0\n')
        os.chmod(script, 0o755)
        ref = f"'{script}' {{build}}"
        self.assertEqual(self.locate("4711", build_ref=ref), {"commit": self.old, "ref": "build 4711"})
        for n in ("4712", "4713", "4714"):
            with self.subTest(n):
                self.assertIn(n, self.locate(n, build_ref=ref)["missing"])
        self.assertIn("4711", self.locate("4711")["missing"], "without the command a number is a release like any other")

    def test_a_number_is_never_taken_for_the_beginning_of_a_commit(self):
        self.assertIn("missing", self.locate("1234567"))

    def test_the_remote_is_asked_first_and_the_checkout_stays_as_it_is(self):
        clone = os.path.join(self.root, "clone")
        self.repo.git("clone", "-q", self.repo.path, clone)
        self.repo.git("tag", "v5.0.0")
        newer = self.repo.commit("a.txt", "3")
        mine = Repo.__new__(Repo)
        mine.test, mine.path = self, clone
        with open(os.path.join(clone, "a.txt"), "w", encoding="utf-8") as f:
            f.write("not committed")

        def state():
            with open(os.path.join(clone, ".git", "config"), encoding="utf-8") as f:
                return (mine.git("status", "--porcelain"), mine.git("rev-parse", "HEAD"), mine.git("branch", "--show-current"),
                        mine.git("worktree", "list"), mine.git("stash", "list"), mine.git("branch", "--list"), sorted(os.listdir(clone)), f.read())
        before = state()
        self.assertEqual(self.locate("5.0.0", repo_path=clone)["commit"], self.new)
        self.assertEqual(self.locate("main", repo_path=clone)["commit"], newer, "the branch of the remote, not the old local one")
        self.assertEqual(state(), before)
        os.rename(self.repo.path, self.repo.path + "-gone")
        got = self.locate("5.0.0", repo_path=clone)
        self.assertEqual(got["commit"], self.new)
        self.assertIn("could not be fetched", got["note"])
        self.assertIn("could not be fetched", self.locate("6.0.0", repo_path=clone)["missing"])

    def test_a_folder_that_is_no_repo_is_an_error(self):
        with self.assertRaises(RuntimeError):
            self.locate("4.2.0", repo_path=self.root)


if __name__ == "__main__":
    unittest.main()
