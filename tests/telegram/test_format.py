"""HTML messages: escaping, splitting, the plain-text fallback, templates, edits, quiet flags,
topics, the command menu, the menu button, samples, and the scrub inside formatted text."""

import io
import unittest

from roci.telegram import html as H
from roci.telegram import render as R
from roci.telegram import samples as S
from roci.telegram.bot import Bot, ConsoleBot, TelegramError, normalize

from ._util import OWNER_ID, PEM, TOKEN_LIKE, World, private, tap

ROCKET = "\U0001F680"
BOARD = "https://board.example/roci/"
GOAL = {"id": "G-3", "title": "Ship <b>it</b> & more", "state": "open", "step": "build",
        "links": {"pr": "https://git.example/o/r/pull/5", "ticket": "ABC-7"}}


def fmt(**kw):
    return R.Fmt(board_url=kw.pop("board_url", BOARD), ticket_url=kw.pop("ticket_url", "https://t.example/i/{id}"),
                 **kw)


class EscapeTest(unittest.TestCase):
    def test_every_special_character(self):
        self.assertEqual(H.esc('a & b < c > d " e \''), "a &amp; b &lt; c &gt; d \" e '")
        self.assertEqual(H.attr('x"y&z<'), "x&quot;y&amp;z&lt;")
        self.assertEqual(H.unesc(H.attr('<a href="x">&amp;</a>')), '<a href="x">&amp;</a>')

    def test_user_text_with_tags_and_ampersands_is_shown_as_text(self):
        f = R.Fmt()
        out = R.finish(R.render_started(GOAL, None, f), 1)
        self.assertIn("Ship &lt;b&gt;it&lt;/b&gt; &amp; more", out.parts[0])
        self.assertIsNone(H.check(out.parts[0]))
        self.assertIn("Ship <b>it</b> & more", H.visible(out.parts[0]))

    def test_rich_escapes_once_and_formats_urls_ids_and_ticks(self):
        h = H.rich('see https://x.example/a?b=1&c="2" and `rm -rf <x>` for ABC-12, G-4 & **bold**')
        self.assertIsNone(H.check(h))
        self.assertIn('<a href="https://x.example/a?b=1&amp;c=">', h)      # a quote ends the URL
        self.assertIn("<code>rm -rf &lt;x&gt;</code>", h)
        self.assertIn("<code>ABC-12</code>", h)
        self.assertIn("<code>G-4</code> &amp; <b>bold</b>", h)
        self.assertNotIn("&amp;amp;", h)

    def test_links_only_http_and_the_url_is_escaped(self):
        self.assertEqual(H.link("javascript:alert(1)", "x"), "x")
        self.assertEqual(H.link("ftp://h/x", "x"), "x")
        self.assertEqual(H.link('https://h/x"onclick="y', "x"), "x")             # quotes are not a URL
        self.assertEqual(H.link("https://h/a?b=1&c=2", "x"), '<a href="https://h/a?b=1&amp;c=2">x</a>')
        self.assertEqual(H.url_label("https://github.com/o/r/pull/12"), "PR #12")
        self.assertEqual(H.url_label("https://linear.app/w/issue/ABC-3/slug"), "ABC-3")
        self.assertEqual(H.url_label("https://acme.atlassian.net/browse/ABC-4"), "ABC-4")
        self.assertEqual(H.url_label("https://jira.example.test/browse/ABC-5?focusedCommentId=1"), "ABC-5")

    def test_to_plain_keeps_link_targets(self):
        h = 'a <b>b</b> <a href="https://h/x?a=1&amp;b=2">PR #1</a> <a href="https://h/y">https://h/y</a>'
        self.assertEqual(H.to_plain(h), "a b PR #1 (https://h/x?a=1&b=2) https://h/y")

    def test_check_finds_broken_markup(self):
        self.assertIsNone(H.check("<b>x <code>y</code></b> <blockquote expandable>z</blockquote>"))
        self.assertIsNotNone(H.check("<b>x"))
        self.assertIsNotNone(H.check("<b>x</i>"))
        self.assertIsNotNone(H.check("<div>x</div>"))
        self.assertIsNotNone(H.check("a < b"))
        self.assertIsNotNone(H.check("<blockquote><blockquote>x</blockquote></blockquote>"))


class SplitTest(unittest.TestCase):
    def test_split_counts_visible_utf16_units_and_reopens_tags(self):
        body = "<b>Title</b>\n" + H.fold(H.esc((ROCKET * 50 + " &<>\n") * 120))
        parts = H.split(body, 1000)
        self.assertGreater(len(parts), 1)
        for p in parts:
            self.assertIsNone(H.check(p), p[:80])
            self.assertLessEqual(H.units(H.visible(p)), 1000)
        self.assertTrue(all(p.startswith("<blockquote expandable>") for p in parts[1:]))
        joined = "".join(H.visible(p) for p in parts)
        self.assertEqual(joined.count(ROCKET), 50 * 120)
        self.assertEqual(joined.count("&<>"), 120)

    def test_entities_are_never_cut(self):
        body = H.esc("&" * 5000)
        parts = H.split(body, 777)
        for p in parts:
            self.assertIsNone(H.check(p))
        self.assertEqual(sum(H.visible(p).count("&") for p in parts), 5000)

    def test_cut_prefers_a_newline_between_blocks(self):
        body = "\n".join(f"<b>{i}</b> " + "x" * 90 for i in range(100))
        parts = H.split(body, 1000)
        for p in parts:
            self.assertTrue(p.startswith("<b>"), p[:20])
            self.assertIsNone(H.check(p))

    def test_finish_long_view_parts_fit_and_buttons_go_once(self):
        e = {"id": "E-1", "kind": "slack.reply", "state": "waiting_tap"}
        out = R.finish(R.render_approval(e, {"target": "#c", "draft": (ROCKET + "<&>") * 3000}, None, R.Fmt()), 9)
        self.assertGreater(len(out.parts), 1)
        for p in out.parts:
            self.assertIsNone(H.check(p))
            self.assertLessEqual(H.units(H.visible(p)), R.TEXT_MAX)
        self.assertEqual(out.rows[0][0]["data"], "t:9:0")


