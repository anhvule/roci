"""Live check that the pack `autopilot` and a real Autopilot still understand each other. RUN BY HAND ONLY, after an update of
Autopilot and before a change of the pack; not part of the test suite (no `test` prefix). About ten seconds, no agent, no network.

    AUTOPILOT_PY=/path/to/autopilot/autopilot.py python3 tests/live/autopilot_contract.py [-v]

`AUTOPILOT_PY` is the `autopilot.py` in a checkout of Autopilot's repo, and every test here needs it. The checkout is only read.

- `Status` runs the real `status --json`, and no other command, on a made-up home of Autopilot in a temp folder.
- `Ticket` gives the Jira ticket that this pack makes for a bug to the functions with which Autopilot decides whether it starts one.
- `Fixtures` compares the copies in `tests/fixtures/autopilot_status/` with the fixtures of the checkout. When it fails, Autopilot
  says something new: `README.md` beside the copies has what to do.

Jira and Telegram are stand-ins. `HARNESS_HOME` and `HOME` point into the temp folder, so the owner's own Autopilot is never read.
"""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

CORE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, CORE)
sys.dont_write_bytecode = True          # the checkout is somebody's repo: nothing is written there

from tests.autopilot.bugs import BUG, ME, SHOP, Bugs  # noqa: E402
from tests.autopilot.test_status_fixtures import paths, text  # noqa: E402
from tests.autopilot.world import PR, World  # noqa: E402

AUTOPILOT_PY = os.environ.get("AUTOPILOT_PY", "")
CHECKOUT = os.path.dirname(os.path.dirname(os.path.abspath(AUTOPILOT_PY)))


def away_from_home(world):
    """`World` puts the environment back when the test ends."""
    os.environ.update(HOME=world.dir, HARNESS_HOME=os.path.join(world.dir, "harness-home"), PYTHONDONTWRITEBYTECODE="1")


class Status(unittest.TestCase):
    """The real `status --json`, read by the trigger of the pack."""

    def setUp(self):
        self.w = World(self)
        away_from_home(self.w)
        self.home = os.path.join(os.environ["HARNESS_HOME"], "autopilot")
        repo = os.path.join(self.w.dir, "repo")
        os.makedirs(self.home)
        os.makedirs(repo)
        with open(os.path.join(self.home, "config.toml"), "w", encoding="utf-8") as f:
            f.write(f'[repos.my-app]\npath = "{repo}"\nteam = "APP"\n')
        self.w.toml = self.w.toml.replace(f"{self.w.dir}/standin.py", os.path.abspath(AUTOPILOT_PY))

    def ledger(self, tickets, refusals):
        with open(os.path.join(self.home, "ledger.json"), "w", encoding="utf-8") as f:
            json.dump({"tickets": tickets, "refusals": refusals, "restarts": {}}, f)

    def test_status(self):
        w, done = self.w, {"repo": "my-app", "status": "delivered", "pr": PR, "detail": "d"}
        self.ledger({"APP-1": done}, {"APP-2": ["no-label"]})
        w.restart()
        w.poll(3)
        self.assertEqual(w.sent, [])
        self.ledger({"APP-1": done, "APP-3": {"repo": "my-app", "status": "blocked", "detail": "APP-3 needs you: x", "title": "T"}}, {})
        w.poll(3)
        self.assertEqual(w.titles(), [])
        w.later(11)
        w.poll()
        self.assertEqual(w.titles(), ["APP-3 is still blocked"])
        with open(os.path.join(self.home, "ledger.json"), "w", encoding="utf-8") as f:
            f.write("{")
        w.poll(3)
        self.assertEqual(w.titles()[1:], ["Roci cannot follow Autopilot"])


