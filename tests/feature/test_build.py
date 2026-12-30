"""An approved feature is built ticket by ticket: the flow (with the pack's own builder, and with a workflow
of the home), the worktrees, the watch of the pull requests, and the script that marks one ready."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace

from roci import ids
from roci.engine.sim import Simulator
from roci.model import Event
from roci.packs import LoadError
from roci.runtime.ctx import Ctx
from roci.runtime.triggers import TriggerRunner
from roci.store import Store

from . import test_feature_pack as base

ONE = {"id": "01", "title": "Share a basket", "minutes": 20, "blocked_by": []}
TWO = {"id": "02", "title": "List a basket", "minutes": 20, "blocked_by": ["01"]}
THREE = {"id": "03", "title": "Leave a basket", "minutes": 10, "blocked_by": []}
SHOP = base.SHOP + 'check = "make test"\n'
SHOPS = SHOP + '[[pack.feature.repos]]\nname = "docs"\npath = "/work/docs"\n'
JIRA_PACK = os.path.join(base.CORE, "packs", "jira")
PR = "https://git.example/o/shop/pull/{}".format

# A stand-in for the workflow of a home that calls its own build harness.
HARNESS = '''name = "harness"
handles = ["harness-ticket"]
start = "work"
[step.work]
type = "wait"
for = ["harness.done"]
on."harness.done" = "end.done"
'''


def harness(test):
    """The folder of a pack with the stand-in workflow."""
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    os.makedirs(os.path.join(tmp.name, "home-pack", "workflows"))
    for name, text in (("pack.toml", 'name = "home-pack"\nversion = "1"\n'), ("workflows/harness.toml", HARNESS)):
        with open(os.path.join(tmp.name, "home-pack", name), "w", encoding="utf-8") as f:
            f.write(text)
    return os.path.join(tmp.name, "home-pack")


class BuildCase(unittest.TestCase):
    text, packs, inputs, tickets = SHOP, (), {}, (ONE, TWO, THREE)

    def setUp(self):
        self.reg = base.load(self.text, packs=(base.CORE_PACK, base.PACK, *self.more_packs()))
        self.sim = Simulator(self.reg)
        self.addCleanup(self.sim.store.close)

    def more_packs(self):
        return self.packs

    def goal(self, gid="G-1"):
        return self.sim.goal(gid)

    def at(self, gid="G-1"):
        return self.goal(gid)["step"]

    def job(self, gid="G-1"):
        return self.sim.store.list_jobs(goal=gid)[-1]

    def report(self, verdict="ok", gid="G-1", summary="s", **data):
        """The newest job of the goal runs and reports. Returns the step the goal is at then."""
        j = self.job(gid)
        self.assertEqual(j["state"], "ready", j)
        for t, b in (("job.leased", {"runner": "r", "until": ids.add_seconds(self.sim.now, 90)}), ("job.started", {"session": "S-1"}),
                     ("job.result", {"verdict": verdict, "summary": summary, "outputs": [{"name": "data", "data": data}]})):
            self.sim.feed({"type": t, "job": j["id"], "body": b})
        return self.at(gid)

    def tap(self, option, gid="G-1"):
        q = self.sim.store.list_questions(goal=gid)[-1]["id"]
        self.sim.feed({"type": "question.answered", "question": q, "actor": "you",
                       "body": {"by": "you", "option": option, "answer": option}})
        return self.at(gid)

    def approve(self, repo="shop", title="Baskets", tickets=None):
        """A new feature up to its second approval, given. Returns its goal."""
        gid = self.sim.start_goal("feature", title=title, inputs={"repo": repo, **self.inputs})
        self.report(gid=gid, commit="abc", jira={"type": "Story", "level": 0})
        for _ in range(3):
            self.report(gid=gid)
        self.tap("approve", gid)
        self.report(gid=gid, tickets=list(tickets or self.tickets))
        self.approve_tickets(gid)
        return gid

    def approve_tickets(self, gid):
        self.tap("approve", gid)

    def built(self, n, gid="G-1"):
        """The ticket at hand, built and reviewed, up to the wait for its merge."""
        self.assertEqual(self.report(gid=gid, pull_request=PR(n)), "review")
        self.assertEqual(self.report(gid=gid, passed=True), "ready")
        self.assertEqual(self.report(gid=gid), "merge")

    def checked(self, gid="G-1"):
        """All is merged: what was built is compared with the spec, and every story is met."""
        self.assertEqual(self.at(gid), "end-read")
        self.assertEqual(self.report(gid=gid), "end-check")
        self.assertEqual(self.report(gid=gid, stories=[{"story": "Share a basket", "state": "met", "where": "a.py:1"}]), "end.done")

    def pull(self, what, n):
        self.sim.feed({"type": f"github.pr.{what}", "body": {"url": PR(n)}})

    def question(self, gid="G-1"):
        return self.sim.store.list_questions(goal=gid)[-1]

    def reason(self, gid="G-1"):
        return self.sim.store.events(goal=gid, type="goal.step")[-1].body["reason"]

    def told(self, gid="G-1"):
        return [e["payload"]["text"] for e in self.sim.store.list_effects(goal=gid, kind="telegram.send")]


class OwnBuilderTest(BuildCase):
    def test_what_the_dev_and_the_reviewer_are_given(self):
        self.inputs = {"figma": ["https://figma.example/f1"], "slack": ["https://chat.example/t1"], "notes": "Secret note."}
        self.approve()
        self.assertEqual(self.at(), "build")
        dev = self.job()
        self.assertEqual((dev["worker"], dev["inputs"]["role"]), ("feature-dev", "dev"))
        self.assertEqual({k: dev["inputs"][k] for k in ("ticket", "ticket_title", "repo_path", "branch", "work_branch", "check",
                                                        "pr_title", "docs", "pull_request")},
                         {"ticket": "01", "ticket_title": "Share a basket", "repo_path": "/work/shop", "branch": "main",
                          "work_branch": "feature/g1-01-share-a-basket", "check": "make test", "pr_title": "Share a basket",
                          "docs": "feature-g1", "pull_request": ""})
        self.assertEqual(self.report(pull_request=PR(1)), "review")
        rev = self.job()
        self.assertEqual((rev["worker"], rev["inputs"]["role"], rev["inputs"]["ticket"]), ("feature-reviewer", "reviewer", "01"))
        for j in (dev, rev):
            text = json.dumps(j["inputs"])
            for source in ("figma.example", "chat.example", "Secret note", "source_tools"):
                self.assertNotIn(source, text)

    def test_the_prompts_render(self):
        self.approve()
        for data in ({"pull_request": PR(1)}, {"passed": False, "findings": ["No test."]}):
            j = self.job()
            w = self.reg.worker(j["worker"], role=j["inputs"]["role"])
            ad = self.reg.load_class(w.adapter, "feature")(w)
            ad.repos = {j["id"]: {"work_dir": "/w", "diff_file": "/d"}}
            text = ad.kickoff(j, w)
            self.assertIn("ticket 01", text)
            self.assertNotRegex(text, r"\{[a-z_]+\}")
            self.report(**data)

    def test_the_title_of_the_pull_request_has_the_jira_key(self):
        self.approve()
        self.sim.feed({"type": "goal.fact", "goal": "G-1", "body": {"name": "tickets", "value": [
            {**ONE, "state": "merged"}, {**TWO, "jira": "ABC-9"}]}})
        self.sim.store.append(Event("goal.step", {"to": "turn"}, goal="G-1"))
        self.sim.step()
        self.assertEqual(self.job()["inputs"]["pr_title"], "ABC-9: List a basket")

    def test_one_pull_request_at_a_time_and_the_next_after_the_merge(self):
        self.approve()
        for n, t in enumerate((ONE, TWO, THREE), 1):
            self.assertEqual((self.at(), self.job()["inputs"]["ticket"]), ("build", t["id"]))
            self.built(n)
            self.assertEqual(self.goal()["links"]["pr"], PR(n))
            jobs = len(self.sim.store.list_jobs(goal="G-1"))
            self.sim.feed({"type": "tick"})
            self.assertEqual((self.at(), len(self.sim.store.list_jobs(goal="G-1"))), ("merge", jobs))
            self.assertIn(f"Ticket {n} of 3", self.goal()["facts"]["progress"])
            self.pull("merged", n)
        self.assertEqual(self.reason(), "all 3 tickets are merged")
        self.checked()
        self.assertEqual((self.goal()["state"], self.reason()), ("done", "all 3 tickets are merged"))
        self.assertEqual([(t["state"], t["pr"]) for t in self.goal()["facts"]["tickets"]], [("merged", PR(n)) for n in (1, 2, 3)])
        told = self.told()
        self.assertEqual(len(told), 3, "that the goal is done is told by the core")
        self.assertIn(PR(2), told[1])
        self.assertIn("All 3 tickets are merged.", self.goal()["facts"]["progress"])

    def test_it_requests_no_merge_and_nothing_else_outside(self):
        self.approve(tickets=[ONE])
        self.built(1)
        self.pull("merged", 1)
        self.assertEqual({e["kind"] for e in self.sim.store.list_effects(goal="G-1")}, {"telegram.send"})

    def test_the_events_of_another_pull_request_move_nothing(self):
        self.approve()
        self.built(1)
        self.pull("merged", 7)
        self.assertEqual(self.at(), "merge")

    def test_a_merge_that_came_before_the_wait_is_seen(self):
        self.approve()
        self.report(pull_request=PR(1))
        self.report(passed=True)
        self.sim.store.append(Event("goal.link", {"name": "pr", "value": PR(1)}, goal="G-1"))
        self.report()
        self.sim.feed({"type": "goal.fact", "goal": "G-1", "body": {"name": "pr", "value": {"url": PR(1), "state": "merged"}}})
        self.sim.feed({"type": "tick"})
        self.assertEqual((self.at(), self.job()["inputs"]["ticket"]), ("build", "02"))

    def test_a_review_sends_it_back_once(self):
        self.approve()
        self.report(pull_request=PR(1))
        self.assertEqual(self.report(passed=False, findings=["No test for an empty basket."]), "build")
        again = self.job()["inputs"]
        self.assertEqual((again["findings"], again["pull_request"], again["work_branch"]),
                         ("- No test for an empty basket.", PR(1), "feature/g1-01-share-a-basket"))
        self.assertEqual(self.report(pull_request=PR(1)), "review")
        self.assertEqual(self.report(passed=False, findings=["Still none."]), "stuck")
        self.assertIn("Still none.", self.question()["text"])
        self.assertIn(PR(1), self.question()["text"])
        self.assertEqual(self.tap("retry"), "build")
        self.assertEqual(self.job()["inputs"]["findings"], "- Still none.")
        self.report(pull_request=PR(1))
        self.assertEqual(self.report(passed=True), "ready")

    def test_a_review_that_says_neither_is_not_a_pass(self):
        self.approve()
        self.report(pull_request=PR(1))
        self.assertEqual(self.report(), "review")
        self.assertEqual(self.report(passed=False), "stuck")

    def test_the_second_failure_asks(self):
        self.approve()
        self.assertEqual(self.report("failed", summary="The build tool is gone."), "build")
        self.assertIn("The build tool is gone.", self.job()["inputs"]["problem"])
        self.assertEqual(self.report("failed", summary="Gone again."), "stuck")
        q = self.question()
        self.assertEqual([o["id"] for o in q["options"]], ["retry", "skip", "change", "stop"])
        self.assertIn("Ticket 1 of 3", q["text"])
        self.assertIn("Gone again.", q["text"])
        self.assertEqual(self.tap("retry"), "build")
        self.assertEqual(self.report("failed"), "build", "a retry has two tries again")
        self.assertEqual(self.report("failed"), "stuck")
        self.tap("stop")
        self.assertEqual(self.goal()["state"], "dropped")

    def test_what_counts_as_a_failure_of_the_dev(self):
        for verdict, data in (("ok", {}), ("ok", {"pull_request": "done"}), ("partial", {"pull_request": PR(1)})):
            with self.subTest(verdict=verdict, data=data):
                gid = self.approve(repo="shop")
                self.assertEqual(self.report(verdict, gid=gid, **data), "build")
                self.assertTrue(self.job(gid)["inputs"]["problem"])
                self.sim.feed({"type": "goal.state", "goal": gid, "actor": "you", "body": {"state": "dropped"}})

    def test_a_lost_job_is_a_failure_with_its_reason(self):
        self.approve()
        j = self.job()["id"]
        self.sim.feed({"type": "job.leased", "job": j, "body": {"runner": "r", "until": ids.add_seconds(self.sim.now, 90)}})
        self.sim.feed({"type": "job.lost", "job": j, "body": {"reason": "start: RuntimeError: main could not be fetched"}})
        self.assertEqual(self.at(), "build")
        self.assertIn("main could not be fetched", self.job()["inputs"]["problem"])

    def test_a_failed_review_or_a_failed_mark_is_tried_there_again(self):
        self.approve()
        self.report(pull_request=PR(1))
        self.assertEqual([self.report("failed"), self.report("failed")], ["review", "stuck"])
        self.assertEqual(self.tap("retry"), "review")
        self.report(passed=True)
        self.assertEqual([self.report("failed", summary="no gh"), self.report("failed", summary="no gh")], ["ready", "stuck"])
        self.assertEqual(self.tap("retry"), "ready")
        self.assertEqual(self.report(), "merge")

    def test_closed_without_a_merge_asks_and_a_retry_starts_a_new_pull_request(self):
        self.approve()
        self.built(1)
        self.pull("closed", 1)
        self.assertEqual(self.at(), "stuck")
        self.assertIn("closed without a merge", self.question()["text"])
        self.assertEqual(self.tap("retry"), "build")
        again = self.job()["inputs"]
        self.assertEqual((again["pull_request"], again["work_branch"]), ("", "feature/g1-01-share-a-basket-2"))
        self.assertIn(PR(1), again["problem"])
        self.built(2)
        self.sim.feed({"type": "tick"})
        self.assertEqual(self.at(), "merge", "the state of the closed one is not taken for that of the new one")
        self.pull("merged", 2)
        self.assertEqual(self.job()["inputs"]["ticket"], "02")

    def test_one_that_was_closed_and_then_merged_after_all_is_merged(self):
        self.approve()
        self.built(1)
        self.pull("closed", 1)
        self.pull("merged", 1)
        self.assertEqual(self.tap("retry"), "build")
        self.assertEqual(self.job()["inputs"]["ticket"], "02")

    def test_skip_and_change_start_a_change_request(self):
        for option, step in (("skip", "since"), ("change", "request-words")):
            with self.subTest(option=option):
                gid = self.approve()
                self.report("failed", gid=gid)
                self.report("failed", gid=gid)
                self.assertEqual(self.tap(option, gid), step)
                self.assertEqual(self.goal(gid)["state"], "waiting_you" if option == "change" else "open")
                if option == "skip":
                    self.assertIn("ticket 01", self.goal(gid)["facts"]["request"]["texts"][0])
                self.sim.feed({"type": "goal.step", "goal": gid, "body": {"to": "turn", "reason": "again"}})
                self.assertEqual(self.at(gid), "since" if option == "skip" else "build", "a request that began is not forgotten")
                self.sim.feed({"type": "goal.state", "goal": gid, "actor": "you", "body": {"state": "dropped"}})
        self.assertIn("turn", self.reg.workflow("feature").manager_may)


class TurnTest(BuildCase):
    text, tickets = SHOPS, (ONE,)

    def finish(self, gid, n):
        self.built(n, gid)
        self.pull("merged", n)
        self.checked(gid)
        self.assertEqual(self.goal(gid)["state"], "done")

    def test_the_second_feature_of_a_repo_waits_and_the_oldest_waiting_goes_first(self):
        a = self.approve(title="A")
        c_first = self.sim.start_goal("feature", title="Older, but approved last", inputs={"repo": "shop"})
        self.sim.advance(60)
        b = self.approve(title="B")
        self.sim.advance(60)
        self.assertEqual([self.at(a), self.at(b)], ["build", "turn"])
        self.assertIn(a, self.goal(b)["facts"]["progress"])
        c = c_first
        self.report(gid=c)
        for _ in range(3):
            self.report(gid=c)
        self.tap("approve", c)
        self.report(gid=c, tickets=[ONE])
        self.tap("approve", c)
        self.assertEqual(self.at(c), "turn")
        self.finish(a, 1)
        self.assertEqual([self.at(b), self.at(c)], ["build", "turn"], "B has waited longer")
        self.assertIn("Ticket 1 of 1", self.goal(b)["facts"]["progress"])
        self.finish(b, 2)
        self.assertEqual(self.at(c), "build")

    def test_a_feature_that_is_dropped_lets_the_next_one_go(self):
        a, b, c = self.approve(), self.approve(), self.approve()
        for gone, then in ((b, a), (a, c)):
            self.sim.feed({"type": "goal.state", "goal": gone, "actor": "you", "body": {"state": "dropped"}})
            self.assertEqual(self.at(then), "build")

    def test_a_parked_feature_keeps_its_turn(self):
        a, b = self.approve(), self.approve()
        self.sim.feed({"type": "goal.step", "goal": a, "body": {"to": "end.parked", "reason": "x"}})
        self.sim.feed({"type": "tick"})
        self.assertEqual((self.goal(a)["state"], self.at(b)), ("parked", "turn"))

    def test_one_that_was_parked_while_it_waited_is_passed_over(self):
        a, b, c = self.approve(), self.approve(), self.approve()
        self.sim.feed({"type": "goal.state", "goal": b, "actor": "you", "body": {"state": "parked"}})
        self.finish(a, 1)
        self.assertEqual((self.at(b), self.at(c)), ("turn", "build"))

    def test_two_repos_build_together(self):
        a, b = self.approve("shop"), self.approve("docs")
        self.assertEqual([self.at(a), self.at(b)], ["build", "build"])
        self.assertEqual([self.goal(g)["links"]["repo"] for g in (a, b)], ["shop", "docs"])

    def test_a_feature_that_only_plans_holds_nobody(self):
        self.sim.start_goal("feature", title="Planning", inputs={"repo": "shop"}, links={"repo": "shop"})
        self.assertEqual(self.at(self.approve()), "build")


class OutsideBuilderTest(BuildCase):
    """The home names a goal kind of its own as the builder."""

    inside = 'ticket = "{id}"\ntitle = "{title}"\nrepo = "{repo}"\nfile = "{file}"\nmode = "pr"\n'
    top = ""

    @property
    def text(self):
        return f"[pack.feature]\n{self.top}\n[pack.feature.builder]\nkind = \"harness-ticket\"\ninputs = {{ {self.table()} }}\n{SHOP}"

    def table(self):
        return ", ".join(self.inside.strip().splitlines())

    def more_packs(self):
        return (harness(self), *self.packs)

    TEXTS = {"01": "# One\n", "02": "# Two\n", "03": "# Three\n"}

    def hand(self):
        """The script job reported the text and the path of the ticket's file."""
        j = self.job()
        self.assertEqual((self.at(), j["worker"], len(j["inputs"]["tickets"])), ("hand", "feature-files", 1))
        t = j["inputs"]["tickets"][0]["id"]
        return self.report(texts={t: self.TEXTS[t]}, files={t: f"/state/{t}.md"})

    def child(self):
        return self.sim.store.list_goals(parent="G-1")[-1]

    def end(self, state, link=None, reason=""):
        gid = self.child()["id"]
        if link:
            self.sim.feed({"type": "goal.link", "goal": gid, "body": {"name": "pr", "value": link}})
        self.sim.feed({"type": "goal.state", "goal": gid, "actor": "you", "body": {"state": state, "reason": reason}})
        return self.at()

    def test_each_ticket_is_a_goal_of_that_kind_and_the_merge_is_waited_on(self):
        self.approve()
        for n, t in enumerate((ONE, TWO, THREE), 1):
            self.assertEqual(self.hand(), "outside")
            c = self.child()
            self.assertEqual((c["kind"], c["state"], c["inputs"]), ("harness-ticket", "open", {
                "ticket": t["id"], "title": t["title"], "repo": "shop", "file": f"/state/{t['id']}.md", "mode": "pr"}))
            self.assertEqual(self.end("done", PR(n)), "merge")
            self.assertIn("yours to mark ready", self.told()[-1])
            self.pull("merged", n)
        self.checked()
        self.assertEqual(self.goal()["state"], "done")
        self.assertEqual({j["worker"] for j in self.sim.store.list_jobs(goal="G-1")} & {"feature-dev", "feature-reviewer"}, set())
        self.assertNotIn("ready", {j["step"] for j in self.sim.store.list_jobs(goal="G-1")})
        self.assertEqual(len(self.sim.store.list_goals(parent="G-1")), 3)

    def test_parked_and_dropped_ask_with_the_builders_reason(self):
        self.approve()
        self.hand()
        self.assertEqual(self.end("parked", reason="The proof failed."), "stuck")
        self.assertIn("The proof failed.", self.question()["text"])
        first = self.child()["id"]
        self.assertEqual(self.tap("retry"), "hand")
        self.assertEqual(self.sim.goal(first)["state"], "dropped", "two builders never work on one ticket")
        self.assertEqual(self.hand(), "outside")
        self.assertNotEqual(self.child()["id"], first)
        self.assertEqual(self.end("dropped", reason="Not today."), "stuck")
        self.assertIn("Not today.", self.question()["text"])

    def test_a_parked_builder_that_was_resumed_and_delivered_is_taken(self):
        self.approve()
        self.hand()
        self.end("parked")
        self.end("open")
        self.end("done", PR(1))
        self.assertEqual(self.tap("retry"), "merge")
        self.assertEqual(len(self.sim.store.list_goals(parent="G-1")), 1)

    def test_a_parked_builder_that_works_again_is_waited_for(self):
        self.approve()
        self.hand()
        self.end("parked")
        self.end("open")
        self.assertEqual(self.tap("retry"), "outside")
        self.assertEqual(self.end("done", PR(1)), "merge")

    def test_done_without_a_pull_request_asks(self):
        self.approve()
        self.hand()
        self.assertEqual(self.end("done"), "stuck")
        self.assertIn("no pull request", self.question()["text"])

    def test_closed_starts_the_builder_again(self):
        self.approve()
        self.hand()
        self.end("done", PR(1))
        self.pull("closed", 1)
        self.assertEqual(self.tap("retry"), "hand")
        self.assertEqual(self.hand(), "outside")
        self.assertEqual(len(self.sim.store.list_goals(parent="G-1")), 2)


