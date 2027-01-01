# Setting up Roci and Autopilot for a new project

This is the order of steps for one new project: a repo whose tickets Autopilot builds, with Roci
asking you, following each run and carrying your answers. Each tool has its own guide. This page
joins them and names the steps that neither guide lists.

- Roci alone (an instance, its packs, your own workflows): `BUILD-WORKFLOWS.md`.
- Autopilot and the harness alone: the `README.md` of the Autopilot repo.

The names here are examples: the repo is `my-app` at `~/code/my-app`, its Jira project is `APP`,
the Roci home is `~/my-roci` with the instance `mine`, and Autopilot is loaded from
`~/code/autopilot-main`.

## Who does what

| Part | What it does | Where its state is |
| --- | --- | --- |
| The harness | One run: builds one ticket into a draft pull request, under the repo's own rules | `.harness/` in the repo |
| Autopilot | The loop: picks ready tickets, starts runs, verifies each claim, watches the pull request | `~/.harness/autopilot/` |
| Roci | Your desk: cards in Telegram and on the board, the bug and feature workflows, your answers | the instance's `state_dir` |
| The bridge pack | A Roci pack that asks Autopilot (`start`), follows it (`status --json`) and answers it (`answer`) | a pack in your Roci home |

The bridge pack is not in either repo yet. Until it is a built-in pack of the core, copy it from a
home that has one (step 6). The ticket for that move is
`.scratch/autopilot-pack/issues/01-bridge-pack-into-the-core.md`.

## What you need first

- Python 3.11 or newer, `git`, `gh` logged in, and `tmux`.
- The `claude` CLI, logged in.
- A Jira site, your account's email, an API token, and your Jira account id.
- A Telegram bot token and your Telegram user id, if you want cards on your phone.

Tokens never go into a repo or a config file. Roci reads them from the Keychain or from the
environment (`BUILD-WORKFLOWS.md`, "Secrets rule").

## 1. Install Autopilot where you do not develop it

Load the plugin from a worktree of `main` or from an install copy, never from a checkout you work in:

```bash
git worktree add ~/code/autopilot-main main
```

Add the alias that every message of the harness assumes, in your shell's startup file:

```bash
alias harness='python3 ~/code/autopilot-main/skills/build/scripts/harness.py'
```

## 2. Set the repo up for the harness

In the repo's main checkout, start Claude Code with the plugin and run the init skill:

```bash
claude --plugin-dir ~/code/autopilot-main
```

Then `/harness:harness-init`. It detects the repo's commands, asks whether the repo is team or solo,
whether it moves money, and which docs move with which code. It writes `.harness/` and ends when
`harness doctor --full` passes.

Two answers matter later and are easy to skip:

- **Release branches.** If hotfixes go to a release branch, give its pattern, for example
  `release/{version}`. It is stored as `branch_template` under `[release]` in `.harness/config.toml`.
  Without it a Hotfix is measured against the wrong base.
- **The deployed ref.** If bugs are investigated on the build that is live, give the command that
  prints it.

## 3. Commit the harness files on the base branch

```bash
git add .harness && git commit -m "Harness files" && git push
```

This is required, not tidy-up. In a solo repo the Verifier reads the check commands from
`.harness/config.toml` as committed on the base branch, because every run can edit its own copy.
Until the file is on `origin/<base>`, `autopilot check` says that no run starts in this repo.

In a team repo the Verifier instead reads the config you approved. Approve it yourself, in your own
terminal, from the repo:

```bash
harness approve-config
```

An agent session cannot run this command for you: it refuses there.

## 4. Tell Autopilot about the repo

Autopilot's own config is `~/.harness/autopilot/config.toml`:

```toml
owner = "<your Jira account id>"

[ai.claude]
cmd = "claude --plugin-dir ~/code/autopilot-main"

[jira]
site  = "your-site.atlassian.net"
email = "you@example.com"

[repos.my-app]
path = "~/code/my-app"
# token_cap = 2_000_000     # what one run may use; each has a default
# hours_cap = 4
```

Then check it. It exits non-zero and says what is missing, repo by repo, until all of it is there:

```bash
python3 ~/code/autopilot-main/autopilot/autopilot.py check
```

## 5. Make the Roci home

Follow `BUILD-WORKFLOWS.md`, sections 1 to 3, for the layout, the minimal config and how core and
runner are started. In short:

```text
~/my-roci/
  core/                  a clone of the Roci repo
  instance/mine.toml     the config
  packs/                 your own packs
```

Store the tokens once:

