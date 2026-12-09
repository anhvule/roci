"""`roci msg <G-n|J-n> "<text>"` and `roci open G-n` print the goal's talk plan."""

import io
import os

from roci.cli import main

from ._util import ServerCase, _mod

PACK = os.path.join(_mod.TESTS, "fixtures", "pack_talk")
CODEX_ID = "01a1ecec-a2be-7313-b740-e793ae38cc3a"


def run(argv, env):
    out, err = io.StringIO(), io.StringIO()
    rc = main(argv, env=dict(env), out=out, err=err)
    return rc, out.getvalue(), err.getvalue()


class TalkCli(ServerCase):
    packs = (PACK,)

    def env(self, **kw):
        return {"ROCI_URL": self.srv.url, **kw}

    def adopted(self, **inputs):
        r = self.c.post("/v1/goals", {"kind": "adopted", "title": "APP-1581",
                                      "inputs": {"ticket": "APP-1581", "worker": "app-north-codex", **inputs},
                                      "via": "cli"})
        self.step()
        return r["goal"]

    def test_msg_a_goal_prints_the_plan(self):
        gid = self.adopted()
        rc, out, err = run(["set", gid, f"agent_session={CODEX_ID}"], self.env())
        self.assertEqual(rc, 0, err)
        rc, out, err = run(["msg", gid.lower(), "what is left?"], self.env())
        self.assertEqual(rc, 0, err)
        [talk] = self.store.list_jobs(goal=gid)
        self.assertEqual(out, f"{gid} has no live session; I will resume its Codex session 01a1ecec in a new "
                              f"terminal in space roci-tp and send this.\n  talk job {talk['id']} · space roci-tp\n")
        self.assertEqual(self.store.inbox(talk["id"])[0]["text"], "Owner (via Roci): what is left?")

    def test_msg_a_job_still_queues_while_it_is_active(self):
        r = self.c.post("/v1/goals", {"kind": "ticket", "title": "APP-7", "inputs": {"ticket": "APP-7"},
                                      "via": "cli"})
        self.step()
        [job] = self.store.list_jobs(goal=r["goal"])
        rc, out, _ = run(["msg", job["id"], "hurry"], self.env())
        self.assertEqual((rc, out), (0, f"queued for {job['id']}\n"))

    def test_open_prints_what_it_starts_and_refusals_exit_2(self):
        gid = self.adopted()
        rc, out, err = run(["open", gid], self.env())
        self.assertEqual(rc, 0, err)
        self.assertTrue(out.startswith(f"{gid} has no live session and no session id; I will open a fresh "
                                       "Codex session in ~/projects/app"), out)
        self.assertIn("nothing is typed. To reload the run there, type `$app-north APP-1581`", out)
        self.c.post(f"/v1/goals/{gid}/stop", {"via": "cli"})
        rc, out, _ = run(["msg", gid, "hi"], self.env())
        self.assertEqual((rc, out), (2, f"{gid} is dropped; nothing to prompt.\n"))
        rc, _, err = run(["msg", "Q-1", "hi"], self.env())
        self.assertEqual(rc, 2)
        self.assertIn("goal (G-n) or job (J-n)", err)
        rc, _, err = run(["open", gid], self.env(ROCI_JOB="J-1"))
        self.assertEqual(rc, 2)
        self.assertIn("refused inside a job session", err)
