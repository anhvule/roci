"""The board in a headless Chrome against a live API with the sample pack and a scripted scene.

Skipped when no Chrome is installed or `ROCI_SKIP_BROWSER` is set; `test_views_data` then still
checks the data the views read."""

import collections
import json
import os
import time
import unittest
from unittest import mock

from roci.config import parse_config

from ._cdp import Browser, find_chrome
from ._util import BoardCase, expected_transitions

CHROME = find_chrome()

READY = "document.body.dataset.view === %s && !document.body.dataset.loading"
# Elements that stick out of the viewport sideways, unless a scrolling or clipping box holds them.
OVERFLOW = """(() => {
  const W = document.documentElement.clientWidth, bad = [];
  for (const el of document.querySelectorAll('body *')) {
    const r = el.getBoundingClientRect();
    if (!r.width || (r.right <= W + 1 && r.left >= -1)) continue;
    let p = el.parentElement, held = false;
    while (p && p !== document.body) {
      if (['auto', 'scroll', 'hidden'].includes(getComputedStyle(p).overflowX)) { held = true; break; }
      p = p.parentElement;
    }
    if (!held) bad.push(el.tagName + '.' + el.className + ' right=' + Math.round(r.right));
  }
  return JSON.stringify({width: W, inner: innerWidth, bad: bad.slice(0, 8)});
})()"""


def view_name(tag: str) -> str:
    """`document.body.dataset.view` for a hash: `goal-G-1` -> `goal:G-1`, `workflow-x` -> `workflow:x`."""
    for prefix in ("goal", "workflow"):   # `history` and the rest name themselves
        if tag.startswith(prefix + "-"):
            return prefix + ":" + tag[len(prefix) + 1:]
    return tag


class _InBrowser(BoardCase):
    @classmethod
    def setUpClass(cls):
        cls.browser = Browser(CHROME)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()

    def setUp(self):
        super().setUp()
        self.s = self.scene()
        self.page = None

    def tearDown(self):
        if self.page is not None:
            try:
                self.page.close()
            except Exception:
                pass
        super().tearDown()

    def open(self, view, width=1200, height=900, mobile=False):
        self.page = self.browser.new_page(width, height, mobile)
        self.page.goto(f"{self.srv.url}/#{view}")
        self.wait_view(view)
        return self.page

    def wait_view(self, view, timeout=10):
        self.page.wait_for(READY % json.dumps(view_name(view)), timeout)

    def go(self, view):
        self.page.eval(f"location.hash = {json.dumps(view)}; 1")
        self.wait_view(view)

    def has(self, selector) -> bool:
        return bool(self.page.eval(f"!!document.querySelector({json.dumps(selector)})"))

    def text(self, selector) -> str:
        return self.page.eval(f"(document.querySelector({json.dumps(selector)}) || {{}}).textContent || ''")

    def no_errors(self):
        self.assertEqual(self.page.errors(), [])
        self.assertTrue(self.page.eval("document.getElementById('problem').hidden"),
                        self.text("#problem"))


