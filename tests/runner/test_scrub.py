"""The generic secret scrub for screen text and program output (runner/scrub.py)."""

import unittest

from roci.runner.scrub import MASK, scrub

from ._util import RunnerCase

# made-up values, assembled at run time so no token-shaped literal sits in the file
FAKE = "Ab1Cd2Ef3Gh4Ij5Kl6Mn7Op8Qr9St0Uv"


class ScrubTest(unittest.TestCase):
    def test_known_values_are_redacted(self):
        self.assertEqual(scrub("token tok-J-1 here", ["tok-J-1"]), f"token {MASK} here")

    def test_prefixed_tokens(self):
        for prefix in ("sk-", "xoxb-", "xoxp-", "ghp_", "github_pat_"):
            text = f"key={prefix}{FAKE} next"
            self.assertEqual(scrub(text), f"key={MASK} next", prefix)

    def test_bot_token(self):
        self.assertEqual(scrub(f"bot 1234567890:{FAKE}xyz done"), f"bot {MASK} done")

    def test_bot_token_in_a_telegram_url(self):
        line = f"GET /bot1234567890:{FAKE}xyz HTTP/1.1"
        self.assertEqual(scrub(line), f"GET /bot{MASK} HTTP/1.1")

    def test_bearer_and_one_case_tokens(self):
        lower = FAKE.lower()
        self.assertEqual(scrub(f"Authorization: Bearer {lower}.x"), f"Authorization: Bearer {MASK}")
        self.assertEqual(scrub(f"key lin_api_{lower}abcd end"), f"key {MASK} end")
        self.assertEqual(scrub(f"s {lower}{lower} e"), f"s {MASK} e")
        one_digit = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYFAKEKEYVALUE"
        self.assertEqual(scrub(f"aws {one_digit} e"), f"aws {MASK} e")

    def test_long_hex_and_base64_runs(self):
        self.assertEqual(scrub("h " + "0123456789abcdef" * 3 + " e"), f"h {MASK} e")
        self.assertEqual(scrub("b " + FAKE + FAKE + "== e"), f"b {MASK} e")

    def test_pem_private_key_block(self):
        pem = ("-----BEGIN RSA PRIVATE KEY-----\n" + FAKE + "\n" + FAKE
               + "\n-----END RSA PRIVATE KEY-----")
        self.assertEqual(scrub(f"before\n{pem}\nafter"), f"before\n{MASK}\nafter")
        self.assertEqual(scrub("x -----BEGIN PRIVATE KEY-----\nabc"), f"x {MASK}", "cut off block")

    def test_ordinary_text_stays(self):
        for text in ("Allow Bash(rm -rf build)? 1. Yes 2. No",
                     "/Users/someone/projects/a-long-folder-name/with/many/Parts2/file12.py",
                     "session 00000000-0000-4000-8000-000000000001",
                     "Thisisaverylongwordwithoutanydigitsatallreallylongindeed",
                     "tasks/roci-orchestrator-2026-11-22-design-draft-two-final",
                     "Bearer tokens expire after an hour"):
            self.assertEqual(scrub(text), text)
        self.assertEqual(scrub(""), "")


class BlockedScreenScrubTest(RunnerCase):
    def test_blocked_question_screen_is_scrubbed(self):
        g, j, s = self.started()
        self.backend.set_status(s["terminal_name"], "blocked", turn=1,
                                screen=f"export GH=ghp_{FAKE}\nAllow Bash(curl)? 1. Yes 2. No")
        self.tick(5)
        q = self.store.list_questions(job=j)[0]
        self.assertIn("Allow Bash(curl)", q["text"])
        self.assertNotIn(FAKE, q["text"])
        self.assertIn(MASK, q["text"])


if __name__ == "__main__":
    unittest.main()