class JiraBuilderTest(OutsideBuilderTest):
    """That builder reads its tickets from Jira. (The tests of the base class hold for it too.)"""

    packs = (JIRA_PACK,)
    inputs = {"jira": "ABC-7"}
    top = 'builder_reads_jira = true\nready_marker = "Go now"'
    inside = 'ticket = "{jira}"\ntitle = "{title}"\nrepo = "{repo}"\nfile = "{file}"\nmode = "pr"\n'

    def approve_tickets(self, gid):
        self.tap("jira", gid)
        self.report(gid=gid, texts={t: f"{x}\nGo now\n" for t, x in self.TEXTS.items()})
        e = self.sim.store.list_effects(goal=gid, kind="jira.create")[-1]
        self.assertNotIn("go now", json.dumps(e["payload"]).lower())
        self.sim.feed({"type": "effect.approved", "actor": "you", "body": {"effect": e["id"], "via": "board"}})
        self.sent(e, created=[{"ref": f"0{n}", "ticket": f"ABC-{n + 10}", "url": "u"} for n in (1, 2, 3)])
        self.report(gid=gid)

    def sent(self, e, dry_run=False, **result):
        self.sim.feed({"type": "effect.sent", "actor": "core", "body": {"effect": e["id"], "dry_run": dry_run, "result": result}})

    def updates(self):
        return self.sim.store.list_effects(goal="G-1", kind="jira.update")

    def hand(self, **sent):
        before = len(self.updates())
        self.assertEqual(super().hand(), "mark")
        self.assertEqual(len(self.updates()), before + 1)
        self.sent(self.updates()[-1], **sent)
        return self.at()

    def test_each_ticket_is_a_goal_of_that_kind_and_the_merge_is_waited_on(self):
        self.approve()
        for n, t in enumerate((ONE, TWO, THREE), 1):
            self.assertEqual(len(self.updates()), n - 1, "no marker before its turn")
            self.assertEqual(self.hand(), "outside")
            u = self.updates()[-1]
            self.assertEqual((u["policy"], u["payload"]), ("auto", {
                "ticket": f"ABC-{n + 10}", "assignee": "me", "format": "markdown", "description": self.TEXTS[t["id"]] + ("\nBlocked by: 01: Share a basket\n" if t is TWO else "") + "\nGo now\n"}))
            self.assertEqual(self.child()["inputs"]["ticket"], f"ABC-{n + 10}")
            self.end("done", PR(n))
            self.pull("merged", n)
        self.checked()
        self.assertEqual(self.goal()["state"], "done")

    def test_the_builder_starts_only_after_the_marker_is_there(self):
        self.approve()
        super().hand()
        self.assertEqual((self.at(), self.sim.store.list_goals(parent="G-1")), ("mark", []))

    def test_a_dry_run_or_a_failed_update_parks_with_the_reason(self):
        self.approve()
        self.assertEqual(self.hand(dry_run=True), "end.parked")
        self.assertIn("jira.update is not in [effects] live", self.reason())
        self.sim.feed({"type": "goal.state", "goal": "G-1", "actor": "you", "body": {"state": "open"}})
        self.sim.feed({"type": "goal.step", "goal": "G-1", "body": {"to": "turn", "reason": "again"}})
        OutsideBuilderTest.hand(self)
        self.sim.feed({"type": "effect.failed", "actor": "core", "body": {
            "effect": self.updates()[-1]["id"], "error": "Jira answered 403", "attempt": 1, "retryable": False}})
        self.assertEqual(self.at(), "end.parked")
        self.assertIn("Jira answered 403", self.reason())
        self.assertEqual(self.sim.store.list_goals(parent="G-1"), [])


