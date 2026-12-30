"""The feature pack with the Jira pack: where tickets go, what is asked for them, and the script that reads the
ticket files and writes the keys into them. Jira itself is faked in `tests/jira/`; nothing here calls it."""

import os
import sys
import unittest
from unittest import mock

from roci.api.app import Api
from roci.engine import apply
from roci.model import RetryJob
from roci.packs import LoadError
from roci.store import Store

from ..cli.test_job_docs import JobDocs
from . import test_feature_pack as base

JIRA = os.path.join(base.CORE, "packs", "jira")
PACKS = (base.CORE_PACK, JIRA, base.PACK)
READS = "[pack.feature]\nbuilder_reads_jira = true\n"
ONE = {"id": "01", "title": "Share a basket", "minutes": 20, "blocked_by": []}
TWO = {"id": "02", "title": "List a basket", "minutes": 20, "blocked_by": ["01"]}
TEXTS = {"01": "# 01: Share a basket\n\n**What to build:** a link.\n\n**Blocked by:** None\n",
         "02": "# 02: List a basket\n\n**What to build:** a list.\n\n**Blocked by:** 01\n"}


_load = base.load


def load(text="", packs=PACKS):
    return _load(text, packs=packs)


class LoadTest(unittest.TestCase):
    def test_the_form_requires_the_jira_ticket_only_for_a_builder_that_reads_jira(self):
        for text, want in (("", False), (READS, True)):
            cfg = base.config(text, packs=PACKS)
            store = Store.open(":memory:")
            self.addCleanup(store.close)
            api = Api(store, load(text), results_dir="/nowhere", config=cfg)
            row = next(i for p in api._packs() if p["name"] == "feature" for i in p["intake"])
            fields = {f["name"]: f["required"] for f in row["fields"]}
            self.assertEqual((fields["jira"], fields["repo"], fields["figma"]), (want, True, False))

    def test_a_wrong_value_fails_the_load_with_the_key_named(self):
        for text, key in (('builder_reads_jira = "yes"', "builder_reads_jira"), ("ready_marker = 3", "ready_marker"),
                          ('subtask_type = ""', "subtask_type")):
            with self.subTest(key=key), self.assertRaises(LoadError) as cm:
                load("[pack.feature]\n" + text)
            self.assertIn(f"home.toml: pack.feature.{key}: ", str(cm.exception))

    def test_the_pack_loads_without_the_jira_pack(self):
        self.assertIsNone(load(packs=(base.CORE_PACK, base.PACK)).effect_def("jira.create"))

    def test_the_pack_names_no_marker(self):
        self.assertEqual(load().pack("feature").config["ready_marker"], "")