class Ticket(unittest.TestCase):
    """The ticket this pack makes for a bug, as Autopilot's own code reads it from Jira."""

    def setUp(self):
        self.w = Bugs(self, config=SHOP.replace(', "The cart" = "MISSING — prerequisite: APP-1"', "") + BUG)
        away_from_home(self.w)
        for folder in ("autopilot", "skills/build/scripts"):
            sys.path.insert(0, os.path.join(CHECKOUT, folder))
            self.addCleanup(sys.path.remove, os.path.join(CHECKOUT, folder))
        import jira
        import trigger
        self.jira, self.trigger = jira, trigger
        self.w.investigate(observation="It closes.\n## Repo reality\n- agent: no")

    def make(self, me=ME):
        """The ticket as it was created, and as it is once the effects are through: who has it comes from `jira.update`."""
        self.w.me = me
        self.w.allow()
        adapter = self.w.registry.load_class("adapters.jira.JiraCreate", "jira")
        t, = self.w.created
        tree = sys.modules[adapter.__module__]._doc(t["description"], t["format"])
        created = {"id": "APP-7", "state_type": "unstarted", "description": self.jira.text(tree), "assignee": None,
                   "description_history": [{"at": "2026-01-01", "editor": me}]}
        return created, {**created, "assignee": self.jira.account(self.w.issues["APP-7"]["assignee"])}

    def test_as_created_only_the_assignee_is_missing_and_then_it_is_ok(self):
        created, assigned = self.make()
        self.assertEqual(self.trigger.check(created, ME, files=False)[:2], (False, "not-assigned-to-owner"))
        self.assertEqual(self.trigger.check(assigned, ME, files=False),
                         (True, "ok", {"agent": "ready", "kind": "investigate", "repo": "my-app"}))
        self.assertTrue(self.trigger.investigates(self.trigger.check(assigned, ME, files=False)[2]))     # so its loop starts no ordinary build on it

    def test_the_table_is_checked_at_the_base(self):
        repo = os.path.join(self.w.dir, "repo")
        os.makedirs(os.path.join(repo, "Sources"))

        def git(*args):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", repo, *args], check=True, capture_output=True)
        git("init", "-b", "main")
        git("commit", "--allow-empty", "-m", "x")
        t = self.make()[1]
        self.assertIn("is not at base", self.trigger.check(t, ME, Path(repo))[1])
        with open(os.path.join(repo, "Sources", "Checkout.swift"), "w", encoding="utf-8") as f:
            f.write("struct Checkout {}\n")
        git("add", ".")
        git("commit", "-m", "y")
        self.assertEqual(self.trigger.check(t, ME, Path(repo))[1], "ok")

    def test_somebody_elses_token_is_refused(self):
        t = self.make(me="acc-2")[1]
        self.assertEqual(t["assignee"], "acc-2")
        self.assertEqual(self.trigger.check(t, ME, files=False)[1], "not-assigned-to-owner")
        self.assertEqual(self.trigger.check({**t, "assignee": ME}, ME, files=False)[1], "last-edit-not-owner")


class Fixtures(unittest.TestCase):
    """Whether the copies have every key that this Autopilot's own fixtures have. Only the keys: the copies have example names."""

    def keys(self, name):
        with open(os.path.join(CHECKOUT, "tests", "fixtures", name), encoding="utf-8") as f:
            return paths(json.load(f))

    def test_the_oldest_status_is_still_that(self):
        self.assertEqual(paths(json.loads(text("oldest.json"))), self.keys("status-json-v1.json"))

    def test_the_full_status_is_still_all_of_it(self):
        ours = paths(json.loads(text("full.json")))
        try:
            theirs = self.keys("status-json-full.json")
        except FileNotFoundError:           # Autopilot has it since 0.7.111. Before, its oldest status is all there is to compare
            theirs = self.keys("status-json-v1.json")
        self.assertEqual(theirs - ours, set(), "Autopilot's status has keys that the copy does not have: see tests/fixtures/autopilot_status/README.md")


if __name__ == "__main__":
    if not os.path.isfile(AUTOPILOT_PY):
        sys.exit("set AUTOPILOT_PY to the autopilot.py in a checkout of Autopilot's repo")
    unittest.main()
