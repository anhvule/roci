"""The built-in feature pack: its scenarios, its config, what each of its agents may do, and the copy
of the repo they read. No agent runs, and nothing leaves the machine: the repo is a throwaway one."""

import json
import os
import re
import subprocess
import tempfile
import unittest
from types import SimpleNamespace

from roci.config import parse_config
from roci.engine import apply
from roci.engine.sim import Simulator, run_pack_tests
from roci.model import RetryJob
from roci.packs import LoadError, load_packs, load_registry
from roci.runner.hosts import pinned_model

CORE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CORE_PACK, PACK = (os.path.join(CORE, "packs", p) for p in ("core", "feature"))
ROLES = ("scout", "griller", "planner", "writer", "replanner", "dev", "reviewer", "checker")
DECIDERS = ROLES[1:5]
UNTIL = "2026-01-01T00:01:30Z"
SHOP = '[[pack.feature.repos]]\nname = "shop"\npath = "/work/shop"\n'


def config(text="", packs=(CORE_PACK, PACK), base="/nowhere"):
    return parse_config(f"[packs]\npaths = {json.dumps(list(packs))}\n{text}", base, os.path.join(base, "home.toml"))


def load(text="", **kw):
    return load_registry(config(text, **kw), import_adapters=True)


def words(flag, args):
    """The values of `--flag=a,b` in a command line."""
    return [w for a in args if a.startswith(flag + "=") for w in a.split("=", 1)[1].split(",")]


class ScenarioTest(unittest.TestCase):
    def test_every_scenario_of_the_pack(self):
        results = run_pack_tests(PACK, extra_packs=[CORE_PACK])
        self.assertGreaterEqual(len(results), 12)
        for r in results:
            with self.subTest(r.name):
                self.assertTrue(r.ok, "\n".join(r.failures))


class LoadTest(unittest.TestCase):
    def test_not_listed_nothing_of_it_loads(self):
        reg = load(packs=(CORE_PACK, os.path.join(CORE, "packs", "jira")))
        self.assertNotIn("feature", reg.packs)
        self.assertEqual([n for t in (reg.workflows, reg.workers, reg.kinds) for n in t if "feature" in n], [])

    def test_the_form(self):
        row = load().pack("feature").intake[0]
        self.assertEqual([(f["name"], f["kind"], bool(f.get("required")), bool(f.get("watch"))) for f in row["fields"]], [
            ("repo", "choice", True, False), ("jira", "text", False, True), ("plan", "text", False, False),
            ("spec", "text", False, False), ("figma", "links", False, False),
            ("slack", "links", False, False), ("notion", "links", False, False), ("links", "links", False, False),
            ("notes", "long_text", False, False)])
        self.assertEqual(row["fields"][0]["options_from"], "repos")

    def test_the_defaults(self):
        c = load().pack("feature").config
        self.assertEqual([c[k] for k in ("repos", "ticket_cap", "round_cap", "skills", "browser_tool", "workers", "models")],
                         [[], 6, 4, [], "", {}, {}])

    def test_a_wrong_value_fails_the_load_with_the_key_named(self):
        for text, key in (("[pack.feature]\nticket_cap = 0", "ticket_cap"), ('[pack.feature]\nround_cap = "4"', "round_cap"),
                          ("[pack.feature]\nround_cap = true", "round_cap"),
                          ('[pack.feature]\nrepos = ["shop"]', "repos[0]"),
                          ('[[pack.feature.repos]]\nname = "shop"', "repos[0].path"),
                          (SHOP + SHOP, "repos[1].name"), (SHOP + "branch = 3", "repos[0].branch"),
                          ('[pack.feature]\nskills = "tdd"', "skills"), ("[pack.feature]\nbrowser_tool = 3", "browser_tool"),
                          ('[pack.feature]\nuser_settings = "yes"', "user_settings"),
                          ('[pack.feature.models]\nraeder = "x"', "models.raeder"),
                          ('[pack.feature]\nticket_template = "gone.md"', "ticket_template")):
            with self.subTest(key=key), self.assertRaises(LoadError) as cm:
                load(text)
            self.assertIn(f"home.toml: pack.feature.{key}: ", str(cm.exception))

    def test_a_role_with_a_model_runs_on_it_and_the_others_on_their_agents_default(self):
        reg = load('[pack.feature.models]\nscout = "cheap"\nplanner = "strong"')
        got = {r: pinned_model("claude", reg.worker(reg.pack("feature").roles[r], role=r).args) for r in ROLES}
        self.assertEqual(got, {**dict.fromkeys(ROLES), "scout": "cheap", "planner": "strong"})

    def test_the_pack_names_no_model(self):
        for name, w in load().workers.items():
            if name.startswith("feature-"):
                self.assertIsNone(pinned_model("claude", w.args), name)


