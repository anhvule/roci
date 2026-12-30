"""The bug pack from the form to the tap, on a rehearsal instance: the real core, runner, CLI, document store and script,
with `bug_agent.py` in place of the agent and a throwaway git repo. The tracker's effect is a dry run."""

import json
import os
import shutil
import subprocess

from ._home import REHEARSAL, Home, RehearsalCase


class BugHome(Home):
    def _build(self):
        self.repo = os.path.join(self.root, "shop")
        os.makedirs(self.repo)
        self.git("init", "-q", "-b", "main")
        for text, tag in (("sum of all\n", "v4.2.0"), ("sum without refunds\n", None)):
            with open(os.path.join(self.repo, "cart.txt"), "w", encoding="utf-8") as f:
                f.write(text)
            self.git("add", "-A")
            self.git("-c", "user.name=t", "-c", "user.email=t@example.test", "-c", "commit.gpgsign=false", "commit", "-qm", "x")
            if tag:
                self.git("tag", tag)
        super()._build()
        workers = os.path.join(self.core, "packs", "bug", "workers")
        for name in os.listdir(workers):        # they ship with `live = false`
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
