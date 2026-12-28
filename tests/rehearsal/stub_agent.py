#!/usr/bin/env python3
"""The stub agent of the rehearsal: the program the pack's worker starts in place of an agent.

It reads the job env the runner sets (`ROCI_JOB`, `ROCI_TOKEN`, `ROCI_URL`), prints one line that
says what it found, and stays at rest: it reads what is typed into its terminal and does nothing
with it, until its input ends or it is stopped. The token itself is never printed.

    stub: ready job=J-1 url=http://127.0.0.1:7624 token=set

Without one of the three it prints `stub: not in a job: no <names>` and exits 2.
Standard library only. It writes nothing but its own terminal.
"""

import os
import sys

JOB_ENV = ("ROCI_JOB", "ROCI_TOKEN", "ROCI_URL")


def main(env=None, stdin=None, out=None) -> int:
    env = os.environ if env is None else env
    stdin = sys.stdin if stdin is None else stdin
    out = sys.stdout if out is None else out
    missing = [k for k in JOB_ENV if not env.get(k)]
    if missing:
        print(f"stub: not in a job: no {' '.join(missing)}", file=out, flush=True)
        return 2
    print(f"stub: ready job={env['ROCI_JOB']} url={env['ROCI_URL']} token=set", file=out, flush=True)
    try:
        for _line in stdin:
            pass
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
