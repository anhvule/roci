"""What goes along with a bug report: the script of the bug pack says which documents and files of the evidence may be
attached, and which stay behind because they name a user. Nothing is uploaded: the files are throwaway ones, `roci` is faked."""

import os
import tempfile
import unittest
from types import SimpleNamespace

from .test_bug_pack import load
from .test_files import BUILD, GOOD, Repo, script

USERS = ("Seen by ann@shop.example.", "Device 6F9619FF-8B86-D011-B42D-00CF4FC964FF")


class Files(unittest.TestCase):
    def setUp(self):
        self.files = script()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.realpath(tmp.name)
        self.store = os.path.join(self.root, "state", "packs", "bug", "store", "bug-g1")

    def write(self, path, data):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode())
        return path

    def doc(self, name, text="It closes.\n"):
        return self.write(os.path.join(self.store, *name.split("/")), text)

    def file(self, name, data=b"Tap Pay.\n"):
        return self.write(os.path.join(self.root, name), data)


class EvidenceTest(Files):
    def evidence(self, names, attachments=""):
        return self.files.evidence(names, self.store, attachments)

    def test_the_documents_of_the_evidence_and_the_files_of_the_form_go_along(self):
        crash, said, notes = self.doc("evidence/crash.md"), self.doc("evidence/description.md"), self.file("my notes.txt")
        self.doc("diagnosis.md")
        self.doc("report.md")
        got = self.evidence(["diagnosis.md", "evidence/description.md", "evidence/crash.md", "report.md"], f"{notes}\n")
        self.assertEqual(got, {"files": [crash, said, notes], "unchecked": [], "held": []})

    def test_one_that_names_a_user_stays_behind_and_is_named(self):
        for text in USERS:
            with self.subTest(text):
                crash, log = self.doc("evidence/crash.md"), self.file("log.txt", text)
                self.doc("evidence/issue.md", f"The tester wrote:\n\n{text}\n")
                got = self.evidence(["evidence/crash.md", "evidence/issue.md"], log)
                self.assertEqual((got["files"], [h["file"] for h in got["held"]]), ([crash], ["evidence/issue.md", log]))
                for h in got["held"]:
                    self.assertIn("identifier of a user", h["why"])
                    self.assertNotIn(text[10:16], h["why"], "the card goes to a chat: it does not repeat it")

    def test_the_address_of_a_crash_and_the_name_of_a_picture_are_no_user(self):
        doc = self.doc("evidence/crash.md", "See https://c.example/6f9619ff-8b86-d011-b42d-00cf4fc964ff and icon@2x.png.\n")
        self.assertEqual(self.evidence(["evidence/crash.md"]), {"files": [doc], "unchecked": [], "held": []})

    def test_a_picture_or_a_recording_goes_along_and_is_named_as_not_checked(self):
        shot = self.file("shot.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR ann@shop.example")
        film = self.file("run.mov", b"\x00\x00\x00\x14ftypqt  " + b"m" * 100000)
        got = self.evidence([], f"{shot}\n{film}")
        self.assertEqual(got, {"files": [shot, film], "unchecked": [shot, film], "held": []})

    def test_an_identifier_at_the_end_of_a_long_text_is_found(self):
        log = self.file("log.txt", b"line\n" * 20000 + b"ann@shop.example\n")
        self.assertEqual(self.evidence([], log)["files"], [])

    def test_text_in_any_script_is_read_as_text(self):
        notes = self.file("ghi chú.txt", "Màn hình đóng lại. " * 1000)
        old = self.file("old.txt", "Café: ann@shop.example".encode("latin-1"))
        got = self.evidence([], f"{notes}\n{old}")
        self.assertEqual((got["files"], got["unchecked"], [h["file"] for h in got["held"]]), ([notes], [], [old]))

    def test_what_the_tracker_would_refuse_stays_behind_with_the_reason(self):
        folder, none = os.path.join(self.root, "shots"), os.path.join(self.root, "none.png")
        os.makedirs(folder)
        link, quote = os.path.join(self.root, "link.txt"), self.file('a "b".txt')
        os.symlink(self.file("real.txt"), link)
        got = self.evidence(["evidence/gone.md"], "\n".join(["notes.txt", none, folder, link, quote]))
        self.assertEqual(got["files"], [])
        self.assertEqual([h["file"] for h in got["held"]], ["evidence/gone.md", "notes.txt", none, folder, link, quote])
        for h, why in zip(got["held"], ("no file", "full path", "no file", "folder", "link", "name")):
            self.assertIn(why, h["why"])

    def test_a_file_that_may_not_be_read_stays_behind(self):
        secret = self.file("secret.txt")
        os.chmod(secret, 0)
        self.addCleanup(os.chmod, secret, 0o600)
        if not os.access(secret, os.R_OK):         # root reads it anyway
            self.assertIn("read", self.evidence([], secret)["held"][0]["why"])

    def test_without_the_folder_of_the_documents_none_of_them_goes(self):
        self.doc("evidence/crash.md")
        got = self.files.evidence(["evidence/crash.md"], "", "")
        self.assertEqual((got["files"], got["held"][0]["file"]), ([], "evidence/crash.md"))
        self.assertIn("not on this machine", got["held"][0]["why"])

    def test_a_file_named_twice_goes_once_and_an_empty_line_is_nothing(self):
        notes = self.file("notes.txt")
        self.assertEqual(self.evidence([], f"\n{notes}\n\n  {notes}  \n"), {"files": [notes], "unchecked": [], "held": []})

    def test_a_document_that_is_no_evidence_does_not_go(self):
        self.doc("evidencex/a.md")
        self.doc("notes/evidence/a.md")
        self.assertEqual(self.evidence(["evidencex/a.md", "notes/evidence/a.md", "result.json"])["files"], [])