class ConfigTest(unittest.TestCase):
    def test_the_defaults(self):
        c = base.load().pack("feature").config
        self.assertEqual((c["builder"], c["watch_pull_requests"]), ({}, True))

    def test_a_wrong_value_fails_the_load_with_the_key_named(self):
        for text, key in (('[pack.feature]\nwatch_pull_requests = "no"', "watch_pull_requests"), ('[pack.feature]\nbuilder = "x"', "builder"),
                          ("[pack.feature.builder]\nkind = 3", "builder.kind"), ('[pack.feature.builder]\ninputs = {}', "builder.kind"),
                          ('[pack.feature.builder]\nkind = "a"\ninputs = "x"', "builder.inputs"),
                          ('[pack.feature.builder]\nkind = "a"\ninputs = { t = "{number}" }', "builder.inputs.t"),
                          ('[pack.feature.builder]\nkind = "a"\nkindd = "b"', "builder.kindd")):
            with self.subTest(key=key), self.assertRaises(LoadError) as cm:
                base.load(text)
            self.assertIn(f"home.toml: pack.feature.{key}: ", str(cm.exception))

    def test_a_kind_no_pack_has_stops_the_feature_at_its_start(self):
        reg = base.load('[pack.feature.builder]\nkind = "no-such-kind"\n' + SHOP)
        sim = Simulator(reg)
        self.addCleanup(sim.store.close)
        with self.assertRaisesRegex(ValueError, "no-such-kind"):
            sim.start_goal("feature", inputs={"repo": "shop"})

    def test_a_model_for_the_dev_and_the_reviewer(self):
        reg = base.load('[pack.feature.models]\ndev = "usual"\nreviewer = "strong"')
        self.assertEqual({r: base.pinned_model("claude", reg.worker(reg.pack("feature").roles[r], role=r).args)
                          for r in ("dev", "reviewer", "scout")}, {"dev": "usual", "reviewer": "strong", "scout": None})


