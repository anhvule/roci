#!/usr/bin/env python3
"""The fake agent of the rehearsal: what the core's own agent turns (front door, manager, triage)
run in place of an agent CLI (`[agents] claude_bin`).

It takes any arguments, reads its prompt from the input, calls nothing, and answers every turn
with one note and no decision, in the shape `claude -p --output-format json` prints. So a turn
costs nothing and leaves the question with the owner.
Standard library only. It reads its input and writes its output, nothing else.
"""

import json
import sys

ANSWER = {
    "type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 0.0, "result": "",
    "structured_output": {
        "reason": "the fake agent settles nothing",
        "actions": [{"type": "note", "text": "A rehearsal: the owner decides."}]},
}


def main(stdin=None, out=None) -> int:
    (sys.stdin if stdin is None else stdin).read()
    print(json.dumps(ANSWER), file=sys.stdout if out is None else out, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
