"""`SetLink`: a hook sets, changes or removes a link of its own goal (event `goal.link`)."""

import unittest

from roci.model import SetLink, command_from_dict
from roci.store import Store

from ._util import job_flow, registry, run, sim_for

DONE = ("job.result", {"verdict": "ok", "summary": "s"})


class SetLinkTest(unittest.TestCase):
    def start(self, *links):
        def after(view, job, now):
            return [SetLink(goal=view.id, name=n, value=v, key=view.key(f"link:{i}")) for i, (n, v) in enumerate(links)]
        return sim_for(self, registry(job_flow(then="after"), hooks={"after": after}))[0]

    def links_after(self, *links):
        sim = self.start(*links)
        sim.feed({"type": "goal.link", "goal": "G-1", "body": {"name": "old", "value": "x"}})
        run(sim, "J-1", DONE)
        return sim.goal()["links"]

    def test_it_sets_changes_and_removes_one_link(self):
        self.assertEqual(self.links_after(("repo", "shop")), {"old": "x", "repo": "shop"})
        self.assertEqual(self.links_after(("old", "y")), {"old": "y"})
        self.assertEqual(self.links_after(("old", None)), {})

    def test_a_link_set_this_way_gets_the_events_of_what_it_names(self):
        sim = self.start(("pr", "https://git.example/o/r/pull/1"))
        sim.feed({"type": "goal.link", "goal": "G-1", "body": {"name": "pr", "value": "https://git.example/o/r/pull/1"}})
        sim.feed({"type": "github.pr.merged", "body": {"url": "https://git.example/o/r/pull/1"}})
        self.assertEqual(sim.goal()["facts"]["pr"]["state"], "merged")

    def test_a_bad_name_or_value_is_refused(self):
        sim = self.start()
        for body in ({"value": "x"}, {"name": "", "value": "x"}, {"name": "pr", "value": 3}, {"name": "pr", "value": ""}):
            sim.feed({"type": "goal.link", "goal": "G-1", "body": body})
            self.assertTrue(sim.store.events(type="goal.link")[-1].rejected, body)
        self.assertEqual(sim.goal()["links"], {})

    def test_it_is_a_command_like_the_others_and_a_rebuild_keeps_it(self):
        self.assertEqual(command_from_dict({"type": "SetLink", "goal": "G-1", "name": "a", "value": "b"}),
                         SetLink(goal="G-1", name="a", value="b"))
        sim = self.start(("repo", "shop"))
        run(sim, "J-1", DONE)
        sim.store.rebuild()
        self.assertEqual(sim.goal()["links"], {"repo": "shop"})
        self.assertIsInstance(sim.store, Store)


if __name__ == "__main__":
    unittest.main()
