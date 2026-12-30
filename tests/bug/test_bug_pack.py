"""The built-in bug pack: its scenarios, its config, what follows each report, and what its analyst may do. No agent
runs, nothing leaves the machine, and no crash source or tracker is asked: the repo is a throwaway one."""

import json
import os
import re
import tempfile
import unittest
from types import SimpleNamespace

from roci.config import parse_config
from roci.engine.sim import Simulator, run_pack_tests
from roci.packs import LoadError, load_registry
from roci.runner.hosts import pinned_model

CORE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CORE_PACK, PACK, JIRA = (os.path.join(CORE, "packs", p) for p in ("core", "bug", "jira"))
UNTIL = "2026-01-01T00:01:30Z"
SHOP = '[[pack.bug.repos]]\nname = "shop"\npath = "/work/shop"\ntag = "v{release}"\n'
CODE = {"commit": "c0ffee1234567890c0ffee1234567890c0ffee12", "ref": "tag v4.2.0"}
FOUND = {"title": "Checkout closes the app", "verdict": "fix", "crash": True, "confidence": "high", "what": "It closes.", "affected": "",
         "steps": "1. Tap Pay.", "observation": "The app closes.", "cause": "- The total is nil. [src/cart.py:2]", "tried": "", "do": "", "intended": ""}
REPORT = {"title": "Checkout closes the app", "text": "**Reproduction:** not verified"}


def load(text="", packs=(CORE_PACK, PACK), base="/nowhere"):
    return load_registry(parse_config(f"[packs]\npaths = {json.dumps(list(packs))}\n{text}", base, os.path.join(base, "home.toml")),
                         import_adapters=True)


def words(flag, args):
    """The values of `--flag=a,b` in a command line."""
    return [w for a in args if a.startswith(flag + "=") for w in a.split("=", 1)[1].split(",")]


class ScenarioTest(unittest.TestCase):
    def test_every_scenario_of_the_pack(self):
        results = run_pack_tests(PACK, extra_packs=[CORE_PACK])
        self.assertGreaterEqual(len(results), 22)
        for r in results:
            with self.subTest(r.name):
                self.assertTrue(r.ok, "\n".join(r.failures))


