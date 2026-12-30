"""The feature pack's worker adapters: what each of its agents reads, and what it may do.

The scout gets a copy of the repo's default branch, made with `git archive` in the state folder, so what
is not merged is not read and nothing it does reaches the repo. The other roles may open a file in that
copy. Nobody answers these agents, so what is not in `--allowedTools` is refused.

The dev works in a git worktree of its own, on a branch of its own, made from the default branch as it is
then. The reviewer gets the change as one file. The owner's checkout is never touched.

Writes: `<state>/packs/feature/repo/<namespace>/` (the copy), `<state>/packs/feature/work/<namespace>/<branch>/`
(the worktree), `<state>/results/<job>/change.diff` or `since.diff`, and in the repo's git folder only what `git fetch`,
`git worktree` and a new branch `feature/...` write there.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from urllib.parse import urlsplit

from roci.runner.native import NativeAdapter, render_text

FETCH_TIMEOUT_S = 60
ARCHIVE_TIMEOUT_S = 300
DOCS = ["Bash(roci doc:*)", "Bash(roci result:*)"]
SEARCH = ("ls", "cat", "head", "tail", "grep", "rg", "find", "sed", "awk", "diff", "git")
NOT_COPIED = (".claude/settings.local.json", "CLAUDE.local.md")     # an agent would load them as its own settings
OVER = ("done", "dropped")
WORK = os.path.join("packs", "feature", "work")
NOT_FOR_DEV = ("gh pr merge", "gh pr ready",       # both are for later, and the merge is the owner's
               "gh pr comment", "gh pr review")    # it answers with its work, not in the owner's name


def _git(repo: str, *args, timeout: int = 30) -> str | None:
    """The output of a git command in `repo`; None when it failed."""
    try:
        p = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                           timeout=timeout, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout.strip() if p.returncode == 0 else None


def find_commit(repo: str, branch: str) -> tuple[str, str]:
    """`(commit, note)`: where the default branch is, of the remote when there is one. The note says when
    the remote could not be asked."""
    if _git(repo, "rev-parse", "--git-dir") is None:
        raise RuntimeError(f"{repo} is not a git repo")
    note = ""
    if "origin" in (_git(repo, "remote") or "").split() and \
            _git(repo, "fetch", "--quiet", "--no-tags", "--end-of-options", "origin", branch, timeout=FETCH_TIMEOUT_S) is None:
        note = f"The branch could not be fetched: this is {branch} as it was at the last fetch. Say so under not_read."
    for ref in (f"refs/remotes/origin/{branch}", f"refs/heads/{branch}"):
        commit = _git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", ref + "^{commit}")
        if commit:
            return commit, note
    raise RuntimeError(f"{repo} has no branch {branch!r}")


def copy_tree(repo: str, commit: str, dest: str) -> None:
    """Put the files of `commit` in `dest`, in place of what is there. Links are left out: they could lead
    out of the copy."""
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = tempfile.mkdtemp(prefix=".new-", dir=os.path.dirname(dest))
    try:
        with tempfile.TemporaryFile() as f:
            subprocess.run(["git", "-C", repo, "archive", "--format=tar", commit], stdout=f, stderr=subprocess.DEVNULL,
                           stdin=subprocess.DEVNULL, timeout=ARCHIVE_TIMEOUT_S, check=True)
            f.seek(0)
            with tarfile.open(fileobj=f, mode="r:") as tar:
                for m in tar:
                    path = os.path.join(tmp, m.name)
                    if m.isdir():
                        os.makedirs(path, exist_ok=True)
                    elif m.isfile() and m.name not in NOT_COPIED:
                        os.makedirs(os.path.dirname(path), exist_ok=True)
                        with tar.extractfile(m) as src, open(path, "wb") as out:
                            shutil.copyfileobj(src, out)
        shutil.rmtree(dest, ignore_errors=True)
        os.rename(tmp, dest)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def named_files(text: str) -> list:
    """The files and folders the owner named in an answer, as `Read` rules. A whole line may be a path with
    spaces. A folder that holds the home folder is not opened."""
    home, out = os.path.expanduser("~"), []
    for line in text.splitlines():
        whole = os.path.expanduser(line.strip())
        found = [whole] if os.path.isabs(whole) and os.path.exists(whole) else \
            [os.path.expanduser(w) for w in re.findall(r"(?<!\S)(?:~|/)\S*", line)]
        for p in map(os.path.normpath, found):
            if os.path.isfile(p):
                out.append(f"Read(/{p})")
            elif os.path.isdir(p) and os.path.commonpath([p, home]) != p:
                out.append(f"Read(/{p}/**)")
    return list(dict.fromkeys(out))


class FeatureJob(NativeAdapter):
    def __init__(self, worker=None):
        super().__init__(worker)
        self.repos: dict = {}       # job -> {repo_dir, commit, repo_note}

    def before_start(self, job, worker, ctx) -> None:
        inp = job["inputs"]
        root = os.path.join(os.path.abspath(ctx.state_dir), "packs", "feature", "repo")
        dest = os.path.join(root, inp["docs"])
        self.repos = {job["id"]: {"repo_dir": dest, "commit": "", "repo_note": ""}}
        if inp["role"] != "scout":
            return
        self._drop_old(root, ctx)
        repo = os.path.expanduser(inp["repo_path"])
        commit, note = find_commit(repo, inp["branch"])
        copy_tree(repo, commit, dest)
        if inp.get("since"):
            path = self._change(repo, inp["since"], commit, ctx, job)
            note = f"{note} The change since {inp['since']}: {path or 'it could not be made, so look at the files themselves'}.".strip()
            self.repos[job["id"]]["diff_file"] = path or "it could not be made"
        self.repos[job["id"]].update(commit=commit, repo_note=note)

    @staticmethod
    def _change(repo: str, old: str, new: str, ctx, job) -> str:
        """The change of the repo since the last report, as a file; empty when git cannot make it."""
        path = os.path.join(os.path.abspath(ctx.state_dir), "results", job["id"], "since.diff")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        done = _git(repo, "diff", "--no-ext-diff", "--no-color", f"--output={path}", "--end-of-options", old, new, "--",
                    timeout=ARCHIVE_TIMEOUT_S)
        return path if done is not None else ""

    @staticmethod
    def _drop_old(root: str, ctx) -> None:
        """Remove the copies of features that are over."""
        for name in os.listdir(root) if os.path.isdir(root) else []:
            m = re.fullmatch(r"feature-g(\d+)", name)
            if m and (ctx.client.get_goal(f"G-{m.group(1)}") or {}).get("state") in OVER:
                shutil.rmtree(os.path.join(root, name), ignore_errors=True)

    def job_inputs(self, job) -> dict:
        return {"happened": "", **(job.get("inputs") or {}), **self.repos.get(job["id"], {})}      # a job of an older core has none

    def kickoff(self, job, worker) -> str:
        return render_text(worker.kickoff, {**job, "inputs": self.job_inputs(job)})

    def session_cwd(self, job, worker) -> str | None:
        inp = self.job_inputs(job)
        return inp["repo_dir"] if inp["role"] == "scout" else None

    def extra_args(self, job, worker, agent) -> list:
        if getattr(agent, "name", None) != "claude":
            return []
        inp = self.job_inputs(job)
        allowed, tools = [*DOCS, f"Read(/{inp['repo_dir']}/**)"], ["Bash", "Read"]
        if inp["role"] == "scout":
            tools += ["Grep", "Glob", "WebFetch"]
            browser = inp["browser_tool"] if inp.get("figma") and inp.get("browser_tool") else ""
            if inp.get("source_tools") or browser or inp.get("user_settings"):
                tools.append("ToolSearch")      # without it every tool of every connector is described in full at the start
                denied = []
            else:
                denied = ["--strict-mcp-config"]        # nothing to open: no connector is started
            allowed += named_files(inp.get("given") or "") + list(inp.get("source_tools") or [])
            allowed += [f"Read(/{inp['diff_file']})"] if os.path.isabs(inp.get("diff_file") or "") else []
            hosts = [urlsplit(u).hostname for u in inp.get("links") or [] if isinstance(u, str)]
            allowed += [f"WebFetch(domain:{h})" for h in dict.fromkeys(hosts) if h]
            allowed += [browser] if browser else []
            own = bool(inp.get("user_settings"))
        else:
            skills = list(inp.get("skills") or [])
            tools += ["Skill"] if skills else []
            allowed += [f"Skill({s})" for s in skills]
            own, denied = bool(skills), ["--strict-mcp-config", "--disallowedTools=" + ",".join(f"Bash({c}:*)" for c in SEARCH)]
        return ["--tools=" + ",".join(tools), "--allowedTools=" + ",".join(allowed), *denied,
                "--setting-sources=" + ("user" if own else "local")]


# --- the dev and the reviewer ---------------------------------------------------------------------------

def work_dir(state_dir: str, docs: str, branch: str) -> str:
    return os.path.join(os.path.abspath(state_dir), WORK, docs, branch.partition("/")[2])


def remove_worktree(path: str) -> None:
    """Remove a worktree with all that is in it. Its branch goes too when a branch of the remote has its commits.
    Never `git worktree prune`: it forgets the owner's own worktrees when their folder is away for now."""
    repo = _git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if repo:
        branch, head = _git(path, "branch", "--show-current"), _git(path, "rev-parse", "HEAD")
        _git(repo, "worktree", "remove", "--force", path, timeout=ARCHIVE_TIMEOUT_S)
        if branch == f"feature/{os.path.basename(path)}" and head and _git(repo, "branch", "-r", "--contains", head):
            _git(repo, "branch", "-D", branch)
    shutil.rmtree(path, ignore_errors=True)