class FakeAPI:
    """Bot API double: refuses parse_mode HTML once with `error` when set."""

    def __init__(self, error=None):
        self.calls, self.error = [], error

    def call(self, method, params=None, timeout=30):
        self.calls.append((method, dict(params or {})))
        if self.error and (params or {}).get("parse_mode") == "HTML":
            e, self.error = self.error, None
            raise e
        return {"message_id": 7}


class BotTest(unittest.TestCase):
    def test_html_send_turns_previews_off_and_sets_parse_mode(self):
        api = FakeAPI()
        Bot(api, OWNER_ID).send("<b>x</b>", html=True, quiet=True, thread=12)
        _, p = api.calls[0]
        self.assertEqual((p["parse_mode"], p["link_preview_options"], p["disable_notification"],
                          p["message_thread_id"]), ("HTML", {"is_disabled": True}, True, 12))

    def test_parse_error_resends_once_as_plain_text(self):
        api = FakeAPI(TelegramError("sendMessage: Bad Request: can't parse entities: unclosed tag", retryable=False))
        b = Bot(api, OWNER_ID)
        mid = b.send('<b>Hi</b> <a href="https://h/x">PR #1</a>', html=True)
        self.assertEqual(mid, 7)
        self.assertEqual([c[1].get("parse_mode") for c in api.calls], ["HTML", None])
        self.assertEqual(api.calls[1][1]["text"], "Hi PR #1 (https://h/x)")
        self.assertEqual(b.fallbacks, 1)

    def test_edit_falls_back_too_and_other_errors_still_raise(self):
        api = FakeAPI(TelegramError("editMessageText: can't parse entities", retryable=False))
        Bot(api, OWNER_ID).edit(5, "<b>x</b>", html=True)
        self.assertEqual([c[1].get("parse_mode") for c in api.calls], ["HTML", None])
        api = FakeAPI(TelegramError("sendMessage: Bad Request: chat not found", retryable=False))
        with self.assertRaises(TelegramError):
            Bot(api, OWNER_ID).send("<b>x</b>", html=True)

    def test_bot_scrub_masks_inside_markup_without_breaking_tags(self):
        api = FakeAPI()
        Bot(api, OWNER_ID, scrub=lambda s: s.replace("hunter2hunter2", "[secret]")).send(
            "<b>pw hunter2hunter2</b>", html=True)
        self.assertEqual(api.calls[0][1]["text"], "<b>pw [secret]</b>")

    def test_buttons_carry_style_and_copy_text(self):
        from roci.telegram.bot import markup
        kb = markup([[{"text": "Send", "data": "t:1:0", "style": "success"},
                      {"text": "Skip", "data": "t:1:1", "style": "bogus"}],
                     [{"text": "Copy command", "copy": "codex login"}]])["inline_keyboard"]
        self.assertEqual(kb[0][0]["style"], "success")
        self.assertNotIn("style", kb[0][1])
        self.assertEqual(kb[1][0]["copy_text"], {"text": "codex login"})

    def test_setup_calls(self):
        api = FakeAPI()
        b = Bot(api, OWNER_ID)
        b.set_commands(R.COMMAND_MENU)
        b.set_menu_board(BOARD)
        b.create_topic("G-1 " + "x" * 300)
        names = [c[0] for c in api.calls]
        self.assertEqual(names, ["setMyCommands", "setChatMenuButton", "createForumTopic"])
        self.assertEqual(api.calls[0][1]["scope"], {"type": "chat", "chat_id": OWNER_ID})
        self.assertEqual([c["command"] for c in api.calls[0][1]["commands"]],
                         ["now", "goals", "pause", "resume", "stop", "edit",
                          "screen", "retry", "cancel", "quotas", "machines", "rules", "help"])
        self.assertEqual(api.calls[1][1]["menu_button"], {"type": "web_app", "text": "Board", "web_app": {"url": BOARD}})
        self.assertEqual(len(api.calls[2][1]["name"]), 128)
        with self.assertRaises(ValueError):
            b.set_menu_board("http://plain/")

    def test_console_bot_falls_back_like_telegram(self):
        b = ConsoleBot()
        b.send("<b>broken", html=True)
        self.assertTrue(b.sent[-1]["fallback"])
        b.send("<b>ok</b>", html=True)
        self.assertEqual((b.sent[-1]["text"], b.sent[-1]["html"]), ("ok", "<b>ok</b>"))

    def test_normalize_keeps_the_topic_id(self):
        u = private(1, "hi", message_thread_id=55, is_topic_message=True)
        self.assertEqual(normalize(u, OWNER_ID)["thread"], 55)
        self.assertIsNone(normalize(private(2, "hi"), OWNER_ID)["thread"])
        self.assertIsNone(normalize(private(3, "hi", from_id=999), OWNER_ID))      # the whitelist first