class WorktreeTest(base.AllowedTest):
    """The dev's worktree and the reviewer's diff, with a real git. (Run again here: what the other roles get.)"""

    BRANCH = "feature/g1-01-share"
    WORK = property(lambda self: os.path.join(self.state, "packs", "feature", "work", "feature-g1", "g1-01-share"))

    def setUp(self):
        super().setUp()
        self.goals = {"G-1": {"state": "open", "facts": {"build": {"branch": self.BRANCH}}}}

    def dev(self, role="dev", **kw):
        return self.prepare(role, work_branch=kw.pop("work_branch", self.BRANCH), **kw)

    def owner(self):
        return (self.git("status", "--porcelain"), self.git("rev-parse", "HEAD"), self.git("branch", "--show-current"),
                sorted(os.listdir(self.repo)))

    def test_the_dev_starts_in_a_new_worktree_of_the_default_branch_and_the_owners_checkout_stays(self):
        head = self.git("rev-parse", "HEAD")
        self.git("checkout", "-qb", "mine")
        self.commit("src/a.py", "not merged\n")
        with open(os.path.join(self.repo, "src", "a.py"), "w") as f:
            f.write("not committed\n")
        before = self.owner()
        args = self.dev()
        self.assertEqual(self.copy, self.WORK)
        self.assertEqual((self.git("rev-parse", "HEAD", cwd=self.WORK), self.git("branch", "--show-current", cwd=self.WORK)),
                         (head, self.BRANCH))
        self.assertEqual(self.owner(), before)
        self.assertIn(f"Edit(/{self.WORK}/**)", base.words("--allowedTools", args))
        self.assertIn("Bash", base.words("--allowedTools", args))
        self.assertIn("Bash(gh pr merge:*)", base.words("--disallowedTools", args))
        self.assertIn("--strict-mcp-config", args, "it has no connector to the sources")

    def test_a_second_try_goes_on_in_the_same_worktree(self):
        self.dev()
        self.commit("src/new.py", "half\n", cwd=self.WORK)
        self.commit("src/a.py", "main went on\n")
        self.dev()
        self.assertTrue(os.path.exists(os.path.join(self.WORK, "src", "new.py")))

    def test_a_new_ticket_starts_from_the_new_default_branch_and_the_old_worktree_goes(self):
        self.dev()
        new = self.commit("src/a.py", "merged\n")
        other = "feature/g1-02-list"
        self.goals["G-1"]["facts"]["build"]["branch"] = other
        self.dev(work_branch=other)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.copy), new)
        self.assertEqual(os.listdir(os.path.dirname(self.WORK)), ["g1-02-list"])

    def test_a_default_branch_that_cannot_be_fetched_stops_the_job(self):
        self.git("remote", "add", "origin", os.path.join(self.root, "gone"))
        with self.assertRaisesRegex(RuntimeError, "could not be fetched"):
            self.dev()

    def sweep(self):
        reg = base.load()
        sweeper = reg.load_class("adapters.jobs.Worktrees", "feature")()
        ctx = SimpleNamespace(config=SimpleNamespace(state_dir=self.state), log=SimpleNamespace(warning=lambda *a: None),
                              state=SimpleNamespace(get_goal=self.goals.get))
        self.assertEqual(sweeper.poll(None, ctx)[0], [])
        return os.path.exists(self.WORK)

    def test_no_worktree_is_left_after_the_end_of_a_feature_or_its_ticket(self):
        for over in ({"state": "done"}, {"state": "dropped"}, {"state": "open", "facts": {"build": {"branch": "feature/g1-02-x"}}}):
            with self.subTest(over=over):
                self.dev()
                with open(os.path.join(self.WORK, "left.txt"), "w") as f:
                    f.write("not committed\n")
                self.assertTrue(self.sweep(), "it is needed")
                keep, self.goals["G-1"] = self.goals["G-1"], {"facts": keep_facts(self.goals["G-1"]), **over}
                self.assertFalse(self.sweep())
                self.goals["G-1"] = keep
                self.assertEqual(len(self.git("worktree", "list").splitlines()), 1)

    def test_a_parked_feature_and_one_the_core_does_not_know_keep_theirs(self):
        self.dev()
        for goals in ({"G-1": {**self.goals["G-1"], "state": "parked"}}, {}):
            self.goals = goals
            self.assertTrue(self.sweep())

    def test_a_branch_goes_only_when_nothing_of_it_would_be_lost(self):
        origin = os.path.join(self.root, "origin.git")
        self.git("init", "-q", "--bare", origin)
        self.git("remote", "add", "origin", origin)
        self.git("push", "-q", "origin", "main")
        for push in (False, True):
            self.dev()
            self.commit("src/new.py", f"{push}\n", cwd=self.WORK)
            if push:
                self.git("push", "-q", "origin", self.BRANCH, cwd=self.WORK)
            keep, self.goals["G-1"] = self.goals["G-1"], {"state": "dropped"}
            self.assertFalse(self.sweep())
            self.goals["G-1"] = keep
            self.assertEqual(self.BRANCH in self.git("branch"), not push)

    def test_the_owners_own_worktrees_and_branches_stay(self):
        away = os.path.join(self.root, "on-a-drive")
        self.git("worktree", "add", "-q", "-b", "theirs", away)
        self.git("branch", "theirs-too")
        os.rename(away, away + "-unplugged")
        self.dev()
        shutil.rmtree(self.WORK)
        self.dev()
        self.assertEqual(self.git("branch", "--show-current", cwd=self.WORK), self.BRANCH, "a folder that went is made again")
        self.git("remote", "add", "origin", self.repo)
        self.git("fetch", "-q", "origin")
        self.git("switch", "-q", "theirs-too", cwd=self.WORK)       # what a dev is told not to do
        self.goals["G-1"] = {"state": "done"}
        self.assertFalse(self.sweep())
        self.assertIn("theirs-too", self.git("branch"))
        os.rename(away + "-unplugged", away)
        self.assertEqual(self.git("branch", "--show-current", cwd=away), "theirs")
        self.assertEqual(self.git("status", "--porcelain", cwd=away), "")

    def test_a_folder_that_is_no_worktree_goes_and_the_repo_around_it_stays(self):
        self.git("init", "-q", "-b", "feature/of-the-home", self.state)
        os.makedirs(self.WORK)
        self.goals["G-1"] = {"state": "done"}
        self.assertFalse(self.sweep())
        self.assertEqual(self.git("symbolic-ref", "--short", "HEAD", cwd=self.state), "feature/of-the-home")

    def test_the_reviewer_gets_one_diff_and_changes_nothing(self):
        self.dev()
        with self.assertRaisesRegex(RuntimeError, "no change"):
            self.dev("reviewer")
        self.commit("src/new.py", "a new line\n", cwd=self.WORK)
        self.commit("src/other.py", "of somebody else\n")
        args = self.dev("reviewer")
        self.assertIsNone(self.copy)
        with open(self.told["diff_file"]) as f:
            diff = f.read()
        self.assertIn("+a new line", diff)
        self.assertNotIn("somebody else", diff)
        self.assertEqual(base.words("--tools", args), ["Bash", "Read"])
        self.assertEqual(base.words("--allowedTools", args), ["Bash(roci doc:*)", "Bash(roci result:*)",
                                                              f"Read(/{self.told['diff_file']})", f"Read(/{self.WORK}/**)"])
        self.assertIn("Bash(git:*)", base.words("--disallowedTools", args))