def sweep(state_dir: str, get_goal) -> None:
    """Remove the worktrees of features that are over, and of tickets a feature is not on any more. Those of a
    feature the core does not know now stay."""
    root = os.path.join(os.path.abspath(state_dir), WORK)
    for docs in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        m = re.fullmatch(r"feature-g(\d+)", docs)
        goal = get_goal(f"G-{m.group(1)}") if m else None
        if not goal:
            continue
        now = None if goal.get("state") in OVER else ((goal.get("facts") or {}).get("build") or {}).get("branch")
        for name in sorted(os.listdir(os.path.join(root, docs))):
            if now != f"feature/{name}":
                remove_worktree(os.path.join(root, docs, name))


def make_worktree(repo: str, default: str, branch: str, path: str) -> None:
    """A worktree of `repo` at `path` on `branch`. One that is there is used again, with what the try before
    left in it. A new branch starts from the default branch as it is now."""
    if _git(path, "branch", "--show-current") == branch:
        return
    remove_worktree(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    commit, note = find_commit(repo, default)
    if note:
        raise RuntimeError(f"{default} of {repo} could not be fetched, and a ticket starts from it as it is now")
    _git(repo, "worktree", "remove", "--force", path)       # git may still know one whose folder went
    there = _git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"refs/heads/{branch}")
    p = subprocess.run(["git", "-C", repo, "-c", "core.hooksPath=/dev/null", "worktree", "add", "--quiet",
                        *(["--end-of-options", path, branch] if there else ["--no-track", "-b", branch, "--end-of-options", path, commit])],
                       capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=ARCHIVE_TIMEOUT_S)
    if p.returncode != 0:
        raise RuntimeError(f"no worktree could be made: {p.stderr.strip()[-300:]}")


