"""Live check that a Claude session resumes by id in a new terminal. RUN BY HAND ONLY; not part
of the test suite (no `test` prefix). It costs two short Claude turns.

    python3 roci/core/tests/live/claude_resume.py

1. In a temp folder, start Claude in `roci-test-resume-1` with `--session-id <uuid>` and ask it
   to remember a code word. The terminal also gets `ROCI_JOB` through the env-file wrapper.
2. Wait for the turn, then kill and remove that terminal.
3. Start `claude --resume <uuid>` in `roci-test-resume-2` and ask for the word.
4. PASS when the word comes back. Both terminals carry `roci=1`, `roci.role=test` and are removed.

The temp folder is new to Claude, so step 1 meets the trust dialog (and step 3 may too); `start()`
clears it (Down until "❯ Yes, I trust", then Enter) and Claude then runs the positional message.
Watch for "log: … trusting the folder" in the output.
"""

import os
import shutil
import sys
import tempfile
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from roci.backends.base import BackendError, SessionSpec  # noqa: E402
from roci.backends.hc import HcBackend  # noqa: E402
from roci.runner import naming  # noqa: E402

LABELS = {"roci": "1", "roci.role": "test"}


def wait_turn(b, ref, min_turn=1):
    # `hc wait` can return while the agent is still busy (seen live right after the trust
    # dialog), so wait for a finished turn
    info = b.info(ref)
    for _ in range(18):
        if info.status in ("done", "idle", "blocked", "error") and info.turn >= min_turn:
            break
        try:
            b._hc("wait", ref.target, "--timeout", "10", timeout=30)
        except BackendError as e:
            print(f"  wait: {e}")
        info = b.info(ref)
    return info


def main() -> int:
    b = HcBackend("local", log=lambda m: print(f"  log: {m}"))
    problems = b.preflight()
    if problems:
        print("preflight:", "; ".join(problems))
        return 2
    folder = tempfile.mkdtemp(prefix="roci-resume-")
    sid = str(uuid.uuid4())
    word = f"rocinante-{uuid.uuid4().hex[:6]}"
    refs = []
    ok = False
    try:
        argv = naming.agent_argv("claude", [], session_id=sid, title="roci resume check")
        print(f"start roci-test-resume-1 (session {sid})")
        r1 = b.start(SessionSpec(name="roci-test-resume-1", cwd=folder, argv=argv, labels=LABELS,
                                 env={"ROCI_JOB": "J-test"},
                                 first_message=f"Remember this code word: {word}. Reply only OK."))
        refs.append(r1)
        i1 = wait_turn(b, r1)
        print("  after turn 1:", i1.status, "turn", i1.turn)
        if os.environ.get("ROCI_DEBUG"):
            print(b.read(r1, 30)[-1500:])
        b.stop(r1)
        refs.remove(r1)
        print("removed roci-test-resume-1")
        r2 = b.start(SessionSpec(name="roci-test-resume-2", cwd=folder,
                                 argv=naming.agent_argv("claude", [], resume_id=sid), labels=LABELS,
                                 first_message="What code word did I ask you to remember? "
                                               "Reply with the word only."))
        refs.append(r2)
        i2 = wait_turn(b, r2)
        print("  after turn 2:", i2.status, "turn", i2.turn)
        screen = b.read(r2, 60)
        # a resumed screen also shows the old turn; only the reply after the new question counts
        ok = word in screen.rsplit("Reply with the word only.", 1)[-1]
        print("word came back:", "yes" if ok else "NO")
        if not ok and os.environ.get("ROCI_DEBUG"):
            print(screen[-1500:])
    finally:
        for r in refs:
            try:
                b.stop(r)
            except BackendError as e:
                print(f"  cleanup {r.terminal_name}: {e}")
        shutil.rmtree(folder, ignore_errors=True)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
