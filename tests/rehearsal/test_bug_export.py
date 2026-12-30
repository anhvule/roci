"""A release review whose numbers come from the export of the crash source, on a rehearsal instance: the real core, runner,
script and document store, with `fake_bq.py` in place of the vendor's command line. No query leaves the machine."""

import json
import os
import shutil

from ._home import REHEARSAL, RehearsalCase
from .test_bug import BugHome

TABLES = 'export = { crashes = "proj-1.crashes.shop_app", sessions = "proj-1.sessions.shop_app" }\n'
ROW = {"frame": {"file": "Cart.swift", "line": "42", "symbol": "Cart.total()"}, "releases": ["4.2.0"], "os": ["17.4"], "timed": "0",
       "early": "0", "day1": "0", "day2": "0", "day3": "0"}


class ExportHome(BugHome):
    def _build(self):
        super()._build()
        self.answers = os.path.join(self.root, "export.json")
        with open(self.answers, "w", encoding="utf-8") as f:       # the query about the crashes names both tables: its word comes first
            json.dump({"issue_id": [{**ROW, "id": "c1", "users": "3", "events": "9"}, {**ROW, "id": "c2", "users": "2", "events": "2", "frame": None}],
                       "instance_id": [{"users": "5000", "crashed": "10"}]}, f)
        shutil.copy(os.path.join(REHEARSAL, "fake_bq.py"), os.path.join(self.root, "rehearsal"))
        self._wrapper("bq", os.path.join(self.root, "rehearsal", "fake_bq.py"), self.answers)

    def config_text(self):
        return super().config_text() + TABLES + '\n[pack.bug]\nsource = "bigquery"\nsource_tools = ["mcp__crashes__read"]\n'

    def asked(self):
        with open(self.answers + ".calls", encoding="utf-8") as f:
            return [json.loads(line) for line in f]


class ExportTest(RehearsalCase):
    def test_a_review_reads_its_numbers_from_the_export(self):
        home = ExportHome(self)
        home.start()
        with home.explained():
            goal = home.client.post("/v1/goals", {"kind": "release-review", "title": "Release 4.2.0", "via": "board",
                                                  "inputs": {"repo": "shop", "release": "4.2.0"}})["goal"]
            home.wait_event("goal.state", lambda e: e["goal"] == goal and e["body"]["state"] == "done", timeout=60)
            d = home.client.get(f"/v1/goals/{goal}")
            jobs = sorted(d["jobs"], key=lambda j: int(j["id"][2:]))
            self.assertEqual([(j["step"], j["worker"]) for j in jobs], [("locate", "bug-files"), ("fetch", "bug-files"), ("write", "bug-files")],
                             "no agent ran: the numbers leave nothing to judge")
            said = d["goal"]["facts"]["progress"]
            for part in ("Release 4.2.0 of shop: 5,000 users, 99.80 % of them met no crash", "Cart.total() (Cart.swift:42): 3 users (0.06 %), 9 events",
                         "Crash c2: 2 users", "Under the floor of 5 users", "There is none to investigate."):
                self.assertIn(part, said)
            self.assertEqual({f["name"] for f in d["files"] if f["source"] == "store"}, {"review.md"})
            calls = home.asked()
            self.assertEqual(len(calls), 2, "one query about the release and one about its crashes")
            for argv in calls:
                self.assertEqual(argv[:6], ["--quiet", "--headless", "--format=json", "--project_id=proj-1", "query", "--nouse_legacy_sql"])
                self.assertIn("--parameter=release:STRING:4.2.0", argv)
                self.assertNotIn("4.2.0", argv[-1], "the release is a parameter, not a part of the query")
            self.assertEqual([e for e in home.events(goal=goal) if e["body"].get("_rejected")], [])