class JiraFlowTest(base.FlowTest):
    """The flow with the Jira pack loaded. (The tests of the base class run here too: with no Jira ticket
    on the form, the Jira pack changes nothing.)"""

    def start(self, text=base.SHOP, **inputs):
        with mock.patch.object(base, "load", load):
            return super().start(text, **inputs)

    def to_approval(self, level=0, text="", tickets=(ONE, TWO), jira="ABC-7"):
        self.start(text + base.SHOP, jira=jira)
        self.report(jira={"type": "Any", "level": level})
        for _ in range(3):
            self.report()
        self.tap("approve")
        return self.report(tickets=list(tickets))

    def say(self, text):
        q = self.sim.store.list_questions(goal="G-1")[-1]["id"]
        self.sim.feed({"type": "question.answered", "question": q, "actor": "you", "body": {"by": "you", "answer": text}})
        return self.sim.goal()["step"]

    def effects(self):
        return self.sim.store.list_effects(goal="G-1", kind="jira.create")

    def to_jira(self, option="jira", texts=TEXTS, **kw):
        """Up to the one request that waits for the owner's tap; returns its payload."""
        self.to_approval(**kw)
        self.tap(option)
        self.assertEqual(self.sim.goal()["step"], "texts")
        self.assertEqual(self.report(texts=texts), "jira")
        self.assertEqual([e["state"] for e in self.effects()], ["waiting_tap"])
        return self.effects()[0]["payload"]

    def outcome(self, kind, **body):
        e = self.effects()[-1]["id"]
        if kind != "declined":
            self.sim.feed({"type": "effect.approved", "actor": "you", "body": {"effect": e, "via": "board"}})
        self.sim.feed({"type": f"effect.{kind}", "actor": "you" if kind == "declined" else "core",
                       "body": {"effect": e, **({"via": "board"} if kind == "declined" else {}), **body}})
        return self.sim.goal()["step"]

    MADE = [{"ref": "01", "ticket": "ABC-8", "url": "u8"}, {"ref": "02", "ticket": "ABC-9", "url": "u9"}]

    def question(self):
        return self.sim.store.list_questions(goal="G-1")[-1]

    # --- where the tickets go ---------------------------------------------------------------

    def test_under_a_story_they_are_subtasks(self):
        self.assertEqual(self.to_jira(), {"tickets": [
            {"ref": "01", "project": "ABC", "parent": "ABC-7", "type": "Sub-task", "title": "01: Share a basket",
             "description": TEXTS["01"], "format": "markdown"},
            {"ref": "02", "project": "ABC", "parent": "ABC-7", "type": "Sub-task", "title": "02: List a basket",
             "description": TEXTS["02"], "format": "markdown"}]})

    def test_the_name_of_the_subtask_type_is_the_owners(self):
        got = self.to_jira(text='[pack.feature]\nsubtask_type = "Subtask"\n')
        self.assertEqual({t["type"] for t in got["tickets"]}, {"Subtask"})

    def test_under_an_epic_they_are_issues_of_the_jira_packs_own_type(self):
        got = self.to_jira(level=1)
        self.assertEqual([(t["parent"], "type" in t) for t in got["tickets"]], [("ABC-7", False)] * 2)

    def test_the_card_says_where_they_go(self):
        for level, kind in ((0, "subtasks"), (1, "child issues")):
            self.assertEqual(self.to_approval(level=level), "approve-jira")
            self.assertTrue(self.question()["text"].endswith(f"\nIn Jira they go under ABC-7, as {kind}."))
            self.assertEqual([o["id"] for o in self.question()["options"]], ["approve", "jira", "change", "drop"])

    def test_the_type_is_known_by_its_name_when_the_level_is_missing(self):
        for name, step in (("Epic", "approve-jira"), ("story", "approve-jira"), ("Sub-task", "parent"), ("Odd one", "parent")):
            with self.subTest(name=name):
                self.assertEqual(self.typed(name), step)

    def typed(self, name):
        self.start(jira="ABC-7")
        self.report(jira={"type": name})
        for _ in range(3):
            self.report()
        self.tap("approve")
        return self.report(tickets=[ONE])

    def test_a_link_to_the_ticket_will_do(self):
        got = self.to_jira(jira="https://acme.atlassian.net/browse/ABC-7?focusedCommentId=3")
        self.assertEqual({t["parent"] for t in got["tickets"]}, {"ABC-7"})

    def test_a_subtask_asks_for_another_ticket_until_one_will_do(self):
        self.assertEqual(self.to_approval(level=-1), "parent")
        self.assertIn("ABC-7 is itself a subtask", self.question()["text"])
        self.assertEqual(self.say("ABC-3"), "parent-read")
        job = self.job()
        self.assertEqual((job["worker"], job["inputs"]["question"]), ("feature-scout", "ABC-3"))
        self.assertEqual((job["inputs"]["links"], job["inputs"]["figma"]), ([], False))
        self.assertNotIn("figma", job["inputs"]["sources"].lower())
        self.assertIn("The question: ABC-3", self.kickoff(job))
        self.assertEqual(self.report(failed=[{"source": "ABC-3", "kind": "jira", "why": "no access"}]), "parent")
        self.assertIn("ABC-3 could not be read: no access", self.question()["text"])
        self.say("nothing I know")
        self.assertEqual(self.report(), "parent")
        self.assertIn("names no Jira ticket", self.question()["text"])
        self.say("abc-4 then")
        self.assertEqual(self.report(jira={"type": "Epic", "level": 1}), "approve-jira")
        self.tap("jira")
        self.report(texts=TEXTS)
        self.assertEqual({t["parent"] for t in self.effects()[0]["payload"]["tickets"]}, {"ABC-4"})

    def test_a_scout_that_fails_there_asks_again(self):
        self.to_approval(level=-1)
        self.say("ABC-3")
        self.assertEqual(self.report("failed"), "parent")

    def test_the_owner_may_go_on_without_jira_and_is_not_asked_again(self):
        self.to_approval(level=-1)
        self.tap("skip")
        self.assertEqual(self.sim.goal()["step"], "approve-tickets")
        self.assertEqual(self.say("Fewer tickets."), "write")
        self.assertEqual(self.report(tickets=[ONE]), "approve-tickets")

    def test_a_change_asked_for_at_the_jira_card_reaches_the_writer(self):
        self.to_approval()
        self.assertEqual(self.say("Fewer tickets."), "write")
        self.assertEqual(self.job()["inputs"]["change"], "Fewer tickets.")
        self.assertEqual(self.report(tickets=[ONE]), "approve-jira")
        self.tap("change")
        self.assertEqual(self.sim.goal()["step"], "tickets-words")

    # --- what is written there --------------------------------------------------------------

    def test_what_blocks_a_ticket_is_named_when_its_file_does_not(self):
        got = self.to_jira(texts={"01": "# One\n", "02": "# Two\n\nBlocked by: see above\n"})
        self.assertEqual([t["description"] for t in got["tickets"]],
                         ["# One\n", "# Two\n\nBlocked by: see above\n\nBlocked by: 01: Share a basket\n"])

    def test_no_text_carries_the_ready_marker(self):
        texts = {"01": "# One\n\n**State:** Go-Now\n\nGo-now\n\n## Rest\n\ngo-now, she said.\n", "02": TEXTS["02"]}
        got = self.to_jira(texts=texts, text='[pack.feature]\nready_marker = "go-now"\n')
        self.assertEqual(got["tickets"][0]["description"], "# One\n\n**State:**\n\n\n## Rest\n\n, she said.\n")

    # --- the tap ---------------------------------------------------------------------------

    def test_the_keys_are_kept_and_go_to_the_files(self):
        self.to_jira()
        self.assertEqual(self.outcome("sent", result={"created": self.MADE}), "keys")
        self.assertEqual([t["jira"] for t in self.sim.goal()["facts"]["tickets"]], ["ABC-8", "ABC-9"])
        self.assertEqual((self.job()["worker"], self.job()["inputs"]["tickets"][1]),
                         ("feature-files", {"id": "02", "title": "List a basket", "jira": "ABC-9"}))
        self.assertEqual(self.report(), "build")

    def test_another_effect_of_the_goal_moves_nothing(self):
        self.to_jira()
        self.sim.feed({"type": "effect.requested", "goal": "G-1", "body": {
            "effect": "E-90", "kind": "telegram.send", "payload": {}, "policy": "auto"}})
        self.sim.feed({"type": "effect.sent", "actor": "core", "body": {"effect": "E-90", "result": {}}})
        self.assertEqual(self.sim.goal()["step"], "jira")

    def test_a_declined_tap_goes_on_with_the_files_only(self):
        self.to_jira()
        self.assertEqual(self.outcome("declined"), "build")
        self.assertEqual([t.get("jira") for t in self.sim.goal()["facts"]["tickets"]], [None, None])

    def test_a_dry_run_says_that_nothing_was_created(self):
        self.to_jira()
        self.assertEqual(self.outcome("sent", result={"would": {}}, dry_run=True), "build")
        self.assertIn("not in [effects] live", next(e.body["reason"] for e in self.sim.store.events(type="goal.step")
                                                    if e.body["to"] == "turn"))

    def again(self):
        self.sim.feed({"type": "goal.state", "goal": "G-1", "actor": "you", "body": {"state": "open"}})
        self.assertEqual(self.sim.goal()["step"], "manager")
        self.sim.feed({"type": "goal.step", "goal": "G-1", "body": {"to": "texts", "reason": "again"}})

    def test_a_failed_create_parks_with_the_reason_and_a_retry_sends_only_the_rest(self):
        self.to_jira()
        self.outcome("failed", error="Jira answered 400: no such type; already created: 01 = ABC-8", attempt=1,
                     retryable=False, result={"created": self.MADE[:1]})
        g = self.sim.goal()
        self.assertEqual((g["state"], g["step"]), ("parked", "end.parked"))
        self.assertIn("no such type", self.sim.store.events(type="goal.step")[-1].body["reason"])
        self.again()
        self.assertEqual(self.report(texts=TEXTS), "jira")
        got = self.effects()[-1]["payload"]
        self.assertEqual(([t["ref"] for t in got["tickets"]], got["find_existing"]), (["02"], True))
        self.assertEqual(self.outcome("sent", result={"created": self.MADE[1:]}), "keys")
        self.assertEqual([t["jira"] for t in self.sim.goal()["facts"]["tickets"]], ["ABC-8", "ABC-9"])

    def test_a_failure_that_is_tried_again_by_itself_moves_nothing(self):
        self.to_jira()
        self.assertEqual(self.outcome("failed", error="429", attempt=1, retryable=True), "jira")

    def test_what_exists_already_is_not_requested_again(self):
        self.to_jira()
        self.outcome("failed", error="x", attempt=1, retryable=False, result={"created": self.MADE})
        self.again()
        self.assertEqual(self.report(texts=TEXTS), "keys")
        self.assertEqual(len(self.effects()), 1)

    def test_files_that_cannot_be_read_go_to_the_manager(self):
        self.to_approval()
        self.tap("jira")
        self.assertEqual(self.report("failed"), "manager")
        self.assertEqual(self.effects(), [])
        apply(self.sim.store, [RetryJob(key="agent:retry:1", job=self.job()["id"])], self.sim.now, self.reg)
        self.n -= 1
        self.assertEqual(self.report(texts=TEXTS), "jira")

    # --- a builder that reads Jira -----------------------------------------------------------

    def test_for_a_builder_that_reads_jira_there_is_one_way_on(self):
        self.to_jira(text=READS)
        self.assertEqual([o["id"] for o in self.question()["options"]], ["jira", "change", "drop"])
        self.assertEqual(self.outcome("declined"), "approve-publish")
        self.tap("jira")
        self.report(texts=TEXTS)
        self.outcome("sent", result={"would": {}}, dry_run=True)
        self.assertEqual(self.sim.goal()["state"], "parked")

    def test_for_a_builder_that_reads_jira_a_missing_ticket_is_asked_for(self):
        self.assertEqual(self.to_approval(text=READS, jira=""), "parent-needed")
        self.assertEqual([o["id"] for o in self.question()["options"]], ["drop"], "there is no way on without Jira")
        self.say("ABC-3")
        self.assertEqual(self.report(jira={"type": "Story", "level": 0}), "approve-publish")

    def test_a_builder_that_reads_jira_needs_the_jira_pack(self):
        with self.assertRaisesRegex(ValueError, "needs the Jira pack"):      # the core parks the goal with it
            base.FlowTest.start(self, READS + base.SHOP, jira="ABC-7")


