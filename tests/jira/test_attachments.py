"""Files that go along with `jira.create` and `jira.comment`. A fake Jira that keeps what it gets; no network."""

import email
import email.policy
import io
import json
import os
import tempfile
import unittest
import urllib.error

from roci import ids

from .test_jira_pack import SITE, JiraCase, Reply

API = SITE + "/rest/api/3/"


class Jira:
    """Makes issues ABC-1, ABC-2, …, takes comments and files. `answers` holds, for a file name or a path of the
    API, what to answer first: a status, or an exception. `lost` names files it keeps although the answer is one of those."""

    def __init__(self):
        self.asked, self.made, self.comments, self.files, self.answers, self.lost = [], [], [], {}, {}, set()
        self.requests = []

    def names(self, key):
        return [n for n, _ in self.files.get(key, [])]

    def __call__(self, req, timeout):
        path, kind = req.full_url.removeprefix(API), req.get_header("Content-type") or ""
        self.asked.append(f"{req.get_method()} {path}")
        self.requests.append(req)
        name = None
        if path.endswith("/attachments"):
            head = f"Content-Type: {kind}\r\n\r\n".encode()
            [part] = email.message_from_bytes(head + req.data, policy=email.policy.HTTP).iter_parts()
            assert part.get_param("name", header="content-disposition") == "file"
            name = part.get_filename()
        answer = (self.answers.get(name or path) or [None]).pop(0)
        if name and (answer is None or name in self.lost):
            self.files.setdefault(path.split("/")[1], []).append((name, part.get_payload(decode=True)))
        if isinstance(answer, Exception):
            raise answer
        if answer:
            raise urllib.error.HTTPError(req.full_url, answer, "x", {}, io.BytesIO(b'{"errorMessages": ["not this one"]}'))
        if name:
            return Reply(200, [{"filename": name}])
        if path.endswith("?fields=attachment"):
            return Reply(200, {"fields": {"attachment": [
                {"filename": n, "size": len(d)} for n, d in self.files.get(path[6:].split("?")[0], [])]}})
        if path.endswith("?fields=subtasks"):
            return Reply(200, {"fields": {"subtasks": [
                {"key": f"ABC-{i}", "fields": {"summary": f["summary"]}} for i, f in enumerate(self.made, 1)]}})
        if path == "search/jql":
            return Reply(200, {"issues": []})
        body = json.loads(req.data)
        if path.endswith("/comment"):
            self.comments.append(body)
            return Reply(201, {"id": "77"})
        assert path == "issue", path
        self.made.append(body["fields"])
        return Reply(201, {"key": f"ABC-{len(self.made)}"})


class AttachCase(JiraCase):
    def setUp(self):
        super().setUp()
        self.jira = Jira()
        self.effects.ctx._opener = self.jira
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.shot, self.film = self.file("shot.png", b"\x89PNG\r\n--x\r\n\x00"), self.file("run.mov", b"m" * 3 * 1024 * 1024)

    def file(self, name, data=b"x"):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def again(self, e):
        """The worker's next try of an effect that may be retried."""
        self.assertEqual(e["state"], "pending")
        self.clock.now = ids.add_seconds(self.clock.now, 300)
        self.effects.process()
        return self.store.get_effect(e["id"])

    def row(self, *files, **kw):
        return {"project": "ABC", "title": "Crash", "attachments": list(files), **kw}

    def words(self, *files, **kw):
        return {"ticket": "ABC-8", "text": "Seen again", "attachments": list(files), **kw}


class UploadTest(AttachCase):
    def test_a_new_issue_gets_its_files_as_they_are(self):
        e = self.effect("jira.create", self.row(self.shot, self.film))
        self.assertEqual((e["state"], e["result"]["result"]),
                         ("sent", {"created": [{"ref": "1", "ticket": "ABC-1", "url": f"{SITE}/browse/ABC-1"}]}))
        self.assertEqual(self.jira.asked, ["POST issue"] + ["POST issue/ABC-1/attachments"] * 2)
        self.assertEqual(self.jira.files["ABC-1"], [("shot.png", b"\x89PNG\r\n--x\r\n\x00"), ("run.mov", b"m" * 3 * 1024 * 1024)])
        self.assertEqual(self.jira.requests[1].get_header("X-atlassian-token"), "no-check", "Jira refuses an upload without it")
        self.assertNotIn("attachments", self.jira.made[0])

    def test_each_ticket_gets_its_own(self):
        self.effect("jira.create", {"tickets": [self.row(self.shot), self.row(title="None"), self.row(self.film)]})
        self.assertEqual({k: self.jira.names(k) for k in self.jira.files}, {"ABC-1": ["shot.png"], "ABC-3": ["run.mov"]})

    def test_a_comment_comes_first_then_its_files(self):
        e = self.effect("jira.comment", self.words(self.shot, self.film))
        self.assertEqual(e["result"]["result"], {"comment": f"{SITE}/browse/ABC-8?focusedCommentId=77"})
        self.assertEqual(self.jira.asked, ["POST issue/ABC-8/comment"] + ["POST issue/ABC-8/attachments"] * 2)
        self.assertEqual(self.jira.names("ABC-8"), ["shot.png", "run.mov"])

    def test_two_files_of_one_name_and_a_name_in_another_script(self):
        a, b, c = self.file("a/s.png", b"1"), self.file("b/s.png", b"2"), self.file("màn hình.png", b"3")
        self.effect("jira.comment", self.words(a, b, c))
        self.assertEqual(self.jira.files["ABC-8"], [("s.png", b"1"), ("s.png", b"2"), ("màn hình.png", b"3")])

    def test_without_attachments_all_is_as_before(self):
        for extra in ({}, {"attachments": []}, {"attachments": None}, {"created": "x", "comment": 7}):
            with self.subTest(extra=extra):
                self.jira.asked.clear()
                a = self.effect("jira.create", {"project": "ABC", "title": "T", "description": "D", **extra})
                b = self.effect("jira.comment", {"ticket": "ABC-8", "text": "Hi", **extra})
                self.assertEqual(self.jira.asked, ["POST issue", "POST issue/ABC-8/comment"])
                self.assertEqual(sorted(self.jira.made[-1]), ["description", "issuetype", "project", "summary"])
                self.assertEqual((a["state"], b["state"]), ("sent", "sent"))
                self.assertEqual(self.effects.describe(a["id"]),
                                 {"target": "Jira: 1 ticket", "preview": "ABC Task: T", "draft": "ABC Task: T\nD"})
                self.assertEqual(self.effects.describe(b["id"]), {"target": "Jira ABC-8", "draft": "Hi"})