class TemplateTest(unittest.TestCase):
    def setUp(self):
        self.f = fmt()

    def html(self, view):
        out = R.finish(view, 1)
        for p in out.parts:
            self.assertIsNone(H.check(p), p)
        return out.parts[0], out

    def test_question(self):
        q = {"id": "Q-2", "state": "open", "text": "Which?", "options": [
            {"id": "A", "label": "Left", "recommended": True}, {"id": "B", "label": "Right"}]}
        h, out = self.html(R.render_question(q, GOAL, self.f))
        self.assertTrue(h.startswith("❓ <b>Question <code>Q-2</code></b>\n<code>G-3</code> "))
        self.assertIn("<b>A.</b> Left <i>(recommended)</i>", h)
        self.assertEqual(out.rows[0][0].get("style"), "primary")
        self.assertIn(f'<a href="{BOARD}#goal-G-3">Board</a>', h)
        self.assertNotIn("<blockquote expandable>", h)
        self.assertNotIn("Tapping an option only replies to the paused session", h)

    def test_question_from_job_shows_paused_session_action_cue_and_option_effects(self):
        q = {"id": "Q-9", "job": "J-7", "state": "open", "text": "Which copy?", "options": [
            {"id": "a", "label": "Show fee + time", "effect": "Writes local draft contracts only", "recommended": True},
            {"id": "b", "label": "Hold", "effect": "Ends without tickets"}]}
        h, _ = self.html(R.render_question(q, GOAL, self.f))
        self.assertIn("<b>a.</b> Show fee + time — Writes local draft contracts only <i>(recommended)</i>", h)
        self.assertIn("<b>b.</b> Hold — Ends without tickets", h)
        self.assertIn("Tapping an option only replies to the paused session; external writes still ask separately.", h)
        # Blocked terminal-key cards do not show the paused-session option cue
        q_blocked = dict(q, tags=["blocked"])
        hb, _ = self.html(R.render_question(q_blocked, GOAL, self.f))
        self.assertNotIn("Tapping an option only replies to the paused session", hb)

    def test_question_context_with_parent_and_ticket_title(self):
        goal = {"id": "G-4", "title": "ABC-7", "state": "open",
                "facts": {"ticket": {"ticket": "ABC-7", "title": "Fix balance parsing"}},
                "inputs": {"mc": "balance-fix"}}
        q = {"id": "Q-3", "state": "open", "text": "Treat null as zero?",
             "parent_id": "G-1", "parent_title": "Ship wallet redesign",
             "options": [{"id": "A", "label": "Yes"}]}
        h, _ = self.html(R.render_question(q, goal, self.f))
        lines = h.split("\n")
        self.assertEqual(lines[1], "<code>G-4</code> ABC-7 — Fix balance parsing")
        self.assertEqual(lines[2], "<i>Part of:</i> Ship wallet redesign")

        # Without parent_title, falls back to goal.inputs.mc as Task
        q_no_parent = {"id": "Q-4", "state": "open", "text": "Treat null as zero?"}
        h2, _ = self.html(R.render_question(q_no_parent, goal, self.f))
        self.assertIn("\n<i>Task:</i> balance-fix\n", h2)

        # Ticket title already in goal.title is not duplicated
        goal_dup = dict(goal, title="ABC-7: Fix balance parsing")
        h3, _ = self.html(R.render_question(q_no_parent, goal_dup, self.f))
        self.assertEqual(h3.split("\n")[1], "<code>G-4</code> ABC-7: Fix balance parsing")

    def test_question_short_text_unfolded_and_tried_always_folded(self):
        q = {"id": "Q-5", "state": "open", "text": "Short question on one line?",
             "tried": "Checked logs.", "options": [{"id": "A", "label": "Go"}]}
        h, _ = self.html(R.render_question(q, GOAL, self.f))
        self.assertIn("Short question on one line?", h)
        self.assertIn("<i>Tried:</i>\n<blockquote expandable>Checked logs.</blockquote>", h)
        # Only Tried is folded, not the short question text
        self.assertEqual(h.count("<blockquote expandable>"), 1)

    def test_question_long_text_splits_into_lead_and_fold(self):
        # Multi-paragraph long text: first paragraph stays above the fold, rest folded
        first = "Should we keep the legacy parser path for older clients?"
        second = "Background: " + ("detail " * 60).strip()
        q = {"id": "Q-6", "state": "open", "text": f"{first}\n\n{second}",
             "tried": "Ran test suite.", "options": [{"id": "A", "label": "Keep"}]}
        h, _ = self.html(R.render_question(q, GOAL, self.f))
        self.assertIn(first, h)
        self.assertLess(h.index(first), h.index("<blockquote expandable>"))
        self.assertIn(f"<blockquote expandable>{second}</blockquote>", h)
        self.assertIn("<i>Tried:</i>\n<blockquote expandable>Ran test suite.</blockquote>", h)
        self.assertEqual(h.count("<blockquote expandable>"), 2)

        # Single long paragraph without blank lines: split cleanly at sentence/word boundary
        single = ("Sentence one explains the problem clearly. " * 12).strip()
        q2 = {"id": "Q-7", "state": "open", "text": single, "options": [{"id": "A", "label": "Ok"}]}
        h2, _ = self.html(R.render_question(q2, GOAL, self.f))
        self.assertEqual(h2.count("<blockquote expandable>"), 1)
        lead_part, folded_part = h2.split("<blockquote expandable>", 1)
        self.assertIn("Sentence one explains the problem clearly.", lead_part)
        self.assertIn("Sentence one explains the problem clearly.", folded_part)

        # Many short lines (> 5 newlines) also fold even if under 350 units
        many_lines = "\n".join(f"Line {i}" for i in range(1, 9))
        q3 = {"id": "Q-8", "state": "open", "text": many_lines}
        h3, _ = self.html(R.render_question(q3, GOAL, self.f))
        self.assertEqual(h3.count("<blockquote expandable>"), 1)
        self.assertLess(h3.index("Line 1"), h3.index("<blockquote expandable>"))
        self.assertIn("Line 8", h3.split("<blockquote expandable>", 1)[1])

    def test_question_renders_pros_cons_and_hides_ask_json_tried_noise(self):
        q = {
            "id": "Q-9", "state": "open",
            "text": "Need a quick call on Test 0.",
            "tried": "DEMO-42 run asked in logs/ask.json",
            "options": [
                {"id": "a", "label": "Let agent handle it", "recommended": True,
                 "effect": "Opens min loan and closes it.",
                 "pros": "Hands-off", "cons": "Few cents in fees"},
            ],
        }
        h, _ = self.html(R.render_question(q, GOAL, self.f))
        self.assertNotIn("logs/ask.json", h)
        self.assertNotIn("<i>Tried:</i>", h)
        self.assertIn("+ Hands-off", h)
        self.assertIn("- Few cents in fees", h)

    def test_approval(self):
        h, out = self.html(R.render_approval({"id": "E-1", "kind": "slack.reply", "state": "waiting_tap"},
                                             {"target": "#c", "draft": "hi <there>"}, GOAL, self.f))
        self.assertTrue(h.startswith("✍️ <b>Approve <code>slack.reply</code> <code>E-1</code></b>"))
        self.assertIn("<blockquote>hi &lt;there&gt;</blockquote>", h)
        self.assertEqual([(b["text"], b.get("style")) for b in out.rows[0]], [("Send", "success"), ("Skip", None)])
        long_ = R.render_approval({"id": "E-1", "kind": "k", "state": "waiting_tap"}, {"draft": "x\n" * 50}, None,
                                  self.f)
        self.assertIn("<blockquote expandable>", long_.text)

    def test_approval_preview_is_visible_above_the_folded_draft(self):
        h, out = self.html(R.render_approval(
            {"id": "E-1", "kind": "note.send", "state": "waiting_tap"},
            {"target": "notes", "preview": "First <item>\nSecond item", "draft": "Details\n" * 20},
            GOAL, self.f))
        self.assertLess(h.index("First &lt;item&gt;\nSecond item"), h.index("<blockquote expandable>"))
        self.assertEqual(out.rows[0][0]["text"], "Send")

    def test_goal_card_follows_the_goal(self):
        h, out = self.html(R.render_started(GOAL, None, self.f))
        self.assertTrue(h.startswith(f"{ROCKET} <b>Started <code>G-3</code></b>\n"))
        self.assertIn('<a href="https://git.example/o/r/pull/5">PR #5</a>', h)
        self.assertIn('<a href="https://t.example/i/ABC-7">ABC-7</a>', h)
        self.assertEqual(out.rows[0][0]["style"], "danger")
        review = R.render_started(dict(GOAL, step="review"), None, self.f).text
        self.assertTrue(review.startswith("\U0001F440 <b>In review"))
        merged = R.render_started(dict(GOAL, state="done", facts={"pr": {"state": "merged"}}), None, self.f)
        self.assertTrue(merged.text.startswith("✅ <b>Merged"))
        self.assertEqual(merged.buttons, [])

    def test_adopted_notice(self):
        v = R.render_started(GOAL, "Adopted, not started: Roci started nothing.", self.f)
        self.assertTrue(v.text.startswith("\U0001F4E5 <b>Adopted, not started <code>G-3</code></b>"))
        self.assertIn("Roci started nothing.", v.text)
        self.assertEqual([b["label"] for b in v.buttons], ["Stop"])

    def test_pr_ready_result_problem(self):
        job = {"id": "J-1", "goal": "G-3", "result": {"summary": "done `x`", "outputs": [
            {"name": "PR", "url": "https://git.example/o/r/pull/5"}]}}
        h, out = self.html(R.render_pr_ready(job, GOAL, self.f))
        self.assertTrue(h.startswith("\U0001F500 <b>PR ready <code>G-3</code></b>"))
        self.assertEqual(out.rows, [[{"text": "Open PR", "url": "https://git.example/o/r/pull/5"}]])
        h, _ = self.html(R.render_result(dict(GOAL, state="done"), {"result": {
            "verdict": "failed", "summary": "no", "needs_you": [{"tag": "device", "text": "try"}]}}, self.f))
        self.assertTrue(h.startswith("❌ <b>Failed <code>G-3</code></b>"))
        self.assertIn("<b>Needs you</b> (device): try", h)
        done = dict(GOAL, state="done", facts={"progress": "All 3 tickets are merged."})
        h, _ = self.html(R.render_result(done, {"result": {"summary": "The third is ready."}}, self.f))
        self.assertIn("All 3 tickets are merged.", h, "what the workflow says of the goal, not its last job")
        self.assertNotIn("The third is ready.", h)
        h, _ = self.html(R.render_problem("Runner m1 paused: disk full", "", self.f))
        self.assertTrue(h.startswith("⚠️ <b>Problem</b>\nRunner m1 paused"))
        h, _ = self.html(R.render_problem("Runner m1 paused: disk full", "Resumed.", self.f))
        self.assertTrue(h.startswith("✅ <b>Resolved</b>"))
        self.assertTrue(h.endswith("<i>Resumed.</i>"))

    def test_login_needed(self):
        text = ("Codex is logged out on m5: its jobs wait (none is started or resumed). Run `codex login` "
                "on m5; they go on by themselves after the login.")
        h, out = self.html(R.render_problem(text, "", self.f))
        self.assertTrue(h.startswith("\U0001F511 <b>Login needed: Codex on <code>m5</code></b>"))
        self.assertIn("\n<code>codex login</code>", h)
        self.assertEqual(out.rows, [[{"text": "Copy command", "copy": "codex login"}]])
        h, out = self.html(R.render_problem(text, "Resumed.", self.f))
        self.assertTrue(h.startswith("✅ <b>Logged in again"))
        self.assertEqual(out.rows, [])

    def test_send_cards(self):
        brief = R.render_send({"kind": "brief", "text": "- G-1 runs\n- nothing waits"}, self.f)
        self.assertTrue(brief.quiet)
        self.assertEqual(brief.text, "☀️ <b>Daily brief</b>\n• <code>G-1</code> runs\n• nothing waits")
        stack = R.render_send({"kind": "result", "status": "stack", "title": "Stack ready, merge bottom-up",
                               "items": ["ABC-1 https://g/o/r/pull/1", "ABC-2 https://g/o/r/pull/2"],
                               "body": "Everything is green.", "text": "plain copy"}, self.f)
        self.assertFalse(stack.quiet)
        self.assertEqual(stack.text.split("\n"), [
            "\U0001F4DA <b>Stack ready, merge bottom-up</b>",
            '<b>1.</b> <code>ABC-1</code> <a href="https://g/o/r/pull/1">PR #1</a>',
            '<b>2.</b> <code>ABC-2</code> <a href="https://g/o/r/pull/2">PR #2</a>',
            "Everything is green."])
        chain = R.render_send({"kind": "result", "status": "chain", "title": "Auto-merge chain G-1 finished",
                               "items": ["a"], "detail": "Try on device:\n- x", "text": "t"}, self.f)
        self.assertIn("<blockquote expandable>Try on device:\n• x</blockquote>", chain.text)
        note = R.render_send({"kind": "notify", "text": "Heads up\nthe build is slow"}, self.f)
        self.assertEqual(note.text, "\U0001F514 <b>Heads up</b>\nthe build is slow")

    def test_custom_emoji_only_with_a_map(self):
        f = fmt(custom_emoji={"started": "5368324170671202286", "question": "not-a-number"})
        self.assertTrue(R.render_started(GOAL, None, f).text.startswith(
            f'<tg-emoji emoji-id="5368324170671202286">{ROCKET}</tg-emoji> <b>'))
        self.assertTrue(R.render_question({"id": "Q-1", "state": "open", "text": "x"}, None, f).text
                        .startswith("❓ <b>"))


