"""`roci test` for the core and news-digest packs, and what the packs promise."""

import unittest

from roci.engine.sim import Simulator, format_results, run_pack_tests

from ._util import CORE_PACK, NEWS_PACK, SAMPLE, registry


class CorePacksTest(unittest.TestCase):
    def test_pack_tests_pass(self):
        for pack in (CORE_PACK, NEWS_PACK):
            res = run_pack_tests(pack)
            self.assertTrue(res, pack)
            self.assertTrue(all(r.ok for r in res), format_results(res))

    def test_packs_load_together_with_the_sample(self):
        reg = registry(SAMPLE, CORE_PACK, NEWS_PACK)
        self.assertEqual(set(reg.packs), {"sample", "core", "news-digest"})
        self.assertEqual(reg.workflow_for_kind("brief").name, "daily-brief")
        self.assertEqual(reg.workflow_for_kind("digest").name, "news-digest")

    def test_every_workflow_says_what_it_does_in_plain_words(self):
        # The board's Workflows page reads these; a workflow without them shows only step ids.
        reg = registry(CORE_PACK, NEWS_PACK)
        for name, wf in reg.workflows.items():
            self.assertTrue(wf.title and wf.description and wf.starts, name)
            self.assertEqual([s.id for s in wf.steps.values() if not s.note], [], name)
        for pack in reg.packs.values():
            self.assertTrue(pack.raw.get("title") and pack.raw.get("description"), pack.name)
        # The Workers page reads these; a worker without them shows only its file name.
        for name, w in reg.workers.items():
            self.assertTrue(w.title and w.role and w.icon, name)
            self.assertRegex(w.icon, r"^[A-Za-z]{2,4}$", name)      # letters for a tile, never a picture

    def test_brief_is_scheduled_and_live_digest_is_off(self):
        reg = registry(CORE_PACK, NEWS_PACK)
        [s] = reg.pack("core").schedules
        self.assertEqual((s["cron"], s["goal_kind"]), ("30 8 * * *", "brief"))
        self.assertTrue(reg.worker("brief").live)
        self.assertFalse(reg.worker("digest-reader").live)
        [d] = reg.pack("news-digest").schedules
        self.assertIs(d.get("enabled"), False)
        self.assertTrue(reg.pack("news-digest").raw["config"]["sources"])

    def test_workers_allow_only_the_commands_they_need(self):
        reg = registry(CORE_PACK, NEWS_PACK)

        def allowed(worker):
            [arg] = [a for a in reg.worker(worker).args if a.startswith("--allowedTools")]
            return set(arg.split("=", 1)[1].split(","))

        self.assertEqual(allowed("brief"), {"Bash(roci now:*)", "Bash(roci goals:*)", "Bash(roci goal:*)",
                                            "Bash(roci why:*)", "Bash(roci result:*)"})
        self.assertEqual(allowed("digest-reader"), {"Bash(roci result:*)", "WebFetch"})
        for w in ("brief", "digest-reader"):
            self.assertEqual(len([a for a in reg.worker(w).args if "allowedTools" in a]), 1)
            self.assertNotIn("Bash(roci:*)", " ".join(reg.worker(w).args))
            self.assertNotIn("dangerously", " ".join(reg.worker(w).args))

    def test_kickoffs_carry_the_rules(self):
        from roci.runner.native import render_text
        reg = registry(CORE_PACK, NEWS_PACK)
        brief = reg.worker("brief")
        text = render_text(brief.kickoff, {"inputs": {"goal": "G-1"}})
        for part in ("Decided without you", "Finished", "Waits on you", "Oldest first", "nothing to report"):
            self.assertIn(part, text)
        digest = reg.worker("digest-reader")
        text = render_text(digest.kickoff, {"inputs": {"sources": ["https://example.org/rss"], "max_items": 3}})
        self.assertIn("at most 3 items", text)
        self.assertIn("https://example.org/rss", text)

    def test_ok_brief_with_a_blank_summary_requests_no_send(self):
        for summary in ("", "  \n\t", None):
            sim = Simulator(registry(CORE_PACK))
            self.addCleanup(sim.store.close)
            gid = sim.start_goal("daily-brief")
            [job] = sim.store.list_jobs(goal=gid)
            body = {"verdict": "ok"} if summary is None else {"verdict": "ok", "summary": summary}
            for t, b in (("job.leased", {"runner": "r1", "until": "2026-01-01T00:01:30Z"}),
                         ("job.started", {"session": "S-1"}), ("job.result", body)):
                sim.feed({"type": t, "job": job["id"], "body": b})
            sim.advance(3600)                   # the backstop timer fires on a finished goal
            self.assertFalse([c for c in sim.commands if c["type"] == "RequestEffect"], repr(summary))
            self.assertEqual(sim.store.list_effects(goal=gid), [])
            self.assertEqual((sim.goal(gid)["state"], sim.goal(gid)["step"]), ("done", "end.done"))

    def test_ok_brief_with_text_is_sent(self):
        sim = Simulator(registry(CORE_PACK))
        self.addCleanup(sim.store.close)
        gid = sim.start_goal("daily-brief")
        [job] = sim.store.list_jobs(goal=gid)
        for t, b in (("job.leased", {"runner": "r1", "until": "2026-01-01T00:01:30Z"}),
                     ("job.started", {"session": "S-1"}),
                     ("job.result", {"verdict": "ok", "summary": "Finished: G-4."})):
            sim.feed({"type": t, "job": job["id"], "body": b})
        [e] = sim.store.list_effects(goal=gid)
        self.assertEqual((e["kind"], e["payload"]["text"]), ("telegram.send", "Finished: G-4."))

    def test_a_digest_job_for_a_worker_that_is_not_live_still_starts_as_a_command(self):
        reg = registry(NEWS_PACK)
        sim = Simulator(reg)
        self.addCleanup(sim.store.close)
        sim.start_goal("news-digest", inputs={"sources": ["https://example.org/rss"], "max_items": 2})
        self.assertEqual(sim.commands[0]["type"], "StartJob")
        self.assertEqual(sim.store.list_jobs()[0]["state"], "ready")     # the runner leaves it there


if __name__ == "__main__":
    unittest.main()