class CardTest(AttachCase):
    def test_it_names_each_file_and_its_size(self):
        small = self.file("log.txt", b"x" * 1536)
        d = self.effects.describe(self.effect("jira.create", {"tickets": [
            self.row(self.shot, self.film, description="Steps"), self.row(small, title="Other")]})["id"])
        self.assertEqual(d["preview"].split("\n"), ["ABC Task: Crash", "Attached: shot.png (12 B), run.mov (3.0 MB)",
                                                    "ABC Task: Other", "Attached: log.txt (1.5 KB)"])
        self.assertIn("Steps\nAttached: shot.png (12 B), run.mov (3.0 MB)", d["draft"])
        d = self.effects.describe(self.effect("jira.comment", self.words(self.shot))["id"])
        self.assertEqual(d["draft"], "Seen again\n\nAttached: shot.png (12 B)")

    def test_a_path_that_is_no_file_is_refused_before_anything_is_sent(self):
        gone, link = os.path.join(self.dir, "gone.png"), os.path.join(self.dir, "link.png")
        os.symlink(self.shot, link)
        for bad, word in ((gone, gone), (self.dir, self.dir), (link, link), ("shot.png", "shot.png"), (os.path.relpath(self.shot), "full path"), ("", "attachments"),
                          (7, "attachments"), (self.file('a"b.png'), 'a"b.png'), (self.file("a\nb.png"), "a\\nb.png")):
            for kind, payload in (("jira.create", {"tickets": [self.row(self.shot), self.row(self.shot, bad)]}),
                                  ("jira.comment", self.words(self.shot, bad))):
                with self.subTest(bad=bad, kind=kind):
                    e = self.effect(kind, payload)
                    self.assertEqual(e["state"], "failed")
                    self.assertIn(word, e["result"]["error"])
                    self.assertIn(word, self.effects.describe(e["id"])["broken"])
        for payload in ({"attachments": self.shot}, {"attachments": [self.shot], "tickets": [self.row()]}):
            self.assertIn("attachments", self.effect("jira.create", {"project": "ABC", "title": "T", **payload})["result"]["error"])
        self.assertEqual(self.jira.asked, [])