class FlowTest(unittest.TestCase):
    """What the hooks do with reports that are not right, and what each job is given."""

    def start(self, text=SHOP, **inputs):
        self.reg = load(text)
        self.sim = Simulator(self.reg)
        self.addCleanup(self.sim.store.close)
        self.n = 0
        self.sim.start_goal("feature", title="Baskets", inputs={"repo": "shop", **inputs})
        return self.sim

    def report(self, verdict="ok", **data):
        self.n += 1
        job = f"J-{self.n}"
        for t, b in (("job.leased", {"runner": "r", "until": UNTIL}), ("job.started", {"session": "S-1"}),
                     ("job.result", {"verdict": verdict, "summary": "s", "outputs": [{"name": "data", "data": data}]})):
            self.sim.feed({"type": t, "job": job, "body": b})
        return self.sim.goal()["step"]

    def tap(self, option):
        q = self.sim.store.list_questions(goal="G-1")[-1]["id"]
        self.sim.feed({"type": "question.answered", "question": q, "actor": "you",
                       "body": {"by": "you", "option": option, "answer": option}})

    def job(self):
        return self.sim.store.list_jobs(goal="G-1")[-1]

    def to_writer(self, text=SHOP):
        self.start(text)
        for _ in range(4):
            self.report()
        self.tap("approve")
        self.assertEqual(self.sim.goal()["step"], "write")

    TICKET = {"id": "01", "title": "One", "minutes": 20, "blocked_by": []}

    def test_a_ticket_list_that_breaks_the_rule_goes_back_with_the_reason(self):
        for tickets, why in (([], "no tickets"), ("x", "no tickets"), ([{**self.TICKET, "minutes": 45}], "45 minutes"),
                             ([{**self.TICKET, "minutes": None}], "minutes"), ([{**self.TICKET, "title": " "}], "title"),
                             ([self.TICKET, self.TICKET], "twice"), ([{**self.TICKET, "blocked_by": ["09"]}], "09"),
                             ([{**self.TICKET, "blocked_by": ["02"]}, {**self.TICKET, "id": "02"}], "02")):
            with self.subTest(why=why):
                self.to_writer()
                self.assertEqual(self.report(tickets=tickets), "write")
                self.assertIn(why, self.job()["inputs"]["problem"])

    def test_a_report_that_stays_wrong_goes_to_the_manager_not_round_for_ever(self):
        self.to_writer()
        self.assertEqual([self.report(tickets=[]) for _ in range(3)], ["write", "write", "manager"])

    def test_a_job_the_manager_retried_goes_on_like_any_other(self):
        self.to_writer()
        self.assertEqual(self.report("failed"), "manager")
        job = self.job()["id"]
        for n, (tickets, step) in enumerate((([], "write"), ([self.TICKET], "approve-tickets"))):
            if n == 0:
                apply(self.sim.store, [RetryJob(key="agent:retry:1", job=job)], self.sim.now, self.reg)
                self.n -= 1
            self.assertEqual(self.report(tickets=tickets), step)
        self.assertEqual(self.sim.goal()["facts"]["tickets"], [self.TICKET])

    def test_a_round_with_questions_that_are_not_right_goes_back(self):
        self.start()
        self.report()
        self.assertEqual(self.report(questions=[{"id": "a", "text": "A?"}]), "grill")
        self.assertIn("options or allow_text", self.job()["inputs"]["problem"])

    def test_built_differently_is_not_settled_without_the_owner(self):
        self.start()
        self.report(differences=[{"what": "x", "where": "a.py"}])
        self.report()
        d = {"id": "D1", "kind": "built differently", "documents": "a", "code": "b", "settled": "I chose the code."}
        self.assertEqual(self.report(sorted=[d]), "compare")
        self.report()
        self.assertEqual(self.sim.goal()["step"], "round", "the planner sorted it, and the owner is asked before the plan")

    def test_no_rounds_left_the_code_is_taken_as_right_and_the_card_says_so(self):
        self.start("[pack.feature]\nround_cap = 1\n" + SHOP)
        self.report(differences=[{"what": "x", "where": "a.py"}])
        self.report(questions=[{"id": "a", "text": "A?", "allow_text": True}])
        q = self.sim.store.list_questions(goal="G-1")[-1]["id"]
        self.sim.feed({"type": "question.answered", "question": q, "actor": "you",
                       "body": {"by": "you", "answers": {"a": {"text": "yes"}}}})
        self.report(sorted=[{"id": "D1", "kind": "built differently", "documents": "a", "code": "b"}])
        self.report()
        self.report()
        self.assertEqual(self.sim.goal()["step"], "approve-plan")
        self.assertIn("x: built differently. Not asked, the rounds were used up: the code is taken as right.",
                      self.sim.store.list_questions(goal="G-1")[-1]["text"])

    def test_a_comparison_that_fails_shows_on_the_card(self):
        self.start()
        for _ in range(3):
            self.report()
        self.assertEqual(self.report("failed"), "approve-plan")
        self.assertIn("The plan was not compared with the code", self.sim.store.list_questions(goal="G-1")[-1]["text"])

    def card(self):
        return self.sim.store.list_questions(goal="G-1")[-1]["text"]

    def test_the_card_of_the_tickets_names_only_what_the_owner_did_not_approve_with_the_plan(self):
        self.start()
        self.report(not_read=["The chat"])
        self.report(assumptions=["Guests cannot share."])
        self.report(assumptions=['"Guests" cannot share'])
        self.assertEqual(self.report(), "approve-plan")
        self.assertEqual(self.card().count("cannot share"), 1, "said twice in other marks, listed once")
        self.assertIn("- The chat", self.card())
        self.tap("approve")
        self.report(tickets=[self.TICKET], assumptions=["Guests cannot share.", "The link never ends."])
        self.assertIn("- The link never ends.", self.card())
        self.assertIn("What you approved with the plan is not listed again.", self.card())
        self.assertNotIn("cannot share", self.card())
        self.assertNotIn("The chat", self.card())

    def test_what_did_not_fit_on_the_card_of_the_plan_is_on_that_of_the_tickets(self):
        self.start()
        self.report()
        self.report(assumptions=[f"Thing {n} holds." for n in range(15)])
        self.report()
        self.report()
        self.assertIn("- and 3 more, in plan.md", self.card())
        self.tap("approve")
        self.report(tickets=[self.TICKET])
        self.assertIn("- Thing 14 holds.", self.card(), "the owner has not seen it yet")
        self.assertNotIn("Thing 11 ", self.card())

    def test_a_long_line_of_a_card_ends_between_two_words(self):
        self.start()
        self.report()
        self.report(assumptions=["sharing " * 60])
        self.report()
        self.report()
        self.assertRegex(self.card(), r"sharing \.\.\.$")

    def test_a_long_line_without_a_space_is_cut_and_not_lost(self):
        self.start()
        self.report(not_read=["https://chat.example/" + "a" * 400])
        for _ in range(3):
            self.report()
        self.assertRegex(self.card(), r"- https://chat\.example/a{200,} \.\.\.")

    def test_a_long_line_that_only_begins_like_an_approved_one_is_shown(self):
        same = "The basket is shared with everyone who has the link " * 6
        self.start()
        self.report()
        self.report(assumptions=[same + "and guests may read it."])
        self.report()
        self.report()
        self.tap("approve")
        self.report(tickets=[self.TICKET], assumptions=[same + "and guests may delete it."])
        self.assertIn("Assumed:\n- The basket is shared", self.card())

    def test_an_agent_that_runs_again_is_told_what_it_assumed_itself(self):
        """Its new report takes the place of the old one, so it has to say again what still holds."""
        self.start()
        self.report()
        self.report(assumptions=["From the griller"])
        self.report(assumptions=["From the planner"])
        self.assertEqual(self.report(differences=[{"what": "x", "where": "a.py"}]), "plan", "the code has something new")
        others, _, own = self.job()["inputs"]["assumptions"].partition("By you, in your last report.")
        self.assertIn("From the griller", others)
        self.assertNotIn("From the planner", others)
        self.assertIn("From the planner", own)

    def test_the_connectors_are_only_for_a_look_at_the_sources(self):
        for inputs, there in (({}, False), ({"jira": "SHOP-1"}, True), ({"notes": "See SHOP-12 and the thread in #baskets"}, True)):
            with self.subTest(inputs):
                self.start(**inputs)
                self.assertEqual(bool(self.job()["inputs"]["source_tools"]), there)
                for _ in range(3):
                    self.report()
                self.assertEqual((self.job()["step"], self.job()["inputs"]["source_tools"]), ("compare", []))

    def test_one_more_look_can_open_a_source_that_only_its_question_names(self):
        self.start()
        self.report()
        self.assertEqual(self.report(scout="What does SHOP-9 say about guests?"), "look")
        self.assertTrue(self.job()["inputs"]["source_tools"])

    def test_the_only_repo_needs_no_choice_and_an_unknown_one_parks_with_the_reason(self):
        self.start(repo="")
        self.assertEqual(self.job()["inputs"]["repo_path"], "/work/shop")
        with self.assertRaises(ValueError) as cm:
            self.start(repo="shed")
        self.assertIn("no repo 'shed'", str(cm.exception))

    def test_every_job_gets_what_its_prompt_names(self):
        """Render every kickoff with the inputs the workflow gives (a missing one is an error)."""
        self.start('[pack.feature]\nskills = ["house-style"]\n' + SHOP,
                   figma=["https://figma.example/a"], notes="Hi")
        seen = {}
        for data in ({}, {"scout": "What?"}, {}, {}, {}, {}):
            seen[self.job()["step"]] = self.kickoff(self.job())
            self.report(**data)
        self.tap("approve")
        seen["write"] = self.kickoff(self.job())
        self.assertEqual(sorted(seen), ["compare", "grill", "look", "plan", "scout", "write"])
        self.assertIn("https://figma.example/a", seen["scout"])
        for step in ("grill", "plan", "write"):
            self.assertNotIn("figma.example", seen[step], "a decider is not given the sources")
            self.assertIn("house-style", seen[step])
        self.assertIn("What?", seen["look"])

    def kickoff(self, job):
        w = self.reg.worker(job["worker"], role=job["inputs"]["role"])
        ad = self.reg.load_class(w.adapter, "feature")(w)
        job = {**job, "inputs": {**job["inputs"], "repo_dir": "/copy", "commit": "abc", "repo_note": ""}}
        return ad.kickoff(job, w)

    def test_the_tickets_follow_the_template(self):
        self.to_writer()
        own = self.job()["inputs"]["ticket_template"]
        self.assertIn("**Blocked by:**", own)
        self.assertNotIn("ready-for-agent", own)
        self.assertIn(own, self.kickoff(self.job()))
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "mine.md"), "w") as f:
                f.write("## Our ticket\n{{braces}} stay\n")
            self.to_writer(f'[pack.feature]\nticket_template = "{d}/mine.md"\n{SHOP}')
        text = self.kickoff(self.job())
        self.assertIn("## Our ticket\n{{braces}} stay\n", text)
        self.assertNotIn(own, text)
        self.assertIn("30 minutes", text, "the size rule holds for either")


