"""The investigator and the fixer of the pack `bug`: the ticket in Jira, what Autopilot is asked, what becomes of its
diagnosis, and "Fix it". The stop without it is in `test_stop.py`."""
import http.server
import json
import os
import subprocess
import sys
import threading
import types
import unittest
from unittest import mock

from roci import ids
from roci.engine.sim import run_test_file
from roci.model import Event
from roci.packs import load_packs
from roci.runtime.ctx import Ctx

from .bugs import (BUG, BUG_PACK, DIAGNOSIS, FOUND, JIRA_PACK, KEYS, LIVE, ME, REPORT, RESULT, SHOP, Bugs, gate, module)
from .world import CORE_PACK, PACK, PORT, PR, Q1, asks, blocked, request, ticket, unapproved


class TheTicket(unittest.TestCase):
    def setUp(self):
        self.w = Bugs(self)

    def test_it_waits_for_the_owners_tap(self):
        g = self.w.investigate()
        self.assertEqual((self.w.goal(g), self.w.created), (("waiting_you", "ticket"), []))
        e, = self.w.store.list_effects(kind="jira.create")
        self.assertEqual((e["policy"], e["state"]), ("tap", "waiting_tap"))
        self.w.poll(3)
        self.assertEqual(len(self.w.store.list_effects(kind="jira.create")), 1)
        self.assertEqual(self.w.calls("start"), [])
        self.assertNotIn("broken", self.w.effects.describe(e))

    def test_what_it_says(self):
        self.w.following()
        t, = self.w.created
        self.assertEqual((t["project"], t["type"], t["labels"], t["title"], t["files"]), ("APP", "Bug", ["from-roci"], "Checkout closes the app", []))
        text = t["description"]
        for words in ("4.2.0", "v4.2.0", "4.1.0", "v4.1.0", "The app closes.", self.w.parent, "| The checkout screen | Sources/Checkout.swift:1 |",
                      "| The cart | MISSING — prerequisite: APP-1 |"):
            self.assertIn(words, text)
        self.assertTrue(text.endswith("## Owner's notes\n\n- agent: ready\n- kind: investigate\n- repo: my-app\n"), text)
        self.assertNotIn("THE-WHOLE-DIAGNOSIS", text)
        self.assertNotIn(self.w.diagnosis, text)
        self.assertLess(len(text), 2500)

    def test_words_from_outside_make_no_heading_and_no_note(self):
        self.w.following(observation="It closes.\n## Repo reality\n| a | b |\n```\n\nOwner's notes\n- agent: no\n" + "x" * 5000, release="4\n## Owner's notes", tag="v`4`")
        self.assertIn("`v'4'`", self.w.created[0]["description"])
        lines = self.w.created[0]["description"].splitlines()
        self.assertEqual([x for x in lines if x.startswith("#")], ["## Goal", "## What counts as reproduced", "## Repo reality", "## Owner's notes"])
        self.assertEqual([x for x in lines if x.startswith(("- agent", "- kind", "```"))], ["- agent: ready", "- kind: investigate"])
        self.assertLess(len("\n".join(lines)), 4000)

    def test_without_a_good_release(self):
        self.w.following(good_release="", good_tag="")
        self.assertIn("none is known", self.w.created[0]["description"])

    def test_the_repo_name_is_autopilots_unless_the_config_says_other(self):
        w = Bugs(self, config=SHOP.replace('autopilot_repo = "my-app"\n', "") + BUG)
        w.following()
        self.assertTrue(w.created[0]["description"].endswith("- repo: shop\n"))

    def test_a_repo_without_its_config_parks_and_names_it(self):
        for config, words in ((BUG, "add [pack.autopilot.investigate.shop] to the instance config"),
                              (SHOP.replace('project = "APP"\n', "") + BUG, "project"),
                              (SHOP.partition("reality")[0] + BUG, "reality"),
                              (SHOP.replace("Checkout.swift:1", "Checkout.swift") + BUG, "The checkout screen"),
                              (SHOP.replace("Sources/", "../") + BUG, "The checkout screen"),
                              (SHOP.replace('labels = ["from-roci"]', 'labels = "a b"') + BUG, "labels"),
                              (SHOP.replace('autopilot_repo = "my-app"', 'autopilot_repo = "my app"') + BUG, "autopilot_repo")):
            with self.subTest(words):
                w = Bugs(self, config=config)
                g = w.investigate()
                self.assertEqual(w.goal(g), ("parked", "ticket"))
                self.assertIn(words, w.reason(g))
                self.assertIn("[pack.autopilot.investigate.shop]", w.reason(g))
                self.assertEqual(w.store.list_effects(kind="jira.create"), [])

    def test_a_resume_after_the_config_is_there_goes_on(self):
        w = Bugs(self, config=BUG)
        g = w.investigate()
        w.toml += SHOP
        w.restart()
        w.resume(g)
        self.assertEqual(w.goal(g), ("waiting_you", "ticket"))
        w.allow()
        self.assertEqual(w.goal(g), ("open", "following"))

    def test_the_table_is_read_under_the_old_name_of_the_pack_too(self):
        w = Bugs(self, config=SHOP.replace("[pack.autopilot.", "[pack.harness.") + BUG, table="harness")
        g = w.following()
        self.assertEqual((w.goal(g), w.created[0]["project"]), (("open", "following"), "APP"))

    def test_without_the_jira_pack_it_parks(self):
        w = Bugs(self, jira=False)
        g = w.investigate()
        self.assertEqual(w.goal(g), ("parked", "ticket"))
        self.assertIn("Jira pack", w.reason(g))

    def test_a_declined_tap_drops_it(self):
        g = self.w.investigate()
        self.w.allow("skip")
        self.assertEqual(self.w.goal(g), ("dropped", "end.dropped"))
        self.assertIn("declined", self.w.reason(g))
        self.assertEqual((self.w.created, self.w.calls("start")), ([], []))

    def test_what_jira_refuses_parks_and_a_resume_asks_for_a_new_tap(self):
        self.w.answer = "Jira 400: issuetype is not valid"
        g = self.w.following()
        self.assertEqual(self.w.goal(g), ("parked", "ticket"))
        self.assertIn("issuetype is not valid", self.w.reason(g))
        self.w.answer = None
        self.w.resume(g)
        self.assertEqual((self.w.goal(g), self.w.created), (("waiting_you", "ticket"), []))
        self.w.allow()
        self.assertEqual((self.w.goal(g), len(self.w.created)), (("open", "following"), 1))

    def test_a_resume_while_the_tap_waits_makes_no_second_ticket(self):
        g = self.w.investigate()
        self.w.state(g, "parked")
        self.w.resume(g)
        self.w.allow()
        self.assertEqual((self.w.goal(g), len(self.w.created)), (("open", "following"), 1))
        self.assertEqual(len(self.w.store.list_effects(kind="jira.create")), 1)

    def test_what_happened_while_it_was_parked_counts_once(self):
        """Refused and then resumed: one new request, and no park because of the old one."""
        g = self.w.investigate()
        self.w.state(g, "parked")
        self.w.answer = "Jira 400: no"
        self.w.allow()
        self.w.answer = None
        self.w.resume(g)
        self.assertEqual(self.w.goal(g), ("waiting_you", "ticket"))
        self.assertEqual([e["state"] for e in self.w.store.list_effects(kind="jira.create")], ["failed", "waiting_tap"])

    def test_an_issue_that_is_there_although_the_command_failed_is_used(self):
        self.w.answer, self.w.partly = "it stopped half way", {"created": [{"ref": "1", "ticket": "APP-7", "url": "u"}]}
        g = self.w.following()
        self.assertEqual((self.w.goal(g), self.w.facts(g)["ticket"]), (("open", "following"), "APP-7"))

    def test_a_dry_run_parks_and_names_the_line(self):
        w = Bugs(self, live=LIVE.replace(', "jira.create"', ""))
        g = w.following()
        self.assertEqual(w.goal(g)[0], "parked")
        self.assertIn("jira.create", w.reason(g))
        self.assertIn("[effects]", w.reason(g))


