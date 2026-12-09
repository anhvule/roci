"""The `native` worker adapter (CONTRACTS § 8): texts from the worker's templates, plus one
paragraph that tells the session how to report back through the `roci` CLI."""

from __future__ import annotations

from ..engine.templates import render

REPORT = (
    "Report to Roci with its CLI (your job id is in $ROCI_JOB): when the work is finished, run "
    "`roci result --ok` (or `--partial` / `--failed`) with `--summary \"<what you did>\"` and an "
    "`--output name=url` for each link. If you cannot settle something yourself, run "
    "`roci ask --text \"<question>\"` with `--tried`, `--option id:label`, and `--effect id:\"<what happens next>\"` "
    "choices (say what choosing each option triggers, and whether anything posts or files yet), then wait for "
    "the answer, which arrives as a message here. To pass work on, run "
    "`roci handoff --kind <kind> --inputs '<json>'`."
)


def template_ctx(job: dict, goal: dict | None = None) -> dict:
    """Worker templates read the job's inputs by name (`{ticket}`), and `job.*` / `goal.*`."""
    inputs = job.get("inputs") or {}
    ctx = {k: v for k, v in inputs.items() if isinstance(k, str)}
    ctx["job"] = {k: job.get(k) for k in ("id", "goal", "step", "kind", "worker", "mode", "attempt")}
    ctx["job"]["inputs"] = inputs
    if goal:
        ctx["goal"] = {k: goal.get(k) for k in ("id", "kind", "pack", "title", "words", "space")}
        ctx["goal"]["inputs"] = goal.get("inputs") or {}
        ctx["goal"]["links"] = goal.get("links") or {}
    return ctx


def render_text(template: str, job: dict, goal: dict | None = None) -> str:
    """Render a worker text template; a missing value raises `TemplateError`."""
    out = render(template or "", template_ctx(job, goal))
    return out if isinstance(out, str) else str(out)


class NativeAdapter:
    """Reads nothing from disk: everything a native worker says arrives through the CLI."""

    def __init__(self, worker=None, goal_lookup=None):
        self.worker = worker
        self._goal = goal_lookup or (lambda gid: None)

    def kickoff(self, job: dict, worker) -> str:
        text = render_text(worker.kickoff, job, self._goal(job.get("goal")))
        return f"{text}\n\n{REPORT}" if text.strip() else REPORT

    def resume_text(self, job: dict) -> str:
        w = self.worker
        text = render_text(w.resume, job, self._goal(job.get("goal"))) if w and w.resume else ""
        return text.strip() or ("Continue the job where you left off. When it is finished, report "
                                "with `roci result`.")

    def cleanup_text(self, job: dict) -> str:
        w = self.worker
        return render_text(w.cleanup, job, self._goal(job.get("goal"))) if w and w.cleanup else ""

    def observe(self, job: dict, session: dict, ctx) -> list:
        return []