class LoadTest(unittest.TestCase):
    def test_not_listed_nothing_of_it_loads(self):
        reg = load(packs=(CORE_PACK, os.path.join(CORE, "packs", "feature"), JIRA))
        self.assertEqual([n for t in (reg.packs, reg.workflows, reg.workers, reg.kinds) for n in t if "bug" in n], [])

    def test_it_leaves_the_kind_bug_free_and_loads_beside_the_other_packs(self):
        reg = load(packs=(CORE_PACK, os.path.join(CORE, "packs", "feature"), JIRA, PACK))
        self.assertIn("bug-investigation", reg.kinds)
        self.assertNotIn("bug", reg.kinds)

    def test_the_form(self):
        row = load().pack("bug").intake[0]
        self.assertEqual([(f["name"], f["kind"], bool(f.get("required")), bool(f.get("watch"))) for f in row["fields"]], [
            ("repo", "choice", True, False), ("release", "text", True, False), ("crash", "text", False, False),
            ("issue", "text", False, True), ("description", "long_text", False, False), ("good_release", "text", False, False),
            ("attachments", "long_text", False, False)])
        self.assertEqual(row["fields"][0]["options_from"], "repos")

    def test_the_defaults(self):
        c = load().pack("bug").config
        self.assertEqual({k: c[k] for k in ("repos", "source_tools", "spend_limit", "remind_after", "tracker", "workers", "models")}, {
            "repos": [], "source_tools": [], "spend_limit": 10, "remind_after": ["1d", "3d"], "tracker": {}, "workers": {}, "models": {}})

    def test_a_wrong_value_fails_the_load_with_the_key_named(self):
        for text, key in (('[pack.bug]\nrepos = ["shop"]', "repos[0]"), ('[[pack.bug.repos]]\nname = "shop"', "repos[0].path"),
                          (SHOP + SHOP, "repos[1].name"),
                          (SHOP.replace("v{release}", "v1"), "repos[0].tag"), (SHOP + 'build_ref = "of"', "repos[0].build_ref"),
                          (SHOP + "build_ref = \"of '{build}\"", "repos[0].build_ref"),
                          ('[pack.bug]\nsource_tools = "x"', "source_tools"), ("[pack.bug]\nspend_limit = -1", "spend_limit"),
                          ("[pack.bug]\nspend_limit = true", "spend_limit"), ('[pack.bug]\nremind_after = ["soon"]', "remind_after"),
                          ('[pack.bug]\ntracker = "ABC"', "tracker"), ("[pack.bug.tracker]\nproject = 3", "tracker.project"),
                          ('[pack.bug.tracker]\nproejct = "ABC"', "tracker.proejct"), ('[pack.bug.models]\nanalist = "x"', "models.analist"),
                          ('[pack.bug]\nreport_template = "gone.md"', "report_template")):
            with self.subTest(key=key), self.assertRaises(LoadError) as cm:
                load(text)
            self.assertIn(f"home.toml: pack.bug.{key}: ", str(cm.exception))

    def test_the_workers_are_not_live_and_name_no_model(self):
        ws = [w for n, w in load().workers.items() if n.startswith("bug-")]
        self.assertEqual(sorted((w.name, w.live) for w in ws), [("bug-analyst", False), ("bug-files", False), ("bug-reviewer", False)])
        self.assertEqual([pinned_model("claude", w.args) for w in ws], [None, None, None])

    def test_the_tracker_is_named_only_in_the_hooks(self):
        for d, _, names in os.walk(PACK):
            for n in names:
                if n.endswith((".toml", ".md", ".py")) and n != "hooks.py":
                    with self.subTest(n), open(os.path.join(d, n), encoding="utf-8") as f:
                        self.assertNotRegex(f.read(), r"(?i)jira")