class ScrubFormattedTest(unittest.TestCase):
    def test_secrets_inside_formatted_text_are_masked_and_tags_survive(self):
        f = R.Fmt()
        for bad in (TOKEN_LIKE, PEM, "ghp_" + "a" * 36, "api_token: abcdefghijklmnopqrstuv"):
            views = [R.render_question({"id": "Q-1", "state": "open", "text": f"<b>{bad}</b>", "tried": bad,
                                        "options": [{"id": "A", "label": bad}]}, dict(GOAL, title=bad), f),
                     R.render_started(dict(GOAL, title=bad), f"Head: {bad}", f),
                     R.render_send({"kind": "result", "title": bad, "items": [bad], "detail": bad, "text": bad}, f),
                     R.render_problem(f"x is logged out on m5: `{bad}`", "", f)]
            for v in views:
                out = R.finish(v, 1)
                blob = "\n".join(out.parts) + str(out.rows)
                self.assertNotIn("abcdefghijklmnopqrstuv", blob)
                self.assertNotIn("AAEexample", blob)
                self.assertNotIn("MIIEexample", blob)
                self.assertNotIn("a" * 36, blob)
                for p in out.parts:
                    self.assertIsNone(H.check(p), p)

    def test_final_scrub_never_cuts_a_tag(self):
        # The assignment pattern would run on through `</b>` if it saw the raw markup.
        raw = "<b>password: abcdefghijklmnop</b> <code>x</code>"
        out = H.scrub_html(raw, lambda s: R._scrubbed(R.default_scrub, s))
        self.assertEqual(out, "<b>password: [secret]</b> <code>x</code>")

    def test_a_link_whose_url_holds_a_secret_is_left_out(self):
        f = R.Fmt()
        line = f.links_line({"id": "G-1", "links": {"pr": "https://h/x?token=" + TOKEN_LIKE}})
        self.assertNotIn("AAEexample", line)


