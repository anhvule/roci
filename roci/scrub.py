"""The one secret scrubber (CONTRACTS § 14, § 18 rule 2). Pure: no I/O.

`scrub(text, extra_values)` replaces known secret values, then anything shaped like a credential:
PEM private key blocks, bot tokens (also glued to other text), well-known token prefixes, bearer
tokens, long hex, base64 and base58 runs, a 64-number JSON array (a keypair), and the value in
`NAME_KEY=value` / `token: value` lines (a seed phrase's whole value, spaces and all). A public
base58 address and a bare `key=` stay. Screen text, program output, logs and Telegram all use it.
"""

from __future__ import annotations

import re

from . import secrets as _secrets

MASK = "[secret]"

_PEM = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)",
                  re.S)
# Two tokens glued together: the lazy body stops where the next `<digits>:` begins.
_GLUED_BOT = re.compile(r"(?<!\d)\d{6,12}:[A-Za-z0-9_-]{30,}?(?=\d{6,12}:|[^A-Za-z0-9_-]|$)")
# no `\b`: in a Telegram URL the token follows `/bot` with no word boundary
_BOT = re.compile(r"(?<!\d)\d{5,}:[A-Za-z0-9_-]{30,}")
_PREFIXED = re.compile(r"(?<![A-Za-z0-9])(?:sk-|sk_live_|sk_test_|xox[a-z]-|ghp_|gho_|ghs_|ghu_|ghr_|"
                       r"github_pat_|glpat-|lin_api_|lin_oauth_|AKIA)[A-Za-z0-9_-]{8,}"
                       r"|(?<![A-Za-z0-9])sk_[A-Za-z0-9_-]{20,}")
_BEARER = re.compile(r"(?i)(\bbearer\s+)[A-Za-z0-9._~+/-]{16,}=*")
_KEYPAIR = re.compile(r"\[\s*(?:\d{1,3}\s*,\s*){63}\d{1,3}\s*\]")
_B58 = re.compile(r"(?<![A-Za-z0-9])[1-9A-HJ-NP-Za-km-z]{80,}(?![A-Za-z0-9])")
_HEX = re.compile(r"(?<![A-Za-z0-9])[0-9a-fA-F]{32,}(?![A-Za-z0-9])")
_B64 = re.compile(r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{40,}={0,2}")


def _name(words: str) -> str:
    # The secret word must be its own part of the name (API_KEY, db_password, apiKey), so `monkey`
    # or `turkey` is not a secret name.
    up = words.upper()
    cap = "|".join(w.capitalize() for w in up.split("|"))
    return (rf"\b((?:[A-Za-z0-9]+[_-])*(?:{up}|{words.lower()}|[a-z0-9]+(?:{cap}))"
            rf"(?:[_-][A-Za-z0-9]+)*)\b")


_ASSIGN = re.compile(_name("KEY|TOKEN|SECRET|SEED|MNEMONIC|PASSWORD|PASSWD")
                     + r"([\"']?\s*[=:]\s*[\"']?)[^\s\"']{12,}")
# A seed phrase has spaces: mask the whole quoted value, or the rest of the line.
_PHRASE = re.compile(_name("SEED|MNEMONIC") + r"([\"']?\s*[=:]\s*)(?:\"[^\"\n]{12,}\"|'[^'\n]{12,}'"
                     r"|(?![\"'\s])(?=[^\n]{12,})[^\n]*[ \t][^\n]*)")


def _token_like(run: str) -> bool:
    # a file path, a long word or a dated slug is not a token: paths have many '/', words have no
    # digits, slugs are cut into many parts; a token mixes cases, or packs digits in one case
    if run.count("/") >= 3:
        return False
    digits = sum(c.isdigit() for c in run)
    if not digits:
        return False
    if any(c.isupper() for c in run) and any(c.islower() for c in run):
        return True
    return digits >= 4 and sum(run.count(c) for c in "-_/") <= 2


# A repeated letter ("q" * 9000) is filler, not a key: random keys mix digits and letters.
def _mixed(run: str) -> bool:
    return (any(c.isdigit() for c in run) and any(c.isupper() for c in run)
            and any(c.islower() for c in run))


def _hex_like(run: str) -> bool:
    return len(set(run.lower())) >= 4


# A public base58 address (32 to 44 characters) is not a secret; longer base58 is a key.
def _address(run: str) -> bool:
    return 32 <= len(run) <= 44 and all(c in _B58_CHARS for c in run)


_B58_CHARS = frozenset("123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz")


def _assign(m) -> str:
    # a bare `key=` is too common (dedupe keys, map keys) to call a secret
    return m.group(0) if m.group(1).lower() == "key" else m.group(1) + m.group(2) + MASK


def _phrase(m) -> str:
    rest = m.group(0)[m.end(2) - m.start(0):]
    q = rest[0] if rest[0] in "\"'" else ""
    return m.group(1) + m.group(2) + q + MASK + q


def scrub(text, extra_values=()) -> str:
    """`text` with known secrets and credential-shaped strings replaced by `[secret]`."""
    if text is None:
        return ""
    if not isinstance(text, str):
        text = str(text)
    if not text:
        return text
    text = _secrets.redact(text, sorted((v for v in extra_values or () if isinstance(v, str)),
                                        key=len, reverse=True))
    text = _PEM.sub(MASK, text)
    text = _GLUED_BOT.sub(MASK, text)
    text = _BOT.sub(MASK, text)
    text = _PREFIXED.sub(MASK, text)
    text = _BEARER.sub(lambda m: m.group(1) + MASK, text)
    text = _KEYPAIR.sub(MASK, text)
    text = _B58.sub(lambda m: MASK if _mixed(m.group(0)) else m.group(0), text)
    text = _HEX.sub(lambda m: MASK if _hex_like(m.group(0)) else m.group(0), text)
    text = _B64.sub(lambda m: MASK if _token_like(m.group(0)) and not _address(m.group(0))
                    else m.group(0), text)
    text = _PHRASE.sub(_phrase, text)
    return _ASSIGN.sub(_assign, text)