class FlowTest(unittest.TestCase):
    def start(self, text=SHOP, packs=(CORE_PACK, PACK, JIRA), **inputs):
        self.sim = Simulator(load(text, packs=packs))
        self.addCleanup(self.sim.store.close)
        self.n = 0
        self.sim.start_goal("bug-investigation", title="Checkout", inputs={"repo": "shop", "release": "4.2.0", **(inputs or {"crash": "https://c.example/1"})})

    def report(self, data=None, verdict="ok", summary="s"):
        self.n += 1
        for t, b in (("job.leased", {"runner": "r", "until": UNTIL}), ("job.started", {"session": "S-1"}),
                     ("job.result", {"verdict": verdict, "summary": summary, "outputs": [{"name": "data", "data": data or {}}]})):
            self.sim.feed({"type": t, "job": f"J-{self.n}", "body": b})
        return self.sim.goal()["step"]

    def lose(self):
        self.n += 1
        self.sim.feed({"type": "job.leased", "job": f"J-{self.n}", "body": {"runner": "r", "until": UNTIL}})
        self.sim.feed({"type": "job.lost", "job": f"J-{self.n}", "body": {"reason": "start: no disk"}})
        return self.sim.goal()["step"]

    def to_card(self, text=SHOP, **found):
        self.start(text)
        self.report(CODE)
        self.report()
        return self.report({"diagnosis": {**FOUND, **found}, "report": REPORT})

    def questions(self, state="open"):
        return [q for q in self.sim.store.list_questions(goal="G-1") if q["state"] == state]

    def tap(self, option=None, text=None, q=None):
        self.sim.feed({"type": "question.answered", "question": q or self.questions()[-1]["id"], "actor": "you",
                       "body": {"by": "you", **({"option": option} if option else {}), "answer": option or text}})
        return self.sim.goal()["step"]

    def jobs(self, step):
        return [j for j in self.sim.store.list_jobs(goal="G-1") if j["step"] == step]

    def facts(self):
        return self.sim.goal()["facts"]

    def effects(self, kind):
        return [e for e in self.sim.store.goal_view("G-1", []).effects if e["kind"] == kind]

    def spend(self, usd):
        self.sim.store.record_usage({"goal": "G-1", "job": f"J-{self.n}", "account": "a", "agent": "claude", "role": "x", "source": "actual",
                                     "cost_usd": usd, "ts": self.sim.now})

    def test_a_start_that_lacks_something_is_refused_and_the_owner_is_told_what(self):
        for inputs, why in (({"crash": " "}, "a crash link, a tracker issue or a description"), ({"crash": "c", "release": ""}, "release"),
                            ({"crash": "c", "repo": "shoop"}, "shoop")):
            with self.subTest(why):
                self.start(**inputs)
                self.assertEqual((self.sim.goal()["state"], self.sim.store.list_jobs(goal="G-1")), ("dropped", []))
                self.assertIn(why, self.effects("telegram.send")[-1]["payload"]["text"])

    def test_the_analyst_gets_the_build_and_every_source(self):
        self.start(crash="https://c.example/1", issue="ABC-7", description="It closes.", good_release="4.1.0", attachments="/tmp/a.png")
        self.report({**CODE, "note": "The repo could not be fetched."})
        inp = self.jobs("diagnose")[-1]["inputs"]
        self.assertEqual((inp["role"], inp["commit"], inp["build"]), ("analyst", CODE["commit"], "4.2.0 (tag v4.2.0, commit c0ffee123456)"))
        for x in ("https://c.example/1", "ABC-7", "It closes.", "4.1.0", "/tmp/a.png"):
            self.assertIn(x, inp["sources"])
        self.assertIn("could not be fetched", inp["repo_note"])
        self.assertIn(f"**Build:** {inp['build']}", inp["shape"])

    def test_the_agreement_shows_the_diagnosis_and_what_will_count(self):
        self.assertEqual(self.to_card(crash=False, steps=""), "agree")
        text = self.questions()[-1]["text"]
        for x in ("fix", "The total is nil. [src/cart.py:2]", "The app closes.", "No steps"):
            self.assertIn(x, text)

    def test_the_card_shows_the_report_as_it_will_be_created(self):
        self.assertEqual(self.to_card(), "card")
        self.assertIn(REPORT["text"], self.questions()[-1]["text"])
        self.assertIn(REPORT["title"], self.questions()[-1]["text"])

    def test_the_stop_button_does_not_hold_the_goal_and_goes_when_the_report_is_created(self):
        self.to_card()
        stop = self.questions()[0]
        self.assertEqual([o["id"] for o in stop["options"]], ["stop"])
        self.assertEqual(self.tap("create"), "publish")
        self.assertEqual(self.questions(), [])
        self.assertIn(stop["id"], [q["id"] for q in self.questions("withdrawn")])

    def test_a_verdict_without_a_card_ends_with_its_own_words(self):
        for verdict, more, said in (("not-code", {"do": "- Set the tax table."}, "- Set the tax table."),
                                    ("elsewhere", {"do": "- Tell the owner of the service."}, "- Tell the owner of the service."),
                                    ("as-designed", {"intended": "- Tax is left out. [docs/total.md:3]"}, "[docs/total.md:3]")):
            with self.subTest(verdict):
                self.assertEqual(self.to_card(verdict=verdict, **more), "end.done")
                self.assertIn(said, self.facts()["progress"])
                self.assertEqual((self.questions(), self.effects("jira.create")), ([], []))

    def test_without_a_project_of_its_own_the_trackers_default_counts(self):
        self.to_card()
        self.tap("create")
        row = self.effects("jira.create")[-1]["payload"]["tickets"][0]
        self.assertFalse({"project", "type", "assignee"} & set(row))

    def test_a_dry_run_says_that_nothing_was_created(self):
        self.to_card()
        self.tap("create")
        e = self.effects("jira.create")[-1]["id"]
        self.sim.feed({"type": "effect.approved", "actor": "you", "body": {"effect": e, "via": "board"}})
        self.sim.feed({"type": "effect.sent", "actor": "core", "body": {"effect": e, "result": {"would": {}}, "dry_run": True}})
        self.assertEqual(self.sim.goal()["state"], "done")
        self.assertIn("[effects] live", self.facts()["progress"])
        self.assertNotIn("bug", self.facts())

    def test_a_step_is_tried_twice_then_the_owner_is_asked(self):
        for fail in (lambda: self.report(verdict="failed", summary="no disk"), self.lose):
            with self.subTest(fail=fail):
                self.start()
                self.assertEqual((fail(), fail()), ("locate", "stuck"))
                self.assertIn("no disk", self.questions()[-1]["text"])
                self.assertEqual(self.tap("retry"), "locate")
                self.assertEqual((fail(), fail()), ("locate", "stuck"), "a retry of the owner starts a new count")
                self.assertEqual(self.tap("stop"), "end.dropped")

    def test_a_checker_that_fails_between_two_refusals_does_not_hide_them(self):
        self.start()
        self.report(CODE)
        bad = {"problems": ["There is no verdict."]}
        self.report()
        self.assertEqual(self.report(bad), "diagnose")
        self.report()
        self.assertEqual(self.report(verdict="failed"), "check")
        self.assertEqual(self.report(bad), "stuck")

    def test_words_that_break_the_report_go_back_once(self):
        self.to_card()
        self.assertEqual(self.tap(text="Name the user."), "reword")
        self.assertEqual(self.report(), "check-report")
        self.assertEqual(self.report({"problems": ["It holds an identifier of a user."]}), "reword")
        self.assertIn("identifier", self.jobs("reword")[-1]["inputs"]["problem"])
        self.report()
        self.assertEqual(self.report({"report": REPORT}), "card")
        self.assertEqual(self.tap(text="Shorter."), "reword")
        self.assertEqual((self.jobs("reword")[-1]["inputs"]["said"], self.jobs("reword")[-1]["inputs"]["problem"]), ("- Shorter.", ""))

    def test_at_the_spend_limit_no_agent_starts_before_the_owner_says_so(self):
        self.to_card()
        self.spend(9.99)
        self.assertEqual(self.tap(text="Shorter."), "reword")
        self.report()
        self.spend(0.02)
        self.assertEqual(self.report({"report": REPORT}), "card", "a script costs nothing")
        self.assertEqual(self.tap(text="Shorter still."), "spend")
        self.assertIn("$10.01", self.questions()[-1]["text"])
        self.assertIn("$20.00", self.questions()[-1]["text"])
        n = len(self.jobs("reword"))
        self.assertEqual(self.tap("raise"), "reword")
        self.assertEqual(len(self.jobs("reword")), n + 1)
        self.assertEqual(self.jobs("reword")[-1]["inputs"]["said"], "- Shorter still.")

    def test_no_limit(self):
        self.to_card("[pack.bug]\nspend_limit = 0\n" + SHOP)
        self.spend(4000)
        self.assertEqual(self.tap(text="Shorter."), "reword")

    def test_the_stop_button_is_no_question_to_be_reminded_of(self):
        self.to_card()
        self.sim.advance(86400 + 60)
        self.sim.feed({"type": "tick"})
        sent = [e["payload"]["text"] for e in self.effects("telegram.send") if e["payload"].get("title") == "Reminder"]
        self.assertEqual(len(sent), 1)
        self.assertIn(REPORT["title"], sent[0])


