"""Wave 2 board PWA command center upgrades: inline Ask chat history, live terminal peek and
quick-keys, job cancel/retry and safe restart controls, PR merge radar sorting/age pills, and
zero-overflow layout checks at 390px and 1440px in light and dark themes."""

import json
import unittest

from roci import ids
from roci.cli.client import Client
from roci.runtime import restart as restart_mod

from ._cdp import find_chrome
from .test_browser import OVERFLOW, _InBrowser

CHROME = find_chrome()


@unittest.skipUnless(CHROME, "no Chrome found (or ROCI_SKIP_BROWSER is set)")
class AuditWave2Board(_InBrowser):
    def _seed_blocked_question(self, job_id=None, text="Allow running local build command?"):
        jid = job_id or self.s["j_run"]
        qid = self.append(
            "question.asked",
            {
                "text": text,
                "tags": ["approval", "blocked"],
                "blocking": True,
                "tried": "Waiting for approval in terminal.",
                "options": [{"id": "done", "label": "I handled it"}],
            },
            job=jid,
            source="runner:test",
        ).question
        self.append("question.routed", {"to": "you", "note": "needs terminal key"}, question=qid)
        return qid

    def _seed_waiting_job(self):
        gid = self.c.post(
            "/v1/goals",
            {"kind": "sample-part", "title": "Stuck waiting part", "via": "cli", "inputs": {"part": "w"}},
        )["goal"]
        lease = self.c.post("/v1/runner/lease", {"runner": "r1", "machine": "test", "workers": ["sample-worker"]})
        job = next(j for j in lease["jobs"] if j["goal"] == gid)
        jid = job["id"]
        self.append(
            "session.started",
            {
                "job": jid,
                "attempt": 1,
                "machine": "test",
                "backend": "fake",
                "terminal_name": f"g-wait-{jid.lower()}",
                "status": "working",
            },
            job=jid,
            source="runner:test",
        )
        sid = self.store.session_for_job(jid)["id"]
        self.append("job.started", {"session": sid}, job=jid, source="runner:test")
        jc = Client(self.srv.url, token=job["token"])
        qid = jc.post(
            f"/v1/jobs/{jid}/ask",
            {"text": "Blocked waiting on build", "tags": ["risk"], "blocking": True},
        )["question"]
        self.append("question.routed", {"to": "you"}, question=qid)
        return gid, jid, qid

    def _seed_pr_radar(self):
        now = ids.utc_now()
        specs = [
            ("PR fresh 2h", "https://example.invalid/pr/10", -2 * 3600, "approved", "success"),
            ("PR aging 5d", "https://example.invalid/pr/11", -5 * 86400 - 300, "approved", "success"),
            ("PR aging 2d", "https://example.invalid/pr/12", -2 * 86400 - 300, "none", "success"),
        ]
        out = {}
        for title, url, offset_s, review, checks in specs:
            gid = self.c.post(
                "/v1/goals",
                {"kind": "sample", "title": title, "via": "cli", "inputs": {"count": 1, "parts": ["p"]},
                 "links": {"pr": url}},
            )["goal"]
            self.append(
                "goal.fact",
                {"name": "pr", "value": {"url": url, "state": "open", "review": review, "checks": checks}},
                goal=gid,
            )
            ts = ids.add_seconds(now, offset_s)
            with self.store._lock:
                self.store.conn.execute("UPDATE goals SET created = ?, updated = ? WHERE id = ?", (ts, ts, gid))
                self.store.conn.commit()
            out[title] = gid
        return out

    def test_ask_roci_inline_chat_history_and_reply_polling(self):
        # Seed prior conversation turn before opening the board.
        self.c.post("/v1/say", {"text": "Earlier check", "via": "cli"})
        self.append(
            "effect.requested",
            {
                "kind": "telegram.send",
                "policy": "auto",
                "payload": {"kind": "reply", "text": "Earlier everything looked healthy."},
                "describe": {"target": "owner"},
            },
            key="wave2:chat:prior",
        )

        self.open("now")
        self.page.eval('document.querySelector(\'[data-quick-open="ask"]\').click(); 1')
        self.page.wait_for(
            "document.querySelector('[data-chat-history]') && "
            "document.querySelector('[data-chat-history]').textContent.includes('Earlier everything looked healthy.')",
            timeout=5,
        )
        history_text = self.text("[data-chat-history]")
        self.assertIn("Earlier check", history_text)
        self.assertIn("You", history_text)
        self.assertIn("Roci", history_text)

        # Submit a new question; modal stays open, input clears, and message appears inline.
        self.page.eval("""(() => {
          const ta = document.querySelector('[data-quick-input="say"]');
          ta.value = 'Status on TCK-42?';
          document.querySelector('[data-quick-submit="say"]').click();
          return 1;
        })()""")
        self.page.wait_for(
            "!document.getElementById('sheet').hidden && "
            "document.querySelector('[data-quick-input=\"say\"]').value === '' && "
            "document.querySelector('[data-chat-history]').textContent.includes('Status on TCK-42?')",
            timeout=5,
        )

        # When the front door replies, auto-polling shows the reply inline without reopening.
        self.append(
            "effect.requested",
            {
                "kind": "telegram.send",
                "policy": "auto",
                "payload": {"kind": "reply", "text": "TCK-42 is green and ready."},
                "describe": {"target": "owner"},
            },
            key="wave2:chat:reply",
        )
        self.page.wait_for(
            "document.querySelector('[data-chat-history]').textContent.includes('TCK-42 is green and ready.')",
            timeout=6,
        )
        self.no_errors()

    def test_live_terminal_peek_and_quick_keys_on_blocked_question_and_job_cards(self):
        jid = self.s["j_run"]
        gid = self.s["g_run"]
        qid = self._seed_blocked_question(jid)

        # On Now: blocked question card offers Peek + quick-keys.
        self.open("now")
        qcard = f'[data-col=needs] [data-question="{qid}"]'
        self.assertTrue(self.has(f'{qcard} [data-peek-btn="{jid}"]'))
        for key_name in ("y", "enter", "esc", "ctrl-c"):
            self.assertTrue(self.has(f'{qcard} [data-send-key="{key_name}"]'), key_name)

        self.page.eval(f"document.querySelector({json.dumps(qcard + ' [data-peek-btn]')}).click(); 1")
        self.page.wait_for(f"!!document.querySelector({json.dumps(qcard + ' [data-peek-screen]')})", timeout=5)
        screen_text = self.text(f'{qcard} [data-peek-screen="{jid}"]')
        self.assertIn(jid, screen_text)

        # Clicking Send y posts to /v1/jobs/{id}/keys and shows brief inline feedback.
        send_y = json.dumps(qcard + ' [data-send-key="y"]')
        self.page.eval(f"document.querySelector({send_y}).click(); 1")
        self.page.wait_for(
            f"document.querySelector({json.dumps(qcard + ' [data-key-fb]')}).textContent.includes('Sent y')",
            timeout=5,
        )
        send_esc = json.dumps(qcard + ' [data-send-key="esc"]')
        self.page.eval(f"document.querySelector({send_esc}).click(); 1")
        self.page.wait_for(
            f"document.querySelector({json.dumps(qcard + ' [data-key-fb]')}).textContent.includes('Sent Esc')",
            timeout=5,
        )
        queued_keys = [
            e.body.get("keys")
            for e in self.store.events(type="session.input.queued")
            if e.job == jid and e.body.get("keys")
        ]
        self.assertEqual(queued_keys, ["y", "esc"])

        # On Goal page: active job card has Peek drawer that survives a live SSE refresh.
        self.go("goal-" + gid)
        jcard = f'article.job[data-job="{jid}"]'
        self.assertTrue(self.has(f'{jcard} [data-peek-btn="{jid}"]'))
        self.page.eval(f"document.querySelector({json.dumps(jcard + ' [data-peek-btn]')}).click(); 1")
        self.page.wait_for(f"!!document.querySelector({json.dumps(jcard + ' [data-peek-screen]')})", timeout=5)
        r0 = int(self.page.eval("document.body.dataset.renders"))
        self.append("job.progress", {"text": "still running after peek"}, job=jid, source="runner:test")
        self.page.wait_for(f"+document.body.dataset.renders > {r0} && !document.body.dataset.loading", timeout=8)
        self.assertTrue(self.has(f'{jcard} [data-peek-screen="{jid}"]'))

        # On dedicated Job page: Peek drawer renders cleanly.
        self.page.eval(f"location.hash = {json.dumps('job-' + jid)}; 1")
        self.page.wait_for(
            f"document.body.dataset.view === {json.dumps('job:' + jid)} && !document.body.dataset.loading",
            timeout=5,
        )
        self.assertTrue(self.has(f'[data-job-page="{jid}"] [data-peek-btn="{jid}"]'))
        self.page.eval(f"document.querySelector('[data-job-page=\"{jid}\"] [data-peek-btn]').click(); 1")
        self.page.wait_for(f"!!document.querySelector('[data-job-page=\"{jid}\"] [data-peek-screen]')", timeout=5)

        # After answering the blocked question, a running job shows quick-keys inside its Peek drawer.
        self.c.post(f"/v1/questions/{qid}/answer", {"option": "done", "via": "board"})
        self.go("goal-" + gid)
        self.assertTrue(self.has(f'{jcard} [data-peek-drawer] [data-send-key="y"]'))
        self.assertTrue(self.has(f'{jcard} [data-peek-drawer] [data-send-key="ctrl-c"]'))
        self.no_errors()

    def test_cancel_active_job_two_tap_and_retry_waiting_job(self):
        # 1. Two-tap Cancel on an active job cancels only the job, not the goal.
        gid = self.s["g_run"]
        jid = self.s["j_run"]
        self.open("goal-" + gid)
        self.assertTrue(self.has(f'[data-job-cancel="{jid}"]'))
        # Tap 1 arms confirmation without cancelling.
        self.page.eval(f"document.querySelector('[data-job-cancel=\"{jid}\"]').click(); 1")
        self.page.wait_for(f"!!document.querySelector('[data-job-cancel-confirm=\"{jid}\"]')", timeout=5)
        self.assertEqual(self.store.get_job(jid)["state"], "running")
        # Keep disarms cleanly.
        self.page.eval(f"document.querySelector('[data-job-cancel-keep=\"{jid}\"]').click(); 1")
        self.page.wait_for(f"!!document.querySelector('[data-job-cancel=\"{jid}\"]')", timeout=5)
        self.assertEqual(self.store.get_job(jid)["state"], "running")
        # Tap 1 then Tap 2 confirms cancellation.
        self.page.eval(f"document.querySelector('[data-job-cancel=\"{jid}\"]').click(); 1")
        self.page.wait_for(f"!!document.querySelector('[data-job-cancel-confirm=\"{jid}\"]')", timeout=5)
        self.page.eval(f"document.querySelector('[data-job-cancel-confirm=\"{jid}\"]').click(); 1")
        self.page.wait_for(f"!document.querySelector('[data-job-cancel-confirm=\"{jid}\"]') && !document.querySelector('[data-job-cancel=\"{jid}\"]')", timeout=5)
        self.assertEqual(self.store.get_job(jid)["state"], "cancelled")
        cancelled_evs = [e for e in self.store.events(type="job.cancelled") if e.job == jid and e.source == "board"]
        self.assertEqual(len(cancelled_evs), 1)
        board_stops = [e for e in self.store.events(type="goal.state") if e.goal == gid and e.source == "board"]
        self.assertEqual(board_stops, [])

        # 2. Retry is allowed on stuck waiting jobs too.
        w_gid, w_jid, _ = self._seed_waiting_job()
        self.assertEqual(self.store.get_job(w_jid)["state"], "waiting")
        self.go("goal-" + w_gid)
        self.assertTrue(self.has(f'[data-job-retry="{w_jid}"]'))
        self.assertTrue(self.has(f'[data-retry="{w_jid}"]'))
        self.assertIn("Retry waiting job", self.text(f'[data-retry="{w_jid}"]'))
        self.page.eval(f"document.querySelector('[data-job-retry=\"{w_jid}\"]').click(); 1")
        self.page.wait_for(f"!document.querySelector('[data-job-retry=\"{w_jid}\"]')", timeout=5)
        retried = self.store.get_job(w_jid)
        self.assertEqual(retried["state"], "ready")
        self.assertEqual(retried["attempt"], 2)
        self.no_errors()

    def test_safe_restart_on_workers_and_machines(self):
        # Register a runner heartbeat so Machines view renders machine cards + top bar.
        self.c.post("/v1/runner/heartbeat", {"runner": "r1", "machine": "test", "workers": {"sample-worker": {"cap": 2, "busy": 0}}})

        self.open("workers")
        self.assertTrue(self.has('[data-safe-restart][data-restart-queued="0"]'))
        self.assertFalse(self.has("[data-restart-status]"))
        self.page.eval("document.querySelector('[data-safe-restart]').click(); 1")
        self.page.wait_for(
            "document.querySelector('[data-safe-restart]') && "
            "document.querySelector('[data-safe-restart]').dataset.restartQueued === '1' && "
            "!!document.querySelector('[data-restart-status=\"queued\"]')",
            timeout=5,
        )
        self.assertIsNotNone(restart_mod.wanted(self.store))
        self.assertIn("Restart queued", self.text("[data-restart-status]"))

        # Seed a blocker in restart state and verify Machines shows live restart status cleanly.
        self.store.kv_set(
            restart_mod.STATE_KV,
            json.dumps({"at": ids.utc_now(), "safe": False, "blockers": ["J-9 (triage) runs headless"]}),
        )
        self.go("machines")
        self.assertTrue(self.has('[data-machines-bar] [data-safe-restart][data-restart-queued="1"]'))
        self.assertIn("waiting on 1 blocker", self.text('[data-machines-bar] [data-restart-status="queued"]'))
        self.no_errors()

    def test_pr_merge_radar_sorts_oldest_first_with_age_pills(self):
        prs = self._seed_pr_radar()
        self.open("now")
        order = json.loads(
            self.page.eval("JSON.stringify([...document.querySelectorAll('[data-col=prs] [data-pr-goal]')].map(el => el.dataset.prGoal))")
        )
        self.assertEqual(order, [prs["PR aging 5d"], prs["PR aging 2d"], prs["PR fresh 2h"], self.s["g1"]])

        old_pill = f'[data-pr-goal="{prs["PR aging 5d"]}"] [data-pr-age]'
        mid_pill = f'[data-pr-goal="{prs["PR aging 2d"]}"] [data-pr-age]'
        fresh_pill = f'[data-pr-goal="{prs["PR fresh 2h"]}"] [data-pr-age]'
        self.assertEqual(self.text(old_pill), "5d")
        self.assertEqual(self.text(mid_pill), "2d")
        self.assertEqual(self.text(fresh_pill), "2h")
        self.assertTrue(self.page.eval(f"document.querySelector({json.dumps(old_pill)}).classList.contains('warn')"))
        self.assertTrue(self.page.eval(f"document.querySelector({json.dumps(mid_pill)}).classList.contains('warn')"))
        self.assertFalse(self.page.eval(f"document.querySelector({json.dumps(fresh_pill)}).classList.contains('warn')"))
        self.no_errors()

    def test_wave2_zero_overflow_mobile_and_desktop_light_and_dark(self):
        self._seed_pr_radar()
        qid = self._seed_blocked_question(self.s["j_run"])
        self.c.post("/v1/say", {"text": "Check build pipeline", "via": "board"})
        self.append(
            "effect.requested",
            {
                "kind": "telegram.send",
                "policy": "auto",
                "payload": {"kind": "reply", "text": "All checks passing on the long branch name example-feature-branch-001."},
                "describe": {"target": "owner"},
            },
            key="wave2:overflow:reply",
        )
        self.c.post("/v1/runner/heartbeat", {"runner": "r1", "machine": "test", "workers": {"sample-worker": {"cap": 2, "busy": 1}}})
        self.c.post("/v1/restart", {"reason": "overflow check"})

        for width, height, mobile in ((390, 844, True), (1440, 900, False)):
            for scheme in ("light", "dark"):
                self.open("now", width, height, mobile=mobile)
                self.browser.send(
                    "Emulation.setEmulatedMedia",
                    {"features": [{"name": "prefers-color-scheme", "value": scheme}]},
                    session=self.page.session,
                )
                # 1. Now view with blocked question Peek open + PR radar cards.
                qcard = f'[data-col=needs] [data-question="{qid}"]'
                self.page.eval(f"document.querySelector({json.dumps(qcard + ' [data-peek-btn]')}).click(); 1")
                self.page.wait_for(f"!!document.querySelector({json.dumps(qcard + ' [data-peek-screen]')})", timeout=5)
                got = json.loads(self.page.eval(OVERFLOW))
                if mobile:
                    self.assertEqual(got["width"], 390, f"now {scheme}")
                self.assertEqual(got["bad"], [], f"now {width}px {scheme}")

                # 2. Ask Roci modal open with inline chat history.
                self.page.eval('document.querySelector(\'[data-quick-open="ask"]\').click(); 1')
                self.page.wait_for("!!document.querySelector('[data-chat-msg]')", timeout=5)
                got = json.loads(self.page.eval(OVERFLOW))
                self.assertEqual(got["bad"], [], f"ask-sheet {width}px {scheme}")
                self.page.eval("document.querySelector('.sheet-x').click(); 1")
                self.page.wait_for("document.getElementById('sheet').hidden", timeout=5)

                # 3. Goal page with job Peek open and Cancel armed.
                self.go("goal-" + self.s["g_run"])
                jid = self.s["j_run"]
                self.page.eval(f"document.querySelector('article.job[data-job=\"{jid}\"] [data-peek-btn]').click(); 1")
                self.page.wait_for(f"!!document.querySelector('article.job[data-job=\"{jid}\"] [data-peek-screen]')", timeout=5)
                self.page.eval(f"document.querySelector('[data-job-cancel=\"{jid}\"]').click(); 1")
                self.page.wait_for(f"!!document.querySelector('[data-job-cancel-confirm=\"{jid}\"]')", timeout=5)
                got = json.loads(self.page.eval(OVERFLOW))
                self.assertEqual(got["bad"], [], f"goal {width}px {scheme}")

                # 4. Workers and Machines with Safe restart queued status.
                for view in ("workers", "machines"):
                    self.go(view)
                    got = json.loads(self.page.eval(OVERFLOW))
                    self.assertEqual(got["bad"], [], f"{view} {width}px {scheme}")

                self.no_errors()
                self.page.close()
                self.page = None


if __name__ == "__main__":
    unittest.main()