class ServiceFormatTest(unittest.TestCase):
    def test_every_message_is_html_and_valid(self):
        w = World(self)
        gid = w.goal(title="Ship <it>")
        w.ask(gid)
        w.svc.sync()
        for m in w.bot.sent:
            self.assertIsNotNone(m["html"])
            self.assertIsNone(H.check(m["html"]))
        self.assertIn("Ship &lt;it&gt;", w.bot.sent[0]["html"])

    def test_goal_card_is_edited_on_step_and_fact(self):
        w = World(self)
        gid = w.goal(title="Build it")
        w.svc.sync()
        n_sent = len(w.bot.sent)
        w.record("goal.step", {"from": "wait_go", "to": "review"}, goal=gid, actor="core")
        w.svc.sync()
        self.assertTrue(w.bot.edits[-1]["text"].startswith("\U0001F440 In review"))
        w.record("goal.fact", {"name": "pr", "value": {"state": "merged"}}, goal=gid, actor="core")
        w.record("goal.state", {"state": "done", "reason": "merged"}, goal=gid, actor="core")
        w.svc.sync()
        row = w.svc.find(gid, "started")
        card_edits = [e for e in w.bot.edits if e["msg_id"] == row["msg_id"]]
        self.assertTrue(card_edits[-1]["text"].startswith("✅ Merged"))
        self.assertEqual(len([m for m in w.bot.sent if m["text"].startswith(("\U0001F680", "\U0001F440"))]), 1)
        self.assertGreater(len(w.bot.sent), n_sent)          # the result message still goes out
        n = len(w.bot.edits)
        w.svc.sync()
        self.assertEqual(len(w.bot.edits), n)                  # no change, no edit

    def test_login_problem_is_edited_to_resumed_and_rings_once(self):
        w = World(self)
        text = "Claude is logged out on m5: its jobs wait. Run `claude auth login` on m5."
        w.record("core.paused", {"scope": "runner:m5:claude", "reason": text, "text": text}, actor="runner:m5")
        w.svc.sync()
        [m] = w.bot.sent
        self.assertTrue(m["text"].startswith("\U0001F511 Login needed: Claude on m5"))
        self.assertFalse(m["quiet"])
        w.record("core.resumed", {"scope": "runner:m5:claude"}, actor="runner:m5")
        w.svc.sync()
        self.assertEqual(len(w.bot.sent), 1)
        self.assertTrue(w.bot.edits[-1]["text"].startswith("✅ Logged in again"))
        self.assertTrue(w.bot.edits[-1]["text"].endswith("Resumed."))

    def test_quiet_flags(self):
        w = World(self)
        gid = w.goal(title="Build it")
        w.ask(gid)
        w.svc.sync()
        by_kind = {r["kind"]: r for r in w.svc._rows("SELECT * FROM tg_sent")}
        sent = {m["msg_id"]: m for m in w.bot.sent}
        self.assertTrue(sent[by_kind["started"]["msg_id"]]["quiet"])
        self.assertFalse(sent[by_kind["question"]["msg_id"]]["quiet"])
        for kind, quiet in (("brief", True), ("progress", True), ("resumed", True), ("notify", True),
                            ("problem", False), ("result", False), ("reply", False)):
            self.assertEqual(R.render_send({"kind": kind, "text": "x"}).quiet, quiet, kind)
        self.assertFalse(R.render_send({"kind": "notify", "text": "x", "quiet": False}).quiet)
        self.assertTrue(R.render_send({"kind": "result", "text": "x", "quiet": True}).quiet)

    def test_help_mentions_the_board_only_when_the_menu_button_is_on(self):
        w = World(self, cfg=cfg_with(f'board_url = "{BOARD}"\n'))
        self.assertNotIn("tailnet", w.svc.help_text)