class FailedUploadTest(AttachCase):
    def test_a_refused_file_undoes_nothing_and_holds_no_other_back(self):
        self.jira.answers = {"shot.png": [413]}
        e = self.effect("jira.create", {"tickets": [self.row(self.shot, self.film, ref="A"), self.row(self.film, ref="B")]})
        self.assertEqual(e["state"], "failed", "the same file would be refused again")
        made = [{"ref": r, "ticket": k, "url": f"{SITE}/browse/{k}"} for r, k in (("A", "ABC-1"), ("B", "ABC-2"))]
        self.assertEqual(e["result"]["result"], {"created": made, "not_attached": [{"ticket": "ABC-1", "file": self.shot}]})
        for word in ("A = ABC-1", "B = ABC-2", self.shot, "413", "not this one"):
            self.assertIn(word, e["result"]["error"])
        self.assertEqual((self.jira.names("ABC-1"), self.jira.names("ABC-2")), (["run.mov"], ["run.mov"]))

    def test_a_second_request_with_the_result_uploads_only_what_is_missing(self):
        """What a workflow asks for after a refusal: the same payload and the result of the failed one."""
        for kind, payload in (("jira.create", self.row(self.shot, self.film)), ("jira.comment", self.words(self.shot, self.film))):
            with self.subTest(kind=kind):
                self.jira.answers = {"shot.png": [403]}
                e = self.effect(kind, payload)
                self.assertEqual(e["state"], "failed")
                self.jira.asked.clear()
                key = e["result"]["result"]["not_attached"][0]["ticket"]
                e2 = self.effect(kind, {**payload, **e["result"]["result"]})
                self.assertEqual(self.jira.asked, [f"GET issue/{key}?fields=attachment", f"POST issue/{key}/attachments"])
                self.assertEqual(self.jira.names(key), ["run.mov", "shot.png"])
                self.assertEqual(e2["state"], "sent")
                self.assertNotIn("not_attached", e2["result"]["result"])
                self.assertIn("already", self.effects.describe(e2["id"])["draft"])
        self.assertEqual((len(self.jira.made), len(self.jira.comments)), (1, 1))

    def test_a_passing_error_is_tried_again_by_itself_and_creates_nothing_twice(self):
        for passing in (429, 503, TimeoutError()):
            for kind, payload in (("jira.create", {"tickets": [self.row(self.film), self.row(self.shot, self.film)]}),
                                  ("jira.comment", self.words(self.shot, self.film))):
                with self.subTest(passing=passing, kind=kind):
                    self.jira.__init__()
                    self.jira.answers = {"shot.png": [passing]}
                    e = self.again(self.effect(kind, payload))
                    self.assertEqual(e["state"], "sent")
                    self.assertEqual((len(self.jira.made), len(self.jira.comments)), (2, 0) if kind == "jira.create" else (0, 1))
                    self.assertEqual(sorted(self.jira.names("ABC-2" if kind == "jira.create" else "ABC-8")), ["run.mov", "shot.png"])
                    self.assertEqual(sorted(e["result"]["result"]), ["created" if kind == "jira.create" else "comment"])

    def test_a_file_that_went_through_although_the_answer_was_lost_is_not_sent_again(self):
        self.jira.answers, self.jira.lost = {"shot.png": [TimeoutError()]}, {"shot.png"}
        self.assertEqual(self.again(self.effect("jira.comment", self.words(self.shot)))["state"], "sent")
        self.assertEqual(self.jira.names("ABC-8"), ["shot.png"])

    def test_of_two_files_that_look_the_same_the_missing_one_goes_up(self):
        a, b = self.file("a/s.png", b"1"), self.file("b/s.png", b"2")
        self.jira.files = {"ABC-8": [("s.png", b"1")]}
        self.effect("jira.comment", self.words(a, b, comment=f"{SITE}/browse/ABC-8?focusedCommentId=7"))
        self.assertEqual((self.jira.files["ABC-8"], self.jira.comments), ([("s.png", b"1"), ("s.png", b"2")], []))

    def test_what_exists_is_still_told_when_a_later_try_fails_in_another_way(self):
        def file_gone():
            os.remove(self.shot)

        def look_refused():
            self.jira.answers["issue/ABC-1?fields=attachment"] = [404]

        for change in (look_refused, file_gone):
            with self.subTest(change=change.__name__):
                self.jira.__init__()
                self.jira.answers = {"shot.png": [429]}
                e = self.effect("jira.create", self.row(self.shot))
                change()
                e = self.again(e)
                self.assertEqual((e["state"], e["result"]["result"]["created"][0]["ticket"]), ("failed", "ABC-1"))
                self.assertEqual(len(self.jira.made), 1)

    def test_an_issue_that_is_found_gets_only_the_files_it_lacks(self):
        self.jira.made = [{"summary": "Crash"}]
        self.jira.files = {"ABC-1": [("shot.png", b"other")]}
        self.effect("jira.create", self.row(self.shot, self.film, parent="ABC-9", find_existing=True))
        self.assertEqual(self.jira.names("ABC-1"), ["shot.png", "shot.png", "run.mov"], "same name, another size: another file")
        self.jira.asked.clear()
        self.effect("jira.create", self.row(self.shot, self.film, parent="ABC-9", find_existing=True))
        self.assertNotIn("POST issue/ABC-1/attachments", self.jira.asked)
        self.assertEqual(len(self.jira.made), 1)

    def test_a_result_that_is_none_is_refused(self):
        for kind, payload in (("jira.create", self.row(self.shot, created=[{"ref": "1", "ticket": "../x"}])), ("jira.create", self.row(self.shot, created="ABC-1")),
                              ("jira.comment", self.words(self.shot, comment="https://elsewhere.example/ABC-8")), ("jira.comment", self.words(self.shot, comment=7))):
            with self.subTest(payload=payload):
                self.assertEqual(self.effect(kind, payload)["state"], "failed")
        self.assertEqual(self.jira.asked, [])

    def test_no_content_reaches_the_log_or_the_store(self):
        path = self.file("secret.txt", b"the-words-inside")
        self.jira.answers = {"secret.txt": [413, 503]}
        with self.assertLogs("roci", "DEBUG") as log:
            self.effect("jira.comment", self.words(path))
            self.effect("jira.comment", self.words(path))
        seen = "\n".join(log.output) + json.dumps([e.body for e in self.store.events()])
        self.assertIn("secret.txt", seen)
        self.assertNotIn("the-words-inside", seen)


if __name__ == "__main__":
    unittest.main()