```bash
security add-generic-password -s roci-jira -a roci -w
```

```bash
security add-generic-password -s mine-telegram -a roci -w
```

## 6. Add the bridge pack

Copy the bridge pack from a home that has one into `~/my-roci/packs/harness`. A copy still holds
the first home's path to Autopilot in its `pack.toml`, so set your own in the instance config, which
wins over the pack's value:

```toml
[pack.harness]
autopilot = "/Users/you/code/autopilot-main/autopilot/autopilot.py"
```

A copied pack may also hold workflows and workers for the first home's own projects. Leave them
alone: they do nothing until something asks for them. Once the pack is built into the core, nothing
is copied and only this key is set.

## 7. The instance config

Add the packs, the live effects and one table for each repo. Every effect that is not listed under
`live` is a dry run: it is logged and nothing happens outside Roci.

```toml
[packs]
paths = ["../core/packs/core", "../core/packs/jira", "../core/packs/bug", "../core/packs/feature", "../packs/harness"]

[effects]
live = ["telegram.send", "jira.create", "jira.update",
        "autopilot.start", "autopilot.answer", "autopilot.look",
        "autopilot.investigate", "autopilot.gate"]

[telegram]
user_id  = 123456789
keychain = "mine-telegram"

[pack.jira]
site  = "https://your-site.atlassian.net"
email = "you@example.com"
```

For bugs, the core's pack `bug` diagnoses and the bridge pack has Autopilot reproduce and fix
(`BUILD-WORKFLOWS.md`, "Investigating a bug" and "Your own investigator"):

```toml
[[pack.bug.repos]]
name = "my-app"
path = "~/code/my-app"
tag  = "v{release}"            # how a release is tagged in the repo

[pack.bug.investigator]
kind = "autopilot-investigate"

[pack.bug.investigator.inputs]
repo = "{repo}"
release = "{release}"
tag = "{tag}"
good_release = "{good_release}"
good_tag = "{good_tag}"
diagnosis = "{diagnosis}"
observation = "{observation}"
investigation = "{goal}"

[pack.bug.fixer]
kind = "autopilot-fix"

[pack.bug.fixer.inputs]
diagnosis = "{diagnosis}"
result = "{result}"
repo = "{repo}"
release = "{release}"
issue = "{issue}"

[pack.harness.investigate.my-app]
project = "APP"                # the Jira project the bug's ticket is created in
reality = { "The app's entry point" = "Sources/App.swift:1" }
```

For planned features, add the repo to the pack `feature` (`BUILD-WORKFLOWS.md`, "Planning and
building a feature"):

```toml
[[pack.feature.repos]]
name   = "my-app"
path   = "~/code/my-app"
branch = "main"
check  = "<the command that runs the repo's tests>"
```

## 8. Check, then start

Each of these must pass before the first real ticket:

```bash
python3 ~/code/autopilot-main/autopilot/autopilot.py check
```

```bash
ROCI_CONFIG=~/my-roci/instance/mine.toml python3 ~/my-roci/core/bin/roci doctor --live
```

```bash
python3 ~/my-roci/core/bin/roci test ~/my-roci/packs/harness --with ~/my-roci/core/packs/core
```

Start Roci's core and runner as `BUILD-WORKFLOWS.md` says. Then start the Autopilot loop yourself,
in a terminal tab of its own, and leave it open:

```bash
python3 ~/code/autopilot-main/autopilot/autopilot.py run
```

Look first at what it would pick up, with `run --dry-run`. Never start the loop from an agent
session. Without a loop nothing is picked up, watched or verified; Roci says so when a request waits.

## 9. What stays yours during a run

Roci carries a tap or your words to Autopilot. Four things only your own terminal can do, from the
ticket's repo, and Roci's card shows the exact line when one is needed:

| Command | When |
| --- | --- |
| `harness approve-config` | A team repo's config changed, or was never approved |
| `harness verify <T>` | You want a claim checked again now, for example after you fixed something yourself |
| `harness owner-token <T> <verb> …` | A run needs your word in a form no button has, such as dismissing a finding |
| `autopilot reset <T>` | A run failed or was lost and should start over |

After a command, tap "I ran it, look again" on the card, or wait for the next poll.

## The first ticket

Start with one small ticket and watch it end to end before you hand over more: the card that it is
taken, the draft pull request, the Verification, and the card that it is delivered. Keep the pull
request a draft until you have read it. What went wrong on the first live bug of one install, and
what was changed for it, is in the Autopilot repo under `.scratch/live-trial-1-fixes/`.
