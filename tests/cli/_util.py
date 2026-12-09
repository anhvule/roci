"""Reuse the API test server (loaded by path: test packages cannot import each other by name)."""

import importlib.util
import os

_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "api", "_util.py")
_spec = importlib.util.spec_from_file_location("roci_tests_api_util", _PATH)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

ServerCase = _mod.ServerCase
SAMPLE = _mod.SAMPLE
TICKET = _mod.TICKET
