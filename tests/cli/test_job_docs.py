"""`roci doc` and `roci result --data`: a job keeps documents in its goal's own namespace of the pack
document store, and reports what the workflow's hooks need. The job token opens nothing else."""

import io
import json
import unittest
from unittest import mock

from roci.cli.client import ClientError
from roci.cli.main import main

from ._util import ServerCase


class JobDocs(ServerCase):
    """A leased job of the sample pack, and `roci` called as its session would."""

    def setUp(self):
        super().setUp()
        self.goal = self.drive_to_jobs()
        got = self.lease()["jobs"]
        self.job = got[0]
        self.start_job(self.job["id"])
        self.token = got[0]["token"]
        self.ns = "sample-g" + self.job["goal"][2:]

    def roci(self, *args, stdin="", job=True):
        env = {"ROCI_URL": self.srv.url}
        if job:
            env.update(ROCI_JOB=self.job["id"], ROCI_TOKEN=self.token)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdin", io.TextIOWrapper(io.BytesIO(stdin.encode()), encoding="utf-8")):
            rc = main(list(args), env=env, out=out, err=err)
        return rc, out.getvalue(), err.getvalue()


class JobDocsTest(JobDocs):
    def test_put_get_and_list(self):
        text = "# Plan\n\nIt's `fine`: $HOME stays.\n"
        rc, out, err = self.roci("doc", "put", "plan.md", stdin=text)
        self.assertEqual((rc, err), (0, ""))
        self.assertIn(f"stored plan.md in {self.ns}", out)
        self.assertEqual(self.roci("doc", "put", "tickets/01-a.md", "--text", "# A\n")[0], 0)
        self.assertEqual(self.roci("doc", "get", "plan.md")[:2], (0, text))
        rc, out, _ = self.roci("doc", "list")
        self.assertEqual([ln.split()[0] for ln in out.splitlines()], ["plan.md", "tickets/01-a.md"])
        meta = self.c.pack_store_manifest("sample", self.ns)["files"]["plan.md"]
        self.assertEqual(meta["by"], self.job["id"])
        files = [f["name"] for f in self.c.get(f"/v1/goals/{self.job['goal']}")["files"]]
        self.assertEqual(files, ["plan.md", "tickets/01-a.md"], "the goal's page lists them")

    def test_nothing_there_yet(self):
        self.assertEqual(self.roci("doc", "list")[:2], (0, "no documents yet\n"))
        rc, _, err = self.roci("doc", "get", "plan.md")
        self.assertEqual(rc, 1)
        self.assertIn("no document plan.md", err)

    def test_an_empty_document_is_refused(self):
        rc, _, err = self.roci("doc", "put", "plan.md")
        self.assertEqual(rc, 2)
        self.assertIn("empty", err)

    def test_only_inside_a_job(self):
        rc, _, err = self.roci("doc", "list", job=False)
        self.assertEqual(rc, 2)
        self.assertIn("inside a Roci job session", err)

    def test_only_the_parents_documents_can_be_read_and_none_written(self):
        self.assertEqual(self.c.get(f"/v1/goals/{self.job['goal']}")["goal"]["parent"], self.goal)
        self.c.pack_store_put("sample", "sample-g" + self.goal[2:], "plan.md", b"# Old\n")
        self.assertEqual(self.roci("doc", "get", "plan.md", "--goal", self.goal)[:2], (0, "# Old\n"))
        self.assertIn("plan.md", self.roci("doc", "list", "--goal", self.goal)[1])
        gid = self.c.post("/v1/goals", {"kind": self.c.get(f"/v1/goals/{self.job['goal']}")["goal"]["kind"], "title": "x",
                                        "inputs": {}, "via": "cli"})["goal"]
        self.c.pack_store_put("sample", "sample-g" + gid[2:], "plan.md", b"# Other\n")
        for args in (("get", "plan.md"), ("list",)):
            for other in (gid, "G-3", "G-99"):
                rc, out, err = self.roci("doc", *args, "--goal", other)
                self.assertEqual((rc, out), (2, ""), (args, other))
                self.assertIn(self.goal, err, "it says which one it may read")
        rc, _, err = self.roci("doc", "put", "plan.md", "--goal", self.goal, "--text", "x")
        self.assertEqual(rc, 2)
        self.assertIn("another goal", err)
        self.assertEqual(self.roci("doc", "get", "plan.md", "--goal", self.goal)[1], "# Old\n")

    def test_the_token_writes_only_in_its_own_goals_namespace(self):
        c = self.client(self.token)
        c.pack_store_put("sample", self.ns, "a.md", b"x")
        self.assertEqual(self.c.pack_store_manifest("sample", self.ns)["files"]["a.md"]["by"], self.job["id"])
        other = "sample-g" + str(int(self.job["goal"][2:]) + 1)
        for pack, ns in (("sample", other), ("sample", "sample"), ("sample", "x" + self.ns), ("ticketpack", self.ns)):
            with self.subTest(pack=pack, ns=ns), self.assertRaises(ClientError) as cm:
                c.pack_store_put(pack, ns, "a.md", b"x")
            self.assertIn(cm.exception.status, (403, 404))
            self.assertIsNone(self.c.pack_store_manifest(pack, ns))
        with self.assertRaises(ClientError) as cm:
            c._send("DELETE", f"/v1/packs/sample/store/{self.ns}/files/a.md")
        self.assertEqual(cm.exception.status, 403)

    def test_a_token_that_is_no_longer_good_writes_nothing(self):
        for token, status in (("nonsense", 401), (self.token, 403)):
            if token == self.token:
                self.c.post(f"/v1/goals/{self.job['goal']}/stop", {"via": "cli"})
                self.step()
            with self.subTest(status=status), self.assertRaises(ClientError) as cm:
                self.client(token).pack_store_put("sample", self.ns, "a.md", b"x")
            self.assertEqual(cm.exception.status, status)

    def test_the_owner_writes_anywhere_as_before(self):
        self.assertEqual(self.c.pack_store_put("sample", "anything", "a.md", b"x", by="me")["by"], "me")

    def test_a_result_carries_data_for_the_hooks(self):
        data = {"questions": [{"id": "a", "text": "It's \"which\"?", "allow_text": True}]}
        rc, _, err = self.roci("result", "--ok", "--summary", "s", "--output", "x=http://y", "--data", "-",
                               stdin=json.dumps(data))
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(self.store.get_job(self.job["id"])["result"]["outputs"],
                         [{"name": "x", "url": "http://y"}, {"name": "data", "data": data}])

    def test_data_on_the_command_line_and_data_that_is_none(self):
        for bad in ("{", "[1]", '"x"'):
            rc, _, err = self.roci("result", "--ok", "--summary", "s", "--data", bad)
            self.assertEqual(rc, 2, bad)
            self.assertIn("--data", err)
        self.assertEqual(self.store.get_job(self.job["id"])["state"], "running")
        self.assertEqual(self.roci("result", "--ok", "--summary", "s", "--data", '{"n": 1}')[0], 0)
        self.assertEqual(self.store.get_job(self.job["id"])["result"]["outputs"], [{"name": "data", "data": {"n": 1}}])


if __name__ == "__main__":
    unittest.main()