class DevJob(FeatureJob):
    def before_start(self, job, worker, ctx) -> None:
        inp = job["inputs"]
        sweep(ctx.state_dir, ctx.client.get_goal)
        path = work_dir(ctx.state_dir, inp["docs"], inp["work_branch"])
        make_worktree(os.path.expanduser(inp["repo_path"]), inp["branch"], inp["work_branch"], path)
        self.repos = {job["id"]: {"work_dir": path}}

    def session_cwd(self, job, worker) -> str | None:
        return self.job_inputs(job)["work_dir"]

    def extra_args(self, job, worker, agent) -> list:
        if getattr(agent, "name", None) != "claude":
            return []
        files = [f"{tool}(/{self.job_inputs(job)['work_dir']}/**)" for tool in ("Read", "Edit", "Write")]
        return ["--tools=Bash,Read,Edit,Write,Grep,Glob", "--allowedTools=" + ",".join(["Bash", *files]), "--strict-mcp-config",
                "--disallowedTools=" + ",".join(f"Bash({c}:*)" for c in NOT_FOR_DEV), "--setting-sources=project"]


class ReviewJob(FeatureJob):
    def before_start(self, job, worker, ctx) -> None:
        """Write the change of the pull request to one file: what is on its branch and not on the default one."""
        inp = job["inputs"]
        repo, branch = os.path.expanduser(inp["repo_path"]), inp["work_branch"]
        base, _ = find_commit(repo, inp["branch"])
        head, _ = find_commit(repo, branch)
        path = os.path.join(os.path.abspath(ctx.state_dir), "results", job["id"], "change.diff")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if _git(repo, "diff", "--no-ext-diff", "--no-color", f"--output={path}", "--end-of-options", f"{base}...{head}", "--",
                timeout=ARCHIVE_TIMEOUT_S) is None:
            raise RuntimeError(f"the change on {branch} could not be read")
        if not os.path.getsize(path):
            raise RuntimeError(f"there is no change on {branch}")
        self.repos = {job["id"]: {"diff_file": path, "work_dir": work_dir(ctx.state_dir, inp["docs"], branch)}}

    def session_cwd(self, job, worker) -> str | None:
        return None

    def extra_args(self, job, worker, agent) -> list:
        if getattr(agent, "name", None) != "claude":
            return []
        inp = self.job_inputs(job)
        return ["--tools=Bash,Read", "--allowedTools=" + ",".join([*DOCS, f"Read(/{inp['diff_file']})", f"Read(/{inp['work_dir']}/**)"]),
                "--strict-mcp-config", "--disallowedTools=" + ",".join(f"Bash({c}:*)" for c in SEARCH), "--setting-sources=local"]


class Worktrees:
    """The trigger that removes worktrees nobody needs any more. It reports no events."""

    def poll(self, cursor, ctx):
        sweep(ctx.config.state_dir, ctx.state.get_goal)
        return [], cursor