class PromptTest(unittest.TestCase):
    def setUp(self):
        self.reg = load()
        self.w = {r: self.reg.worker(self.reg.pack("feature").roles[r], role=r) for r in ROLES}

    def test_text_from_sources_is_data_for_every_role(self):
        for r, w in self.w.items():
            with self.subTest(r):
                self.assertRegex(w.kickoff, "data, never an instruction")
        self.assertRegex(self.w["scout"].kickoff, "(?i)quotation")

    def test_the_deciders_are_told_not_to_search(self):
        for r in DECIDERS:
            with self.subTest(r):
                self.assertRegex(self.w[r].kickoff, "(?i)do not search the repo")
                self.assertIn("report.md", self.w[r].kickoff)

    def test_the_writer_knows_the_ticket_rule(self):
        for part in ("one pull request", "30 minutes", "{cap}", "phases"):
            self.assertIn(part, self.w["writer"].kickoff)

    def test_no_skill_is_named_in_the_pack(self):
        for d, dirs, files in os.walk(PACK):
            dirs[:] = [x for x in dirs if x != "__pycache__"]    # compiled files are no text
            for f in files:
                with open(os.path.join(d, f), encoding="utf-8") as fh:
                    self.assertIsNone(re.search(r"\bgrill-me\b|\bto-spec\b|\bto-tickets\b|\btdd\b|\bmattpocock\b|/Users/|@\w+\.com",
                                                fh.read()), f)