def cfg_with(lines: str):
    from roci.config import parse_config
    return parse_config(f"[telegram]\nuser_id = {OWNER_ID}\nquiet = \"23:00-07:30\"\n{lines}"
                        "[schedule]\ntz = \"UTC\"\n")


class SetupTest(unittest.TestCase):
    def test_command_menu_is_set_for_his_chat_and_failure_is_not_fatal(self):
        w = World(self, cfg=cfg_with(""))
        w.bot.user_id = OWNER_ID
        w.svc.setup()
        [(name, body)] = w.bot.calls
        self.assertEqual(name, "setMyCommands")
        self.assertEqual(body["scope"], {"type": "chat", "chat_id": OWNER_ID})
        self.assertEqual(body["commands"], ["now", "goals", "pause", "resume", "stop", "edit",
                                            "screen", "retry", "cancel", "quotas", "machines", "rules", "help"])
        for c in body["commands"]:
            self.assertIn(f"/{c}", R.HELP)

        def boom(*_):
            raise TelegramError("setMyCommands: network error")
        w.bot.set_commands = boom
        w.svc.log.disabled = True
        self.addCleanup(setattr, w.svc.log, "disabled", False)
        w.svc.setup()                                           # logged, not raised

    def test_menu_button_only_when_asked_and_https(self):
        w = World(self, cfg=cfg_with(f'board_url = "{BOARD}"\nmenu_board = true\n'))
        w.svc.setup()
        self.assertIn(("setChatMenuButton", {"url": BOARD, "text": "Board"}), w.bot.calls)
        self.assertIn("tailnet", w.svc.help_text)
        w = World(self, cfg=cfg_with(f'board_url = "{BOARD}"\n'))
        w.svc.setup()
        self.assertNotIn("setChatMenuButton", [c[0] for c in w.bot.calls])
        w = World(self, cfg=cfg_with('board_url = "http://plain/"\nmenu_board = true\n'))
        w.svc.log.disabled = True
        self.addCleanup(setattr, w.svc.log, "disabled", False)
        w.svc.setup()
        self.assertNotIn("setChatMenuButton", [c[0] for c in w.bot.calls])

    def test_set_my_settings_is_never_called(self):
        w = World(self, cfg=cfg_with("topics = true\nmenu_board = true\n"))
        w.svc.setup()
        self.assertNotIn("setMySettings", [c[0] for c in w.bot.calls])