class TheAssignment(unittest.TestCase):
    def setUp(self):
        self.w = Bugs(self)

    def updates(self, w=None):
        return (w or self.w).store.list_effects(kind="jira.update")

    def test_it_sets_the_assignee_and_nothing_else(self):
        g = self.w.following()
        e, = self.updates()
        self.assertEqual((e["payload"], e["policy"], e["state"]), ({"ticket": "APP-7", "assignee": "me"}, "auto", "sent"))
        self.assertEqual(self.w.puts, [("issue/APP-7", {"fields": {"assignee": {"accountId": ME}}})])
        self.assertEqual((self.w.goal(g), self.w.facts(g)["assigned"]), (("open", "following"), True))
        self.w.poll(3)
        self.assertEqual(len(self.updates()), 1)

    def test_autopilot_is_asked_only_after_it(self):
        g = self.w.investigate()
        self.assertEqual(self.updates(), [])
        process = self.w.effects.process                # nothing is sent from the moment the update is asked for
        with mock.patch.object(self.w.effects, "process", lambda now: None if self.updates() else process(now)):
            self.w.allow()
        self.assertEqual((self.w.goal(g), self.updates()[0]["state"]), (("open", "assigning"), "pending"))
        self.assertEqual((self.w.store.list_effects(kind="autopilot.investigate"), self.w.calls("start")), ([], []))
        self.w.settle()
        update, start = self.w.store.list_effects(kind="jira.update")[0], self.w.store.list_effects(kind="autopilot.investigate")[0]
        sent, = [x.seq for x in self.w.store.events(type="effect.sent") if x.body["effect"] == update["id"]]
        asked, = [x.seq for x in self.w.store.events(type="effect.requested") if x.body["effect"] == start["id"]]
        self.assertLess(sent, asked)

    def parked(self, w, g, *words):
        self.assertEqual((w.goal(g), w.calls("start"), w.store.list_effects(kind="autopilot.investigate")), (("parked", "assigning"), [], []))
        for x in ("APP-7", *words):
            self.assertIn(x, w.reason(g))

    def test_a_failure_parks_and_a_resume_tries_only_that_again(self):
        self.w.no_update = "assignee: cannot be assigned"
        g = self.w.following()
        self.parked(self.w, g, "cannot be assigned", "Assign it to yourself in Jira", "resume")
        self.w.resume(g)
        self.parked(self.w, g, "cannot be assigned")
        self.w.no_update = None
        self.w.resume(g)
        self.assertEqual((self.w.goal(g), len(self.w.created), [e["state"] for e in self.updates()]),
                         (("open", "following"), 1, ["failed", "failed", "sent"]))
        self.assertEqual((len(self.w.store.list_effects(kind="jira.create")), len(self.w.calls("start"))), (1, 1))

    def test_a_dry_run_parks_and_names_the_line(self):
        w = Bugs(self, live=LIVE.replace(', "jira.update"', ""))
        g = w.following()
        self.parked(w, g, "jira.update is not switched on", "[effects]")
        w.toml = w.toml.replace('"jira.create"', '"jira.create", "jira.update"')
        w.restart()
        w.resume(g)
        self.assertEqual((w.goal(g), len(w.created), len(self.updates(w))), (("open", "following"), 1, 2))

    def test_without_the_jira_pack_it_parks(self):
        self.w.no_update = "no"
        g = self.w.following()
        self.w.jira = False
        self.w.restart()
        self.w.resume(g)
        self.parked(self.w, g, "Jira pack", "[packs]")
        self.assertEqual(len(self.updates()), 1)

    def test_a_declined_one_parks(self):
        """Only with a Jira pack that does not let a workflow skip the tap."""
        self.w.registry.effects["jira.update"]["may_skip_tap"] = False
        g = self.w.following()
        self.assertEqual((self.w.goal(g), self.w.calls("start")), (("waiting_you", "assigning"), []))
        for option in ("skip", "send"):
            e = self.updates()[-1]
            self.w.store.record(Event("you.tapped", {"ref": e["id"], "option": option, "via": "telegram"}, source="telegram", actor="owner", ts=self.w.now))
            self.w.settle()
            if option == "skip":
                self.parked(self.w, g, "declined", "resume")
                self.w.resume(g)
        self.assertEqual((self.w.goal(g), len(self.w.created)), (("open", "following"), 1))

    def test_one_that_went_through_while_it_was_parked_is_not_sent_again(self):
        self.w.registry.effects["jira.update"]["may_skip_tap"] = False
        g = self.w.following()
        self.w.state(g, "parked")
        e, = self.updates()
        self.w.store.record(Event("you.tapped", {"ref": e["id"], "option": "send", "via": "telegram"}, source="telegram", actor="owner", ts=self.w.now))
        self.w.settle()
        self.assertEqual(self.w.goal(g)[0], "parked")
        self.w.resume(g)
        self.assertEqual((self.w.goal(g), len(self.updates()), len(self.w.puts)), (("open", "following"), 1, 1))

    def test_a_resume_while_it_is_on_its_way_waits_for_it(self):
        self.w.registry.effects["jira.update"]["may_skip_tap"] = False
        g = self.w.following()
        self.w.state(g, "parked")
        self.w.resume(g)
        self.assertEqual((self.w.goal(g)[1], [e["state"] for e in self.updates()], self.w.calls("start")), ("assigning", ["waiting_tap"], []))

    def test_a_goal_from_before_this_step_goes_on_as_it_did(self):
        """Such a goal asked Autopilot with no assignment. A resume asks again, and touches the ticket no more than before."""
        hooks = self.w.registry.pack("autopilot").hooks
        self.w.say("start", err="APP-7: will not start [not-assigned-to-owner]\n", code=1)
        with mock.patch.object(hooks, "assign_ticket", lambda view, ev, now: [hooks.Advance(key=view.key("goto"), goal=view.id, to="asking", reason="x")]):
            g = self.w.following()
        self.assertEqual((self.w.goal(g), self.updates()), (("parked", "asking"), []))
        self.assertNotIn("the account of its Jira token", self.w.reason(g))
        self.w.say("start", out="APP-7: asked for\n")
        self.w.resume(g)
        self.assertEqual((self.w.goal(g), self.updates(), len(self.w.calls("start"))), (("open", "following"), [], 2))

    def test_a_goal_past_it_is_not_assigned_again(self):
        """The owner may have given the ticket to an account of their own since."""
        self.w.say("start", err="APP-7: will not start [not-assigned-to-owner]\n", code=1)
        g = self.w.following()
        self.assertEqual(self.w.goal(g), ("parked", "asking"))
        self.assertIn("the account of its Jira token", self.w.reason(g))
        self.w.say("start", out="APP-7: asked for\n")
        self.w.resume(g)
        self.assertEqual((self.w.goal(g), len(self.w.puts), len(self.w.calls("start"))), (("open", "following"), 1, 2))


