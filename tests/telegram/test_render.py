"""Renderers: limits, parts, buttons, and the secret scrub on everything that leaves."""

import unittest

from roci.telegram import html as H
from roci.telegram import render as R

from ._util import PEM, TOKEN_LIKE

GOAL = {"id": "G-3", "title": "Ship the thing", "state": "open"}


def every_string(out: R.Outgoing) -> str:
    bits = list(out.parts)
    for row in out.rows:
        for b in row:
            bits += [str(v) for v in b.values()]
    bits += [b["label"] for b in out.buttons]
    return "\n".join(bits)


class SplitTest(unittest.TestCase):
    def test_an_action_roci_cannot_read_shows_why_and_no_send(self):
        e = {"id": "E-1", "kind": "linear.create", "state": "waiting_tap"}
        view = R.render_approval(e, {"broken": "ticket 2 needs `team` and `title`"})
        self.assertIn("cannot be sent", view.text)
        self.assertNotIn("{", view.text)
        self.assertEqual([b["option"] for b in view.buttons], ["skip"])
        running = R.render_approval(e, {"broken": "bad"}, fmt=R.Fmt(board_url="https://b.test/"),
                                    self_fix={"status": "running", "id": "G-9"})
        self.assertIn("Auto-fix", running.text)
        self.assertIn("G-9", running.text)
        self.assertIn("no tap needed yet", running.text)
        ended = R.render_approval(e, {"broken": "bad"}, self_fix={"status": "ended", "id": "G-9"})
        self.assertIn("ended without clearing", ended.text)

    def test_9000_characters_make_three_parts_with_buttons_once(self):
        e = {"id": "E-1", "kind": "slack.reply", "state": "waiting_tap"}
        view = R.render_approval(e, {"target": "#chan", "draft": "q" * 9000})
        out = R.finish(view, 12)
        self.assertEqual(len(out.parts), 3)
        for i, p in enumerate(out.parts):
            self.assertTrue(p.startswith(f"<i>Full text {i + 1}/3</i>"))
            self.assertLessEqual(len(p), R.TEXT_MAX)
        self.assertEqual([b["data"] for b in out.rows[0]], ["t:12:0", "t:12:1"])
        self.assertEqual(sum(H.visible(p).count("q") for p in out.parts), 9000)
        for p in out.parts:
            self.assertIsNone(H.check(p))                  # every part is valid HTML on its own
            self.assertLessEqual(R.units(H.visible(p)), R.PART_CHARS)

    def test_short_text_is_one_part_without_label(self):
        out = R.finish(R.render_brief("hello", "notify"), 1)
        self.assertEqual(out.parts, ["\U0001F514 hello"])

    def test_split_prefers_a_newline(self):
        text = ("a" * 3700) + "\n" + ("b" * 3000)
        self.assertEqual([len(c) for c in R.split(text)], [3700, 3000])

    def test_only_an_output_named_pr_is_a_delivered_pr(self):
        url = "https://git.example/o/r/pull/5"
        self.assertEqual(R.pr_output({"outputs": [{"name": "PR", "url": url}]}), {"name": "PR", "url": url})
        # the daily brief links PRs it talks about; a review links the PR it read: neither delivered one
        self.assertIsNone(R.pr_output({"outputs": [{"name": "pr-5", "url": url}]}))
        self.assertIsNone(R.pr_output({"outputs": [{"name": "pull request", "url": url}]}))



class ButtonTest(unittest.TestCase):
    def test_callback_data_and_labels(self):
        q = {"id": "Q-1", "text": "Pick", "state": "open",
             "options": [{"id": "A", "label": "L" * 200}, {"id": "B", "label": "Right", "recommended": True}]}
        out = R.finish(R.render_question(q, GOAL), 999999)
        datas = [row[0]["data"] for row in out.rows]
        self.assertEqual(datas, ["t:999999:0", "t:999999:1"])
        for row in out.rows:
            self.assertLessEqual(len(row[0]["text"]), R.LABEL_MAX)
            self.assertLessEqual(len(row[0]["data"].encode()), R.CALLBACK_MAX)
        self.assertIn("(recommended)", out.parts[0])
        self.assertIn("Reply to this message", out.parts[0])
        self.assertEqual(R.parse_callback("t:12:3"), (12, 3))
        self.assertIsNone(R.parse_callback("f:1:2"))
        self.assertIsNone(R.parse_callback("t:x:2"))

    def test_answered_question_shows_the_choice_and_no_buttons(self):
        q = {"id": "Q-1", "text": "Pick", "state": "answered", "option": "B", "answer": "Right",
             "answered_by": "you", "options": [{"id": "A", "label": "Left"}, {"id": "B", "label": "Right"}]}
        out = R.finish(R.render_question(q, GOAL), 1)
        self.assertEqual(out.rows, [])
        self.assertIn("Chosen: B. Right", out.parts[0])

    def test_started_has_stop_until_final(self):
        self.assertEqual(R.render_started(GOAL).buttons, [{"label": "Stop", "option": "stop", "style": "danger"}])
        v = R.render_started(dict(GOAL, state="dropped"))
        self.assertEqual(v.buttons, [])
        self.assertIn("<b>Stopped <code>G-3</code></b>", v.text)

    def test_pr_ready_has_a_link_and_no_action_button(self):
        job = {"id": "J-2", "goal": "G-3", "result": {"verdict": "ok", "summary": "done",
                                                      "outputs": [{"name": "PR", "url": "https://git.example/o/r/pull/5"}]}}
        out = R.finish(R.render_pr_ready(job, GOAL), 4)
        self.assertEqual(out.buttons, [])
        self.assertEqual(out.rows, [[{"text": "Open PR", "url": "https://git.example/o/r/pull/5"}]])

    def test_non_https_links_are_left_out(self):
        v = R.View("result", "x", links=[{"label": "a", "url": "http://plain"}, {"label": "b", "url": "javascript:x"}])
        self.assertEqual(R.finish(v, 1).rows, [])