class TopicsTest(unittest.TestCase):
    def world(self, topics=True, enabled=True):
        w = World(self, cfg=cfg_with("topics = true\n" if topics else ""))
        w.bot.topics = enabled
        w.svc.setup()
        return w

    def test_off_by_default_and_off_when_the_bot_has_no_topics(self):
        for w in (self.world(topics=False), self.world(enabled=False)):
            gid = w.goal(title="Build it")
            w.ask(gid)
            w.svc.sync()
            self.assertTrue(all(m["thread"] is None for m in w.bot.sent))
            self.assertNotIn("createForumTopic", [c[0] for c in w.bot.calls])

    def test_a_goal_gets_a_topic_and_its_messages_go_there(self):
        w = self.world()
        gid = w.goal(title="Build it")
        w.svc.sync()
        [(name, body)] = [c for c in w.bot.calls if c[0] == "createForumTopic"]
        self.assertEqual(body["name"], f"{gid} Build it")
        tid = body["id"]
        qid = w.ask(gid)
        w.svc.sync()
        self.assertEqual({m["thread"] for m in w.bot.sent}, {tid})
        self.assertEqual(w.svc.find(qid, "question")["ref"], qid)
        other = w.goal(title="scheduled", actor="core", source="trigger:schedule")   # no card: no topic
        w.ask(other, key="k:other")
        w.svc.sync()
        self.assertIsNone(w.bot.sent[-1]["thread"])
        self.assertEqual(len([c for c in w.bot.calls if c[0] == "createForumTopic"]), 1)

    def test_text_in_a_topic_routes_like_a_reply_to_the_goal_card(self):
        w = self.world()
        gid = w.goal(title="Build it")
        w.svc.sync()
        tid = w.bot.sent[0]["thread"]
        w.feed(private(40, "  use the <b>other</b> API  ", message_thread_id=tid, is_topic_message=True))
        [ev] = w.store.events(type="you.said")
        self.assertEqual(ev.body, {"text": "  use the <b>other</b> API  ", "via": "telegram", "reply_to": gid})
        w.feed(private(41, "plain", message_thread_id=9999, is_topic_message=True))   # unknown topic
        self.assertNotIn("reply_to", w.store.events(type="you.said")[-1].body)
        row = w.svc.find(gid, "started")
        w.feed(tap(42, f"t:{row['id']}:0", row["msg_id"]))                           # taps unchanged
        self.assertEqual(w.store.get_goal(gid)["state"], "dropped")

    def test_a_gone_topic_falls_back_to_the_main_chat(self):
        w = self.world()
        gid = w.goal(title="Build it")
        w.svc.sync()
        tid = w.bot.sent[0]["thread"]
        w.bot.gone.add(tid)
        w.svc.log.disabled = True
        self.addCleanup(setattr, w.svc.log, "disabled", False)
        w.ask(gid)
        w.svc.sync()
        self.assertIsNone(w.bot.sent[-1]["thread"])
        self.assertEqual(w.store.kv_get(f"telegram:topic:{gid}"), "gone")
        w.ask(gid, key="k:ask2", text="Again?")
        w.svc.sync()
        self.assertIsNone(w.bot.sent[-1]["thread"])


class SamplesTest(unittest.TestCase):
    def test_one_sample_per_template_all_marked_and_valid(self):
        views = S.samples(fmt())
        names = [n for n, _ in views]
        for want in ("question", "approval", "started", "adopted", "pr_ready", "stack ready", "result",
                     "problem", "login needed", "brief", "chain report"):
            self.assertIn(want, names)
        for name, v in views:
            out = R.finish(v, 0)
            first_lines = "\n".join(H.visible(out.parts[0]).split("\n")[:2])
            self.assertIn(S.SAMPLE, first_lines, name)
            for p in out.parts:
                self.assertIsNone(H.check(p), name)
            for row in out.rows:
                for b in row:
                    if "data" in b:
                        self.assertTrue(b["data"].startswith("t:0:"))     # row 0 never exists

    def test_print_mode_writes_no_store_and_sends_nothing_live(self):
        import contextlib
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "roci.toml")
            with open(path, "w") as fh:
                fh.write(f'state_dir = "{d}/state"\n[telegram]\nuser_id = {OWNER_ID}\n')
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(S.main(["--config", path, "--only", "login needed"]), 0)
            self.assertIn("Login needed", buf.getvalue())
            self.assertFalse(os.path.exists(os.path.join(d, "state")))