class TicketFilesTest(JobDocs):
    """The script job, against a real server and store."""

    def setUp(self):
        super().setUp()
        self.files = load().load_class("adapters.files.TicketFiles", "feature")
        self.run_files = sys.modules[self.files.__module__].run
        self.put("01-share.md", TEXTS["01"])
        self.put("02-list.md", TEXTS["02"])
        self.put("02-old.md", "Not needed any more.\n")
        self.tickets = [{"id": "01", "title": "Share a basket"}, {"id": "02", "title": "List a basket"}]

    def put(self, name, text):
        self.assertEqual(self.roci("doc", "put", "tickets/" + name, stdin=text)[0], 0)

    def go(self, task, tickets=None):
        def roci(*args, text=""):
            rc, out, err = self.roci(*args, stdin=text)
            if rc:
                raise RuntimeError(err)
            return out
        return self.run_files({"task": task, "tickets": tickets or self.tickets}, roci)

    def test_it_reads_the_file_of_each_ticket(self):
        self.assertEqual(self.go("texts"), {"texts": TEXTS})

    def test_no_file_or_two_files_for_a_ticket_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "no file for ticket 03"):
            self.go("texts", [{"id": "03"}])
        self.put("01-again.md", "# Another\n")
        with self.assertRaisesRegex(ValueError, "two files for ticket 01"):
            self.go("texts")

    def test_it_writes_the_keys_once_and_the_text_stays_the_same(self):
        for key in ("ABC-8", "ABC-9"):
            self.go("keys", [{"id": "01", "jira": key}, {"id": "02"}])
            self.assertEqual(self.roci("doc", "get", "tickets/01-share.md")[1],
                             TEXTS["01"].replace("basket\n", f"basket\n\n**Jira:** {key}\n", 1))
        self.assertEqual(self.go("texts"), {"texts": TEXTS})
        self.assertEqual(self.roci("doc", "get", "tickets/02-list.md")[1], TEXTS["02"])

    def test_the_worker_is_a_script_and_no_agent(self):
        w = load().worker("feature-files")
        ad = self.files(w)
        self.assertEqual((w.agents, w.host, ad.kickoff({}, w)), ([], "none", ""))
        argv = w.args + ad.extra_args({}, w, None)
        self.assertEqual((argv[0], os.path.isfile(argv[-1])), ("python3", True))


if __name__ == "__main__":
    unittest.main()