def keep_facts(goal):
    return goal.get("facts") or {}


class WatchTest(unittest.TestCase):
    """The trigger that asks the code host about the open pull requests, with its command line faked."""

    def setUp(self):
        self.store = Store.open(":memory:")
        self.addCleanup(self.store.close)
        self.calls, self.states = [], {}

    def watch(self, text=""):
        reg = base.load(text)
        ctx = Ctx(base.config(text), self.store, clock=lambda: "2026-01-01T00:00:00Z", runner=self.gh)
        self.runner = TriggerRunner(self.store, reg, ctx, clock=lambda: "2026-01-01T00:00:00Z")
        self.slot = next(s for s in self.runner.slots if s.name == "pull-requests")

    def gh(self, argv, **kw):
        self.calls.append(argv)
        state = self.states.get(argv[3])
        if state is None:
            return subprocess.CompletedProcess(argv, 1, "", "could not resolve host")
        return subprocess.CompletedProcess(argv, 0, json.dumps({"number": 4, "title": "T", "url": argv[3], "state": state}), "")

    def goal(self, url, workflow="feature", **more):
        gid = self.store.record(Event("goal.created", {"kind": "k", "workflow": workflow, "links": {"pr": url} if url else {}})).goal
        self.store.append(Event("goal.fact", {"name": "pr", "value": {"url": url, "state": "open", **more}}, goal=gid))
        return gid

    def poll(self):
        after = self.store.last_seq()
        self.runner.poll(self.slot)
        return [(e.type, e.body["url"]) for e in self.store.events(after=after) if e.type.startswith("github.")]

    def test_open_merged_and_closed(self):
        self.watch()
        a, b = self.goal(PR(1)), self.goal(PR(2))
        self.goal("")
        self.goal(PR(3), workflow="another")
        self.states = {PR(1): "OPEN", PR(2): "OPEN"}
        self.assertEqual(self.poll(), [])
        self.assertEqual([c[:3] for c in self.calls], [["gh", "pr", "view"]] * 2)
        self.states = {PR(1): "MERGED", PR(2): "CLOSED"}
        self.assertEqual(self.poll(), [("github.pr.merged", PR(1)), ("github.pr.closed", PR(2))])
        self.assertEqual([self.store.get_goal(g)["facts"]["pr"]["state"] for g in (a, b)], ["merged", "closed"])
        self.calls.clear()
        self.assertEqual(self.poll(), [], "said once")
        self.assertEqual([c[3] for c in self.calls], [PR(2)], "a merged one is not asked about again")
        self.states[PR(2)] = "MERGED"
        self.assertEqual(self.poll(), [("github.pr.merged", PR(2))])

    def test_a_command_that_fails_is_a_failed_poll_and_the_others_are_still_seen(self):
        self.watch()
        self.goal(PR(1))
        self.goal(PR(2))
        self.assertEqual(self.poll(), [])
        self.assertIn("could not resolve host", self.store.cursor_get("trigger:feature:pull-requests")["last_error"])
        self.states = {PR(2): "MERGED"}
        self.assertEqual(self.poll(), [("github.pr.merged", PR(2))])

    def test_the_config_turns_it_off(self):
        self.watch("[pack.feature]\nwatch_pull_requests = false")
        self.goal(PR(1))
        self.assertEqual((self.poll(), self.calls), ([], []))