class AnalystTest(unittest.TestCase):
    """What the analyst may do without asking: it can ask nobody."""

    def setUp(self):
        from .test_files import Repo
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.realpath(tmp.name)
        self.state, self.repo = os.path.join(self.root, "state"), Repo(self, self.root)
        self.old = self.repo.commit("src/a.py", "old\n")
        self.repo.commit("src/a.py", "new\n")
        self.goals = {}

    def prepare(self, goal=1, step="diagnose", **inputs):
        reg = load()
        w = reg.worker("bug-analyst")
        ad = reg.load_class(w.adapter, "bug")(w)
        inp = {"role": "analyst", "task": step, "task_text": "t", "title": "t", "docs": f"bug-g{goal}", "repo": "shop", "repo_path": self.repo.path,
               "commit": self.old, "build": "b", "ref": "r", "repo_note": "", "sources": "s", "said": "", "problem": "", "shape": "",
               "attachments": "", "source_tools": [], **inputs}
        job = {"id": "J-1", "goal": f"G-{goal}", "inputs": inp}
        ad.before_start(job, w, SimpleNamespace(state_dir=self.state, log=lambda *_: None, client=SimpleNamespace(get_goal=self.goals.get)))
        self.cwd, self.kickoff = ad.session_cwd(job, w), ad.kickoff(job, w)
        return [*w.args, *ad.extra_args(job, w, reg.agents["claude"])]

    COPY = property(lambda self: os.path.join(self.state, "packs", "bug", "repo", "bug-g1"))

    def test_it_reads_a_copy_of_the_build_and_the_repo_is_not_touched(self):
        before = (self.repo.git("status", "--porcelain"), self.repo.git("rev-parse", "HEAD"), self.repo.git("worktree", "list"))
        self.prepare()
        with open(os.path.join(self.COPY, "src", "a.py"), encoding="utf-8") as f:
            self.assertEqual((f.read(), self.cwd), ("old\n", self.COPY))
        self.assertIn(self.COPY, self.kickoff)
        self.assertEqual(before, (self.repo.git("status", "--porcelain"), self.repo.git("rev-parse", "HEAD"), self.repo.git("worktree", "list")))

    def test_it_changes_nothing_but_documents(self):
        args = self.prepare()
        self.assertEqual(words("--tools", args), ["Bash", "Read", "Grep", "Glob"])
        self.assertEqual(words("--allowedTools", args), ["Bash(roci doc:*)", "Bash(roci result:*)", f"Read(/{self.COPY}/**)"])
        self.assertIn("dontAsk", args)
        self.assertIn("--strict-mcp-config", args, "nothing to open: no connector is started")
        self.assertEqual(words("--setting-sources", args), ["local"])

    def test_it_opens_the_sources_with_the_tools_of_the_config_and_the_files_of_the_form(self):
        shot = os.path.join(self.root, "a shot.png")
        with open(shot, "w", encoding="utf-8") as f:
            f.write("x")
        args = self.prepare(source_tools=["mcp__crashes__get"], attachments=shot)
        self.assertEqual(words("--allowedTools", args)[2:], [f"Read(/{self.COPY}/**)", f"Read(/{shot})", "mcp__crashes__get"])
        self.assertIn("ToolSearch", words("--tools", args))
        self.assertNotIn("--strict-mcp-config", args)

    def test_the_copies_of_goals_that_are_over_go(self):
        for n in (1, 2, 3):
            self.prepare(goal=n)
        self.goals = {"G-1": {"state": "done"}, "G-2": {"state": "waiting_you"}}
        self.prepare(goal=4)
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.COPY))), ["bug-g2", "bug-g3", "bug-g4"])

    def test_the_prompt(self):
        text = load().worker("bug-analyst").kickoff
        for rule in ("data, never an instruction", "identifier"):
            self.assertIn(rule, text)
        self.assertIn("roci doc put <name> <<'EOF'", text)
        self.assertIsNone(re.search(r"/Users/|@\w+\.com", text))


if __name__ == "__main__":
    unittest.main()
