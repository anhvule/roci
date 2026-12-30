"""What the analyst of the bug pack reads, and what it may do.

It gets a copy of the repo at the commit of the build, so it reads what the users ran and nothing it does reaches the
repo. Nobody answers it, so what is not in `--allowedTools` is refused. For a task without a commit (`split`, of a bug
list) there is no code to read: its folder is empty, and its prompt is the worker's `kickoff_<task>`.

Writes: `<state>/packs/bug/repo/<namespace>/` (the copy), and nothing in the owner's repo.

For a release review it gets two copies there, `release/` and `branch/`: the default branch shows what is fixed since.

The reviewer (`ReviewerJob`) gets the same copy and reads the goal's documents. It stores none.
"""

from __future__ import annotations

import os
import shutil

from roci.runner.native import NativeAdapter, render_text
from roci.runner.repo_copy import copy_tree, drop_old_copies, named_files


class AnalystJob(NativeAdapter):
    def __init__(self, worker=None):
        super().__init__(worker)
        self.copies: dict = {}      # job -> the folder of its copy

    def before_start(self, job, worker, ctx) -> None:
        inp = job["inputs"]
        root = os.path.join(os.path.abspath(ctx.state_dir), "packs", "bug", "repo")
        drop_old_copies(root, "bug", ctx.client.get_goal)
        dest, repo = os.path.join(root, inp["docs"]), os.path.expanduser(inp["repo_path"])
        if not inp.get("commit"):   # no code is read: a folder of its own, with nothing in it
            shutil.rmtree(dest, ignore_errors=True)
            os.makedirs(dest)
        else:
            if inp.get("branch_commit"):
                copy_tree(repo, inp["branch_commit"], os.path.join(dest, "branch"))
                dest = os.path.join(dest, "release")
            copy_tree(repo, inp["commit"], dest)
        self.copies = {job["id"]: dest}

    def _top(self, job) -> str:
        """The folder the job may read: its copy, or the one that holds both copies of a release review."""
        copy = self.copies[job["id"]]
        return os.path.dirname(copy) if job["inputs"].get("branch_commit") else copy

    def kickoff(self, job, worker) -> str:
        """The worker's own prompt. A task that is not about one bug brings its prompt as the input `kickoff`, or has
        one in the worker's key `kickoff_<task>`."""
        inp = {**job["inputs"], "repo_dir": self.copies[job["id"]], "branch_dir": os.path.join(self._top(job), "branch")}
        text = inp.get("kickoff") or worker.raw.get(f"kickoff_{inp.get('task')}") or worker.kickoff
        return render_text(text, {**job, "inputs": inp})

    def session_cwd(self, job, worker) -> str | None:
        return self.copies.get(job["id"])

    def extra_args(self, job, worker, agent) -> list:
        if getattr(agent, "name", None) != "claude":
            return []
        inp = job["inputs"]
        sources = list(inp.get("source_tools") or [])
        allowed = ["Bash(roci doc:*)", "Bash(roci result:*)", f"Read(/{self._top(job)}/**)",
                   *named_files(inp.get("attachments") or ""), *sources]
        # With tool search the tools of a connector are not described in full at the start; without a source none starts.
        return ["--tools=" + ",".join(["Bash", "Read", "Grep", "Glob", *(["ToolSearch"] if sources else [])]),
                "--allowedTools=" + ",".join(allowed), *([] if sources else ["--strict-mcp-config"]), "--setting-sources=local"]


class ReviewerJob(AnalystJob):
    """The reviewer of a drafted bug report: it reads the documents of its goal, the copy of the build and the files that go
    along. It may list and print documents and not store one, so it cannot change what it judges."""

    def extra_args(self, job, worker, agent) -> list:
        return [a.replace("Bash(roci doc:*)", "Bash(roci doc list:*),Bash(roci doc get:*)") for a in super().extra_args(job, worker, agent)]
