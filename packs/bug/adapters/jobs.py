"""What the analyst of the bug pack reads, and what it may do.

It gets a copy of the repo at the commit of the build, so it reads what the users ran and nothing it does reaches the
repo. Nobody answers it, so what is not in `--allowedTools` is refused. For a task without a commit (`split`, of a bug
list) there is no code to read: its folder is empty, and its prompt is the worker's `kickoff_<task>`.

Writes: `<state>/packs/bug/repo/<namespace>/` (the copy), and nothing in the owner's repo.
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
        dest = os.path.join(root, inp["docs"])
        if inp.get("commit"):
            copy_tree(os.path.expanduser(inp["repo_path"]), inp["commit"], dest)
        else:                       # no code is read: a folder of its own, with nothing in it
            shutil.rmtree(dest, ignore_errors=True)
            os.makedirs(dest)
        self.copies = {job["id"]: dest}

    def kickoff(self, job, worker) -> str:
        text = worker.raw.get(f"kickoff_{job['inputs'].get('task')}") or worker.kickoff
        return render_text(text, {**job, "inputs": {**job["inputs"], "repo_dir": self.copies[job["id"]]}})

    def session_cwd(self, job, worker) -> str | None:
        return self.copies.get(job["id"])

    def extra_args(self, job, worker, agent) -> list:
        if getattr(agent, "name", None) != "claude":
            return []
        inp = job["inputs"]
        sources = list(inp.get("source_tools") or [])
        allowed = ["Bash(roci doc:*)", "Bash(roci result:*)", f"Read(/{self.copies[job['id']]}/**)",
                   *named_files(inp.get("attachments") or ""), *sources]
        # With tool search the tools of a connector are not described in full at the start; without a source none starts.
        return ["--tools=" + ",".join(["Bash", "Read", "Grep", "Glob", *(["ToolSearch"] if sources else [])]),
                "--allowedTools=" + ",".join(allowed), *([] if sources else ["--strict-mcp-config"]), "--setting-sources=local"]
