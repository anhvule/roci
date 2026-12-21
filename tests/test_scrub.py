"""The one shared secret scrubber (roci/scrub.py) and the wrappers that use it."""

import unittest

from roci.runner import scrub as runner_scrub
from roci.runtime.ctx import Scrubber
from roci.scrub import MASK, scrub
from roci.telegram import render as R

# made-up values, assembled at run time so no token-shaped literal sits in the file
FAKE = "Ab1Cd2Ef3Gh4Ij5Kl6Mn7Op8Qr9St0Uv"
_B58_ALPHA = "5Kd3NBUAdUnhyzenEwVLy9pBKxSwXvE9FMPyR4UKZvpe6E3AgLr"
B58 = "".join(_B58_ALPHA[i % len(_B58_ALPHA)] for i in range(88))


class SharedScrubTest(unittest.TestCase):
    def test_extra_values_longest_first(self):
        self.assertEqual(scrub("a abcd-long b", ["abcd", "abcd-long"]), f"a {MASK} b")

    def test_glued_bot_tokens(self):
        t1, t2 = "1234567:" + FAKE, "7654321:" + FAKE[::-1]
        out = scrub(f"x {t1}{t2} y")
        self.assertNotIn(FAKE, out)
        self.assertNotIn(FAKE[::-1], out)

    def test_base58_run_of_80_or_more(self):
        self.assertEqual(scrub(f"key {B58} end"), f"key {MASK} end")
        self.assertEqual(scrub("q" * 100), "q" * 100, "filler is not a key")

    def test_keypair_array(self):
        arr = "[" + ", ".join(str((i * 37) % 256) for i in range(64)) + "]"
        self.assertEqual(scrub(f"kp {arr} done"), f"kp {MASK} done")
        short = "[" + ",".join(str(i) for i in range(63)) + "]"
        self.assertEqual(scrub(short), short)

    def test_name_value_lines(self):
        self.assertEqual(scrub("API_KEY=abcdefghijklmnop"), f"API_KEY={MASK}")
        self.assertEqual(scrub("wallet_seed: correct-horse-battery"), f"wallet_seed: {MASK}")
        self.assertEqual(scrub('{"db_password": "hunter2hunter2!"}'), f'{{"db_password": "{MASK}"}}')
        self.assertEqual(scrub("MY_TOKEN = short"), "MY_TOKEN = short")

    def test_seed_phrase_with_spaces(self):
        words = "abandon ability able about above absent absorb"
        self.assertEqual(scrub(f"export X_SEED='{words}'"), f"export X_SEED='{MASK}'")
        self.assertEqual(scrub(f'MNEMONIC="{words}"'), f'MNEMONIC="{MASK}"')
        self.assertEqual(scrub(f"walletMnemonic: {words}\nnext"), f"walletMnemonic: {MASK}\nnext")
        self.assertEqual(scrub("MY_SEED = short"), "MY_SEED = short")

    def test_one_kind_hex_runs(self):
        self.assertEqual(scrub("n " + "1234567890" * 4 + " e"), f"n {MASK} e")
        self.assertEqual(scrub("a " + "abcdef" * 6 + " e"), f"a {MASK} e")

    def test_camel_case_secret_name(self):
        self.assertEqual(scrub("apiKey: abcdefghijklmnop"), f"apiKey: {MASK}")

    def test_40_hex_sha_is_masked_short_sha_stays(self):
        sha = "0123456789abcdef" * 2 + "01234567"
        self.assertEqual(len(sha), 40)
        self.assertEqual(scrub(f"commit {sha} landed"), f"commit {MASK} landed")
        self.assertEqual(scrub("commit 31862597 landed"), "commit 31862597 landed")

    def test_should_stay(self):
        for text in ("tasks/roci-orchestrator-2026-11-22-design-draft-two-final",
                     "ABC-1001 and XYZ-42 are linked to G-12 / J-107 / Q-3",
                     "https://github.com/acme/repo/pull/123",
                     "https://linear.app/acme/issue/ABC-313/fix-the-send-button-on-small-screens",
                     "https://acme.atlassian.net/browse/ABC-313",
                     "command key=G-20261122:start:job applied",
                     "monkey: https://example.com/path",
                     "to 7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU done",
                     "2026-11-22T09:14:03Z",
                     "Allow Bash(rm -rf build)? 1. Yes 2. No",
                     "the token expired, ask again",
                     "d" * 9000):
            self.assertEqual(scrub(text), text)

    def test_none_and_non_text(self):
        self.assertEqual(scrub(None), "")
        self.assertEqual(scrub(""), "")
        self.assertEqual(scrub(12), "12")


class WrapperTest(unittest.TestCase):
    def test_every_wrapper_masks_the_new_shapes(self):
        text = f"SEED={B58}"
        s = Scrubber()
        for out in (runner_scrub.scrub(text), s(text), R.finish(R.render_brief(text), 1).parts[0]):
            self.assertNotIn(B58, out)
            self.assertIn(MASK, out)

    def test_telegram_known_value_runs_before_patterns(self):
        known = "prefix:1234567:" + FAKE
        s = Scrubber()
        s.add(known)
        out = R.plain(f"x {known} y", s)[0]
        self.assertNotIn("prefix", out)
        self.assertNotIn(FAKE, out)

    def test_ctx_scrubber_known_values(self):
        s = Scrubber()
        s.add("plain-known-value")
        self.assertEqual(s("x plain-known-value y"), f"x {MASK} y")


if __name__ == "__main__":
    unittest.main()
