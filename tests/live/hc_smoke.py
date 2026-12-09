"""Live hc smoke check. RUN BY HAND ONLY; not part of the test suite (no `test` prefix).

    python3 roci/core/tests/live/hc_smoke.py

Starts the terminal `roci-test-smoke` (a plain shell, labels `roci=1`, `roci.role=test`), sends
one line, reads it back, prints what `hc get --json` reports so the field names `parse_info`
relies on can be checked, then kills and removes the terminal. Touches no other terminal and
never stops or restarts the hc core.
"""

import json
import os
import sys
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from roci.backends.base import SessionSpec  # noqa: E402
from roci.backends.hc import HcBackend  # noqa: E402

NAME = "roci-test-smoke"


def main() -> int:
    b = HcBackend("local", log=lambda m: print(f"  log: {m}"))
    marker = f"roci-smoke-{uuid.uuid4().hex[:8]}"
    print(f"start {NAME}")
    ref = b.start(SessionSpec(name=NAME, cwd=os.path.expanduser("~"), argv=["/bin/sh"],
                              labels={"roci": "1", "roci.role": "test"}, keep=False))
    ok = False
    try:
        raw = b._hc("get", ref.target)
        print("hc get --json keys:", sorted(raw))
        print("status:", json.dumps(raw.get("status")), "foreground:", json.dumps(raw.get("foreground")))
        print("parsed:", b.info(ref))
        print(f"send: echo {marker}")
        b.send(ref, f"echo {marker}")
        for _ in range(20):            # a hand-run smoke check may wait a few seconds for the echo
            screen = b.read(ref, 20)
            if screen.count(marker) >= 2:
                ok = True
                break
            time.sleep(0.5)
        print("read back:", "yes" if ok else "NO")
    finally:
        print(f"kill and remove {NAME}")
        b.stop(ref)
        print("gone:", b.info(ref).status == "gone")
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