class ScrubTest(unittest.TestCase):
    SECRETS = (TOKEN_LIKE, "MIIEexamplekeymaterial", "ghp_" + "a" * 36, "xoxb-1234567890-abcdefghij")

    def views(self, bad):
        q = {"id": "Q-1", "text": f"token {bad}", "tried": bad, "state": "open",
             "options": [{"id": "A", "label": bad, "effect": bad}]}
        yield R.render_question(q, {"id": "G-1", "title": bad})
        yield R.render_approval({"id": "E-1", "kind": "x", "state": "waiting_tap"}, {"target": bad, "draft": " ".join([bad] * 3)})
        yield R.render_started({"id": "G-1", "title": bad, "state": "open"})
        yield R.render_pr_ready({"id": "J-1", "result": {"summary": bad, "outputs": [{"name": "PR", "url": "https://x/pull/1"}]}})
        yield R.render_result({"id": "G-1", "title": bad}, {"result": {"summary": bad, "outputs": []}})
        yield R.render_problem(bad, bad)
        yield R.render_brief(bad + "\n" + ("y" * 5000) + "\n" + bad)

    def test_nothing_secret_leaves_render(self):
        for bad in (TOKEN_LIKE, PEM, "Bearer abcdefghijklmnopqrstuvwxyz012345", "ghp_" + "a" * 36,
                    "xoxb-1234567890-abcdefghij"):
            for view in self.views(bad):
                out = every_string(R.finish(view, 1))
                for s in self.SECRETS:
                    self.assertNotIn(s, out, f"{view.kind} leaked")
                self.assertNotIn("abcdefghijklmnopqrstuvwxyz012345", out)
                self.assertIn("[secret]", out)
        self.assertNotIn(TOKEN_LIKE, "".join(R.plain("my token " + TOKEN_LIKE)))

    def test_glued_bot_tokens_are_scrubbed(self):
        out = "".join(R.finish(R.render_brief("x" + TOKEN_LIKE * 3), 1).parts)
        self.assertNotIn("AAEexample", out)

    def test_a_secret_on_a_part_boundary_is_scrubbed(self):
        text = "z" * (R.PART_CHARS - 10) + TOKEN_LIKE + "z" * 100
        out = R.finish(R.render_brief(text), 1)
        self.assertNotIn(TOKEN_LIKE[:20], "".join(out.parts))


class Utf16Test(unittest.TestCase):
    def test_parts_and_limits_count_utf16_units(self):
        emoji = "\U0001F680"                             # 2 UTF-16 units, 1 character
        self.assertEqual(R.units(emoji * 3 + "a"), 7)
        text = emoji * 3000                              # 3000 characters, 6000 units
        out = R.finish(R.render_brief(text), 1)
        self.assertEqual(len(out.parts), 2)
        for p in out.parts:
            self.assertLessEqual(R.units(p), R.TEXT_MAX)
        self.assertEqual(sum(p.count(emoji) for p in out.parts), 3000)
        self.assertTrue(all(len(c.encode("utf-16-le")) // 2 <= R.PART_CHARS for c in R.split(text)))

    def test_a_cut_never_splits_a_pair_and_labels_fit(self):
        chunks = R.split("a" + "\U0001F680" * 10, 4)
        self.assertEqual(chunks, ["a\U0001F680", "\U0001F680\U0001F680"] + ["\U0001F680\U0001F680"] * 3
                         + ["\U0001F680"])
        lbl = R.label("\U0001F680" * 40)
        self.assertLessEqual(R.units(lbl), R.LABEL_MAX)
        self.assertTrue(lbl.endswith("…"))


if __name__ == "__main__":
    unittest.main()
