"""The `smoke` worker's adapter: its session is a plain shell command, so it gets no first message.

The native adapter would append its "report with roci result" paragraph as the program's last
argument; the smoke command needs nothing typed or passed (it reads $ROCI_JOB / $ROCI_TOKEN /
$ROCI_URL from the env the runner sets). Reads nothing, writes nothing.
"""


class Smoke:
    def __init__(self, worker=None):
        self.worker = worker

    def kickoff(self, job, worker):
        return ""

    def resume_text(self, job):
        return "# smoke: nothing to resume"

    def cleanup_text(self, job):
        return ""

    def observe(self, job, session, ctx):
        return []


class SmokeAgent:
    """The `smoke-agent` worker's adapter: the first message is one short harmless turn; the job is
    done once the agent is at rest after it (no `roci result` needed). Never sends a resume text."""

    AT_REST = ("idle", "done")

    def __init__(self, worker=None):
        self.worker = worker

    def kickoff(self, job, worker):
        return f"Reply with only OK. (Roci agent smoke test {job.get('goal')}; there is nothing else to do.)"

    def resume_text(self, job):
        return ""

    def cleanup_text(self, job):
        return ""

    def observe(self, job, session, ctx):
        if job.get("mode") != "run" or job.get("state") not in ("running",):
            return []
        if session.get("status") in self.AT_REST and int(session.get("turn") or 0) >= 1:
            return [{"type": "job.result", "key": f"{job['id']}:a{job.get('attempt') or 1}:smoke-agent",
                     "body": {"verdict": "ok", "summary": "smoke-agent: one turn done; the session stays open"}}]
        return []