@unittest.skipUnless(CHROME, "no Chrome found (or ROCI_SKIP_BROWSER is set)")
class BoardInBrowser(_InBrowser):
    # --- each view -------------------------------------------------------------------------

    def test_saved_job_question_names_agent_on_now_and_goal(self):
        gid = self.s["g_run"]
        jid = self.append("job.created", {"worker": "sample-worker", "agent": "claude",
                                          "mode": "talk"}, goal=gid).job
        qid = self.append("question.asked", {"text": "Sign in to the design tool", "tags": ["product"]},
                          job=jid).question
        self.append("question.routed", {"to": "you"}, question=qid)
        self.open("now")
        card = f'[data-question="{qid}"]'
        self.assertIn("Asked by Claude", self.text(card))
        self.go("goal-" + gid)
        self.assertIn("Asked by Claude", self.text(card))

    def test_a_question_keeps_its_lines(self):
        gid = self.s["g_run"]
        qid = self.append("question.asked", {"text": "2 tickets for Baskets:\n01 Limit\n02 List", "options": [
            {"id": "ok", "label": "Approve"}]}, goal=gid).question
        self.append("question.routed", {"to": "you"}, question=qid)
        self.open("now", width=390, mobile=True)
        for page in ("now", "goal-" + gid):
            self.go(page)
            lines = self.page.eval(f"document.querySelector('[data-question=\"{qid}\"] .lead').innerText")
            self.assertEqual(lines.split("\n"), ["2 tickets for Baskets:", "01 Limit", "02 List"], page)

    def test_approval_lists_the_preview_and_can_open_the_full_draft(self):
        gid = self.s["g_run"]
        last_line = "Second item details"
        eid = self.append("effect.requested", {
            "kind": "note.send", "policy": "tap",
            "describe": {"target": "notes", "preview": "First item\nSecond item",
                         "draft": "First item details. " * 130 + last_line},
        }, goal=gid, key="board-test:preview").body["effect"]
        self.open("now", width=390, mobile=True)
        for page, card in (("now", f'[data-effect-card="{eid}"]'),
                           ("goal-" + gid, f'article[data-effect="{eid}"]')):
            self.go(page)
            self.assertEqual(self.text(card + " ul"), "First itemSecond item")
            self.assertFalse(self.has(card + " details[open]"))
            self.page.eval(f"document.querySelector({json.dumps(card + ' summary')}).click(); 1")
            self.assertTrue(self.has(card + " details[open]"))
            self.assertTrue(self.text(card + " blockquote").endswith(last_line))
            self.assertTrue(self.has(card + " [data-action=approve]"))

    def test_goal_links_origin_docs_proposed_usage_related_and_home_card(self):
        perm = "https://workspace.slack.com/archives/C12345/p1700000002000002"
        parent = self.c.post("/v1/goals", {
            "kind": "sample", "title": "Slack channel in feedback: Alice", "via": "cli",
            "inputs": {
                "source": "slack", "channel_name": "feedback", "author": "Alice", "count": 4,
                "permalink": perm,
                "text_excerpt": "Alice: Max fails on <https://solscan.io/tx/5aZg58kAr2HZL8|tx link> " + ("detail " * 40),
            },
            "links": {"subject": "slack:C12345:1700000002.000002"},
        })["goal"]
        sibling = self.c.post("/v1/goals", {
            "kind": "sample", "title": "Prior thread check", "via": "cli",
            "inputs": {"permalink": perm},
            "links": {"subject": "slack:C12345:1700000002.000002"},
        })["goal"]
        child = self.c.post("/v1/goals", {
            "kind": "sample", "title": "Fix max reserve bug", "via": "cli",
            "parent": parent,
            "inputs": {"permalink": perm, "mc": "fix-max-bug", "repo": "app-client"},
        })["goal"]
        self.srv.api.pack_store.put_file("sample", "fix-max-bug", "findings.md",
                                         body=b"Root cause: missing reserve.\n")
        self.srv.api.pack_store.put_file("sample", "fix-max-bug", "tickets/T1-reserve.md",
                                         body=b"# Ticket T1\nReserve fee.\n")
        self.store.record_usage({
            "ts": "2026-12-01T10:00:00Z", "account": "acct", "agent": "claude", "machine": "test",
            "worker": "sample-worker", "role": "build", "job": "J-77", "goal": child,
            "model": "claude-opus-5-5", "turns": 1, "input_tokens": 500, "output_tokens": 200,
            "duration_s": 180.0, "cost_usd": 2.5, "outcome": "ok", "source": "result",
        })
        jid = self.append("job.created", {"worker": "sample-worker", "step": "investigate"}, goal=child).job
        self.append("job.leased", {"runner": "r1", "until": "2099-01-01T00:00:00Z"}, job=jid, goal=child)
        self.append("job.started", {"session": "S-77"}, job=jid, goal=child)
        self.append("job.result", {
            "verdict": "ok", "summary": "Found cause.",
            "outputs": [{"name": "T1-reserve", "file": "/tmp/fix-max-bug/tickets/T1-reserve.md"}],
            "next": [{"id": "T1-reserve", "team": "APP", "title": "Keep reserve on Max",
                      "inputs": {"repo": "app-client", "ticket": "T1-reserve"}}],
        }, job=jid, goal=child)
        eid = self.append("effect.requested", {
            "kind": "note.send", "policy": "tap",
            "describe": {"target": "tracker", "preview": "Create 1 ticket"},
        }, goal=child, key="board-test:child-tap").body["effect"]

        # 1. Home tap card shows clickable Slack link right on the card
        self.open("now")
        card = f'[data-effect-card="{eid}"]'
        self.assertEqual(self.page.eval(f"document.querySelector('{card} [data-card-links] a').getAttribute('href')"), perm)
        self.no_errors()

        # 2. Goal detail page shows Slack + Solscan links, origin card, proposed work, docs modal, usage, related
        self.go("goal-" + child)
        self.assertEqual(self.page.eval("document.querySelector('[data-link=slack] a').getAttribute('href')"), perm)
        self.assertIn("Slack #feedback", self.text("[data-link=slack]"))
        self.assertIn("Solscan 5aZg58", self.text(".links"))
        self.assertIn("Alice", self.text(f'[data-origin="{child}"]'))
        self.assertIn("#feedback", self.text(f'[data-origin="{child}"]'))
        self.assertIn("Keep reserve on Max", self.text(f'[data-proposed-work="{child}"]'))
        self.assertIn("$2.50", self.text("[data-goal-usage]"))
        self.assertIn("Opus", self.text("[data-goal-usage]"))
        self.assertIn("Prior thread check", self.text(f'[data-related-goals="{child}"]'))
        self.assertTrue(self.has(f'[data-related-goal="{sibling}"]'))

        # 3. Clicking findings.md opens inline doc reader modal with real content
        self.page.eval('document.querySelector(\'[data-goal-files] [data-open-file="findings.md"]\').click(); 1')
        self.page.wait_for("document.querySelector('[data-file-content=\"findings.md\"]') && !document.querySelector('[data-file-content=\"findings.md\"]').hidden", timeout=5)
        self.assertIn("Root cause: missing reserve.", self.text('[data-file-content="findings.md"]'))
        self.no_errors()

    def test_jira_links_effect_results_and_events_are_named(self):
        url = "https://acme.atlassian.net/browse/ABC-7"
        gid = self.c.post("/v1/goals", {"kind": "sample", "title": "Jira ticket goal", "via": "cli",
                                        "links": {"ticket": "ABC-7"}})["goal"]
        self.append("jira.issue.changed", {"ticket": "ABC-7", "url": url, "state": "In Review",
                                           "was": "In Progress"}, source="trigger:jira")
        eid = self.append("effect.requested", {"kind": "jira.create", "policy": "auto"}, goal=gid,
                          key="board-test:jira-create").body["effect"]
        self.append("effect.sent", {"effect": eid, "result": {
            "created": [{"ref": "T1", "ticket": "ABC-8", "url": "https://acme.atlassian.net/browse/ABC-8"}],
            "comment": "https://acme.atlassian.net/browse/ABC-7?focusedCommentId=10"}}, source="effect:jira.create")
        self.open("goal-" + gid)
        # the ticket link keeps its own label and takes its URL from the Jira facts
        self.assertIn("Ticket ABC-7", self.text("[data-link=ticket]"))
        self.assertEqual(self.page.eval("document.querySelector('[data-link=ticket] a').getAttribute('href')"), url)
        self.assertIn("Jira ABC-8", self.text("[data-link=abc-8]"))
        self.assertIn("Jira comment", self.text("[data-link=comment]"))
        self.go("events")
        self.page.eval("document.querySelector('[data-seg=outside]').click(); 1")
        self.page.wait_for("(document.querySelector('[data-events]') || {}).textContent.includes('Jira issue ABC-7')",
                           timeout=5)
        self.assertIn("In Progress → In Review", self.text("[data-events]"))
        self.no_errors()

    def test_each_view_renders_without_a_console_error(self):
        s = self.s
        self.open("now")
        self.assertTrue(self.has(f'[data-col=needs] [data-question="{s["q3"]}"]'))
        self.assertTrue(self.has(f'[data-col=needs] [data-effect-card="{s["e_tap"]}"]'))
        self.assertTrue(self.has(f'[data-col=running] [data-job="{s["j_run"]}"]'))
        self.assertIn("Waits for: you send a message", self.text(f'[data-col=waiting] [data-goal-card="{s["g_wait"]}"]'))
        self.assertTrue(self.has(f'[data-col=done] [data-goal-card="{s["g_done"]}"]'))
        # what finished today is folded, with the way to everything that finished before
        self.assertFalse(self.page.eval("document.querySelector('[data-col=done]').open"))
        self.assertTrue(self.has('[data-col=done] a[href="#history"]'))
        self.assertIn("sample-worker", self.text(f'[data-job="{s["j_run"]}"]'))
        self.no_errors()

        self.go("goal-" + s["g_run"])
        self.assertTrue(self.has(f'[data-question="{s["q2"]}"] [data-hop=manager]'))
        self.assertIn("By the manager agent", self.text(f'[data-question="{s["q2"]}"]'))
        # the goal's story: where it is in its workflow, and the folded timeline
        self.assertTrue(self.has("[data-goal] .story [data-path-step]"))
        self.assertFalse(self.page.eval("document.querySelector('[data-timeline]').closest('details').open"))
        self.assertIn(f"g-sample-{s['j_run'].lower()}", self.text("[data-goal]"))
        self.assertTrue(self.has(f'[data-effect="{s["e_tap"]}"][data-action=approve]'))
        self.assertTrue(self.has(f'[data-session-block="{s["g_run"]}"][data-session-state=live]'))
        self.assertFalse(self.has("[data-goal] textarea"))      # the board types nothing into a session
        self.assertGreater(self.page.eval("document.querySelectorAll('[data-timeline] li').length"), 5)
        for action in ("pause", "stop"):       # only what applies: no Resume on a goal that is not paused
            self.assertTrue(self.has(f"[data-goal-action={action}]"))
        self.assertFalse(self.has("[data-goal-action=resume]"))
        self.no_errors()

        self.go("goal-" + s["g1"])
        self.assertTrue(self.has(f'[data-child-goal="{s["g_run"]}"] [data-job="{s["j_run"]}"]'))
        self.assertIn("dry run", self.text(f'[data-effect="{s["e_dry"]}"]'))
        self.assertEqual(self.page.eval("document.querySelector('[data-link=pr] a').getAttribute('href')"),
                         "https://example.invalid/pr/1")
        self.no_errors()

        self.go("workflows")
        self.assertEqual(self.page.eval("document.querySelectorAll('a[data-workflow]').length"), 2)
        self.assertIn("Rules first", self.text("[data-explain]"))
        self.assertIn("manager agent", self.text("[data-explain]"))
        self.no_errors()

        self.go("workflow-sample-flow")
        self.assertEqual(self.page.eval("document.querySelectorAll('[data-flow=sample-flow] [data-step]').length"), 3)
        self.assertIn("Starts when", self.text("[data-flow=sample-flow]"))
        self.no_errors()

        self.go("decisions")
        self.assertIn("the pack's style notes", self.text(f'[data-decision="{s["q2"]}"]'))
        self.assertIn("Plain text matches", self.text("#view"))
        self.no_errors()

        self.go("events")
        self.assertGreater(self.page.eval("document.querySelectorAll('[data-events] li').length"), 20)
        self.page.eval("const t = document.querySelector('[data-keep=ev-type]'); t.value = 'question.asked';"
                       "t.dispatchEvent(new Event('change')); 1")
        self.page.wait_for("[...document.querySelectorAll('[data-events] .type')].length === 3 && "
                           "[...document.querySelectorAll('[data-events] .type')].every(x => x.textContent === 'question.asked')")
        self.no_errors()

        self.go("workers")
        card = self.text("[data-harness=sample-worker]")
        self.assertIn("Working", card)
        self.assertIn("1 of 2 busy", card)
        self.assertEqual(self.page.eval("document.querySelector('[data-worker=sample-worker]').dataset.live"), "1")
        self.assertEqual(self.page.eval("document.querySelector('[data-harness=sample-worker]').dataset.crew"), "work")
        # The job it works on is one tap away, and the crew bar counts it.
        self.assertTrue(self.page.eval("!!document.querySelector('[data-harness=sample-worker] a.wk-job[href^=\"#goal-\"]')"))
        self.assertEqual(self.page.eval("document.querySelector('[data-crew-bar]').dataset.working"), "1")
        self.no_errors()

    def test_workers_are_a_crew_grouped_by_team_with_their_own_words(self):
        """A worker file's title, role, team and icon shape the page; two agents of one harness are
        one crew member; a job that names a worker's older name still counts for it."""
        self.open("events")
        self.page.eval("""(() => { const real = window.fetch;
          window.fetch = async (u, o) => {
            const r = await real(u, o);
            const url = String(u);
            if (!url.startsWith('v1/workers') && !url.startsWith('v1/jobs') && !url.startsWith('v1/health')) return r;
            const d = await r.json();
            if (url.startsWith('v1/workers')) {
              const base = d.workers[0];
              const mk = (o) => Object.assign({}, base, {aliases: [], agents: [], title: '', role: '', team: '', icon: '',
                                                       cap_group: null, host: 'none', args: []}, o);
              d.workers = [
                mk({name: 'docs', agents: ['codex', 'claude'], host: 'codex', cap: 3, title: 'Docs builder', role: 'Writes the docs.',
                    team: 'Builders', icon: 'D', aliases: ['docs-claude'],
                    args: {claude: ['--model', 'model-x'], codex: ['-c', 'model=model-y']}}),
                mk({name: 'planner', host: 'claude', team: 'Planning', title: 'Planner'}),
                mk({name: 'plain', live: false}),
              ];
            }
            if (url.startsWith('v1/jobs')) {
              d.jobs = d.jobs.filter(j => ['leased', 'running', 'waiting'].includes(j.state)).slice(0, 1)
                .map(j => Object.assign(j, {worker: 'docs-claude', agent: null}));
            }
            if (url.startsWith('v1/health')) {
              d.runners = {m1: {ts: new Date().toISOString()}, m2: {ts: new Date().toISOString()}};
              d.paused = ['runner:m1:claude'];
            }
            return new Response(JSON.stringify(d), {status: r.status, headers: r.headers});
          }; return 1; })()""")
        self.go("workers")
        teams = json.loads(self.page.eval("JSON.stringify([...document.querySelectorAll('[data-team]')].map(x => x.dataset.team))"))
        self.assertEqual(teams[0], "Builders")          # the team with work comes first
        self.assertIn("Planning", teams)
        self.assertEqual(self.page.eval("document.querySelectorAll('[data-harness]').length"), 3)
        docs = self.text("[data-harness=docs]")
        for want in ("Docs builder", "Writes the docs.", "1 of 3 busy", "Claude", "Codex", "model-x", "model-y"):
            self.assertIn(want, docs)
        # The job named the worker's older, per-agent name: it counts for that agent only.
        self.assertEqual(self.page.eval("document.querySelector('[data-worker=docs][data-agent=claude] b').textContent"), "1")
        self.assertFalse(self.page.eval("!!document.querySelector('[data-worker=docs][data-agent=codex] b')"))
        self.assertEqual(self.page.eval("document.querySelector('[data-harness=docs] .face').textContent"), "D")
        # A tile's tint is its team's: one per named team, gray for a worker with no team.
        tints = json.loads(self.page.eval("JSON.stringify(['docs', 'planner', 'plain'].map(k => "
                                          "document.querySelector('[data-harness=' + k + '] .face').dataset.tint))"))
        self.assertEqual(tints, ["1", "2", "0"])
        self.assertEqual(self.page.eval("document.querySelector('[data-harness=docs]').dataset.crew"), "work")
        # Claude is logged out on one of two machines: the banner says so, the worker is still free.
        self.assertIn("logged out", self.text("[data-health]"))
        self.assertEqual(self.page.eval("document.querySelector('[data-harness=planner]').dataset.crew"), "free")
        # A worker with no words falls back to its name and its pack; off duty is said on its card.
        plain = self.text("[data-harness=plain]")
        self.assertIn("Off duty", plain)
        self.assertIn("starts no session", plain)
        self.assertEqual(self.page.eval("document.querySelectorAll('[data-crew-bar] button.face').length"), 3)
        self.no_errors()

    def test_workers_do_not_show_historical_last_error(self):
        """Past lost or failed jobs do not render a 'Last error' alarm on worker cards."""
        g = self.s["g_run"]
        j_lost = self.append("job.created", {"step": "work", "worker": "sample-worker", "inputs": {}}, goal=g).job
        self.append("job.leased", {"runner": "r1", "machine": "test", "until": "2099-01-01T00:00:00Z"},
                    goal=g, job=j_lost, source="runner:test")
        self.append("job.lost", {"reason": "runner restarted"}, goal=g, job=j_lost, source="runner:test")
        j_fail = self.append("job.created", {"step": "work", "worker": "sample-worker", "inputs": {}}, goal=g).job
        self.append("job.leased", {"runner": "r1", "machine": "test", "until": "2099-01-01T00:00:00Z"},
                    goal=g, job=j_fail, source="runner:test")
        self.append("session.started", {"job": j_fail, "attempt": 1, "machine": "test", "backend": "fake",
                                        "terminal_name": "g-sample-fail", "status": "working"},
                    job=j_fail, source="runner:test")
        sid = self.store.session_for_job(j_fail)["id"]
        self.append("job.started", {"session": sid}, goal=g, job=j_fail, source="runner:test")
        self.append("job.result", {"verdict": "failed", "summary": "old failure"}, goal=g, job=j_fail)
        self.open("events")
        self.spy()
        self.go("workers")
        card = self.text("[data-harness=sample-worker]")
        self.assertNotIn("Last error", card)
        self.assertNotIn("runner restarted", card)
        self.assertNotIn("old failure", card)
        self.assertFalse(self.page.eval("!!document.querySelector('.wk-err')"))
        self.assertEqual([u for u in self.urls() if "type=job.lost" in u], [])
        self.no_errors()

    def test_workflow_page_shows_every_step_and_transition_once(self):
        self.open("workflows")
        wfs = {w["name"]: w for w in self.c.get("/v1/workflows")["workflows"]}
        active = self.c.get("/v1/goals", state="open,waiting_you")["goals"]
        for name, wf in wfs.items():
            self.go("workflow-" + name)
            sel = json.dumps(f'[data-flow="{name}"]')
            steps = self.page.eval(f"[...document.querySelector({sel}).querySelectorAll('[data-step]')]"
                                   ".map(n => [n.dataset.step, +n.dataset.count])")
            edges = self.page.eval(f"[...document.querySelector({sel}).querySelectorAll('[data-edge]')]"
                                   ".map(e => [e.dataset.edge, e.dataset.labels])")
            expected = expected_transitions(wf)
            ids = [n for n, _ in steps]
            self.assertEqual(len(ids), len(set(ids)), f"{name}: a step drawn twice")
            self.assertEqual(set(ids), {st["id"] for st in wf["steps"]})
            drawn = collections.Counter()
            for edge, labels in edges:
                frm, to = edge.split(">")
                for label in labels.split("|"):
                    drawn[(frm, label, to)] += 1
            self.assertEqual(set(drawn), expected, name)
            self.assertEqual(set(drawn.values()), {1}, f"{name}: a transition drawn twice")
            want = collections.Counter(g["step"] for g in active if g["workflow"] == name and g["step"] in ids)
            self.assertEqual({n: c for n, c in steps if c}, dict(want), name)
        self.no_errors()

    def test_workflow_page_shows_enter_effects_taps_and_hook_moves(self):
        # A step's `enter` effects, what its hook may send (`fires`) and where it may go (`moves`)
        # are on the page, each with its policy: the owner's tap or automatic.
        wf = self.reg.workflow("sample-task")
        step = wf.steps["work"]
        step.enter = [("note.send", "started")]
        step.fires = ["note.send:auto"]
        step.moves = {"end.done": "nothing is left to do"}
        step.note = "The sample worker does the part."
        wf.title, wf.description, wf.starts = "Do one part", "One part of a split.", "A split starts it."
        self.open("workflow-sample-task")
        page = self.text("[data-flow=sample-task]")
        for words in ("Do one part", "One part of a split.", "A split starts it.", "The sample worker does the part."):
            self.assertIn(words, page)
        enter = self.text('[data-step=work] [data-fx="note.send"][data-fx-when=enter]')
        self.assertIn("started", enter)
        self.assertIn("needs your tap", enter)
        self.assertIn("automatic", self.text('[data-step=work] [data-fx="note.send"][data-fx-when=fires]'))
        self.assertIn("nothing is left to do", self.text('[data-step=work] [data-move="work>end.done"]'))
        self.assertIn("Do one part", self.text("a[data-workflow=sample-task]"))
        self.no_errors()

    def test_a_goal_says_where_its_session_is_and_whether_it_is_live(self):
        s = self.s
        self.open("goal-" + s["g_run"])
        block = f'[data-session-block="{s["g_run"]}"]'
        self.assertEqual(self.page.eval(f"document.querySelector({json.dumps(block)}).dataset.sessionState"), "live")
        text = self.text(block)
        for words in ("Live", "In the Herdr app", f"g-sample-{s['j_run'].lower()}", "sample-worker", "test"):
            self.assertIn(words, text)
        self.go("goal-" + s["g_done"])      # its only job is done, its terminal is still open
        block = f'[data-session-block="{s["g_done"]}"]'
        self.assertEqual(self.page.eval(f"document.querySelector({json.dumps(block)}).dataset.sessionState"), "open")
        self.assertIn("Its job is finished, but the terminal is still there", self.text(block))
        sid = self.store.session_for_job(s["j_done"])["id"]
        self.append("session.closed", {"session": sid, "reason": "test"}, job=s["j_done"], source="runner:test")
        self.page.wait_for(f"document.querySelector({json.dumps(block)}).dataset.sessionState === 'gone'")
        self.assertIn("nothing to open in Herdr", self.text(block))
        self.go("goal-" + s["g_wait"])      # no job at all
        self.assertTrue(self.has(f'[data-no-session="{s["g_wait"]}"]'))
        self.assertFalse(self.has("form[data-message]"))
        self.no_errors()

    def test_session_pane_shows_the_herdr_tab_for_a_saved_session(self):
        gid = self.s["g_run"]
        jid = self.append("job.created", {"worker": "sample-worker", "mode": "talk"}, goal=gid).job
        terminal = f"{gid.lower()}-sample-worker-{jid.lower()}"
        self.append("session.started", {
            "job": jid, "attempt": 1, "machine": "test", "backend": "hc",
            "terminal_name": terminal, "space": "sample-space",
            "labels": {"herdr.space": "sample-space", "herdr.tab": terminal,
                       "roci.worker": "sample-worker"},
            "title": f"{jid} Review card from a saved session today", "status": "working",
        }, job=jid, source="runner:test")
        self.open("goal-" + gid)
        block = f'[data-session-block="{gid}"]'
        tab = block + f' b[title="{terminal}"]'
        self.assertEqual(self.text(tab), f"{gid} Review card from a saved session")
        self.assertIn("open space sample-space, tab", self.text(block + " p"))

    def test_finished_goals_page_lists_past_goals_and_filters(self):
        s = self.s
        self.open("history")
        done = f'[data-finished="{s["g_done"]}"]'
        self.assertTrue(self.has(done))
        self.assertEqual(self.page.eval(f"document.querySelector({json.dumps(done)}).getAttribute('href')"), "#goal-" + s["g_done"])
        self.assertIn("Done", self.text(done))
        self.page.eval("document.querySelector('[data-seg=dropped]').click(); 1")
        self.page.wait_for(f"!document.querySelector({json.dumps(done)}) && !document.body.dataset.loading")
        self.page.eval("document.querySelector('[data-seg=all]').click(); 1")
        self.page.wait_for(f"!!document.querySelector({json.dumps(done)})")
        self.page.eval("const i = document.querySelector('[data-keep=hist-q]'); i.value = 'no such goal'; "
                       "i.dispatchEvent(new Event('input')); 1")
        self.assertIn("No finished goal matches", self.text("[data-history=list]"))
        self.page.eval("document.querySelector('[data-seg=\"0\"]').click(); 1")      # all time: asks without `since`
        self.page.wait_for("document.querySelector('[data-seg=\"0\"]').classList.contains('on') && !document.body.dataset.loading")
        self.assertEqual(self.page.eval("document.getElementById('back').getAttribute('href')"), "#now")
        self.page.close()
        self.open("history", 1440, 900)     # a wide window: no list beside it, so the title and the way back stay
        self.assertEqual(self.page.eval("document.getElementById('title').innerText.trim()"), "Finished goals")
        self.assertNotEqual(self.page.eval("getComputedStyle(document.getElementById('back')).display"), "none")
        self.no_errors()

    def test_wide_window_shows_list_and_detail_side_by_side(self):
        s = self.s
        self.open("goal-" + s["g_run"], 1440, 900)
        got = json.loads(self.page.eval("""JSON.stringify((() => {
          const l = document.querySelector('.pane-list').getBoundingClientRect();
          const d = document.querySelector('.pane-detail').getBoundingClientRect();
          const n = document.getElementById('nav').getBoundingClientRect();
          return {list: [l.left, l.right], detail: [d.left, d.right], nav: [n.left, n.right, n.height],
                  back: getComputedStyle(document.getElementById('back')).display,
                  current: !!document.querySelector('.pane-list [aria-current=true]')};
        })())"""))
        self.assertLess(got["nav"][1], got["list"][0] + 1)          # side bar, then the list
        self.assertLessEqual(got["list"][1], got["detail"][0] + 1)  # then the detail
        self.assertGreater(got["detail"][1] - got["detail"][0], 600)
        self.assertEqual(got["back"], "none")
        self.assertTrue(got["current"])
        self.assertEqual(json.loads(self.page.eval(OVERFLOW))["bad"], [])
        self.no_errors()

    def test_answer_and_approve_post_via_board(self):
        s = self.s
        self.open("now")
        self.page.eval(f'document.querySelector(\'[data-answer="{s["q3"]}"][data-option="yes"]\').click(); 1')
        self.page.wait_for(f'!document.querySelector(\'[data-col=needs] [data-question="{s["q3"]}"]\')')
        q = self.store.get_question(s["q3"])
        self.assertEqual((q["state"], q["answered_by"], q["source"]), ("answered", "you", "board"))
        tap = [e for e in self.store.events(type="you.tapped") if e.body.get("ref") == s["q3"]]
        self.assertEqual(tap[-1].body["via"], "board")

        self.page.eval(f'document.querySelector(\'[data-effect="{s["e_tap"]}"][data-action=approve]\').click(); 1')
        self.page.wait_for(f'!document.querySelector(\'[data-effect-card="{s["e_tap"]}"]\')')
        self.assertEqual(self.store.get_effect(s["e_tap"])["state"], "pending")
        tap = [e for e in self.store.events(type="you.tapped") if e.body.get("ref") == s["e_tap"]]
        self.assertEqual((tap[-1].body["via"], tap[-1].source), ("board", "board"))

        self.no_errors()

    def test_reply_to_saved_approval_from_now_and_goal(self):
        eid = self.s["e_tap"]
        self.open("now", width=390, mobile=True)
        for view in ("now", "goal-" + self.s["g_run"]):
            with self.subTest(view=view):
                self.go(view)
                selector = f'[data-effect-reply="{eid}"]'
                text = f"Please revise the draft ({view})."
                self.assertTrue(self.has(selector))
                self.page.eval(f"""(() => {{
                    const form = document.querySelector({json.dumps(selector)});
                    form.querySelector("input").value = {json.dumps(text)};
                    form.querySelector("button").click();
                }})()""")
                self.page.wait_for(f'document.querySelector({json.dumps(selector + " input")})?.value === ""')
                reply = self.store.events(type="you.said")[-1]
                self.assertEqual(reply.body, {"text": text, "reply_to": eid, "via": "board"})
                self.assertEqual(self.store.get_effect(eid)["state"], "waiting_tap")

        self.append("effect.declined", {"effect": eid}, source="core")
        self.page.wait_for(f'!document.querySelector({json.dumps(selector)})')
        self.no_errors()

    def test_question_disappears_after_an_answer_in_telegram_or_the_terminal(self):
        self.open("now")
        for via, source in (("telegram", "telegram"), ("terminal", "runner:test")):
            with self.subTest(via=via):
                q = self.append("question.asked", {"text": "Which API?", "options": [{"id": "a", "label": "A"}]},
                                goal=self.s["g_wait"]).question
                self.append("question.routed", {"to": "you"}, question=q)
                selector = json.dumps(f'[data-col=needs] [data-question="{q}"]')
                self.page.wait_for(f"!!document.querySelector({selector})")
                self.append("you.tapped", {"ref": q, "option": "a", "via": via}, actor="owner", source=source)
                self.page.wait_for(f"!document.querySelector({selector})")
        self.no_errors()

    def test_phone_width_has_no_sideways_scroll(self):
        s = self.s
        self.open("now", 390, 844, mobile=True)
        for view in ("now", "goal-" + s["g1"], "goal-" + s["g_run"], "workflows", "workflow-sample-flow",
                     "workflow-sample-task", "history", "decisions", "events", "workers"):
            self.go(view)
            got = json.loads(self.page.eval(OVERFLOW))
            self.assertEqual(got["width"], 390, view)
            self.assertEqual(got["bad"], [], view)
        self.no_errors()

    def test_a_stopped_core_shows_offline_within_10_seconds_and_reconnects(self):
        self.open("now")
        self.page.wait_for("document.getElementById('conn').dataset.state === 'live'")
        port = self.srv.port
        self.srv.stop()
        t0 = time.monotonic()
        self.page.wait_for("document.getElementById('conn').dataset.state === 'offline'", timeout=10)
        self.assertLess(time.monotonic() - t0, 10)
        self.assertIn("offline", self.text("#conn"))
        self.srv = self.start_server(port)
        self.page.wait_for("document.getElementById('conn').dataset.state === 'live'", timeout=15)
        # Live again: a goal created now reaches the page through the stream.
        g = self.c.post("/v1/goals", {"kind": "sample", "title": "After the restart", "via": "cli",
                                      "inputs": {"count": 1, "parts": ["z"]}})["goal"]
        self.page.wait_for(f'!!document.querySelector(\'[data-goal-card="{g}"]\')', timeout=10)

    # --- what the views ask the API for --------------------------------------------------------

    def spy(self, drop_cursors=False):
        """Records every URL the page fetches in `window.__urls`; `drop_cursors` makes
        `v1/health` answer like an older core without `cursors`."""
        self.page.eval("""(() => {
          const real = window.fetch;
          window.__urls = [];
          window.fetch = async (u, o) => {
            window.__urls.push(String(u));
            const r = await real(u, o);
            if (%s && String(u).startsWith('v1/health')) {
              const d = await r.json();
              delete d.cursors;
              return new Response(JSON.stringify(d), {status: r.status, headers: r.headers});
            }
            return r;
          };
          return 1;
        })()""" % ("true" if drop_cursors else "false"))

    def urls(self) -> list:
        return self.page.eval("window.__urls.slice()")

    def test_workers_show_trigger_health_from_health_cursors(self):
        self.store.cursor_set("linear", "c-9", last_poll="2026-11-22T08:00:00Z", fails=3,
                              last_error="upstream said 502")
        self.store.cursor_set("github", "c-1", last_poll="2026-11-22T08:01:00Z", fails=0)
        self.open("events")
        self.spy()
        self.go("workers")
        self.assertIn("3 fails", self.text("[data-trigger=linear]"))
        self.assertIn("upstream said 502", self.text("[data-trigger=linear]"))
        self.assertIn("ok", self.text("[data-trigger=github]"))
        self.assertNotIn("not served", self.text("#view"))
        # The cursor path needs no scan of recent events.
        self.assertEqual([u for u in self.urls() if u.startswith("v1/events?order=desc")], [])
        self.no_errors()

    def test_workers_fall_back_to_trigger_events_without_cursors(self):
        self.append("linear.mention", {"text": "hi"}, source="trigger:linear")
        self.open("events")
        self.spy(drop_cursors=True)
        self.go("workers")
        self.assertIn("not served", self.text("#view"))
        self.assertIn("recent events", self.text("[data-trigger=linear]"))
        # Such a core predates order=desc, so the fallback pages by `after` instead.
        ev = [u for u in self.urls() if u.startswith("v1/events?") and "type=" not in u]
        self.assertTrue(ev and all("after=" in u and "order=" not in u for u in ev), ev)
        self.no_errors()

    def test_goal_with_more_than_1000_events_keeps_its_newest(self):
        s = self.s
        for i in range(1100):
            self.store.record({"type": "job.progress", "source": "runner:test", "goal": s["g_run"],
                               "job": s["j_run"], "body": {"text": f"filler {i}"}})
        self.store.record({"type": "job.progress", "source": "runner:test", "goal": s["g_run"],
                           "job": s["j_run"], "body": {"text": "the newest line"}})
        self.open("goal-" + s["g_run"])
        first = self.page.eval("document.querySelector('[data-timeline] li').textContent")
        self.assertIn("the newest line", first)
        self.assertGreater(self.page.eval("document.querySelectorAll('[data-timeline] li').length"), 1000)
        self.no_errors()

    def test_goal_and_decisions_page_newest_first(self):
        self.open("events")
        self.spy()
        self.go("goal-" + self.s["g_run"])
        self.go("decisions")
        got = self.urls()
        self.assertIn(f"v1/events?goal={self.s['g_run']}&order=desc&limit=1000", got)
        self.assertIn("v1/events?type=manager.decided&order=desc&limit=500", got)
        # The live stream may (re)open at any moment, and resumes with `after=`: not a page of events.
        self.assertEqual([u for u in got if "after=" in u and not u.startswith("v1/stream")], [])
        # Decisions bounds finished goals and answered questions by `since=`.
        self.assertTrue(any(u.startswith("v1/questions?state=answered&since=") for u in got), got)
        self.assertNotIn("v1/goals?state=done,dropped", got)
        self.no_errors()

    def test_an_announced_goal_card_shows_its_workflow_text(self):
        self.reg.workflow("sample-flow").announce = "Started nothing; waits for {goal.title}."
        self.open("now")
        card = f'[data-goal-card="{self.s["g_wait"]}"] [data-announce]'
        self.assertTrue(self.has(card))
        self.assertEqual(self.text(card), "Started nothing; waits for Waits for a word.")
        self.go("goal-" + self.s["g_wait"])
        self.assertEqual(self.text(f'[data-announce="{self.s["g_wait"]}"]'),
                         "Started nothing; waits for Waits for a word.")
        self.no_errors()

    def test_the_progress_a_pack_notes_is_shown(self):
        g = self.s["g_wait"]
        self.append("goal.fact", {"name": "progress", "value": "Ticket 2 of 3: <b>List</b>"}, goal=g)
        self.open("now")
        self.assertEqual(self.text(f'[data-goal-card="{g}"] [data-progress]'), "Ticket 2 of 3: <b>List</b>")
        self.go("goal-" + g)
        self.assertEqual(self.text(f'[data-progress="{g}"]'), "Ticket 2 of 3: <b>List</b>")
        self.no_errors()
        self.append("goal.fact", {"name": "progress", "value": {"another": "pack's own"}}, goal=g)
        self.open("goal-" + g)
        self.assertFalse(self.has("[data-progress]"))
        self.no_errors()

    def test_a_goal_shows_its_usage_per_role_when_there_are_several(self):
        g = self.s["g_run"]
        for job, role, cost in (("J-81", "scout", 0.5), ("J-82", "dev", 2.25)):
            self.store.record_usage({"agent": "claude", "job": job, "goal": g, "role": role, "cost_usd": cost, "source": "result",
                                     "input_tokens": 1500, "output_tokens": 500})
        self.open("goal-" + g)
        self.assertEqual(self.page.eval("[...document.querySelectorAll('[data-usage-role]')].map(x => x.dataset.usageRole)"),
                         ["dev", "scout"])
        self.assertIn("$2.25", self.text("[data-usage-role=dev]"))
        self.assertIn("2,000", self.text("[data-usage-role=dev]"))
        self.no_errors()

    def test_now_asks_for_goals_finished_since_local_midnight(self):
        self.open("events")
        self.spy()
        self.go("now")
        want = self.page.eval("(() => { const d = new Date(); d.setHours(0, 0, 0, 0);"
                              " return d.toISOString().replace(/\\.\\d{3}Z$/, 'Z'); })()")
        self.assertIn("v1/goals?state=done,dropped&since=" + want.replace(":", "%3A"), self.urls())
        self.assertTrue(self.has(f'[data-col=done] [data-goal-card="{self.s["g_done"]}"]'))
        self.no_errors()

    def test_a_steady_event_stream_renders_throttled_with_a_trailing_render(self):
        s = self.s
        self.open("now")
        self.page.wait_for("document.getElementById('conn').dataset.state === 'live'")
        time.sleep(0.7)
        r0 = int(self.page.eval("document.body.dataset.renders"))
        t0 = time.monotonic()
        for i in range(40):   # one event every ~50 ms for ~2 s
            self.append("job.progress", {"text": f"tick {i}"}, job=s["j_run"], source="runner:test")
            time.sleep(0.05)
        spent = time.monotonic() - t0
        g = self.c.post("/v1/goals", {"kind": "sample", "title": "Last of the burst", "via": "cli",
                                      "inputs": {"count": 1, "parts": ["z"]}})["goal"]
        self.page.wait_for(f'!!document.querySelector(\'[data-goal-card="{g}"]\')', timeout=5)
        time.sleep(0.7)
        renders = int(self.page.eval("document.body.dataset.renders")) - r0
        # A debounce would render once after the burst; a throttle keeps rendering during it.
        self.assertGreaterEqual(renders, 3)
        self.assertLessEqual(renders, int((spent + 1.5) / 0.5) + 2)
        self.no_errors()

    def test_a_view_slower_than_the_throttle_still_updates_during_a_stream(self):
        s = self.s
        self.open("now")
        self.page.wait_for("document.getElementById('conn').dataset.state === 'live'")
        # Every view request takes 700 ms, longer than the 500 ms throttle.
        self.page.eval("""(() => {
          const real = window.fetch;
          window.fetch = async (u, o) => {
            const p = String(u);
            if (!p.startsWith('v1/health') && !p.startsWith('v1/stream')) await new Promise((r) => setTimeout(r, 700));
            return real(u, o);
          };
          return 1;
        })()""")
        time.sleep(1.6)
        r0 = int(self.page.eval("document.body.dataset.renders"))
        for i in range(60):   # one event every ~50 ms for ~3 s
            self.append("job.progress", {"text": f"tick {i}"}, job=s["j_run"], source="runner:test")
            time.sleep(0.05)
        # data-renders counts only renders that replaced the view.
        self.assertGreaterEqual(int(self.page.eval("document.body.dataset.renders")) - r0, 2)
        self.no_errors()

    def test_health_drift_reloads_now_and_reopens_stalled_stream(self):
        """When SSE hangs silently without throwing, health() detects last_seq drift,
        refreshes Now, and aborts/reopens the stalled stream."""
        self.open("now")
        self.page.wait_for("document.getElementById('conn').dataset.state === 'live'")
        # Replace v1/stream with a silent 200 stream that never pushes events or errors.
        self.page.eval("""(() => {
          const real = window.fetch;
          window.__streamCount = 0;
          window.__streamAborted = 0;
          window.fetch = (u, o) => {
            if (String(u).startsWith('v1/stream')) {
              window.__streamCount += 1;
              if (o && o.signal) o.signal.addEventListener('abort', () => { window.__streamAborted += 1; });
              const body = new ReadableStream({ start() {} });
              return Promise.resolve(new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } }));
            }
            return real(u, o);
          };
          document.dispatchEvent(new Event('visibilitychange'));
          return 1;
        })()""")
        self.page.wait_for("window.__streamCount >= 1", timeout=5)
        # Advance last_seq on the server while SSE stays completely silent.
        g = self.c.post("/v1/goals", {"kind": "sample", "title": "After silent stream hang", "via": "cli",
                                      "inputs": {"count": 1, "parts": ["s"]}})["goal"]
        self.page.wait_for(f'!!document.querySelector(\'[data-goal-card="{g}"]\')', timeout=10)
        self.page.wait_for("window.__streamAborted >= 1 && window.__streamCount >= 2", timeout=10)
        self.no_errors()

    def test_manual_refresh_freshness_and_live_timestamps(self):
        self.open("now")
        self.page.wait_for("document.getElementById('conn').dataset.state === 'live'")
        self.page.wait_for("!document.getElementById('fresh').hidden", timeout=5)
        self.assertIn("synced", self.text("#fresh"))
        self.assertGreater(self.page.eval("document.querySelectorAll('[data-ts]').length"), 0)
        # Open the folded Done today section and verify manual refresh keeps it open.
        self.page.eval("document.querySelector('[data-col=done]').open = true; 1")
        r0 = int(self.page.eval("document.body.dataset.renders"))
        self.page.eval("document.getElementById('refresh').click(); 1")
        self.page.wait_for(f"Number(document.body.dataset.renders) > {r0}", timeout=5)
        self.assertTrue(self.page.eval("document.querySelector('[data-col=done]').open"))
        self.no_errors()

    def test_live_refresh_morphs_in_place_and_keeps_page_scroll(self):
        # Wide layout scrolls inside `#view > .page`, not `window`. A live refresh must morph
        # the DOM in place so scroll position and open folds never jump back to the top.
        self.open("events", width=1440, height=500)
        self.page.wait_for("document.getElementById('conn').dataset.state === 'live'")
        self.page.eval("""(() => {
          const p = document.querySelector('#view > .page');
          window.__pageEl = p;
          p.scrollTop = 200;
          const d = document.querySelector('[data-events] details');
          if (d) { d.open = true; window.__detailEl = d; }
          return 1;
        })()""")
        self.assertGreaterEqual(self.page.eval("document.querySelector('#view > .page').scrollTop"), 150)
        r0 = int(self.page.eval("document.body.dataset.renders"))
        self.append("you.said", {"text": "keep scroll"}, source="cli")
        self.page.wait_for(f"Number(document.body.dataset.renders) > {r0} && !document.body.dataset.loading", timeout=8)
        self.assertTrue(self.page.eval("document.querySelector('#view > .page') === window.__pageEl"))
        self.assertGreaterEqual(self.page.eval("document.querySelector('#view > .page').scrollTop"), 150)
        self.assertTrue(self.page.eval("!window.__detailEl || window.__detailEl.open"))
        # Internal noise events (`tick`) advance the stream cursor without re-rendering other views.
        self.go("workers")
        r1 = int(self.page.eval("document.body.dataset.renders"))
        self.append("tick", {}, source="core")
        time.sleep(0.8)
        self.assertEqual(int(self.page.eval("document.body.dataset.renders")), r1)
        self.no_errors()

    def test_workers_pause_and_resume_global_and_per_worker(self):
        self.open("workers")
        self.page.eval('document.querySelector(\'[data-admin-toggle="all"]\').click(); 1')
        self.page.wait_for("!document.getElementById('paused-bar').hidden && "
                           "document.querySelector('[data-admin-toggle=\"all\"]').dataset.paused === '1'", timeout=5)
        self.assertTrue(self.store.paused("all"))
        # Top paused banner stays visible on Now and lets the owner resume in one tap.
        self.go("now")
        self.assertFalse(self.page.eval("document.getElementById('paused-bar').hidden"))
        self.page.eval('document.querySelector(\'[data-admin-resume="all"]\').click(); 1')
        self.page.wait_for("document.getElementById('paused-bar').hidden", timeout=5)
        self.assertFalse(self.store.paused("all"))
        # Per-worker pause/resume toggle on the worker card.
        self.go("workers")
        self.page.eval('document.querySelector(\'[data-worker-toggle="sample-worker"]\').click(); 1')
        self.page.wait_for("document.querySelector('[data-harness=\"sample-worker\"]').dataset.paused === '1'", timeout=5)
        self.assertTrue(self.store.paused("sample-worker"))
        self.page.eval('document.querySelector(\'[data-worker-toggle="sample-worker"]\').click(); 1')
        self.page.wait_for("document.querySelector('[data-harness=\"sample-worker\"]').dataset.paused === '0'", timeout=5)
        self.assertFalse(self.store.paused("sample-worker"))
        self.no_errors()

    def test_goal_switch_agent_on_queued_and_retryable_goals(self):
        s = self.s
        # Give sample-worker two agents so the board offers switching between them.
        self.reg.workers["sample-worker"].agents = ["codex", "claude"]
        # Running goal must NOT offer switching agent.
        self.open("goal-" + s["g_run"])
        self.assertFalse(self.has(f'[data-agent-switch="{s["g_run"]}"]'))
        # Queued goal (sample-part starts with a ready job on sample-worker) offers switching agent.
        g_queued = self.c.post("/v1/goals", {"kind": "sample-part", "title": "Queued part", "via": "cli",
                                             "inputs": {"part": "q"}})["goal"]
        self.go("goal-" + g_queued)
        self.assertTrue(self.has(f'[data-agent-switch="{g_queued}"]'))
        self.assertTrue(self.has('[data-set-agent="codex"].on'))
        self.page.eval('document.querySelector(\'[data-set-agent="claude"]\').click(); 1')
        self.page.wait_for("document.querySelector('[data-set-agent=\"claude\"]').classList.contains('on')", timeout=5)
        self.assertEqual(self.store.get_goal(g_queued)["inputs"]["agent"], "claude")
        # Failed (retryable) job on a non-final goal also offers switching agent before retry.
        self.reg.workflow("sample-task").steps["work"].on["failed"] = "end.parked"
        self.append("job.result", {"verdict": "failed", "summary": "boom"}, job=s["j_run"], source="runner:test")
        self.go("goal-" + s["g_run"])
        self.assertTrue(self.has(f'[data-agent-switch="{s["g_run"]}"]'))
        self.assertIn("retrying", self.text(f'[data-agent-switch="{s["g_run"]}"]'))
        self.page.eval('document.querySelector(\'[data-set-agent="claude"]\').click(); 1')
        self.page.wait_for("document.querySelector('[data-set-agent=\"claude\"]').classList.contains('on')", timeout=5)
        self.assertEqual(self.store.get_goal(s["g_run"])["inputs"]["agent"], "claude")
        self.no_errors()

    def test_goal_auto_merge_toggle_on_running_goal(self):
        s = self.s
        # Hidden by default when workflow/worker do not declare allow_auto_merge.
        self.open("goal-" + s["g_run"])
        self.assertFalse(self.has(f'[data-auto-merge-switch="{s["g_run"]}"]'))
        # Enable allow_auto_merge on both the workflow and the worker: toggle appears even while running.
        self.reg.workflow("sample-task").allow_auto_merge = True
        self.reg.workers["sample-worker"].allow_auto_merge = True
        self.addCleanup(setattr, self.reg.workflow("sample-task"), "allow_auto_merge", False)
        self.addCleanup(setattr, self.reg.workers["sample-worker"], "allow_auto_merge", False)
        self.open("goal-" + s["g_run"])
        self.assertTrue(self.has(f'[data-auto-merge-switch="{s["g_run"]}"]'))
        self.assertTrue(self.has('[data-set-auto-merge="false"].on'))
        self.page.eval('document.querySelector(\'[data-set-auto-merge="true"]\').click(); 1')
        self.page.wait_for("document.querySelector('[data-set-auto-merge=\"true\"]').classList.contains('on')", timeout=5)
        self.assertTrue(self.store.get_goal(s["g_run"])["inputs"]["auto_merge"])
        self.page.eval('document.querySelector(\'[data-set-auto-merge="false"]\').click(); 1')
        self.page.wait_for("document.querySelector('[data-set-auto-merge=\"false\"]').classList.contains('on')", timeout=5)
        self.assertFalse(self.store.get_goal(s["g_run"])["inputs"]["auto_merge"])
        self.no_errors()

    def test_parked_no_manager_workflow_offers_drop_instead_of_resume(self):
        self.reg.workflow("sample-task").manager = False
        self.addCleanup(setattr, self.reg.workflow("sample-task"), "manager", True)
        gid = self.c.post("/v1/goals", {"kind": "sample-part", "title": "No manager parked", "via": "cli",
                                        "inputs": {"part": "nm"}})["goal"]
        self.append("goal.step", {"from": "work", "to": "end.parked", "reason": "job failed"}, goal=gid, source="core")
        self.append("goal.state", {"state": "parked", "reason": "job failed"}, goal=gid, source="core")
        self.open("now")
        self.assertTrue(self.has(f'[data-parked="{gid}"]'))
        self.assertFalse(self.has(f'[data-resume-parked="{gid}"]'))
        self.assertTrue(self.has(f'[data-drop-parked="{gid}"]'))
        self.assertIn("no manager agent", self.text(f'[data-parked="{gid}"]'))
        self.go("goal-" + gid)
        self.assertFalse(self.has(f'[data-resume-parked="{gid}"]'))
        self.assertTrue(self.has(f'[data-drop-parked="{gid}"]'))
        self.no_errors()

    def test_parked_goal_with_manager_offers_resume_and_drop(self):
        gid = self.c.post("/v1/goals", {"kind": "sample-part", "title": "Manager parked", "via": "cli",
                                        "inputs": {"part": "mp"}})["goal"]
        self.append("goal.step", {"from": "work", "to": "manager", "reason": "needs look"}, goal=gid, source="core")
        self.append("goal.state", {"state": "parked", "reason": "nothing left for Roci"}, goal=gid, source="core")
        self.open("now")
        self.assertTrue(self.has(f'[data-parked="{gid}"]'))
        self.assertTrue(self.has(f'[data-resume-parked="{gid}"]'))
        self.assertTrue(self.has(f'[data-drop-parked="{gid}"]'))
        self.go("goal-" + gid)
        self.assertTrue(self.has(f'[data-resume-parked="{gid}"]'))
        self.assertTrue(self.has(f'[data-drop-parked="{gid}"]'))
        self.page.eval(f'window.confirm = () => true; document.querySelector(\'[data-drop-parked="{gid}"]\').click(); 1')
        self.page.wait_for(f'!document.querySelector(\'[data-parked="{gid}"]\')', timeout=5)
        self.assertEqual(self.store.get_goal(gid)["state"], "dropped")
        self.no_errors()

    def test_quick_launch_ask_roci_and_start_goal(self):
        self.open("now")
        # Ask Roci (POST /v1/say)
        self.page.eval('document.querySelector(\'[data-quick-open="ask"]\').click(); 1')
        self.page.wait_for("!!document.querySelector('[data-quick-input=\"say\"]')", timeout=5)
        self.page.eval("""(() => {
          const ta = document.querySelector('[data-quick-input="say"]');
          ta.value = 'Check status from board';
          document.querySelector('[data-quick-submit="say"]').click();
          return 1;
        })()""")
        self.page.wait_for(
            "document.querySelector('[data-chat-history]') && "
            "document.querySelector('[data-chat-history]').textContent.includes('Check status from board') && "
            "document.querySelector('[data-quick-input=\"say\"]').value === ''",
            timeout=5,
        )
        said = [e for e in self.store.events(type="you.said") if e.body.get("text") == "Check status from board"]
        self.assertEqual(len(said), 1)
        self.assertEqual(said[0].body["via"], "board")
        self.page.eval("document.querySelector('.sheet-x').click(); 1")
        self.page.wait_for("document.getElementById('sheet').hidden", timeout=5)
        # Start goal (POST /v1/goals)
        self.page.eval('document.querySelector(\'[data-quick-open="goal"]\').click(); 1')
        self.page.wait_for("!!document.querySelector('[data-quick-field=\"title\"]')", timeout=5)
        self.page.eval("""(() => {
          document.querySelector('[data-quick-field="title"]').value = 'Launched from board';
          document.querySelector('[data-quick-submit="goal"]').click();
          return 1;
        })()""")
        self.page.wait_for("document.getElementById('sheet').hidden && location.hash.startsWith('#goal-G-')", timeout=5)
        gid = self.page.eval("location.hash.slice(6)")
        self.assertEqual(self.store.get_goal(gid)["title"], "Launched from board")
        self.no_errors()
        # Phone width check with the quick sheet open (both tabs) has no sideways overflow.
        self.page.close()
        self.open("now", 390, 844, mobile=True)
        for mode in ("ask", "goal"):
            self.page.eval(f'document.querySelector(\'[data-quick-open="{mode}"]\').click(); 1')
            self.page.wait_for("!!document.querySelector('[data-quick-sheet]')", timeout=5)
            got = json.loads(self.page.eval(OVERFLOW))
            self.assertEqual(got["bad"], [], mode)
            self.page.eval("document.querySelector('.sheet-x').click(); 1")
            self.page.wait_for("document.getElementById('sheet').hidden", timeout=5)
        self.no_errors()

    # --- the form of an intake entry with fields ---------------------------------------------

    def open_start(self, width=1200, height=900, mobile=False):
        self.open("now", width, height, mobile)
        self.page.eval('document.querySelector(\'[data-quick-open="goal"]\').click(); 1')
        self.page.wait_for("!!document.querySelector('[data-quick-field=\"kind\"]')", timeout=5)

    def open_form(self, *size):
        self.open_start(*size)
        self.pick_kind("sample-form")
        self.page.wait_for("!!document.querySelector('[data-quick-form=\"fields\"]')", timeout=5)

    def pick_kind(self, kind):
        self.page.eval("""(() => { const k = document.querySelector('[data-quick-field="kind"]');
          k.value = %s; k.dispatchEvent(new Event('change')); return 1; })()""" % json.dumps(kind))

    def fill(self, **values):
        for name, v in values.items():
            sel = '[data-quick-field="title"]' if name == "title" else f'[data-form-field="{name}"]'
            self.page.eval("""(() => { const el = document.querySelector(%s); el.value = %s;
              el.dispatchEvent(new Event('input', {bubbles: true})); el.dispatchEvent(new Event('change', {bubbles: true}));
              return 1; })()""" % (json.dumps(sel), json.dumps(v)))

    def submit_form(self):
        self.page.eval("document.querySelector('[data-quick-submit=\"goal\"]').click(); 1")

    def field_error(self, name):
        """The message at the field, or '' when none shows."""
        return self.page.eval("""(() => { const e = document.querySelector('[data-field-error="%s"]');
          return e && !e.hidden && e.getClientRects().length ? e.textContent : ''; })()""" % name)

    def test_start_form_on_a_phone_and_a_desktop(self):
        for width, height, mobile in ((390, 844, True), (1440, 900, False)):
            with self.subTest(width=width):
                before = len(self.store.list_goals())
                self.open_form(width, height, mobile)
                got = json.loads(self.page.eval("""JSON.stringify([...document.querySelectorAll('[data-form-field]')]
                    .map((e) => [e.dataset.formField, e.tagName, e.closest('label').querySelector('span').textContent]))"""))
                self.assertEqual(got, [
                    ["ticket", "INPUT", "Ticket"], ["place", "SELECT", "Place"], ["size", "SELECT", "Size (optional)"],
                    ["sources", "TEXTAREA", "Sources (optional), one link per line"], ["owner", "INPUT", "Who asked (optional)"],
                    ["notes", "TEXTAREA", "Notes (optional)"]])
                self.assertFalse(self.has('[data-quick-field="words"]'))     # not the text box as well
                self.assertEqual(json.loads(self.page.eval("""JSON.stringify([...document.querySelectorAll(
                    '[data-form-field="place"] option')].map((o) => o.value))""")), ["", "north", "south"])
                # nothing filled in: a message at each required field, and no goal
                self.submit_form()
                for name in ("title", "ticket", "place"):
                    self.assertTrue(self.field_error(name), name)
                for name in ("size", "sources", "owner", "notes"):
                    self.assertEqual(self.field_error(name), "", name)
                self.assertEqual(self.page.eval("document.activeElement.dataset.quickField"), "title")
                over = json.loads(self.page.eval(OVERFLOW))
                self.assertEqual((over["bad"], over["inner"]), ([], width))
                # a value that is no link stops it too; filling a field in takes its message away
                self.fill(title="From the form", ticket="not a link", place="south",
                          sources="https://example.invalid/a\nnope")
                self.assertEqual((self.field_error("title"), self.field_error("place")), ("", ""))
                self.submit_form()
                self.assertIn("http", self.field_error("ticket"))
                self.assertIn("nope", self.field_error("sources"))
                self.assertEqual(self.page.eval("document.activeElement.dataset.formField"), "ticket")
                self.assertEqual(len(self.store.list_goals()), before)
                self.fill(ticket=" https://example.invalid/t/1 ", notes="First line\nSecond line",
                          sources="https://example.invalid/a\n\n https://example.invalid/b \n")
                self.submit_form()
                self.page.wait_for("document.getElementById('sheet').hidden && location.hash.startsWith('#goal-G-')", timeout=5)
                g = self.store.get_goal(self.page.eval("location.hash.slice(6)"))
                self.assertEqual((g["kind"], g["title"], g["workflow"]), ("sample-form", "From the form", "sample-flow"))
                inputs = {k: v for k, v in g["inputs"].items() if k not in ("agent", "machine")}
                self.assertEqual(inputs, {
                    "ticket": "https://example.invalid/t/1", "place": "south", "size": "", "owner": "",
                    "sources": ["https://example.invalid/a", "https://example.invalid/b"],
                    "notes": "First line\nSecond line"})
                self.assertEqual(g["links"], {"ticket": "https://example.invalid/t/1"})   # only the watched field
                self.no_errors()
                self.page.close()

    def test_a_choice_with_no_options_says_which_config_key_to_set(self):
        self.srv.api.config = parse_config("[pack.sample]\nplaces = []\n")
        self.open_form()
        self.assertIn("[pack.sample] places", self.text('[data-field-hint="place"]'))
        self.assertFalse(self.has('[data-field-hint="size"]'))
        self.no_errors()

    def test_an_entry_without_fields_keeps_the_text_box(self):
        self.open_start()
        self.pick_kind("sample")
        self.page.wait_for("!!document.querySelector('[data-quick-form=\"goal\"]')", timeout=5)
        self.assertTrue(self.has('[data-quick-field="words"]'))
        self.assertFalse(self.has("[data-form-field]"))
        self.fill(title="Plain")
        self.page.eval("document.querySelector('[data-quick-field=\"words\"]').value = 'Some words'; 1")
        self.submit_form()
        self.page.wait_for("document.getElementById('sheet').hidden && location.hash.startsWith('#goal-G-')", timeout=5)
        g = self.store.get_goal(self.page.eval("location.hash.slice(6)"))
        self.assertEqual((g["kind"], g["title"], g["words"], g["links"]), ("sample", "Plain", "Some words", {}))
        self.assertEqual(set(g["inputs"]) - {"agent", "machine"}, set())
        self.no_errors()

    # --- command center: quotas, machines, router choices, PRs, delegation, steering, rules ----

    def seed_command_center(self):
        """Quotas (one healthy probe, one cooldown, one ledger estimate), a capability matrix with
        a second machine offline, two auto-router choices, cost history for build and review, a
        delegated review under the running job, and a PR goal with a tap and a stacked PR."""
        from roci import ids
        s = self.s
        now = ids.utc_now()
        self.reg.workers["sample-worker"].agents = ["codex", "claude"]
        self.c.post("/v1/quotas/report", {"agent": "codex", "account": "acct-a", "machine": "test",
                                          "remaining_pct": 62, "source": "probe",
                                          "resets_at": ids.add_seconds(now, 3 * 3600)})
        self.c.post("/v1/quotas/report", {"agent": "claude", "account": "acct-b", "machine": "test",
                                          "rate_limited": True, "cooldown_s": 5400, "reason": "usage limit hit"})
        for i, (role, cost) in enumerate([("build", 2.0), ("build", 4.0), ("review", 0.5)]):
            self.store.record_usage({"ts": now, "account": "acct-a", "agent": "codex", "machine": "test",
                                     "worker": "sample-worker", "role": role, "job": f"J-90{i}", "cost_usd": cost,
                                     "duration_s": 600, "turns": 9, "tokens": 1000, "outcome": "ok"})
        caps = {"machine": "test", "priority": 0, "ts": now,
                "workers": {"sample-worker": {"cap": 2, "busy": 1, "free": 1, "agents": ["codex"],
                                              "blocked": {"claude": "claude is logged out on test"}}},
                "agents": {"codex": {"logged_in": True}, "claude": {"logged_in": False}}}
        self.store.kv_set("api:caps:test", json.dumps(caps))
        self.store.kv_set("api:machine:test", now)
        self.store.kv_set("api:caps:spare", json.dumps({"machine": "spare", "priority": 5,
                                                        "ts": ids.add_seconds(now, -7200), "workers": {}, "agents": {}}))
        cands = [{"machine": "test", "agent": "codex", "account": "acct-a", "eligible": True, "tier": "primary",
                  "remaining_pct": 62, "reject_reason": None},
                 {"machine": "test", "agent": "claude", "account": "acct-b", "eligible": False, "tier": "rejected",
                  "remaining_pct": 30, "reject_reason": "protected reserve buffer (30% < 40%)"},
                 {"machine": "spare", "agent": "codex", "account": "acct-a", "eligible": False, "tier": "rejected",
                  "reject_reason": "machine spare offline"}]
        a1 = self.store.record_routing_audit({"ts": now, "job": s["j_run"], "goal": s["g_run"], "worker": "sample-worker",
                                              "role": "build", "requested_agent": "auto", "requested_machine": "auto",
                                              "selected_agent": "codex", "selected_machine": "test",
                                              "selected_account": "acct-a", "reason": "selected test/codex (62% left)",
                                              "est_cost_usd": 3.0, "est_pct": 4.5, "candidates": cands})
        self.store.complete_routing_audit(s["j_run"], outcome="ok", actual_duration_s=900, actual_cost_usd=2.4,
                                          completed_at=now)
        self.store.record_routing_audit({"ts": now, "job": "J-999", "goal": s["g_run"], "worker": "sample-worker",
                                         "role": "review", "requested_agent": "auto", "requested_machine": "auto",
                                         "selected_agent": None, "selected_machine": None, "selected_account": None,
                                         "reason": "no eligible candidate (test/claude: in cooldown)",
                                         "est_cost_usd": 0.5, "candidates": cands[1:]})
        # a review delegated from the running job to the other provider
        child = self.append("job.created", {"step": "delegate:review", "kind": "review", "worker": "sample-worker",
                                            "mode": "delegate", "attempt": 1, "agent": "codex", "machine": "test",
                                            "parent_job": s["j_run"],
                                            "inputs": {"role": "review", "parent_job": s["j_run"], "parent_agent": "claude"}},
                            goal=s["g_run"], source="runner:test").body.get("job") or \
            [j for j in self.store.list_jobs(goal=s["g_run"]) if j.get("parent_job") == s["j_run"]][-1]["id"]
        # g1 delivered a PR that waits on review, with a send that needs a tap; g_wait's PR stacks on it
        self.append("goal.fact", {"name": "pr", "value": {"state": "open", "checks": "passing", "review": "approved",
                                                          "url": "https://example.invalid/pr/1"}}, goal=s["g1"])
        e_pr = self.append("effect.requested", {"kind": "note.send", "payload": {"text": "merge?"}, "policy": "tap",
                                                "describe": {"target": "the PR thread", "draft": "Ready to merge"}},
                           goal=s["g1"], key="board-test:pr-tap").body["effect"]
        self.append("goal.fact", {"name": "pr", "value": {"state": "open", "checks": "pending",
                                                          "url": "https://example.invalid/pr/2"}}, goal=s["g_wait"])
        self.append("goal.fact", {"name": "stack_parent", "value": {"id": s["g1"], "title": "Demo split"}}, goal=s["g_wait"])
        return {"audit": a1, "child": child, "e_pr": e_pr}

    def test_workers_show_quotas_cooldown_machines_and_router_choices(self):
        self.seed_command_center()
        self.open("workers", 1440, 900)
        # one slim line per (account, agent) that links to the Usage page: a reading, a cooldown
        self.assertEqual(self.page.eval("document.querySelector('[data-quota-strip]').getAttribute('href')"), "#usage")
        self.assertEqual(self.page.eval("document.querySelector('[data-quota-chip=\"acct-a/codex\"]').dataset.quotaStatus"), "ok")
        self.assertIn("62%", self.text('[data-quota-chip="acct-a/codex"]'))
        self.assertEqual(self.page.eval("document.querySelector('[data-quota-chip=\"acct-b/claude\"]').dataset.quotaStatus"), "cooldown")
        self.assertIn("cooldown", self.text('[data-quota-chip="acct-b/claude"]'))
        self.assertFalse(self.has(".uwin"), "the window cards live on the Usage page")
        # the cooldown is said at the top of the page
        self.assertIn("Claude (acct-b) is in cooldown", self.text("[data-quota-alert]"))
        # machines: online with its slots and agents; the spare is offline
        test_m = self.text("[data-machine=test]")
        self.assertIn("1 / 2 slots busy", test_m)
        self.assertIn("priority 0", test_m)
        self.assertEqual(self.page.eval("document.querySelector('[data-machine-agent=\"test:claude\"]').dataset.loggedIn"), "0")
        self.assertIn("claude is logged out on test", self.text('[data-machine-worker="test:sample-worker"]'))
        self.assertEqual(self.page.eval("document.querySelector('[data-machine=spare]').dataset.online"), "0")
        self.assertIn("Offline", self.text("[data-machine=spare]"))
        # the router's choices fold open, with estimated against actual and why others lost
        self.assertFalse(self.page.eval("document.querySelector('[data-routing-audit]').closest('details').open"))
        self.page.eval("document.querySelector('[data-routing-audit]').closest('details').open = true; 1")
        self.assertTrue(self.has('[data-routing-pick="codex@test"]'))
        pick = self.text('[data-routing-pick="codex@test"]')
        for want in ("est $3.00 (4.5% of quota)", "actual $2.40, 15 min, ok"):
            self.assertIn(want, pick)
        self.page.eval("document.querySelector('[data-routing-pick=\"codex@test\"] details').open = true; 1")
        self.assertIn("protected reserve buffer", self.text('[data-routing-pick="codex@test"] [data-candidate="test:claude"]'))
        self.assertIn("machine spare offline", self.text('[data-routing-pick="codex@test"] [data-candidate="spare:codex"]'))
        self.assertIn("Waited", self.text('[data-routing-pick=""]'))
        # the open fold survives a live refresh
        self.page.eval("document.querySelector('#refresh').click(); 1")
        n = int(self.page.eval("document.body.dataset.renders"))
        self.page.wait_for(f"+document.body.dataset.renders > {n} && !document.body.dataset.loading", timeout=8)
        self.assertTrue(self.page.eval("document.querySelector('[data-routing-audit]').closest('details').open"))
        self.no_errors()

    def test_start_goal_previews_where_auto_will_run(self):
        self.seed_command_center()
        self.open("events")
        # offer the part kind too (the sample pack's intake does not name it)
        self.page.eval("""(() => { const real = window.fetch;
          window.fetch = async (u, o) => {
            const r = await real(u, o);
            if (!String(u).startsWith('v1/workflows')) return r;
            const d = await r.json();
            for (const p of d.packs || []) if (p.name === 'sample') p.intake = (p.intake || []).concat([{kind: 'sample-part', workflow: 'sample-task'}]);
            return new Response(JSON.stringify(d), {status: r.status, headers: r.headers});
          }; return 1; })()""")
        self.go("now")
        self.page.eval('document.querySelector(\'[data-quick-open="goal"]\').click(); 1')
        self.page.wait_for("!!document.querySelector('[data-quick-field=\"kind\"] option[value=\"sample-part\"]')", timeout=5)
        self.page.eval("""(() => { const k = document.querySelector('[data-quick-field="kind"]');
          k.value = 'sample-part'; k.dispatchEvent(new Event('change')); return 1; })()""")
        self.page.wait_for("!!document.querySelector('[data-quick-field=\"machine\"]')", timeout=5)
        machines = json.loads(self.page.eval("JSON.stringify([...document.querySelectorAll('[data-quick-field=\"machine\"] option')].map(o => o.value))"))
        self.assertEqual(machines, ["", "auto", "test"])        # the offline spare is not offered
        self.assertEqual(self.page.eval("document.querySelector('[data-quick-field=agent]').value"), "auto")
        self.page.wait_for("document.querySelector('[data-route-hint]').dataset.routeHint === 'pick'", timeout=5)
        self.assertIn("Auto will pick: Codex on test", self.text("[data-route-hint]"))
        # a kind whose worker the pack picks later says so instead of guessing
        self.page.eval("""(() => { const k = document.querySelector('[data-quick-field="kind"]');
          k.value = 'sample'; k.dispatchEvent(new Event('change')); return 1; })()""")
        self.page.wait_for("document.querySelector('[data-route-hint]').dataset.routeHint === 'later'", timeout=5)
        self.assertIn("pack chooses its worker", self.text("[data-route-hint]"))
        # submitting without touching the agent selector saves Auto explicitly
        self.page.eval("""(() => { document.querySelector('[data-quick-field="title"]').value = 'Auto goal';
          const m = document.querySelector('[data-quick-field="machine"]'); m.value = 'auto';
          document.querySelector('[data-quick-submit="goal"]').click(); return 1; })()""")
        self.page.wait_for("document.getElementById('sheet').hidden && location.hash.startsWith('#goal-G-')", timeout=5)
        g = self.store.get_goal(self.page.eval("location.hash.slice(6)"))
        self.assertEqual((g["inputs"].get("agent"), g["inputs"].get("machine")), ("auto", "auto"))
        self.no_errors()

    def test_goal_nests_delegated_jobs_under_their_parent(self):
        s = self.s
        seeded = self.seed_command_center()
        child = seeded["child"]
        self.open("goal-" + s["g_run"])
        sel = f'[data-job="{s["j_run"]}"] [data-delegated-of="{s["j_run"]}"] [data-delegated-job="{child}"]'
        self.assertTrue(self.has(sel))
        row = self.text(sel)
        for want in ("Review", "Codex on test", "Queued", "sample-worker"):
            self.assertIn(want, row)
        # it is not also a card of its own at the top level
        self.assertFalse(self.page.eval(f"!!document.querySelector('[data-goal] .stack > article[data-job=\"{child}\"]')"))
        self.no_errors()

    def test_now_shows_prs_ready_for_review_with_their_taps_inline(self):
        s = self.s
        seeded = self.seed_command_center()
        self.open("now")
        card = f'[data-col=prs] [data-pr-goal="{s["g1"]}"]'
        self.assertTrue(self.has(card))
        self.assertEqual(self.page.eval(f"document.querySelector('{card}').dataset.prState"), "Ready to merge")
        self.assertEqual(self.page.eval(f"document.querySelector('{card} a.btn').getAttribute('href')"), "https://example.invalid/pr/1")
        self.assertIn("Checks passing", self.text(card))
        self.assertIn("Has 1 PR stacked on it", self.text(card))
        stacked = f'[data-col=prs] [data-pr-goal="{s["g_wait"]}"]'
        self.assertEqual(self.page.eval(f"document.querySelector('{stacked}').dataset.prState"), "Checks running")
        self.assertTrue(self.has(f'{stacked} [data-stack-parent="{s["g1"]}"]'))
        # a goal with a running job is not waiting on its PR
        self.assertFalse(self.has(f'[data-col=prs] [data-pr-goal="{s["g_run"]}"]'))
        # the PR's send waits for the same tap as anywhere else; tapping Send approves it via the board
        tap = f'{card} [data-pr-tap="{seeded["e_pr"]}"]'
        self.assertIn("Send", self.text(tap))
        self.page.eval(f"document.querySelector('{tap} [data-action=approve]').click(); 1")
        self.page.wait_for(f"!document.querySelector('[data-pr-tap=\"{seeded['e_pr']}\"]')", timeout=5)
        taps = [e for e in self.store.events(type="you.tapped") if e.body.get("ref") == seeded["e_pr"]]
        self.assertEqual([(e.source, e.body["option"]) for e in taps], [("board", "approve")])
        self.no_errors()

    def test_saved_pr_check_summaries_render_as_status_text(self):
        goal = self.s["g1"]
        url = "https://example.invalid/pr/1"
        # The checks object saved for the draft PR in the reported screenshot.
        event = self.append("github.pr.changed", {"url": url, "state": "open", "draft": True,
                                                 "checks": {"failed": [], "pending": [], "state": "success", "total": 10}})
        ready = self.s["g_wait"]
        self.append("goal.fact", {"name": "pr", "value": {
            "url": "https://example.invalid/pr/2", "state": "open", "review": "approved",
            "checks": {"state": "pending", "total": 2, "failed": [], "pending": ["build"]},
        }}, goal=ready)

        self.open("now", 390, 844, mobile=True)
        draft_card = f'[data-pr-goal="{goal}"]'
        self.assertIn("Checks passing", self.text(draft_card))
        self.assertTrue(self.has(f'{draft_card}[data-pr-state="Draft"]'))
        self.assertTrue(self.has(f'[data-pr-goal="{ready}"][data-pr-state="Checks running"]'))

        self.go("goal-" + goal)
        self.assertIn("checks passing", self.text(".links p"))
        self.assertEqual(self.text(f'[data-timeline] [data-seq="{event.seq}"] .ev-x'),
                         "open, draft, checks passing")

    def test_goal_session_shows_saved_message_queue(self):
        from ._util import OWNER

        goal, job = self.s["g_run"], self.s["j_run"]
        self.append("session.input.queued", {"job": job, "from": "workflow", "text": "Check the result"},
                    job=job, source="core")
        first = self.append("session.input.queued", {"job": job, "from": OWNER, "text": "First message"},
                            job=job, actor=OWNER, source="board")
        last = self.append("session.input.queued", {"job": job, "from": OWNER, "text": "Second message"},
                           job=job, actor=OWNER, source="board")
        sid = self.store.session_for_job(job)["id"]
        self.append("session.input.sent", {"job": job, "input_seq": first.seq, "session": sid, "turn": 2},
                    job=job, source="runner:test")

        self.open("goal-" + goal, 390, 844, mobile=True)
        self.assertEqual(self.text("[data-session-queue]"), "1 message queued")
        self.append("session.input.sent", {"job": job, "input_seq": last.seq, "session": sid, "turn": 3},
                    job=job, source="runner:test")
        self.page.wait_for("!document.querySelector('[data-session-queue]')", timeout=8)
        self.no_errors()

    def test_goal_session_open_and_quick_steer_keep_the_draft(self):
        s = self.s
        self.open("goal-" + s["g_run"])
        block = f'[data-session-block="{s["g_run"]}"]'
        self.assertTrue(self.has(f'{block} [data-session-open="{s["g_run"]}"]'))
        # the one-line message is folded away until asked for
        self.assertFalse(self.page.eval(f"document.querySelector('{block} [data-steer]').open"))
        self.page.eval(f"document.querySelector('{block} [data-steer] summary').click(); 1")
        self.page.eval(f"""(() => {{ const i = document.querySelector('[data-steer-input="{s['g_run']}"]');
          i.focus(); i.value = 'please also update the notes'; return 1; }})()""")
        # a live refresh keeps the fold open and the draft
        n = int(self.page.eval("document.body.dataset.renders"))
        self.append("job.progress", {"text": "still writing"}, job=s["j_run"], source="runner:test")
        self.page.wait_for(f"+document.body.dataset.renders > {n} && !document.body.dataset.loading", timeout=8)
        self.assertTrue(self.page.eval(f"document.querySelector('{block} [data-steer]').open"))
        self.assertEqual(self.page.eval(f"document.querySelector('[data-steer-input=\"{s['g_run']}\"]').value"),
                         "please also update the notes")
        self.page.eval(f"document.querySelector('[data-steer-form=\"{s['g_run']}\"] button').click(); 1")
        self.page.wait_for(f"document.querySelector('[data-steer-input=\"{s['g_run']}\"]').value === ''", timeout=5)
        queued = [e for e in self.store.events(type="session.input.queued") if "please also update the notes" in (e.body.get("text") or "")]
        self.assertEqual(len(queued), 1)
        self.assertEqual(queued[0].source, "board")
        self.assertEqual(self.text("#toast"), "Message queued. It will go to the session when the agent is idle.")
        # Open asks the talk plan to show the session; the board says what it did
        self.page.eval(f"document.querySelector('[data-session-open=\"{s['g_run']}\"]').click(); 1")
        self.page.wait_for("!document.getElementById('toast').hidden", timeout=5)
        self.no_errors()

    def test_open_session_opens_a_window_shows_the_command_or_says_why_not(self):
        gid, jid = self.s["g_done"], self.s["j_done"]
        conf = '[board]\nopen_terminal = %s\n[runner]\nbackends = ["headless", "tmux"]\n'
        self.srv.api.config = parse_config(conf % "true")
        sid = self.store.session_for_job(jid)["id"]
        self.append("session.closed", {"session": sid, "reason": "test"}, job=jid, source="runner:test")
        self.open("goal-" + gid)
        self.assertIn("Nothing to open", self.text(f'[data-nothing-to-open="{gid}"]'))
        self.assertFalse(self.has(f'[data-session-open="{gid}"]'))
        self.append("session.started", {
            "job": jid, "attempt": 2, "machine": "test", "backend": "headless", "terminal_name": "g-again",
            "agent_host": "claude", "agent_session": "889fde6a-0fc7-43ca-9e43-514fc0a42c98", "cwd": "/tmp",
            "status": "done"}, job=jid, source="runner:test")
        opened = []
        with mock.patch("roci.terminal.supported", lambda: True), \
                mock.patch("roci.terminal.open_window", lambda command, path: opened.append(command)):
            self.page.wait_for(f"!!document.querySelector('[data-session-open=\"{gid}\"]')", timeout=8)
            block = self.text(f'[data-session-block="{gid}"]')
            self.assertIn("without a terminal (headless)", block)
            self.assertNotIn("Herdr", block)
            self.assertFalse(self.has("[data-stale-sessions]"))
            self.page.eval(f"document.querySelector('[data-session-open=\"{gid}\"]').click(); 1")
            self.page.wait_for("!document.getElementById('toast').hidden", timeout=5)
            self.assertEqual(self.text("#toast"), "Opening a Terminal window")
            self.assertEqual(opened, ["cd /tmp && claude --resume 889fde6a-0fc7-43ca-9e43-514fc0a42c98"])
            self.srv.api.config = parse_config(conf % "false")
            self.append("job.progress", {"text": "x"}, job=self.s["j_run"], source="runner:test")
            self.page.wait_for(f"!!document.querySelector('[data-session-command=\"{gid}\"]')", timeout=8)
        self.assertIn("claude --resume 889fde6a", self.text(f'[data-session-command="{gid}"] pre'))
        self.assertTrue(self.has(f'[data-copy-command="{gid}"]'))
        self.no_errors()

    def test_decisions_view_adds_and_removes_standing_rules(self):
        self.open("decisions")
        self.assertEqual(self.page.eval("document.querySelector('[data-rules]').dataset.rules"), "0")
        self.page.eval("""(() => { const i = document.querySelector('[data-rule-input]');
          i.value = 'Ask before touching shared config';
          document.querySelector('[data-rule-form] button').click(); return 1; })()""")
        self.page.wait_for("document.querySelector('[data-rules]') && document.querySelector('[data-rules]').dataset.rules === '1'", timeout=5)
        from roci.agents import rules
        self.assertEqual(rules.texts(self.store), ["Ask before touching shared config"])
        self.assertIn("Ask before touching shared config", self.text("[data-rules]"))
        self.page.eval("window.confirm = () => true; document.querySelector('[data-rule-delete]').click(); 1")
        self.page.wait_for("document.querySelector('[data-rules]') && document.querySelector('[data-rules]').dataset.rules === '0'", timeout=5)
        self.assertEqual(rules.texts(self.store), [])
        self.no_errors()

    def test_command_center_fits_phone_and_desk_in_light_and_dark(self):
        s = self.s
        self.seed_command_center()
        for width, height, mobile in ((390, 844, True), (1440, 900, False)):
            for scheme in ("light", "dark"):
                self.open("now", width, height, mobile=mobile)
                self.browser.send("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-color-scheme", "value": scheme}]},
                                  session=self.page.session)
                bg = self.page.eval("getComputedStyle(document.body).backgroundColor")
                self.assertEqual(bg, "rgb(7, 13, 24)" if scheme == "dark" else "rgb(241, 244, 249)", scheme)
                for view in ("now", "goal-" + s["g_run"], "workers", "decisions"):
                    self.go(view)
                    if view == "workers":
                        self.page.eval("document.querySelector('[data-routing-audit]').closest('details').open = true; 1")
                    if view.startswith("goal-"):
                        self.page.eval("document.querySelector('[data-steer]').open = true; 1")
                    got = json.loads(self.page.eval(OVERFLOW))
                    if mobile:
                        self.assertEqual(got["width"], 390, view)
                    self.assertEqual(got["bad"], [], f"{view} {width}px {scheme}")
                self.no_errors()
                self.page.close()
                self.page = None