class ScriptTest(unittest.TestCase):
    """The script worker: marking a pull request ready, and handing a ticket to an outside builder."""

    def setUp(self):
        self.files = sys.modules[base.load().load_class("adapters.files.TicketFiles", "feature").__module__]

    def ready(self, **pull):
        calls = []

        def gh(*args):
            calls.append(args)
            return json.dumps({"state": "OPEN", "isDraft": True, "headRefName": "feature/g1-01-share", **pull})
        self.assertEqual(self.files.run({"task": "ready", "pull_request": PR(1), "work_branch": "feature/g1-01-share"}, None, gh=gh), {})
        return [c[:2] for c in calls]

    def test_a_draft_is_marked_ready_and_one_that_is_no_draft_or_not_open_is_left(self):
        self.assertEqual(self.ready(), [("pr", "view"), ("pr", "ready")])
        self.assertEqual(self.ready(isDraft=False), [("pr", "view")])
        self.assertEqual(self.ready(state="MERGED"), [("pr", "view")])

    def test_a_pull_request_of_another_branch_is_not_marked(self):
        with self.assertRaisesRegex(ValueError, "not the pull request of feature/g1-01-share"):
            self.ready(headRefName="feature/somebody-elses")

    def test_the_path_of_the_file_goes_to_an_outside_builder(self):
        def roci(*args, text=""):
            return "tickets/01-share.md  3 B\n" if args[1] == "list" else "# One\n\n**Jira:** ABC-8\n"
        got = self.files.run({"task": "hand", "tickets": [{"id": "01"}]}, roci, store="/s")
        self.assertEqual(got, {"texts": {"01": "# One\n"}, "files": {"01": "/s/tickets/01-share.md"}})


if __name__ == "__main__":
    unittest.main()