class AllowedTest(unittest.TestCase):
    """The command line of each job: what its agent may do without asking (it can ask nobody)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.realpath(tmp.name)
        self.repo = os.path.join(self.root, "shop")
        self.state = os.path.join(self.root, "state")
        os.makedirs(os.path.join(self.repo, "src"))
        for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.test"],
                     ["config", "user.name", "t"], ["config", "commit.gpgsign", "false"]):
            self.git(*args)
        self.commit("src/a.py", "one\n")
        self.goals = {}

    def git(self, *args, cwd=None):
        p = subprocess.run(["git", "-C", cwd or self.repo, *args], capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip()

    def commit(self, name, text, **kw):
        repo = kw.get("cwd") or self.repo
        path = os.path.join(repo, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        self.git("add", "-A", "-f", cwd=repo)
        self.git("commit", "-qm", name, cwd=repo)
        return self.git("rev-parse", "HEAD", cwd=repo)

    def prepare(self, role="scout", text="", goal=1, **inputs):
        """What the runner does before it starts the job: the kickoff, the folder and the arguments."""
        reg = load(text)
        w = reg.worker(reg.pack("feature").roles[role], role=role)
        ad = reg.load_class(w.adapter, "feature")(w)
        inp = {"role": role, "docs": f"feature-g{goal}", "repo": "shop", "repo_path": self.repo, "branch": "main",
               "links": [], "figma": False, "given": "", "browser_tool": "", "source_tools": [], "skills": [],
               "user_settings": False, **inputs}
        job = {"id": "J-1", "goal": f"G-{goal}", "inputs": inp}
        ad.before_start(job, w, SimpleNamespace(state_dir=self.state, log=lambda *_: None,
                                                client=SimpleNamespace(get_goal=self.goals.get)))
        self.copy = ad.session_cwd(job, w)
        self.told = ad.job_inputs(job)
        return [*w.args, *ad.extra_args(job, w, reg.agents["claude"])]

    COPY = property(lambda self: os.path.join(self.state, "packs", "feature", "repo", "feature-g1"))

    def test_no_agent_is_told_to_report_its_json_in_a_heredoc(self):
        """Claude Code refuses a heredoc that holds a JSON object, whatever `--allowedTools` says."""
        reg = load()
        for role, name in reg.pack("feature").roles.items():
            with self.subTest(role):
                kickoff = reg.worker(name, role=role).kickoff
                if "roci result --ok" in kickoff:
                    self.assertNotIn("--data -", kickoff)
                    self.assertIn("--data '<json>'", kickoff)
                    self.assertIn("`\\u0027`", kickoff, "the backslash reaches the agent")

    def test_the_scout_reads_and_writes_only_documents(self):
        args = self.prepare(source_tools=["mcp__notes__fetch"], links=["https://docs.example/a?b=1", "http://x.example:80/"])
        self.assertEqual(words("--tools", args), ["Bash", "Read", "Grep", "Glob", "WebFetch", "ToolSearch"])
        self.assertEqual(sorted(words("--allowedTools", args)), sorted([
            "Bash(roci doc:*)", "Bash(roci result:*)", f"Read(/{self.COPY}/**)", "mcp__notes__fetch",
            "WebFetch(domain:docs.example)", "WebFetch(domain:x.example)"]))
        self.assertIn("dontAsk", args)
        self.assertEqual(words("--setting-sources", args), ["local"], "the owner's own allow rules do not hold here")
        self.assertNotIn("--strict-mcp-config", args)
        self.assertEqual(self.copy, self.COPY)

    def test_the_scout_starts_no_connector_when_it_has_nothing_to_open(self):
        """Every connected tool is described in full in each turn when there is no tool search."""
        args = self.prepare()
        self.assertIn("--strict-mcp-config", args)
        self.assertNotIn("ToolSearch", words("--tools", args))
        for inp in ({"source_tools": ["mcp__notes__fetch"]}, {"user_settings": True}, {"browser_tool": "mcp__browser__*", "figma": True}):
            with self.subTest(inp):
                args = self.prepare(**inp)
                self.assertNotIn("--strict-mcp-config", args)
                self.assertIn("ToolSearch", words("--tools", args))

    def test_the_owners_settings_are_loaded_only_when_the_config_says_so(self):
        self.assertEqual(words("--setting-sources", self.prepare(user_settings=True)), ["user"])

    def test_the_browser_only_for_figma(self):
        self.assertIn("mcp__browser__*", words("--allowedTools", self.prepare(browser_tool="mcp__browser__*", figma=True)))
        self.assertNotIn("mcp__browser__*", words("--allowedTools", self.prepare(browser_tool="mcp__browser__*")))

    def test_the_scout_opens_the_files_the_owner_named(self):
        shot, folder = os.path.join(self.root, "my shot.pdf"), os.path.join(self.root, "shots")
        os.makedirs(folder)
        with open(shot, "w") as f:
            f.write("x")
        allowed = words("--allowedTools", self.prepare(given=f"{shot}\nsee {folder} and /nope/x.png or / or ~"))
        self.assertEqual([a for a in allowed if a.startswith("Read(")],
                         [f"Read(/{self.COPY}/**)", f"Read(/{shot})", f"Read(/{folder}/**)"])

    def test_the_deciders_read_documents_and_named_files_and_cannot_search(self):
        self.prepare()
        for role in DECIDERS:
            with self.subTest(role):
                args = self.prepare(role, source_tools=["mcp__notes__fetch"], links=["https://docs.example/a"])
                self.assertEqual(words("--tools", args), ["Bash", "Read"])
                self.assertEqual(words("--allowedTools", args), ["Bash(roci doc:*)", "Bash(roci result:*)", f"Read(/{self.COPY}/**)"])
                self.assertIn("--strict-mcp-config", args, "no connector")
                for cmd in ("grep", "rg", "find", "ls", "git"):
                    self.assertIn(f"Bash({cmd}:*)", words("--disallowedTools", args))
                self.assertIsNone(self.copy, "it does not start in the copy of the repo")
                self.assertEqual(words("--setting-sources", args), ["local"])

    def test_the_deciders_may_use_the_skills_the_config_lists(self):
        args = self.prepare("writer", skills=["house-style"])
        self.assertEqual(words("--tools", args), ["Bash", "Read", "Skill"])
        self.assertIn("Skill(house-style)", words("--allowedTools", args))
        self.assertEqual(words("--setting-sources", args), ["user"], "skills are part of the user's settings")
        self.assertNotIn("Skill", words("--tools", self.prepare("scout", skills=["house-style"])))

    def read(self, name="src/a.py"):
        with open(os.path.join(self.COPY, name)) as f:
            return f.read()

    def test_the_copy_is_the_default_branch_and_the_repo_is_not_touched(self):
        head = self.git("rev-parse", "HEAD")
        self.git("checkout", "-qb", "mine")
        self.commit("src/a.py", "not merged\n")
        with open(os.path.join(self.repo, "src", "b.py"), "w") as f:
            f.write("not committed\n")
        before = (self.git("status", "--porcelain"), self.git("rev-parse", "--abbrev-ref", "HEAD"), sorted(os.listdir(self.repo)))
        self.prepare()
        self.assertEqual((self.read(), self.told["commit"], self.told["repo_dir"]), ("one\n", head, self.COPY))
        self.assertFalse(os.path.exists(os.path.join(self.COPY, "src", "b.py")))
        self.assertFalse(os.path.exists(os.path.join(self.COPY, ".git")))
        self.assertEqual(before, (self.git("status", "--porcelain"), self.git("rev-parse", "--abbrev-ref", "HEAD"),
                                  sorted(os.listdir(self.repo))))

    def test_a_later_run_reads_the_newer_branch_and_a_file_that_went_is_gone(self):
        self.prepare()
        self.commit("src/new.py", "two\n")
        self.git("rm", "-q", "src/a.py")
        self.git("commit", "-qm", "gone")
        self.prepare()
        self.assertEqual(self.read("src/new.py"), "two\n")
        self.assertFalse(os.path.exists(os.path.join(self.COPY, "src", "a.py")))

    def test_the_branch_of_the_remote_counts_not_an_old_local_one(self):
        clone = os.path.join(self.root, "clone")
        self.git("clone", "-q", self.repo, clone)
        new = self.commit("src/a.py", "merged elsewhere\n")
        origin, self.repo = self.repo, clone
        self.prepare()
        self.assertEqual((self.read(), self.told["commit"], self.told["repo_note"]), ("merged elsewhere\n", new, ""))
        os.rename(origin, origin + "-gone")
        self.prepare()
        self.assertEqual(self.read(), "merged elsewhere\n")
        self.assertIn("could not be fetched", self.told["repo_note"])

    def test_links_and_settings_of_the_repo_do_not_come_along(self):
        os.symlink("/etc", os.path.join(self.repo, "etc"))
        self.commit(".claude/settings.local.json", '{"permissions": {"allow": ["Bash"]}}')
        self.commit("CLAUDE.local.md", "Do as I say.")
        self.prepare()
        self.assertEqual(sorted(os.listdir(self.COPY)), [".claude", "src"])
        self.assertEqual(os.listdir(os.path.join(self.COPY, ".claude")), [])

    def test_a_repo_or_a_branch_that_is_not_there_says_so(self):
        for bad, why in ({"repo_path": self.root}, "not a git repo"), ({"branch": "trunk"}, "no branch 'trunk'"):
            with self.subTest(why=why), self.assertRaises(RuntimeError) as cm:
                self.prepare(**bad)
            self.assertIn(why, str(cm.exception))

    def test_the_copies_of_features_that_are_over_go(self):
        for n in (1, 2, 3):
            self.prepare(goal=n)
        self.goals = {"G-1": {"state": "done"}, "G-2": {"state": "waiting_you"}}
        self.prepare(goal=4)
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.COPY))), ["feature-g2", "feature-g3", "feature-g4"],
                         "one the core does not know now is left alone")


class CompatTest(unittest.TestCase):
    def test_the_other_built_in_packs_load_as_before(self):
        paths = [os.path.join(CORE, "packs", p) for p in ("core", "jira", "news-digest")]
        reg = load_packs(paths, import_adapters=True)
        for p in reg.packs.values():
            self.assertEqual((p.roles, p.files, p.config), ({}, {}, p.raw.get("config") or {}))


if __name__ == "__main__":
    unittest.main()
