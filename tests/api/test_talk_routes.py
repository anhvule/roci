"""Prompt any goal over HTTP: goal message, open, session preview, a job message through the goal's
plan, the lease (talk jobs skip caps, run on parked goals, only for a runner that says `talk`), and a
talk job's events in the goal's activity."""

import os

from roci.cli.client import ClientError
from roci.model import Event

from ._util import TESTS, ServerCase

PACK = os.path.join(TESTS, "fixtures", "pack_talk")
CODEX_ID = "01a1ecec-a2be-7313-b740-e793ae38cc3a"


class TalkRoutes(ServerCase):
    packs = (PACK,)

    def adopted(self, **inputs):
        r = self.c.post("/v1/goals", {"kind": "adopted", "title": "APP-1581",
                                      "inputs": {"ticket": "APP-1581", "worker": "app-north-codex", **inputs},
                                      "via": "cli"})
        self.step()
        return r["goal"]

    def ticket(self):
        r = self.c.post("/v1/goals", {"kind": "ticket", "title": "APP-7", "inputs": {"ticket": "APP-7"},
                                      "via": "cli"})
        self.step()
        return r["goal"]

    def test_goal_message_resumes_and_queues(self):
        gid = self.adopted()
        r = self.c.post(f"/v1/goals/{gid}/inputs", {"set": {"agent_session": CODEX_ID}, "via": "cli"})
        self.assertEqual(r["inputs"]["agent_session"], CODEX_ID)
        pre = self.c.get(f"/v1/goals/{gid}/session")
        self.assertEqual((pre["plan"]["how"], pre["session"], pre["agent"], pre["worker"]),
                         ("resume", None, "codex", "app-north-codex"))
        self.assertEqual(self.store.list_jobs(goal=gid), [], "a preview changes nothing")
        r = self.c.post(f"/v1/goals/{gid}/message", {"text": "what is left?", "via": "board"})
        self.assertEqual(r["plan"]["text"], f"{gid} has no live session; I will resume its Codex session 01a1ecec "
                                            "in a new terminal in space roci-tp and send this.")
        self.assertTrue(r["sent"])
        job = self.store.get_job(r["job"])
        self.assertEqual((job["mode"], job["inputs"]["resume"]["id"]), ("talk", CODEX_ID))
        [item] = self.store.inbox(r["job"])
        self.assertEqual((item["text"], item["sender"]), ("Owner (via Roci): what is left?", "owner"))
        # the talk job is active now: the next message waits for it
        r2 = self.c.post(f"/v1/goals/{gid}/message", {"text": "and the PR?", "via": "cli"})
        self.assertEqual((r2["plan"]["how"], r2["plan"]["job"], r2["job"]), ("busy", r["job"], None))
        with self.assertRaises(ClientError) as cm:
            self.c.post(f"/v1/goals/{gid}/message", {"via": "cli"})
        self.assertEqual(cm.exception.status, 400)

    def test_the_same_key_returns_the_first_job(self):
        gid = self.adopted()
        a = self.c.post(f"/v1/goals/{gid}/message", {"text": "hi", "via": "cli", "key": "m1"})
        b = self.c.post(f"/v1/goals/{gid}/message", {"text": "hi", "via": "cli", "key": "m1"})
        self.assertIsNotNone(a["job"])
        self.assertEqual((b["job"], b["seq"], b["sent"]), (a["job"], a["seq"], True))
        self.assertEqual(len(self.store.list_jobs(goal=gid)), 1)
        self.assertEqual(len(self.store.inbox(a["job"])), 1)

    def test_store_client_lease_matches_the_api(self):
        from roci.runner.client import StoreClient
        busy = self.ticket()
        [b] = self.store.list_jobs(goal=busy)
        gid = self.adopted()
        self.c.post(f"/v1/goals/{gid}/park", {"via": "cli"})
        talk = self.c.post(f"/v1/goals/{gid}/message", {"text": "hi", "via": "cli"})["job"]
        parked_run = self.ticket()
        [pr] = self.store.list_jobs(goal=parked_run)
        self.c.post(f"/v1/goals/{parked_run}/park", {"via": "cli"})
        sc = StoreClient(self.store, mint=lambda j: "tok")
        args = dict(runner="r1", machine="test", workers=["app-north-codex"], reclaim=[], now=self.clock())
        got = sc.lease(capacity={"app-north-codex": 1}, **args)
        self.assertEqual([j["id"] for j in got], [b["id"]], "no talk without talk; a parked goal's run job waits")
        got = sc.lease(capacity={"app-north-codex": 0}, talk=True, **args)
        self.assertEqual([j["id"] for j in got], [talk], "a talk job skips capacity and runs on a parked goal")
        self.assertEqual(self.store.get_job(pr["id"])["state"], "ready")

    def test_open_and_bad_inputs(self):
        gid = self.adopted()
        r = self.c.post(f"/v1/goals/{gid}/open", {"via": "cli"})
        self.assertEqual((r["plan"]["how"], r["plan"]["command"], r["space"], r["terminal"]),
                         ("fresh", "$app-north APP-1581", "roci-tp", None))
        self.assertEqual(self.store.inbox(r["job"]), [], "open sends no words")
        with self.assertRaises(ClientError) as cm:
            self.c.post(f"/v1/goals/{gid}/inputs", {"set": {"agent_session": "no spaces please"}, "via": "cli"})
        self.assertEqual(cm.exception.status, 400)

    def test_job_message_on_a_finished_job_goes_through_the_goal_plan(self):
        gid = self.ticket()
        [build] = self.store.list_jobs(goal=gid)
        self.store.record(Event("job.leased", {"runner": "r1", "until": "2026-01-01T01:00:00Z"}, job=build["id"]))
        self.start_job(build["id"], None)
        self.store.record(Event("job.result", {"verdict": "ok", "summary": "x"}, job=build["id"]))
        r = self.c.post(f"/v1/jobs/{build['id']}/message", {"text": "one more", "via": "cli"})
        self.assertEqual(r["plan"]["how"], "fresh")
        self.assertEqual(self.store.inbox(r["job"])[0]["text"], "Owner (via Roci): one more")
        # an active job keeps the old route: queued on it, no plan
        gid2 = self.ticket()
        [b2] = self.store.list_jobs(goal=gid2)
        r = self.c.post(f"/v1/jobs/{b2['id']}/message", {"text": "hurry", "via": "cli"})
        self.assertNotIn("plan", r)
        self.assertEqual(self.store.inbox(b2["id"])[0]["text"], "Owner (via Roci): hurry")

    def test_lease_skips_caps_runs_on_parked_goals_and_needs_a_talk_runner(self):
        busy = self.ticket()                   # its build job takes the codex worker's one slot
        [b] = self.store.list_jobs(goal=busy)
        got = self.lease(workers=("app-north-codex",))
        self.assertEqual([j["id"] for j in got["jobs"]], [b["id"]])
        gid = self.adopted()
        self.c.post(f"/v1/goals/{gid}/park", {"via": "cli"})
        r = self.c.post(f"/v1/goals/{gid}/message", {"text": "hi", "via": "cli"})
        talk = r["job"]
        self.assertIsNotNone(talk, "a parked goal may be prompted")
        other = self.ticket()                  # a run job: at capacity
        [o] = self.store.list_jobs(goal=other)
        got = self.lease(workers=("app-north-codex",))
        skipped = {s["job"]: s["reason"] for s in got["skipped"]}
        self.assertEqual(skipped[talk], "this runner does not run talk jobs")
        self.assertEqual(skipped[o["id"]], "worker at capacity")
        got = self.lease(workers=("app-north-codex",), talk=True)
        self.assertEqual([j["id"] for j in got["jobs"]], [talk])
        self.assertEqual(got["jobs"][0]["mode"], "talk")
        # a held talk job does not count against the cap either
        self.c.post(f"/v1/jobs/{b['id']}/cancel", {"via": "cli"})
        got = self.lease(workers=("app-north-codex",), talk=True)
        self.assertEqual([j["id"] for j in got["jobs"]], [o["id"]])

    def test_a_finished_goal_refuses_and_its_events_include_talk(self):
        gid = self.adopted()
        r = self.c.post(f"/v1/goals/{gid}/message", {"text": "hi", "via": "cli"})
        evs = self.c.get("/v1/events", goal=gid)["events"]
        talk_types = [e["type"] for e in evs if e.get("job") == r["job"]]
        self.assertEqual(talk_types, ["job.created", "session.input.queued"])
        self.assertTrue(all(e["goal"] == gid for e in evs if e.get("job") == r["job"]))
        self.c.post(f"/v1/goals/{gid}/stop", {"via": "cli"})
        r = self.c.post(f"/v1/goals/{gid}/message", {"text": "hi", "via": "cli"})
        self.assertEqual((r["plan"]["how"], r["plan"]["text"], r["job"], r["sent"]),
                         ("refuse", f"{gid} is dropped; nothing to prompt.", None, False))

    def test_max_active_caps_run_and_talk_and_orders_stacks_bottom_up(self):
        from roci.config import Config
        self.srv.api.config = Config(machine=self.srv.api.machine,
                                     runner={"workers": {"app-north-codex": {"max_active": 1}}})
        # Build a 2-layer stack: parent -> child, with child's talk job created FIRST (lower job id).
        parent = self.adopted()
        child = self.adopted()
        self.store.record(Event("goal.fact", {"name": "stack_parent", "value": {"goal": parent, "n": 1}}, goal=child))
        c_talk = self.c.post(f"/v1/goals/{child}/message", {"text": "fix child", "via": "cli"})["job"]
        p_talk = self.c.post(f"/v1/goals/{parent}/message", {"text": "fix parent", "via": "cli"})["job"]
        # Bottom-up + ancestor guard: parent leases first even though child had an earlier job id.
        got = self.lease(workers=("app-north-codex",), talk=True)
        self.assertEqual([j["id"] for j in got["jobs"]], [p_talk])
        skipped = {s["job"]: s["reason"] for s in got["skipped"]}
        self.assertIn(parent, skipped[c_talk])
        # Another unrelated goal's talk job is blocked by max_active = 1 while parent's talk holds the slot.
        other = self.adopted()
        o_talk = self.c.post(f"/v1/goals/{other}/message", {"text": "unrelated", "via": "cli"})["job"]
        got2 = self.lease(workers=("app-north-codex",), talk=True)
        self.assertEqual(got2["jobs"], [])
        self.assertEqual({s["job"]: s["reason"] for s in got2["skipped"]}[o_talk], "worker at max_active (1)")
        # Cancel unrelated job and finish parent cleanly (started + input delivered + result ok): child unblocks.
        self.c.post(f"/v1/jobs/{o_talk}/cancel", {"via": "cli"})
        self.start_job(p_talk, None)
        inp = self.store.inbox(job=p_talk)[0]
        self.store.record(Event("session.input.sent", {"input_seq": inp["seq"]}, job=p_talk))
        self.store.record(Event("job.result", {"verdict": "ok", "summary": "done"}, job=p_talk))
        got3 = self.lease(workers=("app-north-codex",), talk=True)
        self.assertEqual([j["id"] for j in got3["jobs"]], [c_talk])