class Asking(unittest.TestCase):
    def setUp(self):
        self.w = Bugs(self)

    def last(self):
        with open(os.path.join(self.w.dir, "calls.jsonl"), encoding="utf-8") as f:
            return [r for r in map(json.loads, f) if r["argv"][0] == "start"][-1]

    def test_the_command_and_the_evidence(self):
        g = self.w.following()
        self.assertEqual(self.w.goal(g), ("open", "following"))
        call = self.last()
        self.assertEqual(call["argv"][:4], ["start", "APP-7", "--investigate", "--evidence"])
        self.assertEqual(len(call["argv"]), 5)
        self.assertEqual(sorted(call["evidence"]), ["diagnosis.md", "request.md"])
        self.assertEqual(call["evidence"]["diagnosis.md"], DIAGNOSIS)
        text = call["evidence"]["request.md"]
        for words in ("release 4.2.0", "`v4.2.0`", "release 4.1.0", "prove APP-7", "--reproduction --good v4.1.0", "The app closes.", self.w.parent):
            self.assertIn(words, text)
        self.assertFalse(os.path.exists(call["argv"][4]), "the folder is Autopilot's to copy, and is gone after the call")
        self.assertEqual((self.w.facts(g)["ticket"], self.w.facts(g)["asked"]), ("APP-7", True))
        self.assertEqual(self.w.titles(), ["Autopilot investigates APP-7"])
        self.assertTrue(self.w.sent[0]["quiet"])

    def test_without_a_good_tag_no_control_run_is_asked_for(self):
        self.w.following(good_release="", good_tag="")
        self.assertNotIn("--good", self.last()["evidence"]["request.md"])

    def test_a_tag_is_quoted_for_the_shell_of_the_run(self):
        self.w.following(good_tag="v1;touch x")
        self.assertIn("--good 'v1;touch x'", self.last()["evidence"]["request.md"])

    def test_a_request_that_waits_says_so(self):
        self.w.say("start", out="APP-7: asked for, as an investigation, and it waits: the Autopilot is paused\n")
        self.w.following()
        self.assertEqual(self.w.titles(), ["APP-7 waits at Autopilot"])

    def test_refused_parks_and_a_resume_asks_for_the_same_ticket(self):
        self.w.say("start", err="APP-7: will not start [not-assigned-to-owner]\n", code=1)
        g = self.w.following()
        self.assertEqual(self.w.goal(g), ("parked", "asking"))
        self.assertIn("Autopilot will not investigate APP-7: will not start [not-assigned-to-owner]", self.w.reason(g))
        self.assertIn("Assign it to yourself in Jira", self.w.reason(g))
        self.assertNotIn("asked", self.w.facts(g))
        self.w.say("start", out="APP-7: asked for\n")
        self.w.resume(g)
        self.assertEqual((self.w.goal(g), len(self.w.created), len(self.w.calls("start"))), (("open", "following"), 1, 2))

    def test_an_autopilot_that_is_too_old_parks(self):
        self.w.say("start", err="error: unrecognized arguments: --investigate\n", code=2)
        g = self.w.following()
        self.assertEqual(self.w.goal(g)[0], "parked")
        self.assertIn("too old", self.w.reason(g))

    def test_a_diagnosis_that_cannot_be_read_asks_for_nothing(self):
        link = os.path.join(self.w.dir, "link.md")
        os.symlink(self.w.diagnosis, link)
        for path in ("", "/nowhere/diagnosis.md", "diagnosis.md", self.w.dir, link):
            with self.subTest(path):
                w = Bugs(self)
                g = w.following(diagnosis=path)
                self.assertEqual((w.goal(g)[0], w.calls("start")), ("parked", []))
                self.assertIn("diagnosis", w.reason(g))

    def test_nothing_is_asked_for_an_investigation_that_is_over(self):
        for end in ("done", "dropped"):
            with self.subTest(end):
                w = Bugs(self)
                g = w.investigate()
                w.state(w.parent, end)
                w.allow()
                self.assertEqual((w.goal(g), w.calls("start")), (("parked", "asking"), []))
                self.assertIn(f"{w.parent} is over", w.reason(g))

    def test_a_command_that_hangs_is_tried_again_and_parks_in_the_end(self):
        with mock.patch.object(Ctx, "run", side_effect=subprocess.TimeoutExpired("x", 1)):
            g = self.w.following()
            self.assertEqual(self.w.goal(g), ("open", "asking"))
            for _ in range(8):
                self.w.now = ids.add_seconds(self.w.now, 3600)
                self.w.settle()
        self.assertEqual(self.w.goal(g), ("parked", "asking"))

    def test_not_live_parks_and_names_the_line(self):
        w = Bugs(self, live=LIVE.replace(', "autopilot.investigate"', ""))
        g = w.following()
        self.assertEqual((w.goal(g)[0], w.calls("start")), ("parked", []))
        self.assertIn("autopilot.investigate is not switched on", w.reason(g))

    def test_without_the_path_it_parks_with_the_sentence_to_copy(self):
        w = Bugs(self)
        g = w.investigate()
        w.toml = w.toml.replace(f'autopilot = "{w.dir}/standin.py"', "")
        w.restart()
        w.allow()
        self.assertEqual(w.goal(g), ("parked", "asking"))
        self.assertIn("`autopilot = \"/path/to/autopilot.py\"` under [pack.autopilot]", w.reason(g))


