"""Workers of one `cap_group` share one cap at lease time; a job whose worker is an alias leases
under the worker that answers to it; `POST /v1/goals/{id}/inputs` is refused while a job runs."""

import dataclasses

from roci.cli.client import ClientError

from ._util import ServerCase


class CapGroup(ServerCase):
    def setUp(self):
        super().setUp()
        self.drive_to_jobs()
        base = self.reg.workers["sample-worker"]
        self.reg.workers["sample-worker"] = dataclasses.replace(base, cap=1, cap_group="grp",
                                                                aliases=["old-sample"])
        self.reg.workers["sample-twin"] = dataclasses.replace(base, name="sample-twin", cap=1,
                                                              cap_group="grp", aliases=[])
        self.reg.aliases["old-sample"] = "sample-worker"

    def test_one_group_one_cap(self):
        self.store.record({"type": "job.worker", "job": "J-2", "source": "core", "body": {"worker": "sample-twin"}})
        got = self.lease(workers=("sample-worker", "sample-twin"))
        self.assertEqual(len(got["jobs"]), 1)
        self.assertIn("worker at capacity", [s["reason"] for s in got["skipped"]])

    def test_an_alias_job_leases_under_its_worker(self):
        self.store.record({"type": "job.worker", "job": "J-1", "source": "core", "body": {"worker": "old-sample"}})
        got = self.lease(workers=("sample-worker",))
        self.assertEqual([j["id"] for j in got["jobs"]], ["J-1"])

    def test_inputs_refused_while_a_job_runs(self):
        self.lease(workers=("sample-worker",))
        self.start_job("J-1")
        goal = self.store.get_job("J-1")["goal"]
        with self.assertRaises(ClientError) as cm:
            self.c.post(f"/v1/goals/{goal}/inputs", {"set": {"ai": "codex"}, "via": "cli"})
        self.assertEqual(cm.exception.status, 409)
        self.assertIn("J-1", cm.exception.message)
        with self.assertRaises(ClientError) as cm:
            self.c.post(f"/v1/goals/{goal}/inputs", {"set": {}, "via": "cli"})
        self.assertEqual(cm.exception.status, 400)


class InputsAllowList(CapGroup):
    def test_keys_outside_the_allow_list_are_400_naming_the_key(self):
        goal = self.store.get_job("J-1")["goal"]
        for key, val in (("ticket", "X-1"), ("machine", "other"), ("repo", "r"),
                         ("worker", "w"), ("allowed_paths", ["**"])):
            with self.assertRaises(ClientError) as cm:
                self.c.post(f"/v1/goals/{goal}/inputs", {"set": {key: val}, "via": "cli"})
            self.assertEqual(cm.exception.status, 400, key)
            self.assertIn(repr(key), cm.exception.message)
        with self.assertRaises(ClientError) as cm:
            self.c.post(f"/v1/goals/{goal}/inputs", {"set": {"auto_merge": "yes"}, "via": "cli"})
        self.assertEqual(cm.exception.status, 400)
        self.assertIn("auto_merge must be", cm.exception.message)
        with self.assertRaises(ClientError) as cm:
            self.c.post(f"/v1/goals/{goal}/inputs", {"set": {"ai": "llama"}, "via": "cli"})
        self.assertEqual(cm.exception.status, 400)
        self.assertIn("agent must be", cm.exception.message)

    def test_auto_merge_toggle_checks_capabilities_and_allows_running_job(self):
        self.lease(workers=("sample-worker",))
        self.start_job("J-1")
        goal = self.store.get_job("J-1")["goal"]
        g = self.store.get_goal(goal)
        wf = self.reg.workflows[g["workflow"]]
        # Refused when workflow lacks allow_auto_merge
        with self.assertRaises(ClientError) as cm:
            self.c.post(f"/v1/goals/{goal}/inputs", {"set": {"auto_merge": True}, "via": "board"})
        self.assertEqual(cm.exception.status, 409)
        self.assertIn("does not support auto-merge", cm.exception.message)
        # Refused when workflow allows it but worker does not
        self.reg.workflows[g["workflow"]] = dataclasses.replace(wf, allow_auto_merge=True)
        with self.assertRaises(ClientError) as cm:
            self.c.post(f"/v1/goals/{goal}/inputs", {"set": {"auto_merge": True}, "via": "board"})
        self.assertEqual(cm.exception.status, 409)
        self.assertIn("sample-worker does not support auto-merge", cm.exception.message)
        # Allowed even while the job is running when both workflow and worker support auto-merge
        self.reg.workers["sample-worker"] = dataclasses.replace(
            self.reg.workers["sample-worker"], allow_auto_merge=True)
        r = self.c.post(f"/v1/goals/{goal}/inputs", {"set": {"auto_merge": True}, "via": "board"})
        self.assertTrue(r["inputs"]["auto_merge"])
        r2 = self.c.post(f"/v1/goals/{goal}/inputs", {"set": {"auto_merge": False}, "via": "board"})
        self.assertFalse(r2["inputs"]["auto_merge"])

    def test_a_running_job_refuses_a_new_agent_in_plain_words(self):
        self.lease(workers=("sample-worker",))
        self.start_job("J-1")
        goal = self.store.get_job("J-1")["goal"]
        with self.assertRaises(ClientError) as cm:
            self.c.post(f"/v1/goals/{goal}/inputs", {"set": {"agent": "codex"}, "via": "cli"})
        self.assertEqual(cm.exception.status, 409)
        self.assertIn("J-1 is running on", cm.exception.message)
        self.assertIn("applies to a job not started yet or to a retry. Stop or finish J-1 first",
                      cm.exception.message)
        self.assertIn("follow-up message", cm.exception.message)