class JobTest(Files):
    """The two tasks that come before the card report the evidence with what they made."""

    def setUp(self):
        super().setUp()
        self.repo, self.docs = Repo(self, self.root), {}
        self.commit = self.repo.commit("src/cart.py", "one\ntwo\n")
        self.put("diagnosis.md", GOOD)
        self.crash = self.put("evidence/crash.md", "1,204 users in 7 days.\n")

    def put(self, name, text):
        self.docs[name] = text
        return self.doc(name, text)

    def roci(self, *args, text=""):
        if args[1] == "list":
            return "".join(f"{n}  1 KB\n" for n in self.docs)
        if args[1] == "put":
            self.put(args[2], text)
        return self.docs[args[2]]

    def check(self, **more):
        return self.files.run({"task": "check", "repo_path": self.repo.path, "commit": self.commit, "build": BUILD, "source": "Crash: https://c.example/1",
                               "report_template": load().pack("bug").files["report_template"], **more}, self.roci, self.store)

    def test_an_accepted_diagnosis_comes_with_its_evidence(self):
        shot = self.file("shot.png", b"\x89PNG\x00")
        self.assertEqual(self.check(attachments=shot)["evidence"], {"files": [self.crash, shot], "unchecked": [shot], "held": []})

    def test_a_refused_one_has_none(self):
        self.put("diagnosis.md", GOOD.replace("**Verdict:** fix\n", ""))
        data = self.check()
        self.assertTrue(data["problems"])
        self.assertNotIn("evidence", data)

    def test_evidence_that_names_a_user_refuses_nothing(self):
        self.put("evidence/issue.md", USERS[0])
        data = self.check()
        self.assertEqual((data.get("problems"), data["evidence"]["files"]), (None, [self.crash]))
        self.assertEqual(data["evidence"]["held"][0]["file"], "evidence/issue.md")

    def test_a_changed_report_comes_with_it_too(self):
        self.put("report.md", "# Only on tablets\n\nIt closes.\n")
        notes = self.file("notes.txt")
        data = self.files.run({"task": "report", "attachments": notes}, self.roci, self.store)
        self.assertEqual((data["report"]["title"], data["evidence"]["files"]), ("Only on tablets", [self.crash, notes]))
        self.put("report.md", "It closes.\n")
        self.assertNotIn("evidence", self.files.run({"task": "report"}, self.roci, self.store))

    def test_a_job_of_an_older_core_still_runs(self):
        """It has no `attachments` among its inputs, and the script is not told where the documents are."""
        self.put("report.md", "# Only on tablets\n\nIt closes.\n")
        self.assertEqual(self.files.run({"task": "report"}, self.roci)["evidence"]["files"], [])

    def test_the_script_is_told_where_the_documents_are(self):
        reg = load()
        w = reg.worker("bug-files")
        ad, job = reg.load_class(w.adapter, "bug")(w), {"id": "J-1", "goal": "G-12", "inputs": {"task": "check"}}
        self.assertEqual(len(ad.extra_args(job, w, None)), 1, "as before, when nothing told it the state folder")
        ad.before_start(job, w, SimpleNamespace(state_dir=os.path.join(self.root, "state")))
        path, store = ad.extra_args(job, w, None)
        self.assertEqual(store, os.path.join(self.root, "state", "packs", "bug", "store", "bug-g12"))
        self.assertEqual(os.path.basename(path), "files.py")


class CoveredTest(unittest.TestCase):
    """The line of a diagnosis that names an open bug report which covers the bug."""

    def check(self, line):
        return script().check(GOOD.replace("**Crash:** yes\n", f"**Crash:** yes\n{line}"), BUILD, {"src/cart.py": 2}.get,
                              ["diagnosis.md", "evidence/crash.md"])

    def test_it_is_read_when_it_is_there(self):
        for line, want in (("**Covered by:** ABC-9\n", "ABC-9"), ("**Covered by:** `ABC-9`\n", "ABC-9"),
                           ("**Covered by:** https://t.example/browse/ABC-9\n", "https://t.example/browse/ABC-9"),
                           ("**Covered by:** none\n", ""), ("**Covered by:** None.\n", ""), ("**Covered by:**\n", ""), ("", "")):
            with self.subTest(line):
                d, problems = self.check(line)
                self.assertEqual((problems, d["covered"]), ([], want))

    def test_two_of_them_are_refused(self):
        self.assertIn("**Covered by:**", "\n".join(self.check("**Covered by:** ABC-9\n**Covered by:** ABC-10\n")[1]))


if __name__ == "__main__":
    unittest.main()