class ToTheGate(unittest.TestCase):
    def setUp(self):
        self.w = Bugs(self)

    def test_the_gate_leads_to_the_report_and_the_goal_ends_with_its_data(self):
        g = self.w.following()
        path = self.w.result_file()
        self.w.status(ticket("running"))
        self.w.poll(3)
        self.assertEqual(self.w.goal(g), ("open", "following"))
        self.w.status(gate(result=path))
        self.w.poll()
        self.assertEqual(self.w.goal(g), ("open", "report"))
        f = self.w.facts(g)
        self.assertEqual((f["ticket"], f["gate_mark"], f["result"]), ("APP-7", "ccc333", path))
        self.assertEqual((self.w.job(g)["worker"], self.w.job(g)["inputs"]), ("autopilot-result", {"result": path}))
        self.w.run_result_job(g)
        self.assertEqual(self.w.goal(g), ("done", "end.done"))
        data = self.w.job(g)["result"]["outputs"][0]
        self.assertEqual((data["name"], data["data"], sorted(data["data"])), ("data", RESULT, sorted(KEYS)))
        bug = module(os.path.join(BUG_PACK, "adapters", "files.py"), "bug_files")
        self.assertEqual(bug.result_shape(data["data"]), (RESULT, []))
        told = {"goal": self.w.store.get_goal(g), "jobs": self.w.store.list_jobs(goal=g), "files": []}
        self.assertEqual(bug.investigator_result(g, lambda path: json.dumps(told).encode()), (RESULT, ""))

    def test_a_gate_with_no_result_is_waited_for(self):
        g = self.w.following()
        self.w.status(gate(result=""))
        self.w.poll(2)
        self.assertEqual(self.w.goal(g), ("open", "following"))

    def test_a_delivered_one_with_a_result_reports_too(self):
        g = self.w.following()
        self.w.status(ticket("delivered", verdict="not-code", gate="answered", result=self.w.result_file({**RESULT, "verdict": "not-code"})))
        self.w.poll()
        self.w.run_result_job(g)
        self.assertEqual(self.w.goal(g)[0], "done")

    def test_a_gate_without_its_mark_is_waited_for(self):
        g = self.w.following()
        s = gate(result=self.w.result_file())
        self.w.status({k: v for k, v in s.items() if k != "gate_mark"})
        self.w.poll(2)
        self.assertEqual(self.w.goal(g), ("open", "following"))
        self.w.status(s)
        self.w.poll()
        self.assertEqual(self.w.goal(g), ("open", "report"))

    def test_an_answered_gate_is_not_taken_for_a_waiting_one(self):
        g = self.w.following()
        self.w.status(ticket("running", gate="answered", result=self.w.result_file()))
        self.w.poll(2)
        self.assertEqual(self.w.goal(g), ("open", "following"))

        self.w.status(ticket("running", gate="answered", gate_mark="ccc333", result=self.w.result_file()))
        self.w.poll(2)
        self.assertEqual(self.w.goal(g), ("open", "following"))

    def test_a_question_that_was_open_goes_away_at_the_gate(self):
        g = self.w.following()
        self.w.status(blocked(Q1))
        self.w.poll()
        self.assertEqual(len(self.w.open()), 1)
        self.w.status(gate(result=self.w.result_file()))
        self.w.poll()
        self.assertEqual((self.w.goal(g)[1], self.w.open()), ("report", []))

    def test_what_ends_without_a_result_parks(self):
        for state, words in ((ticket("failed", detail="no prompt"), "failed. no prompt"), (ticket("lost", detail="agent gone"), "was lost"),
                             (ticket("delivered", verdict="fix"), "no result"), (ticket("cleaned"), "no result"), (ticket("adopted"), "no result"),
                             (None, "no longer has APP-7")):
            with self.subTest(words):
                w = Bugs(self)
                g = w.following()
                w.status(*([state] if state else []))
                w.poll(3)
                self.assertEqual(w.goal(g), ("parked", "following"))
                self.assertIn(words, w.reason(g))
        w = Bugs(self)
        g = w.following()
        w.status(refusals=[{"id": "APP-7", "reasons": ["blocked-by-APP-1"]}])
        w.poll()
        self.assertEqual(w.goal(g)[0], "parked")
        self.assertIn("blocked-by-APP-1", w.reason(g))

    def test_a_request_with_no_loop_is_told_once(self):
        g = self.w.following()
        self.w.status(requests=[request(waits_for_loop=True)], looping=False)
        self.w.poll(3)
        self.assertEqual(self.w.titles()[-1], "APP-7 waits, and no Autopilot loop runs")
        self.assertEqual(self.w.titles().count(self.w.titles()[-1]), 1)
        self.assertIn(f"`python3 {self.w.dir}/standin.py run`", self.w.sent[-1]["text"])      # the path of the instance's config
        self.w.at_gate(g)
        self.assertEqual(self.w.goal(g), ("done", "end.done"))

    def test_a_question_before_the_gate_has_its_card_and_its_answer(self):
        g = self.w.following()
        self.w.status(blocked(Q1, why="run cap: tokens"))
        self.w.poll()
        q, = self.w.open()
        self.w.tap(q)
        self.assertEqual(self.w.calls("answer"), [["answer", "APP-7", "--question", "aaa111", "--via", "roci"]])
        self.assertEqual(self.w.goal(g), ("open", "following"))

    def test_a_command_before_the_gate_is_a_question_too(self):
        g = self.w.following()
        self.w.status(unapproved())
        self.w.poll()
        self.w.tap(self.w.open()[0])
        self.assertEqual((len(self.w.open()), self.w.goal(g)), (1, ("waiting_you", "following")))

    def test_a_bad_result_file_parks_and_a_resume_reads_it_again(self):
        for content in ("no json", "[1]", '{"verdict": NaN}', json.dumps({**RESULT, "notes": "x" * 300_000})):
            with self.subTest(content[:20]):
                w = Bugs(self)
                g = w.following()
                w.status(gate(result=w.result_file(content)))
                w.poll()
                w.run_result_job(g)
                self.assertEqual(w.goal(g), ("parked", "following"))
                self.assertIn("The result of APP-7 was not taken: ", w.reason(g))
                w.result_file()
                w.resume(g)
                w.poll()
                self.assertEqual(w.goal(g), ("open", "report"))
                w.run_result_job(g)
                self.assertEqual((w.goal(g)[0], len(w.created)), ("done", 1))

    def test_a_job_that_is_cleaned_up_early_still_counts(self):
        hooks = self.w.registry.pack("autopilot").hooks
        view = types.SimpleNamespace(id="G-1", goal={"facts": {"ticket": "APP-7"}}, key=lambda what: what)
        for state, verdict, ends in (("done", "ok", True), ("cleaned", "ok", True), ("cleaned", "failed", False), ("done", "partial", False),
                                     ("cancelled", None, False)):
            job = {"id": "J-1", "state": state, "result": {"verdict": verdict}}
            self.assertEqual(hooks.reported(view, job, "") == [], ends, (state, verdict))

    def test_a_lost_job_parks(self):
        g = self.w.following()
        self.w.status(gate(result=self.w.result_file()))
        self.w.poll()
        self.w.store.record(Event("job.cancelled", {"reason": "x"}, source="cli", actor="owner", job=self.w.job(g)["id"], ts=self.w.now))
        self.w.settle()
        self.assertEqual(self.w.goal(g), ("parked", "following"))

    def test_the_owners_build_of_the_same_ticket_does_not_take_it_away(self):
        g = self.w.following()
        b = self.w.ask()
        self.w.status(ticket("running"))
        self.w.poll()
        self.assertEqual((self.w.goal(g), self.w.goal(b)[0]), (("open", "following"), "done"))


