# A feature's plan, spec and tickets live in the home, not in the target repo

When Roci plans a feature, it writes the plan, the spec and the tickets to a folder in the home, outside every repo, and passes that path to each job. The owner wants these documents never to reach a remote, and each ticket is built in its own fresh worktree, where untracked files of the repo do not appear.

## Considered options

- **In the target repo under `.scratch/<feature>/`, ignored through `.git/info/exclude`.** Rejected: a fresh worktree has none of the files, so every build job would need them copied in, and one wrong `git add -f` pushes them.
- **In the target repo, committed.** This is how this repo keeps its own tickets, and it stays so. Rejected for planned features: the owner does not want the documents on a remote.

## Consequences

- The documents exist on one machine only. A feature cannot be continued from another machine unless the home folder is copied.
- A pull request cannot link to its ticket file. When the feature has Jira issues, the pull request names the Jira key instead.