@unittest.skipUnless(CHROME, "no Chrome found (or ROCI_SKIP_BROWSER is set)")
class UsageInBrowser(_InBrowser):
    """The Usage page: live limit windows per provider, spend and tokens, filters and refresh."""

    def seed_usage(self):
        from roci import ids
        now = ids.utc_now()
        at = lambda s_: ids.add_seconds(now, s_)
        self.reg.workers["sample-worker"].agents = ["codex", "claude"]

        def win(bucket, label, used, mins, resets, models=(), probed=now, **kw):
            return {"bucket": bucket, "label": label, "used_pct": used, "remaining_pct": 100 - used,
                    "window_minutes": mins, "resets_at": resets, "models": list(models), "source": "live_probe",
                    "probed_at": probed, **kw}
        self.c.post("/v1/quotas/report", {"agent": "codex", "account": "acct-a", "machine": "test", "source": "live_probe",
                                          "remaining_pct": 92, "probed_at": now,
                                          "windows": [win("codex-primary", "Weekly", 8, 10080, at(6 * 86400 + 21 * 3600))]})
        self.c.post("/v1/quotas/report", {"agent": "claude", "account": "acct-b", "machine": "test", "source": "live_probe",
                                          "remaining_pct": 37, "probed_at": now, "windows": [
                                              win("seven_day", "Weekly", 63, 10080, at(18 * 3600 + 23 * 60)),
                                              win("seven_day_fable", "Weekly · Fable", 0, 10080, at(18 * 3600 + 23 * 60), ["Fable"], active=False),
                                              win("five_hour", "5-hour", 90, 300, at(-600))]})
        old = at(-2400)
        self.c.post("/v1/quotas/report", {"agent": "agy", "account": "acct-c", "machine": "spare", "source": "live_probe",
                                          "remaining_pct": 36, "probed_at": old, "windows": [
                                              win("gemini-5h", "Gemini · 5-hour", 64, 300, at(100 * 60), ["Gemini 4 Neon"], probed=old, group="Gemini"),
                                              win("gemini-weekly", "Gemini · Weekly", 55, 10080, at(5 * 86400 + 22 * 3600), ["Gemini 4 Neon"], probed=old, group="Gemini")]})
        rows = [("build", "codex", 2.0, 0, "estimated"), ("build", "codex", 4.0, 1_200_000, "actual"),
                ("review", "claude", 0.5, 300_000, "actual"), ("review", "codex", 0.8, 0, "estimated")]
        for i, (role, ag, cost, tokens, src) in enumerate(rows):
            self.store.record_usage({"ts": now, "account": {"codex": "acct-a", "claude": "acct-b"}[ag], "agent": ag,
                                     "machine": "test", "worker": "sample-worker", "role": role, "job": f"J-80{i}",
                                     "cost_usd": cost, "duration_s": 600, "turns": 9, "tokens": tokens or 600_000,
                                     "input_tokens": tokens * 3 // 4 if src == "actual" else 0,
                                     "output_tokens": tokens // 4 if src == "actual" else 0, "outcome": "ok", "source": src})
        # 30 days of history (older than 24 h): trend-a's builds got costlier this week, trend-b's reviews cheaper
        hist = [("trend-a", "build", "codex", d, 4.0 + (d % 3) * 0.3, 0, "estimated") for d in (28, 25, 22, 19, 16, 13, 10, 9)]
        hist += [("trend-a", "build", "codex", d, 6.2 + (d % 2) * 0.4, 0, "estimated") for d in (6, 4, 3, 2)]
        hist += [("trend-b", "review", "claude", d, 1.0, 120_000, "actual") for d in (27, 21, 15, 12, 8)]
        hist += [("trend-b", "review", "claude", d, 0.6, 80_000, "actual") for d in (5, 4, 2)]
        for i, (w, role, ag, d, cost, tokens, src) in enumerate(hist):
            self.store.record_usage({"ts": at(-d * 86400 - 3600), "account": {"codex": "acct-a", "claude": "acct-b"}[ag], "agent": ag,
                                     "machine": "test", "worker": w, "role": role, "job": f"J-7{i:02d}", "cost_usd": cost,
                                     "duration_s": 900, "turns": 9, "tokens": tokens or 500_000, "input_tokens": tokens * 3 // 4,
                                     "output_tokens": tokens // 4, "outcome": "ok", "source": src})
        caps = {"machine": "test", "priority": 0, "ts": now, "workers": {}, "agents": {"codex": {"logged_in": True}},
                "accounts": {}}
        self.store.kv_set("api:caps:test", json.dumps(caps))
        self.store.kv_set("api:machine:test", now)
        self.store.kv_set("api:caps:spare", json.dumps({"machine": "spare", "priority": 5, "ts": now, "workers": {},
                                                        "agents": {}}))
        self.store.kv_set("api:machine:spare", now)
        self.store.record_routing_audit({"ts": now, "job": "J-801", "worker": "sample-worker", "role": "build",
                                         "requested_agent": "auto", "requested_machine": "auto", "selected_agent": "codex",
                                         "selected_machine": "test", "selected_account": "acct-a", "reason": "selected",
                                         "est_cost_usd": 3.0, "candidates": []})

    def pick(self, key, value):
        self.page.eval(f"(() => {{ const el = document.querySelector('[data-usage-filter={key}]'); el.value = {json.dumps(value)};"
                       " el.dispatchEvent(new Event('change')); return 1; })()")

    def mode(self, key):
        self.page.eval(f"document.querySelector('[data-usage-bar] [data-seg={key}]').click(); 1")
        self.page.wait_for(f"document.querySelector('[data-usage-mode={key}]') && !document.body.dataset.loading", timeout=8)

    def shot(self, name):
        d = os.environ.get("ROCI_SHOTS")
        if d:
            os.makedirs(d, exist_ok=True)
            # the page scrolls inside the app shell, so grow the viewport to the content first
            w, vh, tall, mob = json.loads(self.page.eval("JSON.stringify([innerWidth, innerHeight, Math.max(...[...document.querySelectorAll('*')]"
                                                         ".map((e) => e.scrollHeight)), matchMedia('(pointer: coarse)').matches || innerWidth < 500])"))
            metrics = {"width": w, "deviceScaleFactor": 2 if mob else 1, "mobile": bool(mob)}
            self.browser.send("Emulation.setDeviceMetricsOverride", {**metrics, "height": max(vh, tall)}, session=self.page.session)
            self.page.screenshot(os.path.join(d, name + ".png"))
            self.browser.send("Emulation.setDeviceMetricsOverride", {**metrics, "height": vh}, session=self.page.session)

    def setUp(self):
        super().setUp()
        self.seed_usage()

    def test_usage_limits_show_each_window_with_pace_marker_reset_and_freshness(self):
        self.open("usage", 1440, 900)
        self.page.eval("localStorage.clear(); 1")
        self.assertTrue(self.has('#nav a[data-view=usage].on'))
        # grouped by provider, one card per window
        for ag in ("codex", "claude", "agy"):
            self.assertTrue(self.has(f'[data-usage-provider={ag}]'), ag)
        codex = self.text('[data-window="codex:codex-primary"]')
        self.assertIn("92%", codex)
        self.assertIn("left", codex)
        self.assertIn("6d 2", codex)        # reset pill: 6d 21h (or 6d 20h a minute later)
        self.assertEqual(self.page.eval("document.querySelector('[data-window=\"codex:codex-primary\"] .ubar').getAttribute('aria-valuenow')"), "92")
        # the pace marker sits at 100 - elapsed: ~2% elapsed of the week -> near the right end
        mark = float(self.page.eval("parseFloat(document.querySelector('[data-window=\"codex:codex-primary\"] .ub-mark').style.left)"))
        self.assertGreater(mark, 96)
        self.assertEqual(self.page.eval("document.querySelector('[data-window=\"codex:codex-primary\"]').dataset.pace"), "over")
        self.assertIn("burning fast", codex)
        # claude: 63% used with 89% of the week gone is under pace; the scoped window is shown idle
        claude = self.text('[data-window="claude:seven_day"]')
        self.assertIn("37%", claude)
        self.assertIn("under pace", claude)
        cm = float(self.page.eval("parseFloat(document.querySelector('[data-window=\"claude:seven_day\"] .ub-mark').style.left)"))
        self.assertAlmostEqual(cm, 100 - (100 * (10080 - (18 * 60 + 23)) / 10080), delta=1.5)
        self.assertIn("Weekly · Fable", self.text('[data-window="claude:seven_day_fable"]'))
        self.assertIn("idle", self.text('[data-window="claude:seven_day_fable"]'))
        # a window whose reset passed keeps no number
        exp = self.text('[data-window="claude:five_hour"]')
        self.assertIn("Reset", exp)
        self.assertNotIn("10%", exp)
        self.assertEqual(self.page.eval("document.querySelector('[data-window=\"claude:five_hour\"]').dataset.expired"), "1")
        # freshness: live for codex, stale for agy (read 40 minutes ago)
        self.assertEqual(self.page.eval("document.querySelector('[data-quota=\"acct-a/codex\"] [data-usage-fresh]').dataset.usageFresh"), "live")
        self.assertEqual(self.page.eval("document.querySelector('[data-quota=\"acct-c/agy\"] [data-usage-fresh]').dataset.usageFresh"), "stale")
        self.assertIn("Refresh reads it again", self.text('[data-window="agy:gemini-5h"]'))
        self.shot("usage-limits-1440-light")
        # provider filter
        self.pick("agent", "claude")
        self.page.wait_for("!document.querySelector('[data-usage-provider=codex]') && !!document.querySelector('[data-usage-provider=claude]')", timeout=8)
        self.pick("agent", "")
        # machine filter: the spare machine reads only agy
        self.pick("machine", "spare")
        self.page.wait_for("!document.querySelector('[data-usage-provider=codex]') && !!document.querySelector('[data-usage-provider=agy]')", timeout=8)
        self.pick("machine", "")
        self.page.wait_for("!!document.querySelector('[data-usage-provider=codex]')", timeout=8)
        self.no_errors()

    def test_saved_provider_filter_clears_when_agent_is_disabled(self):
        from roci.config import parse_config

        self.open("usage", 1440, 900)
        self.pick("agent", "agy")
        self.mode("cost")
        cfg = parse_config('[packs]\nagents_off = ["agy"]\n')
        self.srv.api.config = self.srv.api.quotas.config = cfg
        self.page.eval("location.reload(); 1")
        self.page.wait_for(
            "document.querySelector('[data-usage-tile=cost-24h]')?.textContent.includes('$7.30')",
            timeout=8)
        self.assertFalse(self.has('[data-usage-filter=agent] option[value=agy]'))
        self.assertEqual(self.page.eval("document.querySelector('[data-usage-filter=agent]').value"), "")
        self.no_errors()

    def test_usage_refresh_asks_runners_and_redraws(self):
        self.open("usage", 1440, 900)
        n = int(self.page.eval("document.body.dataset.renders"))
        self.page.eval("document.querySelector('[data-usage-refresh]').click(); 1")
        self.page.wait_for("!document.getElementById('toast').hidden", timeout=8)
        self.assertIn("next heartbeat", self.text("#toast"))
        self.page.wait_for(f"+document.body.dataset.renders > {n} && !document.body.dataset.loading", timeout=8)
        self.assertTrue(self.store.kv_get("quota:refresh:test"))
        self.assertTrue(self.store.kv_get("quota:refresh:spare"))
        self.no_errors()

    def test_usage_cost_and_tokens_tabs(self):
        self.open("usage", 1440, 900)
        self.mode("cost")
        self.assertIn("$7.30", self.text('[data-usage-tile=cost-24h]'))
        self.assertIn("4 jobs", self.text('[data-usage-tile=cost-24h]'))
        self.assertIn("Codex", self.text("[data-usage-table=cost-agent]"))
        roles = self.text("[data-usage-table=cost-roles]")
        self.assertIn("build", roles)
        self.assertIn("review", roles)
        self.assertTrue(self.has("[data-usage-routing]"))
        # daily spend columns and one trend row per worker · role · provider
        self.assertEqual(self.page.eval("document.querySelectorAll('[data-usage-chart=cost-daily] .dcol').length"), 30)
        self.assertTrue(self.has("[data-usage-chart=cost-daily] .dseg.est"))
        trend = "document.querySelector('[data-usage-trend=cost]')"
        self.assertEqual(self.page.eval(trend + ".querySelector('.utr[data-trend=up]').textContent.includes('trend-a')"), True)
        self.assertEqual(self.page.eval(trend + ".querySelector('.utr[data-trend=down]').textContent.includes('trend-b')"), True)
        self.assertIn("Costlier this week: trend-a build (Codex)", self.text(".utrend-sum.up"))
        self.assertIn("Cheaper this week: trend-b review", self.text(".utrend-sum.down"))
        # hovering a column shows that day's split
        self.page.eval("(() => { const c = [...document.querySelectorAll('[data-usage-chart=cost-daily] .dcol')].pop();"
                       " c.dispatchEvent(new MouseEvent('mouseenter')); return 1; })()")
        self.assertIn("Today", self.text("[data-usage-chart=cost-daily] .dx"))
        self.assertIn("$7.30", self.text("[data-usage-chart=cost-daily] .ch-tip"))
        self.shot("usage-cost-1440-light")
        self.mode("tokens")
        self.assertIn("2.3M", self.text("[data-usage-tile=tok-actual]"))
        self.assertIn("1.2M", self.text("[data-usage-table=tok-agent]"))
        self.assertEqual(self.page.eval("document.querySelectorAll('[data-usage-chart=tok-daily] .dcol').length"), 30)
        self.assertIn("Fewer tokens this week: trend-b review", self.text(".utrend-sum.down"))
        self.assertIn("not reported", self.page.eval("document.querySelector('[data-usage-trend=tok]').textContent"))
        self.pick("agent", "claude")
        self.page.wait_for("document.querySelector('[data-usage-table=tok-agent]') && !document.querySelector('[data-usage-table=tok-agent]').textContent.includes('Codex')", timeout=8)
        self.assertIn("1.1M", self.text("[data-usage-table=tok-agent]"))
        self.shot("usage-tokens-1440-light")
        # the choice is kept for the next visit
        self.go("now")
        self.go("usage")
        self.assertTrue(self.has("[data-usage-mode=tokens]"))
        self.no_errors()

    def test_usage_fits_phone_and_desk_in_light_and_dark(self):
        for width, height, mobile in ((390, 844, True), (1440, 900, False)):
            for scheme in ("light", "dark"):
                self.open("usage", width, height, mobile=mobile)
                self.browser.send("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-color-scheme", "value": scheme}]},
                                  session=self.page.session)
                for mode in ("limits", "cost", "tokens"):
                    self.mode(mode)
                    got = json.loads(self.page.eval(OVERFLOW))
                    if mobile:
                        self.assertEqual(got["width"], 390, mode)
                    self.assertEqual(got["bad"], [], f"usage {mode} {width}px {scheme}")
                    self.shot(f"usage-{mode}-{width}-{scheme}")
                    self.shot(f"usage-{mode}-{width}-{scheme}")
                self.mode("limits")
                self.no_errors()
                self.page.close()
                self.page = None


@unittest.skipUnless(CHROME, "no Chrome found (or ROCI_SKIP_BROWSER is set)")
class MachinesInBrowser(_InBrowser):
    """The Machines page: collapsible check sections and a single page scroll (no inner section scroll)."""

    def seed_machines(self):
        from roci import ids
        now = ids.utc_now()

        def checks(alt: bool):
            out = []
            for i in range(6):
                out.append({"group": "harness", "name": f"harness-{i}", "state": "ok", "value": "v1.0", "compare": "v1.0"})
            for i in range(6):
                rev = "def456" if (alt and i == 0) else "abc123"
                out.append({"group": "repo", "name": f"repo-{i}", "state": "ok", "value": f"main @ {rev}", "compare": rev})
            for i in range(6):
                out.append({"group": "tool", "name": f"tool-{i}", "state": "ok", "value": "signed in"})
            out.append({"group": "secret", "name": "env.local", "state": "ok", "value": "present", "compare": "1"})
            for i in range(4):
                out.append({"group": "secret", "name": f"env.local · KEY_{i}", "state": "ok", "value": "set", "compare": f"fp{i}"})
            out.append({"group": "queue", "name": "build queue", "state": "ok", "value": "0/2 busy"})
            return out

        for name, prio, alt in (("test", 0, False), ("spare", 5, True)):
            caps = {
                "machine": name, "priority": prio, "ts": now,
                "workers": {"sample-worker": {"cap": 2, "busy": 0}},
                "agents": {"codex": {"logged_in": True}},
                "status": {"ts": now, "checks": checks(alt)},
            }
            self.store.kv_set(f"api:caps:{name}", json.dumps(caps))
            self.store.kv_set(f"api:machine:{name}", now)

    def setUp(self):
        super().setUp()
        self.seed_machines()

    def test_machines_sections_are_collapsible_and_never_scroll_internally(self):
        for width, height, mobile in ((1440, 900, False), (390, 844, True)):
            for scheme in ("light", "dark"):
                self.open("machines", width, height, mobile=mobile)
                self.browser.send("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-color-scheme", "value": scheme}]},
                                  session=self.page.session)
                # Group with a diff starts open; all-good groups start collapsed.
                state = json.loads(self.page.eval(
                    "JSON.stringify(Object.fromEntries([...document.querySelectorAll('details.mc-sec')]"
                    ".map(d => [d.dataset.checkGroup, d.open])))"))
                self.assertEqual(state, {"harness": False, "repo": True, "tool": False, "secret": False, "queue": False})
                # Expand every section (and nested secret keys) so total height exceeds the viewport.
                self.page.eval("document.querySelectorAll('details.mc-sec, .mc-keys details').forEach(d => { d.open = true; }); 1")
                inner_scroll = json.loads(self.page.eval(
                    "JSON.stringify([...document.querySelectorAll('.mc-sec, .mc-sec .fold-b, .mc-twrap')]"
                    ".filter(el => el.scrollHeight > el.clientHeight + 1)"
                    ".map(el => ({cls: el.className, sh: el.scrollHeight, ch: el.clientHeight})))"))
                self.assertEqual(inner_scroll, [], f"inner vertical scroll at {width}px {scheme}")
                if not mobile:
                    page_scroll = json.loads(self.page.eval(
                        "(() => { const p = document.querySelector('#view > .page');"
                        " return JSON.stringify({sh: p.scrollHeight, ch: p.clientHeight}); })()"))
                    self.assertGreater(page_scroll["sh"], page_scroll["ch"], "page itself should hold the single scroll")
                got = json.loads(self.page.eval(OVERFLOW))
                if mobile:
                    self.assertEqual(got["width"], 390)
                self.assertEqual(got["bad"], [], f"machines {width}px {scheme}")
                # Toggle a section closed and verify live refresh preserves open/closed state.
                self.page.eval("document.querySelector('details.mc-sec[data-check-group=\"repo\"] > summary').click(); 1")
                self.assertFalse(self.page.eval("document.querySelector('details.mc-sec[data-check-group=\"repo\"]').open"))
                self.assertTrue(self.page.eval("document.querySelector('details.mc-sec[data-check-group=\"harness\"]').open"))
                n = int(self.page.eval("document.body.dataset.renders"))
                self.page.eval("document.getElementById('refresh').click(); 1")
                self.page.wait_for(f"+document.body.dataset.renders > {n} && !document.body.dataset.loading", timeout=8)
                self.assertFalse(self.page.eval("document.querySelector('details.mc-sec[data-check-group=\"repo\"]').open"))
                self.assertTrue(self.page.eval("document.querySelector('details.mc-sec[data-check-group=\"harness\"]').open"))
                self.no_errors()
                self.page.close()
                self.page = None