class TheWorker(unittest.TestCase):
    def setUp(self):
        self.w = Bugs(self)
        self.read = module(os.path.join(PACK, "adapters", "result.py"), "result_worker").read

    def test_what_it_refuses(self):
        good = self.w.result_file()
        self.assertEqual(self.read(good), RESULT)
        os.mkdir(os.path.join(self.w.dir, "d"))
        os.mkdir(os.path.join(self.w.dir, "d", "result.json"))
        os.mkdir(os.path.join(self.w.dir, "l"))
        os.symlink(good, os.path.join(self.w.dir, "l", "result.json"))
        os.mkdir(os.path.join(self.w.dir, "p"))
        os.mkfifo(os.path.join(self.w.dir, "p", "result.json"))
        for bad in (None, "", "result.json", self.w.result_file(name="other.json"), os.path.join(self.w.dir, "d", "result.json"),
                    os.path.join(self.w.dir, "l", "result.json"), os.path.join(self.w.dir, "p", "result.json"), "/nowhere/result.json"):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.read(bad)

    def test_a_large_one_is_refused_for_its_size(self):
        with self.assertRaisesRegex(ValueError, "larger than 256 KB"):
            self.read(self.w.result_file({**RESULT, "notes": "x" * 300_000}))

    def test_nothing_is_invented_or_repaired(self):
        odd = {"verdict": "cannot-reproduce", "reproduction": "proven", "tried": None, "more": 1}
        self.assertEqual(self.read(self.w.result_file(odd)), {"verdict": "cannot-reproduce", "reproduction": "proven", "tried": None})

    def test_a_control_that_is_not_applicable_keeps_its_reason(self):
        found = {**RESULT, "control": "not-applicable", "control_reason": "v4.1.0 has no checkout screen."}
        self.assertEqual(self.read(self.w.result_file(found)), found)
        argv, text = self.run_worker({"result": self.w.result_file(found)})
        self.assertEqual((argv[:2], json.loads(text)), (["result", "--ok"], found))

    def test_it_is_switched_on(self):
        w = self.w.registry.workers["autopilot-result"]
        self.assertEqual((w.live, w.agents, w.backend), (True, [], "headless"))

    def run_worker(self, inputs):
        """The script as the runner starts it: a stand-in core on HTTP and a `roci` that writes down what it is given."""
        class Core(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps({"job": {"inputs": inputs}}).encode() if self.path == "/v1/jobs/J-9" else b"{}"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass
        server = http.server.HTTPServer(("127.0.0.1", 0), Core)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        roci, said = os.path.join(self.w.dir, "roci"), os.path.join(self.w.dir, "said.json")
        with open(roci, "w", encoding="utf-8") as f:
            f.write(f"#!{sys.executable}\nimport json, sys\njson.dump([sys.argv[1:], sys.stdin.read()], open({said!r}, 'w'))\n")
        os.chmod(roci, 0o755)
        adapter = self.w.registry.load_class("adapters.result.ResultJob", "autopilot")()
        try:
            subprocess.run([sys.executable, *adapter.extra_args({}, None, None)], check=True, timeout=30, env={
                **os.environ, "ROCI_JOB": "J-9", "ROCI_URL": f"http://127.0.0.1:{server.server_port}", "PATH": self.w.dir + os.pathsep + os.environ["PATH"]})
        finally:
            server.shutdown()
            thread.join()
        with open(said, encoding="utf-8") as f:
            return json.load(f)

    def test_the_script_as_a_job(self):
        argv, text = self.run_worker({"result": self.w.result_file()})
        self.assertEqual((argv[:2], argv[-2:], json.loads(text)), (["result", "--ok"], ["--data", "-"], RESULT))
        argv, text = self.run_worker({"result": "/nowhere/result.json"})
        self.assertEqual((argv[:2], text), (["result", "--failed"], ""))


class TheFixer(unittest.TestCase):
    def setUp(self):
        self.w = Bugs(self)

    def fix(self, w=None, parent=None):
        w = w or self.w
        return w.make("autopilot-fix", parent or w.parent, diagnosis=w.diagnosis, result="", repo="shop", release="4.2.0", issue="")

    def test_it_says_go_and_follows_to_delivered(self):
        self.w.at_gate()
        n = len(self.w.sent)
        f = self.fix()
        call, = self.w.calls("answer")
        self.assertEqual(call[:-1], ["answer", "APP-7", "--question", "ccc333", "--via", "roci", "--gate", "go", "--words"])
        self.assertIn(self.w.parent, call[-1])
        self.assertIn("Roci", call[-1])
        self.assertEqual((self.w.goal(f), self.w.facts(f)["ticket"]), (("open", "following"), "APP-7"))
        self.w.poll(3)
        self.w.status(ticket("running", gate="answered"))
        self.w.poll(2)
        self.w.status(ticket("delivered", gate="answered", pr=PR))
        self.w.poll()
        self.assertEqual(self.w.goal(f), ("done", "end.done"))
        self.assertEqual(self.w.titles()[n:], ["Autopilot fixes APP-7", "APP-7 is delivered"])
        self.assertEqual((self.w.goals("autopilot-ticket"), self.w.goals("autopilot-stop"), len(self.w.calls("start"))), ([], [], 1))

    def test_a_question_of_the_build_has_its_card(self):
        self.w.at_gate()
        self.fix()
        self.w.status(blocked(Q1, gate="answered"))
        self.w.poll()
        self.w.tap(self.w.open()[0])
        self.assertEqual(self.w.calls("answer")[-1], ["answer", "APP-7", "--question", "aaa111", "--via", "roci"])

    def test_the_forward_port_of_the_fix_has_its_two_buttons(self):
        self.w.at_gate()
        f = self.fix()
        self.w.status(asks(PORT, gate="answered"))
        self.w.poll()
        q = [q for q in self.w.open() if q["goal"] == f][0]
        self.w.tap(q, option="2")
        self.assertEqual(self.w.calls("answer")[-1], ["answer", "APP-7", "--question", "fff444", "--via", "roci", "--choice", "2"])
        self.assertEqual(self.w.goal(f), ("open", "following"))

    def test_the_mark_is_the_one_the_gate_has_now(self):
        self.w.at_gate()
        self.w.status(gate(mark="ddd444"))
        self.fix()
        self.assertEqual(self.w.calls("answer")[0][3], "ddd444")

    def test_the_newest_investigation_counts(self):
        first = self.w.at_gate()
        second = self.w.investigate(self.w.parent)
        self.w.allow()
        self.assertEqual((self.w.facts(first)["ticket"], self.w.facts(second)["ticket"]), ("APP-7", "APP-8"))
        self.w.status(gate(), gate(mark="eee555", id="APP-8", result=self.w.result_file()))
        self.w.poll()
        self.fix()
        self.assertEqual(self.w.calls("answer")[0][1:4], ["APP-8", "--question", "eee555"])

    def test_without_an_investigation_it_parks(self):
        g = self.fix(parent=self.w.bug())
        self.assertEqual((self.w.goal(g), self.w.calls("answer")), (("parked", "asking"), []))
        self.assertIn("no investigation", self.w.reason(g))
        self.w.at_gate()
        g = self.w.make("autopilot-fix", diagnosis="", result="", repo="shop", release="4.2.0", issue="")
        self.assertEqual((self.w.goal(g)[0], self.w.calls("answer")), ("parked", []))

    def test_an_investigation_autopilot_refused_is_none(self):
        self.w.say("start", err="APP-7: will not start [x]\n", code=1)
        self.w.following()
        g = self.fix()
        self.assertEqual((self.w.goal(g)[0], self.w.calls("answer")), ("parked", []))
        self.assertIn("no investigation", self.w.reason(g))

    def test_of_another_parent_it_takes_none(self):
        self.w.at_gate()
        g = self.fix(parent=self.w.bug())
        self.assertEqual((self.w.goal(g)[0], self.w.calls("answer")), ("parked", []))

    def test_refused_and_broken_park_and_a_resume_says_go_again(self):
        for canned, words in ((dict(err="APP-7: not answered: no clean cold read\n", code=1), "no clean cold read"),
                              (dict(err="error: unrecognized arguments: --gate\n", code=2), "too old")):
            with self.subTest(words):
                w = Bugs(self)
                w.at_gate()
                w.say("answer", **canned)
                g = self.fix(w)
                self.assertEqual(w.goal(g), ("parked", "asking"))
                self.assertIn(words, w.reason(g))
                self.assertIn("APP-7", w.reason(g))
                w.say("answer", out="APP-7: go recorded\n")
                w.resume(g)
                self.assertEqual((w.goal(g), len(w.calls("answer"))), (("open", "following"), 2))

    def test_too_late_parks_and_a_resume_only_follows(self):
        self.w.at_gate()
        self.w.status(ticket("running", gate="answered"))
        g = self.fix()
        self.assertEqual(self.w.goal(g), ("parked", "asking"))
        self.assertIn("Too late", self.w.reason(g))
        self.w.resume(g)
        self.w.poll()
        self.assertEqual((self.w.goal(g), len(self.w.calls("answer"))), (("open", "following"), 1))
        self.w.status(ticket("delivered", pr=PR))
        self.w.poll()
        self.assertEqual(self.w.goal(g)[0], "done")

    def test_a_resume_after_the_go_never_says_go_again(self):
        self.w.at_gate()
        g = self.fix()
        self.w.status(ticket("failed", detail="x", gate="answered"))
        self.w.poll()
        self.assertEqual(self.w.goal(g), ("parked", "following"))
        self.w.status(ticket("running", gate="answered"))
        self.w.resume(g)
        self.w.poll()
        self.assertEqual((self.w.goal(g), len(self.w.calls("answer"))), (("open", "following"), 1))

    def test_a_status_that_cannot_be_read_parks(self):
        self.w.at_gate()
        self.w.say("status", out="x")
        g = self.fix()
        self.assertEqual((self.w.goal(g)[0], self.w.calls("answer")), ("parked", []))

    def test_without_the_path_it_parks_with_the_sentence_to_copy(self):
        self.w.at_gate()
        self.w.toml = self.w.toml.replace(f'autopilot = "{self.w.dir}/standin.py"', "")
        self.w.restart()
        g = self.fix()
        self.assertEqual(self.w.goal(g), ("parked", "asking"))
        self.assertIn("`autopilot = \"/path/to/autopilot.py\"` under [pack.autopilot]", self.w.reason(g))

    def test_a_ticket_that_an_older_goal_follows_ends_the_fix_and_says_so(self):
        first = self.w.following()
        self.w.status(ticket("failed", detail="x"))
        self.w.poll()
        self.assertEqual(self.w.goal(first), ("parked", "following"))
        self.w.status(gate(result=self.w.result_file()))
        g = self.fix()
        self.w.status(ticket("running", gate="answered"))
        self.w.resume(first)                    # the owner resumes the investigation after "Fix it"
        self.w.poll(2)
        self.assertEqual((self.w.goal(g)[0], self.w.titles()[-1]), ("done", "APP-7 is followed already"))

    def test_not_live_parks(self):
        w = Bugs(self, live=LIVE.replace(', "autopilot.gate"', ""))
        w.at_gate()
        g = self.fix(w)
        self.assertEqual((w.goal(g)[0], w.calls("answer")), ("parked", []))
        self.assertIn("autopilot.gate is not switched on", w.reason(g))


class WithTheBugPack(unittest.TestCase):
    """From the diagnosis to the draft PR: the bug pack makes both goals itself."""

    def to_card(self, w):
        g = w.bug()
        code = {"commit": "c0ffee1234567890c0ffee1234567890c0ffee12", "ref": "tag v4.2.0"}
        w.reports(w.job(g), data=code)
        w.reports(w.job(g), data={})
        w.reports(w.job(g), data={"diagnosis": FOUND, "report": REPORT, "good": {"release": "4.1.0", "tag": "v4.1.0", "how": "before"},
                                  "paths": {"diagnosis": w.diagnosis}})
        self.assertEqual(w.goal(g), ("open", "reproduce"))
        inv, = w.goals("autopilot-investigate")
        self.assertEqual((inv["parent"], inv["inputs"]["investigation"], inv["inputs"]["good_tag"]), (g, g, "v4.1.0"))
        w.allow()
        w.at_gate(inv["id"])
        self.assertEqual(w.goal(g), ("open", "result"))
        bug = module(os.path.join(BUG_PACK, "adapters", "files.py"), "bug_files")
        told = {"goal": w.store.get_goal(inv["id"]), "jobs": w.store.list_jobs(goal=inv["id"]), "files": []}
        found, why = bug.investigator_result(w.job(g)["inputs"]["investigator"], lambda path: json.dumps(told).encode())
        result, bad = bug.result_shape(found)
        self.assertEqual((why, bad), ("", []))
        w.reports(w.job(g), data={"result": result, "report": REPORT, "evidence": {"files": [], "unchecked": [], "held": []}, "paths": {"result": "/s/result.json"}})
        self.assertEqual(w.goal(g)[1], "card")
        return g

    def pick(self, w, g, option):
        q = [q for q in w.open() if q["goal"] == g and any(o["id"] == option for o in q["options"])][-1]
        w.store.record(Event("you.tapped", {"ref": q["id"], "option": option, "via": "telegram"}, source="telegram", actor="owner", ts=w.now))
        w.settle()

    def test_fix_it(self):
        """A bug from its evidence to the gate, and from "Fix it" to a delivered ticket, with these four packs only."""
        w = Bugs(self)
        self.assertEqual(set(w.registry.packs), {"core", "jira", "bug", "autopilot"})
        g = self.to_card(w)
        w.later(60)
        self.assertEqual(w.calls("answer"), [])
        self.pick(w, g, "fix")
        f, = w.goals("autopilot-fix")
        self.assertEqual((w.goal(g)[0], f["parent"], w.goal(f["id"])), ("done", g, ("open", "following")))
        w.poll(3)
        w.status(ticket("delivered", pr=PR, gate="answered"))
        w.poll(2)
        self.assertEqual(w.goal(f["id"])[0], "done")
        self.assertEqual([c[7] for c in w.calls("answer")], ["go"])

    def test_drop(self):
        w = Bugs(self)
        self.pick(w, self.to_card(w), "drop")
        w.poll(3)
        self.assertEqual([c[7] for c in w.calls("answer")], ["stop"])

    def test_a_control_that_is_not_applicable_reaches_the_bug_pack_with_its_reason(self):
        w = Bugs(self)
        found = {**RESULT, "control": "not-applicable", "control_reason": "4.1.0 has no checkout screen."}
        g = w.following()
        w.status(gate(result=w.result_file(found)))
        w.poll()
        w.run_result_job(g)
        bug = module(os.path.join(BUG_PACK, "adapters", "files.py"), "bug_files")
        result, bad = bug.result_shape(w.job(g)["result"]["outputs"][0]["data"])
        self.assertEqual((result["control"], result["control_reason"], bad), (found["control"], found["control_reason"], []))

    def test_a_declined_ticket_brings_the_owner_a_question(self):
        w = Bugs(self)
        g = w.bug()
        w.reports(w.job(g), data={"commit": "c0ffee1234567890c0ffee1234567890c0ffee12", "ref": "tag v4.2.0"})
        w.reports(w.job(g), data={})
        w.reports(w.job(g), data={"diagnosis": FOUND, "report": REPORT, "good": {}, "paths": {"diagnosis": w.diagnosis}})
        w.allow("skip")
        self.assertEqual(w.goal(g)[1], "stuck")
        self.assertIn("declined", w.open()[-1]["text"])

    def stuck(self, w):
        """A bug investigation whose investigator waits for the owner's tap on its ticket."""
        g = w.bug()
        w.reports(w.job(g), data={"commit": "c0ffee1234567890c0ffee1234567890c0ffee12", "ref": "tag v4.2.0"})
        w.reports(w.job(g), data={})
        w.reports(w.job(g), data={"diagnosis": FOUND, "report": REPORT, "good": {}, "paths": {"diagnosis": w.diagnosis}})
        return g, w.goals("autopilot-investigate")[0]["id"]

    def test_try_again_resumes_the_investigator_with_its_ticket(self):
        """Wherever it parks, that is a step it goes on from and never `end.parked`, which the core cannot resume."""
        def unassigned(w, inv):
            w.no_update = "no such user"
            w.allow()

        def refused(w, inv):
            w.say("start", err="APP-7: will not start [x]\n", code=1)
            w.allow()

        def lost(w, inv):
            w.allow()
            w.status(ticket("lost", detail="agent gone"))
            w.poll()

        def bad_result(w, inv):
            w.allow()
            w.status(gate(result=w.result_file("no json")))
            w.poll()
            w.run_result_job(inv)

        def lost_job(w, inv):
            w.allow()
            w.status(gate(result=w.result_file()))
            w.poll()
            w.store.record(Event("job.cancelled", {"reason": "x"}, source="cli", actor="owner", job=w.job(inv)["id"], ts=w.now))
            w.settle()
        for parks, at in ((unassigned, "assigning"), (refused, "asking"), (lost, "following"), (bad_result, "following"), (lost_job, "following")):
            with self.subTest(parks.__name__):
                w = Bugs(self)
                g, inv = self.stuck(w)
                parks(w, inv)
                self.assertEqual((w.goal(inv), w.goal(g)[1]), (("parked", at), "stuck"))
                w.no_update = None
                w.say("start", out="APP-7: asked for, as an investigation\n")
                w.status(gate(result=w.result_file()))
                self.pick(w, g, "retry")
                w.poll(2)
                self.assertEqual((w.goal(inv), w.goal(g)[1]), (("open", "report"), "reproduce"))
                self.assertEqual((len(w.goals("autopilot-investigate")), len(w.created)), (1, 1))


class Simulated(unittest.TestCase):
    """The scenarios that need the pack `jira`. They are in a folder of their own, because `roci test` runs every one beside it
    with the core pack only."""

    def test_every_case_with_the_jira_pack(self):
        folder = os.path.join(PACK, "tests", "with_jira")
        reg = load_packs([CORE_PACK, JIRA_PACK, PACK])
        names = sorted(os.listdir(folder))
        self.assertEqual(len(names), 9)
        for name in names:
            r = run_test_file(reg, os.path.join(folder, name))
            self.assertTrue(r.ok, (r.name, r.failures))
