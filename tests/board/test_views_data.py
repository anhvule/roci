"""Node-free smoke test: with the sample pack and a scripted scene, every route a board view
reads answers, and holds the fields the view draws from. (The browser test renders the views
themselves when a Chrome is installed.)"""

from roci.config import parse_config

from ._util import OWNER, BoardCase, expected_transitions


class ViewData(BoardCase):
    def setUp(self):
        super().setUp()
        self.s = self.scene()

    def test_now(self):
        now = self.c.get("/v1/now")
        self.assertEqual([q["id"] for q in now["questions"]], [self.s["q3"]])
        self.assertEqual([e["id"] for e in now["effects"]], [self.s["e_tap"]])
        self.assertEqual(now["effects"][0]["describe"]["draft"], "Hello there")
        jobs = {j["id"]: j for j in now["jobs"]}
        self.assertEqual(jobs[self.s["j_run"]]["state"], "running")
        self.assertEqual(jobs[self.s["j_run"]]["progress"], "writing part b")
        for j in now["jobs"]:
            for k in ("goal", "step", "worker", "created", "state", "waiting_on"):
                self.assertIn(k, j)
        goals = {g["id"]: g for g in now["goals"]}
        self.assertEqual(goals[self.s["g_wait"]]["step"], "wait_go")
        self.assertEqual(goals[self.s["g_ask"]]["state"], "waiting_you")
        fin = self.c.get("/v1/goals", state="done,dropped")["goals"]
        self.assertIn(self.s["g_done"], [g["id"] for g in fin])
        self.assertTrue(all(g["updated"] and g["created"] for g in fin))

    def test_goal(self):
        d = self.c.get(f"/v1/goals/{self.s['g1']}")
        self.assertEqual(d["goal"]["links"]["pr"], "https://example.invalid/pr/1")
        kids = [c["id"] for c in d["children"]]
        self.assertIn(self.s["g_run"], kids)
        child = self.c.get(f"/v1/goals/{self.s['g_run']}")
        self.assertEqual(child["sessions"][0]["terminal_name"], f"g-sample-{self.s['j_run'].lower()}")
        q2 = next(q for q in child["questions"] if q["id"] == self.s["q2"])
        self.assertEqual((q2["answered_by"], q2["source"]), ("agent:manager", "the pack's style notes"))
        effects = {e["id"]: e for e in child["effects"]}
        self.assertEqual(effects[self.s["e_tap"]]["state"], "waiting_tap")
        dry = next(e for e in d["effects"] if e["id"] == self.s["e_dry"])
        self.assertTrue(dry["result"]["dry_run"])
        evs = self.c.get("/v1/events", goal=self.s["g_run"], limit=1000)["events"]
        hops = [e["body"]["to"] for e in evs if e["type"] == "question.routed" and e["question"] == self.s["q2"]]
        self.assertEqual(hops, ["manager"])
        done = self.c.get(f"/v1/goals/{self.s['g_done']}")
        res = done["jobs"][0]["result"]
        self.assertEqual((res["verdict"], res["outputs"][0]["name"]), ("ok", "notes"))

    def test_workflows_graph_data(self):
        wfs = {w["name"]: w for w in self.c.get("/v1/workflows")["workflows"]}
        self.assertEqual(set(wfs), {"sample-flow", "sample-task"})
        self.assertEqual(expected_transitions(wfs["sample-flow"]), {
            ("wait_go", "you.said", "confirm"), ("wait_go", "after 1h", "end.parked"),
            ("confirm", "yes", "split"), ("confirm", "no", "end.dropped"),
            ("split", "all_done", "end.done"), ("split", "any_dropped", "manager")})
        self.assertEqual(len(expected_transitions(wfs["sample-task"])), 4)
        for w in wfs.values():
            self.assertIn(w["start"], [s["id"] for s in w["steps"]])
        active = self.c.get("/v1/goals", state="open,waiting_you")["goals"]
        self.assertTrue(all(g["workflow"] and g["step"] for g in active))

    def test_workflows_carry_what_the_page_says_about_them(self):
        wf = self.reg.workflow("sample-task")
        wf.title, wf.description, wf.starts = "Do one part", "One part of a split.", "A split starts it."
        wf.steps["work"].note = "The sample worker does the part."
        wf.steps["work"].fires = ["note.send:auto"]
        wf.steps["work"].moves = {"end.done": "nothing is left to do"}
        got = self.c.get("/v1/workflows")
        task = next(w for w in got["workflows"] if w["name"] == "sample-task")
        self.assertEqual((task["title"], task["description"], task["starts"]),
                         ("Do one part", "One part of a split.", "A split starts it."))
        work = next(s for s in task["steps"] if s["id"] == "work")
        self.assertEqual((work["note"], work["fires"], work["moves"]),
                         ("The sample worker does the part.", ["note.send:auto"], {"end.done": "nothing is left to do"}))
        flow = next(w for w in got["workflows"] if w["name"] == "sample-flow")
        self.assertEqual((flow["title"], flow["description"], flow["starts"]), (None, None, None))
        policies = {e["kind"]: e["policy"] for e in got["effects"]}
        self.assertEqual(policies["note.send"], "tap")
        self.assertEqual(policies["telegram.send"], "auto")
        pack = next(p for p in got["packs"] if p["name"] == "sample")
        self.assertEqual([i["workflow"] for i in pack["intake"]], [i["workflow"] for i in self.reg.pack("sample").intake])
        for key in ("title", "description", "schedules", "on_event", "idle_ask"):
            self.assertIn(key, pack)

    def test_packs_carry_the_fields_of_the_start_form(self):
        def rows():
            pack = next(p for p in self.c.get("/v1/workflows")["packs"] if p["name"] == "sample")
            return {i["kind"]: i for i in pack["intake"]}
        # an entry without fields reads as it did
        self.assertEqual(rows()["sample"], {"kind": "sample", "workflow": "sample-flow",
                                            "describe": "Split a sample goal into parts"})
        fields = {f["name"]: f for f in rows()["sample-form"]["fields"]}
        self.assertEqual(fields["ticket"], {"name": "ticket", "label": "Ticket", "kind": "link",
                                            "required": True, "watch": True})
        self.assertEqual(fields["notes"], {"name": "notes", "label": "Notes", "kind": "long_text",
                                           "required": False, "watch": False})
        self.assertEqual(fields["size"]["options"], ["small", "large"])
        # options from the pack's config: only the names leave the core
        self.assertEqual((fields["place"]["options"], fields["place"]["options_from"]), (["north", "south"], "places"))
        self.assertNotIn("/srv/north", str(rows()))
        # the instance's `[pack.sample]` is on top; a list of plain words works too
        for places, want in (('["east"]', ["east"]), ('[{ name = "west" }, { path = "/x" }, 3]', ["west"]),
                             ("[]", []), ('"x"', [])):
            with self.subTest(places=places):
                self.srv.api.config = parse_config(f"[pack.sample]\nplaces = {places}\n")
                got = {f["name"]: f for f in rows()["sample-form"]["fields"]}
                self.assertEqual(got["place"]["options"], want)

    def test_decisions(self):
        dec = self.c.get("/v1/events", type="manager.decided", limit=1000)["events"]
        self.assertEqual(dec[0]["body"]["reason"], "Plain text matches the earlier parts.")
        answered = self.c.get("/v1/questions", state="answered")["questions"]
        others = [q["id"] for q in answered if q["answered_by"] not in ("you", OWNER)]
        self.assertEqual(others, [self.s["q2"]])

    def test_events_filters(self):
        evs = self.c.get("/v1/events", goal=self.s["g_ask"], type="question.asked", limit=1000)["events"]
        self.assertEqual([e["question"] for e in evs], [self.s["q3"]])
        last = self.c.get("/v1/health")["last_seq"]
        tail = self.c.get("/v1/events", after=max(0, last - 5), limit=1000)["events"]
        self.assertEqual(len(tail), 5)

    def test_paging_and_since_routes_the_views_use(self):
        g = self.s["g_run"]
        asc = [e["seq"] for e in self.c.get("/v1/events", goal=g, limit=1000)["events"]]
        newest = self.c.get("/v1/events", goal=g, order="desc", limit=3)["events"]
        self.assertEqual([e["seq"] for e in newest], asc[::-1][:3])
        older = self.c.get("/v1/events", goal=g, order="desc", limit=3, before=newest[-1]["seq"])["events"]
        self.assertEqual([e["seq"] for e in older], asc[::-1][3:6])
        today = self.c.get("/v1/health")["time"][:10] + "T00:00:00Z"
        fin = [x["id"] for x in self.c.get("/v1/goals", state="done,dropped", since=today)["goals"]]
        self.assertIn(self.s["g_done"], fin)
        self.assertEqual(self.c.get("/v1/goals", state="done,dropped", since="2999-01-01T00:00:00Z")["goals"], [])
        self.store.cursor_set("linear", "c-1", last_poll="2026-11-22T08:00:00Z", fails=1, last_error="boom")
        cur = self.c.get("/v1/health")["cursors"]
        self.assertEqual(cur, [{"name": "linear", "last_poll": "2026-11-22T08:00:00Z", "fails": 1,
                                "last_error": "boom"}])

    def test_workers(self):
        ws = self.c.get("/v1/workers")["workers"]
        w = next(x for x in ws if x["name"] == "sample-worker")
        self.assertEqual((w["cap"], w["live"]), (2, True))
        jobs = self.c.get("/v1/jobs")["jobs"]
        self.assertEqual(sum(1 for j in jobs if j["worker"] == "sample-worker"
                             and j["state"] in ("leased", "running", "waiting")), 1)
        health = self.c.get("/v1/health")
        for k in ("version", "machine", "paused", "runners", "last_seq", "time"):
            self.assertIn(k, health)

    def test_goal_enriches_parent_files_usage_and_related(self):
        perm = "https://workspace.slack.com/archives/C12345/p1700000001000001"
        parent = self.c.post("/v1/goals", {
            "kind": "sample", "title": "Slack channel in feedback: Alice", "via": "cli",
            "inputs": {
                "source": "slack", "channel_name": "feedback", "author": "Alice", "count": 5,
                "permalink": perm,
                "text_excerpt": "Alice: Max button fails on tx https://solscan.io/tx/5aZg58kAr2HZL8",
            },
            "links": {"subject": "slack:C12345:1700000001.000001"},
        })["goal"]
        sibling = self.c.post("/v1/goals", {
            "kind": "sample", "title": "Earlier triage on same thread", "via": "cli",
            "inputs": {"permalink": perm},
            "links": {"subject": "slack:C12345:1700000001.000001"},
        })["goal"]
        child = self.c.post("/v1/goals", {
            "kind": "sample", "title": "Fix max button rent check", "via": "cli",
            "parent": parent,
            "inputs": {"permalink": perm, "mc": "fix-max-rent"},
        })["goal"]
        self.srv.api.pack_store.put_file("sample", "fix-max-rent", "findings.md",
                                         body=b"# Findings\nRent reserve missing.\n")
        self.srv.api.pack_store.put_file("sample", "fix-max-rent", "tickets/T1-fix.md",
                                         body=b"# T1\nKeep reserve.\n")
        self.store.record_usage({
            "ts": "2026-12-01T10:00:00Z", "account": "acct", "agent": "claude", "machine": "test",
            "worker": "sample-worker", "role": "build", "job": "J-99", "goal": child,
            "model": "claude-opus-5-5", "turns": 2, "input_tokens": 1000, "output_tokens": 500,
            "duration_s": 120.0, "cost_usd": 1.25, "outcome": "ok", "source": "result",
        })
        got = self.c.get(f"/v1/goals/{child}")
        self.assertEqual(got["parent_goal"]["id"], parent)
        self.assertEqual(got["parent_goal"]["inputs"]["channel_name"], "feedback")
        self.assertEqual(got["parent_goal"]["inputs"]["author"], "Alice")
        self.assertIn("solscan.io", got["parent_goal"]["inputs"]["text_excerpt"])
        fnames = [f["name"] for f in got["files"]]
        self.assertEqual(fnames, ["findings.md", "tickets/T1-fix.md"])
        self.assertAlmostEqual(got["usage"]["cost_usd"], 1.25)
        self.assertEqual(got["usage"]["models"], ["claude-opus-5-5"])
        self.assertEqual([r["id"] for r in got["related"]], [sibling])