if __name__ == "__main__":
    unittest.main()


class ReviewFixTest(unittest.TestCase):
    def test_split_never_overshoots_when_a_part_is_exactly_full(self):
        for h in ("a" * 9 + "<b>\U0001F600\U0001F600</b>", "a" * 10 + "<b>xy</b>", "a" * 10 + "\U0001F600"):
            parts = H.split(h, 10)
            for p in parts:
                self.assertLessEqual(H.units(H.visible(p)), 10, parts)
                self.assertIsNone(H.check(p))
            self.assertEqual("".join(H.visible(p) for p in parts), H.visible(h))

    def test_a_link_whose_href_the_scrub_changes_becomes_its_label(self):
        h = f'see <a href="https://h/x?t={TOKEN_LIKE}">PR #1</a> and <a href="https://h/ok">ok</a>'
        out = H.scrub_html(h, lambda s: R._scrubbed(R.default_scrub, s))
        self.assertEqual(out, 'see PR #1 and <a href="https://h/ok">ok</a>')
        api = FakeAPI()
        Bot(api, OWNER_ID, scrub=lambda s: R._scrubbed(R.default_scrub, s)).send(h, html=True)
        self.assertNotIn("AAEexample", api.calls[0][1]["text"])

    def test_result_card_shows_the_pr_once(self):
        pr = "https://git.example/o/r/pull/5"
        v = R.render_result(dict(GOAL, state="done"), {"result": {"summary": "ok", "outputs": [
            {"name": "PR", "url": pr}, {"name": "Report", "url": "https://h/report"}]}}, fmt())
        self.assertEqual(v.text.count(pr), 1)
        self.assertEqual(v.links, [{"label": "Report", "url": "https://h/report"}])

    def test_result_drops_an_answered_approval_and_says_what_followed(self):
        job = {"result": {"summary": "Found: rows shrink. You: tap Create + agent ready",
                          "needs_you": [{"tag": "approval", "text": "Create: linear_create"},
                                        {"tag": "device", "text": "check on a phone"}]}}
        goal = dict(GOAL, state="done")
        v = R.render_result(goal, job, fmt())                      # nothing answered: the ask stays
        self.assertIn("You: tap Create", v.text)
        self.assertIn("(approval)", v.text)
        child = {"id": "G-9", "title": "Fix rows", "state": "done", "facts": {"pr": {"state": "merged"}},
                 "links": {"ticket": "T-1", "pr": "https://git.example/o/r/pull/5"}}
        v = R.render_result(goal, job, fmt(), effects=[{"id": "E-1", "kind": "linear.create", "state": "sent"}],
                            children=[child])
        self.assertNotIn("You: tap", v.text)
        self.assertNotIn("(approval)", v.text)
        self.assertIn("(device): check on a phone", v.text)
        self.assertIn("<b>Merged</b> <code>G-9</code>", v.text)
        self.assertIn("T-1", v.text)
        self.assertIn("https://git.example/o/r/pull/5", v.text)
        v = R.render_result(goal, job, fmt(), effects=[{"id": "E-1", "kind": "linear.create", "state": "declined"}])
        self.assertIn("<b>Skipped</b> <code>linear.create</code>", v.text)
        self.assertNotIn("(approval)", v.text)

    def test_result_names_the_ticket_and_hides_auto_effects(self):
        goal = dict(GOAL, state="done", title="T-7",
                    facts={"ticket": {"ticket": "T-7", "title": "Stake sends get fee caps"}})
        auto = [{"id": f"E-{n}", "kind": k, "state": "sent", "policy": "auto"}
                for n, k in enumerate(("linear.status", "telegram.send"))]
        v = R.render_result(goal, {"result": {"summary": "T-7: draft PR delivered."}}, fmt(), effects=auto)
        self.assertIn("Stake sends get fee caps", v.text)
        self.assertNotIn("Then:", v.text)
        self.assertNotIn("linear.status", v.text)

    def test_result_comes_from_the_work_job_not_cleanup(self):
        from roci.telegram.service import TelegramService
        jobs = [{"id": "J-1", "step": "build", "result": {"summary": "PR delivered"}},
                {"id": "J-2", "step": "cleanup", "result": {"summary": "cleaned"}}]
        svc = type("S", (), {"store": type("St", (), {"list_jobs": lambda self, goal: jobs})()})()
        self.assertEqual(TelegramService._last_result(svc, "G-1")["id"], "J-1")
        jobs[:] = jobs[1:]
        self.assertEqual(TelegramService._last_result(svc, "G-1")["id"], "J-2")

    def test_topics_refused_turns_topics_off_for_the_run_without_marking_goals(self):
        w = World(self, cfg=cfg_with("topics = true\n"))
        w.bot.topics = True
        w.svc.setup()
        w.svc.log.disabled = True
        self.addCleanup(setattr, w.svc.log, "disabled", False)

        def refuse(name):
            raise TelegramError("createForumTopic: Bad Request: the chat is not a forum", retryable=False)
        w.bot.create_topic = refuse
        gid = w.goal(title="Build it")
        w.svc.sync()
        self.assertFalse(w.svc.topics_on)
        self.assertIsNone(w.store.kv_get(f"telegram:topic:{gid}"))
        self.assertIsNone(w.bot.sent[-1]["thread"])
