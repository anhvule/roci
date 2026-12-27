import os
import tempfile

from roci.config import parse_config
from roci.model import Event
from roci.packs import load_packs
from roci.store import Store

TESTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORE = os.path.dirname(TESTS)
SAMPLE = os.path.join(TESTS, "fixtures", "pack_sample")
CORE_PACK = os.path.join(CORE, "packs", "core")
NEWS_PACK = os.path.join(CORE, "packs", "news-digest")
T0 = "2026-01-01T00:00:00Z"


class Clock:
    def __init__(self, now=T0):
        self.now = now

    def __call__(self):
        return self.now


def config(text: str = "", base_dir=None):
    return parse_config(text, base_dir)


def write_pack(root: str, files: dict) -> str:
    for rel, text in files.items():
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    return root


def tmpdir(test) -> str:
    d = tempfile.TemporaryDirectory()
    test.addCleanup(d.cleanup)
    return d.name


def store(test):
    """A store in memory, closed when `test` ends."""
    st = Store.open(":memory:")
    test.addCleanup(st.close)
    return st


def registry(*paths):
    return load_packs(list(paths))


def ev(type_, body=None, **kw):
    return Event(type_, body or {}, source=kw.pop("source", "test"), **kw)
