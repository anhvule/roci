"""The bug pack from the form to the tap, on a rehearsal instance: the real core, runner, CLI, document store and script,
with `bug_agent.py` in place of the agent and a throwaway git repo. The tracker's effect is a dry run. Once for one bug,
once for a tester's list of three, once for one bug with an investigator (the stand-in kind of `tests/fixtures`), and once
for one bug with the reviewer switched on."""

import json
import os
import shutil
import subprocess

from ._home import REHEARSAL, Home, RehearsalCase

STAND_IN = os.path.join(os.path.dirname(REHEARSAL), "fixtures", "pack_investigator")


class BugHome(Home):
    COMMITS = (("sum of all\n", "v4.2.0"), ("sum without refunds\n", None))

    def _build(self):
        self.repo = os.path.join(self.root, "shop")
        os.makedirs(self.repo)
        self.git("init", "-q", "-b", "main")
        for text, tag in self.COMMITS:
            with open(os.path.join(self.repo, "cart.txt"), "w", encoding="utf-8") as f:
                f.write(text)
            self.git("add", "-A")
            self.git("-c", "user.name=t", "-c", "user.email=t@example.test", "-c", "commit.gpgsign=false", "commit", "-qm", "x")
            if tag:
                self.git("tag", tag)
        super()._build()
        workers = os.path.join(self.core, "packs", "bug", "workers")
        for name in os.listdir(workers):        # they are live now; a copy from before 2026-12-31 has `live = false`
            with open(os.path.join(workers, name), encoding="utf-8") as f:
                text = f.read()
            with open(os.path.join(workers, name), "w", encoding="utf-8") as f:
                f.write(text.replace("live = false", "live = true"))
        shutil.copy(os.path.join(REHEARSAL, "bug_agent.py"), os.path.join(self.root, "rehearsal"))
        self._wrapper("claude", os.path.join(self.root, "rehearsal", "bug_agent.py"))

    def git(self, *args):
        p = subprocess.run(["git", "-C", self.repo, *args], capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if p.returncode != 0:
            raise AssertionError(p.stderr)
        return p.stdout

    def config_text(self):
        return (super().config_text()
                .replace('"../core/packs/core",', '"../core/packs/core", "../core/packs/bug", "../core/packs/jira",')
                .replace('agents_off = ["claude", "codex", "agy"]', 'agents_off = ["codex", "agy"]')
                .replace('["tmux", "hc"]', '["tmux", "hc", "headless"]')
                + '\n[pack.bug.tracker]\nproject = "ABC"\ntype = "Bug"\n'
                + f'\n[[pack.bug.repos]]\nname = "shop"\npath = {json.dumps(self.repo)}\ntag = "v{{release}}"\n')

    def ask(self, goal, step, visit=1):
        return self.wait_event("question.asked", lambda e: e["key"] == f"{goal}:{step}:ask:{visit}", timeout=60)

    def answer(self, q, **body):
        self.client.post(f"/v1/questions/{q['question']}/answer", {"via": "board", **body})


class BugTest(RehearsalCase):
    def test_from_the_form_to_the_tap(self):
        home = BugHome(self)
        home.start()
        with home.explained():
            form = next(i for p in home.client.get("/v1/workflows")["packs"] for i in p["intake"] if i["kind"] == "bug-investigation")
            blank = {f["name"]: "" for f in form["fields"]}
            before = (home.git("rev-parse", "HEAD"), home.git("for-each-ref"), home.git("worktree", "list"))
            goal = home.client.post("/v1/goals", {"kind": "bug-investigation", "title": "Refunds", "via": "board", "inputs": {
                **blank, "repo": "shop", "release": "4.2.0", "description": "The total is wrong after a refund."}})["goal"]

            q = home.ask(goal, "agree")
            self.assertIn('The file says "sum of all". [cart.txt:1]', q["body"]["text"], "the code of the release, not of today")
            home.answer(q, option="agree")
            q = home.ask(goal, "card")
            self.assertIn("not verified", q["body"]["text"])
            home.answer(q, text="The total is wrong after a refund")
            q = home.ask(goal, "card", 2)
            home.answer(q, option="create")
            e = home.wait_event("effect.requested", lambda e: e["goal"] == goal and e["body"]["kind"] == "jira.create", timeout=60)
            row = e["body"]["payload"]["tickets"][0]
            self.assertEqual((e["body"]["policy"], row["title"], row["project"], row["type"]), ("tap", "The total is wrong after a refund", "ABC", "Bug"))
            docs = os.path.join(home.state, "packs", "bug", "store")
            self.assertEqual([os.path.relpath(p, docs).partition(os.sep)[2] for p in row["attachments"]], [os.path.join("evidence", "description.md")])
            self.assertTrue(all(os.path.isfile(p) for p in row["attachments"]), "the tracker's effect takes only files that are there")
            home.client.post(f"/v1/effects/{e['body']['effect']}/approve", {"via": "board"})
            home.wait_event("goal.state", lambda e: e["goal"] == goal and e["body"]["state"] == "done", timeout=60)

            d = home.client.get(f"/v1/goals/{goal}")
            jobs = sorted(d["jobs"], key=lambda j: int(j["id"][2:]))
            self.assertEqual([j["step"] for j in jobs], ["locate", "diagnose", "check", "diagnose", "check", "reword", "check-report"])
            self.assertEqual({f["name"] for f in d["files"] if f["source"] == "store"}, {"diagnosis.md", "report.md", "evidence/description.md"})
            self.assertIn("[effects] live", d["goal"]["facts"]["progress"])
            with open(os.path.join(home.root, "user", "jobs", jobs[3]["id"] + ".json"), encoding="utf-8") as f:
                told = json.load(f)
            self.assertIn("There is no verdict", told["prompt"])
            self.assertEqual(told["cwd"], os.path.join(home.state, "packs", "bug", "repo", d["files"][0]["namespace"]))
            self.assertEqual([e for e in home.events(goal=goal) if e["body"].get("_rejected")], [])
            self.assertEqual(before, (home.git("rev-parse", "HEAD"), home.git("for-each-ref"), home.git("worktree", "list")))
        self.assertEqual(home.git("status", "--porcelain"), "")
        self.assertEqual(sorted(os.listdir(home.repo)), [".git", "cart.txt"], "nothing was written in the repo")


class InvestigatorHome(BugHome):
    """A home with an investigator: the stand-in kind, whose goal stores the `result.json` its inputs hold."""

    COMMITS = (("sum\n", "v4.1.0"), *BugHome.COMMITS)

    def _build(self):
        super()._build()
        pack = os.path.join(self.root, "packs", "stand-in")
        shutil.copytree(STAND_IN, pack)
        worker = os.path.join(pack, "workers", "stand-in.toml")
        with open(worker, encoding="utf-8") as f:
            text = f.read()
        with open(worker, "w", encoding="utf-8") as f:
            f.write(text.replace("live = false", "live = true"))

    def config_text(self):
        return (super().config_text().replace('"../core/packs/core",', '"../core/packs/core", "../packs/stand-in",')
                + '\n[pack.bug.investigator]\nkind = "stand-in-investigator"\n'
                + '\n[pack.bug.investigator.inputs]\nref = "{tag}"\ncontrol = "{good_tag}"\ngood = "{good_release}"\ndiagnosis = "{diagnosis}"\n'
                + 'observation = "{observation}"\nbug = "{goal}"\nas = "document"\n'
                + 'says = { verdict = "fix", reproduction = "proven", control = "passed", suspect = "abc1234", tried = ["A refund of one item."], '
                + 'notes = "It fails each time." }\n')


class BugInvestigatorTest(RehearsalCase):
    def test_with_an_investigator_from_the_form_to_the_tap(self):
        home = InvestigatorHome(self)
        home.start()
        with home.explained():
            form = next(i for p in home.client.get("/v1/workflows")["packs"] for i in p["intake"] if i["kind"] == "bug-investigation")
            goal = home.client.post("/v1/goals", {"kind": "bug-investigation", "title": "Refunds", "via": "board", "inputs": {
                **{f["name"]: "" for f in form["fields"]}, "repo": "shop", "release": "4.2.0", "description": "The total is wrong after a refund."}})["goal"]

            q = home.ask(goal, "agree")
            self.assertIn("An investigator then reproduces it on 4.2.0", q["body"]["text"])
            self.assertIn("with a control run on 4.1.0 (the tag before)", q["body"]["text"])
            home.answer(q, option="agree")
            q = home.ask(goal, "card", 2)                # the first visit went on to the investigator, before anything was asked
            text = q["body"]["text"]
            self.assertIn("Reproduction: proven on 4.2.0", text)
            self.assertIn("Control run: passed on 4.1.0 (the tag before).", text)
            self.assertIn("Suspect change: abc1234.", text)
            self.assertIn("What was tried:\n- A refund of one item.", text)
            self.assertNotIn("not verified", text.lower())
            home.answer(q, option="create")
            e = home.wait_event("effect.requested", lambda e: e["goal"] == goal and e["body"]["kind"] == "jira.create", timeout=60)
            told = e["body"]["payload"]["tickets"][0]["description"]
            self.assertIn("**Reproduction:** proven: a check that captures the bug failed on 4.2.0", told)
            self.assertIn("**Control run:** passed on 4.1.0 (tag v4.1.0): the bug is not there", told)
            self.assertIn("**Suspect change:** abc1234", told)
            self.assertNotIn("not verified", told.lower())
            home.client.post(f"/v1/effects/{e['body']['effect']}/approve", {"via": "board"})
            home.wait_event("goal.state", lambda e: e["goal"] == goal and e["body"]["state"] == "done", timeout=60)

            d = home.client.get(f"/v1/goals/{goal}")
            self.assertEqual([j["step"] for j in sorted(d["jobs"], key=lambda j: int(j["id"][2:]))], ["locate", "diagnose", "check", "diagnose", "check", "result"],
                             "the fake agent's first diagnosis is refused, as in the test above; the investigator's goal has its own job")
            self.assertEqual({f["name"] for f in d["files"] if f["source"] == "store"},
                             {"diagnosis.md", "report.md", "result.json", "evidence/description.md"})
            self.assertEqual([(c["kind"], c["state"]) for c in d["children"]], [("stand-in-investigator", "done")])
            given = home.client.get(f"/v1/goals/{d['children'][0]['id']}")["goal"]["inputs"]
            docs = os.path.join(home.state, "packs", "bug", "store", d["files"][0]["namespace"])
            self.assertEqual({k: given[k] for k in ("ref", "control", "good", "diagnosis", "bug")},
                             {"ref": "v4.2.0", "control": "v4.1.0", "good": "4.1.0", "diagnosis": os.path.join(docs, "diagnosis.md"), "bug": goal})
            with open(os.path.join(docs, "result.json"), encoding="utf-8") as f:
                self.assertEqual(json.load(f), {**given["says"], "evidence": []})
            self.assertEqual(d["goal"]["facts"]["result"], {**given["says"], "evidence": []})
            self.assertEqual([e for e in home.events(goal=goal) if e["body"].get("_rejected")], [])
        self.assertEqual(home.git("status", "--porcelain"), "")


class ReviewerHome(BugHome):
    """A home that switched the reviewer on."""

    def config_text(self):
        return super().config_text() + "\n[pack.bug]\nreviewer = true\n"


class BugReviewerTest(RehearsalCase):
    def test_with_a_reviewer_the_card_has_what_it_found(self):
        home = ReviewerHome(self)
        home.start()
        with home.explained():
            form = next(i for p in home.client.get("/v1/workflows")["packs"] for i in p["intake"] if i["kind"] == "bug-investigation")
            goal = home.client.post("/v1/goals", {"kind": "bug-investigation", "title": "Refunds", "via": "board", "inputs": {
                **{f["name"]: "" for f in form["fields"]}, "repo": "shop", "release": "4.2.0", "description": "The total is wrong after a refund."}})["goal"]

            home.answer(home.ask(goal, "agree"), option="agree")
            q = home.ask(goal, "card", 2)                # the first visit went on to the reviewer, before anything was asked
            text = q["body"]["text"]
            finding = 'The report "The total is wrong" says that the total is wrong after every refund. The evidence has one refund. [evidence/description.md]'
            self.assertIn(f"found that it says more than the evidence shows (1):\n- {finding}\nThe reviewer changed nothing.", text)
            self.assertIn("not verified", text)
            home.answer(q, option="create")
            e = home.wait_event("effect.requested", lambda e: e["goal"] == goal and e["body"]["kind"] == "jira.create", timeout=60)
            row = e["body"]["payload"]["tickets"][0]
            self.assertEqual(row["title"], "The total is wrong")
            self.assertNotIn("every refund", row["description"], "what the reviewer found is for the owner, not for the tracker")
            home.client.post(f"/v1/effects/{e['body']['effect']}/approve", {"via": "board"})
            home.wait_event("goal.state", lambda e: e["goal"] == goal and e["body"]["state"] == "done", timeout=60)

            d = home.client.get(f"/v1/goals/{goal}")
            jobs = sorted(d["jobs"], key=lambda j: int(j["id"][2:]))
            self.assertEqual([j["step"] for j in jobs], ["locate", "diagnose", "check", "diagnose", "check", "review"])
            self.assertEqual(jobs[-1]["worker"], "bug-reviewer")
            self.assertEqual({f["name"] for f in d["files"] if f["source"] == "store"}, {"diagnosis.md", "report.md", "evidence/description.md"},
                             "the reviewer stored no document")
            self.assertEqual(d["goal"]["facts"]["reviewed"]["findings"], [finding])
            with open(os.path.join(home.root, "user", "jobs", jobs[-1]["id"] + ".json"), encoding="utf-8") as f:
                told = json.load(f)
            args = " ".join(told["args"])
            self.assertIn("Bash(roci doc get:*)", args)
            self.assertNotIn("Bash(roci doc:*)", args, "it may not store a document")
            self.assertEqual(told["cwd"], os.path.join(home.state, "packs", "bug", "repo", d["files"][0]["namespace"]))
            self.assertIn("4.2.0 (tag v4.2.0", told["prompt"])
            self.assertEqual([e for e in home.events(goal=goal) if e["body"].get("_rejected")], [])
        self.assertEqual(home.git("status", "--porcelain"), "")


class BugListTest(RehearsalCase):
    def test_a_list_from_the_form_to_the_summary(self):
        home = BugHome(self)
        path = os.path.join(home.root, "round 12.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write("# Round 12\n\n- The total is wrong after a refund\n- The total stays after a refund\n- The badge keeps its number\n")
        home.start()
        with home.explained():
            form = next(i for p in home.client.get("/v1/workflows")["packs"] for i in p["intake"] if i["kind"] == "bug-list")
            goal = home.client.post("/v1/goals", {"kind": "bug-list", "title": "Round 12", "via": "board", "inputs": {
                **{f["name"]: "" for f in form["fields"]}, "repo": "shop", "build": "4.2.0", "file": path}})["goal"]

            q = home.ask(goal, "card")
            parts = {p["id"]: p for p in q["body"]["questions"]}
            self.assertEqual({i: next(o["id"] for o in p["options"] if o.get("recommended")) for i, p in parts.items()},
                             {"b1": "yes", "b2": "no", "b3": "yes"})
            self.assertIn("the same bug as 1", parts["b2"]["text"])
            home.answer(q, answers={i: {"option": "yes" if i != "b2" else "no"} for i in parts})
            kids = [home.wait_event("goal.created", lambda e, n=n: e["key"] == f"{goal}:list:child:{n}", timeout=60)["goal"] for n in (1, 3)]
            for kid in kids:
                home.answer(home.ask(kid, "agree"), option="agree")

            q = home.ask(goal, "reports")
            self.assertEqual([p["id"] for p in q["body"]["questions"]], ["b1", "b3"])
            self.assertIn("not verified", q["body"]["questions"][0]["text"])
            home.answer(q, answers={"b1": {"option": "create"}, "b3": {"option": "create"}})
            e = home.wait_event("effect.requested", lambda e: e["goal"] == goal and e["body"]["kind"] == "jira.create", timeout=60)
            self.assertEqual([(t["ref"], t["project"]) for t in e["body"]["payload"]["tickets"]], [("b1", "ABC"), ("b3", "ABC")])
            home.client.post(f"/v1/effects/{e['body']['effect']}/approve", {"via": "board"})
            home.wait_event("goal.state", lambda e: e["goal"] == goal and e["body"]["state"] == "done", timeout=60)

            d = home.client.get(f"/v1/goals/{goal}")
            jobs = sorted(d["jobs"], key=lambda j: int(j["id"][2:]))
            self.assertEqual([j["step"] for j in jobs], ["split", "check-list", "summary"])
            self.assertEqual({f["name"] for f in d["files"] if f["source"] == "store"}, {"list.md", "summary.md"})
            said = d["goal"]["facts"]["progress"]
            for row in ("Round 12: 3 bugs in the list, 2 investigated.", "1. The total is wrong after a refund: fix. No bug report: a dry run",
                        "2. The total stays after a refund: not investigated (the same bug as 1).", "3. The badge keeps its number: fix."):
                self.assertIn(row, said)
            with open(os.path.join(home.root, "user", "jobs", jobs[0]["id"] + ".json"), encoding="utf-8") as f:
                told = json.load(f)
            self.assertIn('the bug list "Round 12"', told["prompt"])
            self.assertEqual(os.listdir(told["cwd"]), [], "it splits a list without any code")
            self.assertIn(f"Read(/{path})", " ".join(told["args"]))
            for kid in kids:
                k = home.client.get(f"/v1/goals/{kid}")
                self.assertEqual((k["goal"]["state"], k["goal"]["parent"]), ("done", goal))
                self.assertIn(goal, k["goal"]["facts"]["progress"])
                self.assertEqual([e for e in home.events(goal=kid) if e["type"] == "question.asked" and ":card:" in e["key"]], [])
            self.assertEqual([e for e in home.events(goal=goal) if e["body"].get("_rejected")], [])
        self.assertEqual(home.git("status", "--porcelain"), "")
