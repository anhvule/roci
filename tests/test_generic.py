"""roci/core/ stays generic (CONTRACTS § 18.1): no repo, ticket prefix, team or person of the one
install it was built for. The words are assembled from parts so this file does not hold them."""

import os
import re
import unittest

CORE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEXT_EXT = {".py", ".md", ".toml", ".json", ".html", ".js", ".css", ".txt", ".sh", ".cfg", ".ini", ".yaml", ".yml"}

_M, _J = "mob" + "ile", "jup" + "iter"
WORDS = [_M + "-" + "ios", _M + "-" + "api", _M + "-" + "data", _M + "-" + "android",
         _J + "-" + "card", _J + "-" + "kyc", "chain" + "kit", "mission" + "-control",
         _J, "jup" + "-ios", "jup" + ".ag", "kh" + "anh", "pdd" + "kh", "racc" + "oon",
         "5520" + "91065"]
PREFIXES = ["I" + "OS", "MOB" + "API", "ANDR" + "OID", "MOB" + "ILE", "JU" + "GS"]

WORD_RE = re.compile("|".join(re.escape(w) for w in WORDS), re.I)
TICKET_RE = re.compile(r"\b(?:" + "|".join(PREFIXES) + r")-\d")


def scan(root=CORE):
    hits = []
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in ("__pycache__", ".git")]
        for f in files:
            if os.path.splitext(f)[1] not in TEXT_EXT and "." in f:
                continue
            path = os.path.join(d, f)
            with open(path, encoding="utf-8", errors="replace") as fh:
                for n, line in enumerate(fh, 1):
                    for m in list(WORD_RE.finditer(line)) + list(TICKET_RE.finditer(line)):
                        hits.append(f"{os.path.relpath(path, root)}:{n}: {m.group(0)}")
    return hits


class GenericTest(unittest.TestCase):
    def test_core_names_no_install(self):
        self.assertEqual(scan(), [])

    def test_the_scan_finds_what_it_should(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "a.py"), "w") as f:
                f.write("x = '" + _M + "-api'\ny = 'see " + PREFIXES[0] + "-12'\nz = 'scenar" + "ios-1 ok'\n")
            with open(os.path.join(d, "b.md"), "w") as f:
                f.write(_J.capitalize() + " team\n")
            hits = scan(d)
        self.assertEqual(len(hits), 3, hits)


if __name__ == "__main__":
    unittest.main()
