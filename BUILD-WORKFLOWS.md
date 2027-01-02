# Building Workflows on Roci

This guide is for anyone — and any AI coding agent — who clones `roci` and wants to run a personal or team instance and build custom workflows.

Keep all custom configs, packs, prompts, and secrets **outside** this `core/` folder. Never edit `core/` just to add a workflow.

---

## 1. Instance layout

Create a home folder that holds this repo as `core/` next to your instance config and custom packs:

```text
<home>/
  core/                      # clone of this repo (do not put secrets or custom packs here)
  instance/
    my-roci.toml             # your instance config (ports, state dir, backends, pack paths)
  packs/
    my-pack/                 # your own workflows, workers, hooks, adapters, and tests
      pack.toml
      workflows/*.toml
      workers/*.toml
      hooks.py               # optional: pure Python routing/fanout/event hooks
      adapters/*.py          # optional: custom triggers, effects, or worker adapters
      tests/*.json           # offline simulator tests run via `roci test`
```

Requirements:
- Python 3.11+ (standard library only, no `pip install` needed).
- One or more agent CLIs installed and logged in if you run AI workers (`claude`, `codex`, or `agy`), or plain shell commands for agentless workers.
- A session backend: `headless` (no multiplexer required), `tmux`, or `hc` (Herdr).

---

## 2. Minimal instance config (`instance/my-roci.toml`)

```toml
machine   = "local"
state_dir = "~/.my-roci"

[instance]
name = "myroci"              # 2-12 chars: a-z then a-z 0-9; keeps multiple instances apart

[api]
host = "127.0.0.1"
port = 7624

[board]
name        = "My Roci"
theme_color = "#151832"
# macOS: "Open session" on a goal opens a Terminal window. Default false: the board shows the command to copy.
# open_terminal = true

[packs]
# Paths resolve relative to this config file's directory.
paths = [
  "../core/packs/core",
  "../packs/my-pack",
]

[runner]
# Use ["tmux", "headless"] or ["headless"] if you do not use Herdr (`hc`).
# Default when omitted is ["hc", "headless"].
backends = ["tmux", "headless"]
# macOS: no idle sleep while a job is in progress. Default true.
# keep_awake = false

[owner]
actor = "owner"
name  = "Owner"

[effects]
# Effects NOT listed here run in dry-run mode (logged, never executed externally).
live = ["telegram.send"]

# Optional: enable Telegram notifications and interactive approval buttons.
# Set the bot token via env var ROCI_TELEGRAM_TOKEN (or macOS Keychain service `myroci-telegram`).
# [telegram]
# user_id  = 123456789
# keychain = "myroci-telegram"
```

### Secrets rule
Never store tokens or API keys in TOML files or git. `roci.secrets.secret(name)` checks:
1. macOS Keychain generic password with service `<name>` (`security find-generic-password -s <name> -w`), then
2. Environment variable (`ROCI_TELEGRAM_TOKEN` for `roci-telegram`; otherwise uppercase with underscores, e.g. `myroci-telegram` -> `MYROCI_TELEGRAM`).

---

## 3. Running Roci (with or without Herdr)

### Option A — Without Herdr (`tmux` or `headless` backend)
Run the core daemon and the runner in two terminals (or `tmux` windows, `launchd`, or `systemd`):

```sh
# Terminal 1: core (SQLite event store, workflow engine, HTTP API, web board, Telegram, schedules)
ROCI_CONFIG=/path/to/<home>/instance/my-roci.toml \
  python3 /path/to/<home>/core/bin/roci serve

# Terminal 2: runner (leases ready jobs, launches worker sessions, delivers replies)
ROCI_CONFIG=/path/to/<home>/instance/my-roci.toml \
  python3 /path/to/<home>/core/bin/roci runner
```

For `roci restart` to work with `tmux` and no `hc`, make each command the pane's own, with
`--config`:

```sh
tmux new-session -d -s my-roci-core   python3 /path/to/<home>/core/bin/roci serve  --config /path/to/<home>/instance/my-roci.toml
tmux new-session -d -s my-roci-runner python3 /path/to/<home>/core/bin/roci runner --config /path/to/<home>/instance/my-roci.toml
```

Check health and status:
```sh
ROCI_CONFIG=/path/to/<home>/instance/my-roci.toml python3 /path/to/<home>/core/bin/roci doctor
ROCI_CONFIG=/path/to/<home>/instance/my-roci.toml python3 /path/to/<home>/core/bin/roci now
```

Open the local web board at `http://127.0.0.1:7624/`.

### Option B — With Herdr (`hc`)
Set `backends = ["hc", "headless"]` (or omit `[runner].backends`) and use the bundled scripts:

```sh
ROCI_CONFIG=/path/to/<home>/instance/my-roci.toml /path/to/<home>/core/bin/start.sh
ROCI_CONFIG=/path/to/<home>/instance/my-roci.toml /path/to/<home>/core/bin/stop.sh
```

---

## 4. Complete example pack

Existing working examples already live in this repo:
- `packs/news-digest/` — scheduled headless agent + Telegram delivery (`manager` omitted, default on).
- `packs/feature/` — jobs that report data, `then` hooks, rounds of questions, documents and checked settings (section 8).
- `packs/bug/` — a script job that checks what an agent wrote, one retry and then a question, without a manager (section 9).
- `tests/fixtures/pack_sample/` — `wait`, `ask`, `fanout` with dependencies (`blocked_by`), custom `hooks.py`, custom effect adapter, and simulator tests.

Below is a minimal, self-contained example pack (`packs/repo-check/`) that runs a headless agent to review a target repository or URL, asks you if it hits uncertainty, and notifies you when done.

### `packs/repo-check/pack.toml`
```toml
name = "repo-check"
title = "Repo check"
description = "Run a quick automated check on a repository and report back."
version = "0.1.0"
space = "shared"

intake = [
  { kind = "repo-check", workflow = "repo-check", describe = "Check a repo path or topic and report findings" },
]
```

### `packs/repo-check/workers/checker.toml`
```toml
name = "checker"
title = "Repo checker"
role = "Inspects a repository and writes a short summary."
backend = "headless"          # headless | tmux | hc | fake
agents = ["claude", "codex"]  # built-in agents: claude, codex, agy (first is default)
cap = 1
live = false                  # flip to true when ready to run real sessions

kickoff = """Inspect {target} and summarize key findings in under 500 characters.

Focus on: {focus}.
Report back with `roci result --ok --summary "<summary>"`."""

resume = "Finish the check on {target} and report with `roci result`."

# Put `[args]` after top-level keys (TOML attaches following keys to the open table).
[args]
claude = ["--permission-mode", "dontAsk", "--allowedTools=Bash(roci result:*),Read,Glob,Grep"]
codex = ["--sandbox", "read-only"]
```

### `packs/repo-check/workflows/repo-check.toml`
```toml
name = "repo-check"
title = "Repo check"
description = "Run a single check job and send a summary."
handles = ["repo-check"]
start = "run"
manager = false               # deterministic flow; omit or set true to allow manager recovery

[step.run]
type = "job"
worker = "checker"
retries = 1
inputs = { target = "{goal.inputs.target}", focus = "{goal.inputs.focus}" }
on.ok = "notify"
on.partial = "notify"
on.failed = "end.parked"
on.lost = "end.parked"

[step.notify]
type = "effect"
effect = "telegram.send"
payload = { kind = "repo-check", text = "{result.run.summary}", goal = "{goal.id}" }
on.sent = "end.done"
on.declined = "end.done"
on.failed = "end.parked"
```

### `packs/repo-check/tests/happy.json`
A test may also carry `"config": {...}`: values over the pack's `[config]`, as an instance would set them,
and `"packs": ["jira"]`: built-in packs to load for this test besides those of `--with`.
```json
{
  "workflow": "repo-check",
  "goal": {
    "title": "Check demo repo",
    "inputs": {"target": "/tmp/demo", "focus": "tests and lint"}
  },
  "events": [
    {"type": "job.leased", "job": "J-1", "body": {"runner": "local", "until": "2026-01-01T00:20:00Z"}},
    {"type": "job.started", "job": "J-1", "body": {"session": "S-1"}},
    {"type": "job.result", "job": "J-1", "body": {"verdict": "ok", "summary": "All 12 tests pass."}},
    {"type": "effect.sent", "body": {"effect": "E-1", "result": {"ok": true}}}
  ],
  "expect_commands": [
    {"type": "StartJob", "key": "G-1:run:job:1", "worker": "checker"},
    {"type": "Advance", "key": "G-1:run:goto:1", "to": "notify"},
    {"type": "RequestEffect", "key": "G-1:notify:effect:1", "kind": "telegram.send"},
    {"type": "Advance", "key": "G-1:notify:goto:1", "to": "end.done"},
    {"type": "SetGoalState", "key": "G-1:end.done:state:1", "state": "done"}
  ],
  "expect_goal": {"state": "done", "step": "end.done"}
}
```

Run the pack simulator test (no daemon, no network, no agent tokens spent):
```sh
python3 core/bin/roci test packs/repo-check --with core/packs/core
```

---

## 5. Pack & schema reference

### `pack.toml`
| Key | Required | Notes |
|---|---|---|
| `name` | yes | Unique pack identifier. |
| `version` | no | String, default `"0"`. |
| `title`, `description` | no | Display text for board and docs. |
| `space` | no | `"shared"`, `"per_goal"`, a group name (`a-z 0-9 -`), or a table `{ <kind> = "per_goal", default = "shared" }`. |
| `space_by_input` | no | Input key name (`a-z 0-9 _`) to group goals sharing that input value. |
| `intake` | no | List of `{ kind = "...", workflow = "...", describe = "..." }` tables so frontdoor/chat/CLI intake can start your workflows. An entry may carry `fields`: the board then draws a form for it (below). |
| `answerer` | no | Optional worker name that attempts to answer worker questions before escalating to the owner. |
| `[config]` | no | Default pack config values (overridable per instance in `instance/<name>.toml` under `[pack.<name>]`). |
| `[settings]` | no | Checks and uses the pack's config when it loads: `check`, `files`, `roles` (below). |
| `old_names` | no | Names this pack had before. An instance's `[pack.<old name>]` table is still read, and a key that `[pack.<name>]` sets too wins there. |
| `[doctor]` | no | `check = "adapters.<file>.<function>"`: `roci doctor` calls it with the pack's config and prints a line `pack <name>`. A function that takes a second argument gets the names of the loaded packs there, for a pack that needs another one beside it. It returns a list of sentences, one for each thing that is wrong; an empty list is fine. Unlike `[settings] check` it does not stop the load, and it may look at the disk. |
| `[[schedule]]` | no | `{ name, cron (5 fields), goal_kind, inputs = {}, enabled = true/false }`. |
| `[[trigger]]` | no | `{ name, class = "adapters.<file>.<Class>", interval_s = 60, config = {} }`. |
| `[[effect]]` | no | `{ kind, class = "adapters.<file>.<Class>", policy = "tap" \| "auto", may_skip_tap = false }`. With `may_skip_tap = true` a hook may request a `tap` kind with `policy = "auto"`: no tap then, so only where the owner approved the same thing before. Built-in effects (`telegram.send`, `herdr.space`, `roci.restart`) need no declaration. |

**A form for starting a goal.** An `intake` entry with a list of `fields` gets a form under
"Start goal" on the board: a title and one box per field, instead of the title and one text box. An
entry without `fields` keeps the text box. With several keys per field, write the entries as tables:

```toml
[[intake]]
kind = "repo-check"
workflow = "repo-check"
describe = "Check a repo and report findings"
fields = [
  { name = "target", label = "Repository", kind = "choice", options_from = "repos", required = true },
  { name = "ticket", label = "Ticket", kind = "link", watch = true },
  { name = "focus", label = "Focus on", kind = "long_text" },
]

[config]
repos = [{ name = "app", path = "/path/to/app" }]
```

| Field key | Required | Notes |
|---|---|---|
| `name` | yes | The input's name (`a-z 0-9 _`), read as `{goal.inputs.<name>}`. Not `agent`, `ai` or `machine`: the form sets those itself. |
| `label` | yes | The text over the box. |
| `kind` | yes | `text`, `long_text`, `link` (must start with `http://` or `https://`), `links` (one per line; the input is a list) or `choice`. |
| `required` | no | `true` stops the submit while the field is empty, with a message at the field. Default `false`. |
| `required_from` | no | A key of the pack's `[config]`: the field is required while that key is `true`. |
| `watch` | no | `true` also puts the value into the goal's links under the same name, so events about it reach the goal (a ticket or a PR). Default `false`. Works for any kind: a ticket key can be a `text`. |
| `options` | for `choice` | A list of words. |
| `options_from` | for `choice` | Instead of `options`: the key of the pack's `[config]` that holds them, a list of words or of tables with a `name`. An instance sets its own under `[pack.<name>]`. Only the names are shown, and the chosen name is the input. |

Every field is an input of the goal, also an empty one (`""`, or `[]` for `links`), so a template may
name an optional field. The board does these checks; a goal started another way (CLI, HTTP, a
schedule, chat) is not checked against the fields and may lack an input. A field with a missing or
unknown key fails the pack's load, with the file and the field in the message.

**Settings that are checked at load.** With a `[settings]` table a pack says what its config must be. A
value that is not right stops the load, and the message names the file and the key
(`instance/my-roci.toml: pack.repo-check.depth: must be 1 or more`).

```toml
[settings]
check = "check_config"          # hook(config) -> ["<key>: <what is wrong>"]
files = ["template"]            # config keys that hold the path of a text file
[settings.roles]                # role -> the pack's worker for it
checker = "checker"
```

- A path in `files` is relative to the instance's config file, or to the pack's folder for the pack's own default. The text is read once, at load.
- With `roles`, an instance may set `[pack.<name>.workers] <role> = "<worker>"` to use a worker of its own, and `[pack.<name>.models] <role> = "<model>"`. An unknown role stops the load.
- Hooks read all of it from `view.registry.pack("<name>")`: `.config`, `.files[<key>]` and `.roles[<role>]` (return that from `route`).

### `workers/<name>.toml`
| Key | Required | Notes |
|---|---|---|
| `name` | yes | Unique worker name. |
| `backend` | yes | `"headless"`, `"tmux"`, `"hc"`, or `"fake"`. |
| `agents` | no | List of agent names (default first), e.g. `["claude", "codex", "agy"]`. Built-in agents live in `packs/core/agents/`. Omit (or `host = "none"`) for non-AI scripts. |
| `args` | no | List of CLI flags (shared) or `[args]` table per agent (`claude = [...]`, `codex = [...]`). |
| `cap` | no | Max concurrent jobs for this worker (int >= 1, default `1`). Optional `cap_group` shares a cap across workers. |
| `cwd` | no | Working directory for the session (supports `~`). |
| `live` | no | Boolean, default `false`. Must be `true` for the runner to execute real jobs. |
| `kickoff`, `resume`, `cleanup` | no | Prompt templates. Can reference job inputs by name (`{target}`), `{job.*}`, `{goal.*}`, and `{prefix}` (agent command prefix: `/` for Claude/Agy, `$` for Codex). |
| `adapter` | no | Default `"native"`, or `"adapters.<file>.<Class>"` for custom session observation. |
| `aliases` | no | Alternate worker names (e.g. `<worker>-<agent>` pins that agent). |
| `title`, `role`, `team`, `icon` | no | Short labels shown on the board. |

**How native worker sessions talk back to Roci:**
The runner injects `ROCI_JOB`, `ROCI_URL`, and `ROCI_TOKEN` into every job session and appends reporting instructions to the kickoff prompt. Inside a session, the worker calls:
- `roci result --ok|--partial|--failed --summary "<text>" [--output name=url] [--file path]`
- `roci ask --text "<question>" [--tried "<what was tried>"] [--option id:label] [--effect id:"<what happens>"] [--recommended id]`
- `roci progress "<status line>"`
- `roci handoff --kind <kind> --inputs '<json>'`
- `roci result --ok --summary "<text>" --data '<json object>'` (or `--data -` to read it from stdin): adds the output `{"name": "data", "data": {...}}`, for hooks to decide on
- `roci doc list`, `roci doc get <name>`, `roci doc put <name> [--text "<text>"]` (without `--text` from stdin): the goal's own documents in the pack's store, linked from the goal on the board. A job writes only those of its own goal; `list` and `get` take `--goal G-n` to read those of its goal's parent, and of no other.

Owner-only commands (`say`, `answer`, `approve`, `pause`, `resume`, `stop`, `retry`, `clean`, `restart`, `set`) are blocked inside job sessions (`ROCI_JOB` set).

### `workflows/<name>.toml`
Top-level keys:
- `name` (required), `start` (required step id), `handles` (list of goal `kind` strings this workflow handles).
- `manager` (bool, default `true`): when `false`, transitions to `manager` are disallowed and `manager_may` is unused.
- `manager_may`: list of step ids the manager agent is allowed to jump to during recovery.
- `close_after`: list of step ids whose completion into `end.done` cleans up open sessions.
- `announce`: `false` or a template string (`{goal.*}` / `{facts.*}`) for start announcements.
- `peers`: optional hook name in `hooks.py` returning link values to watch on peer goals.
- `always = "<hook>"`: `hook(view, now) -> list[Command | dict]`, called each time an open goal is looked at (at least once a minute), before its step. For limits, reminders and anything else that may happen at every step. The facts it sets are seen by the step's hooks; when it moves the goal, the step is not looked at. Give what it sends or asks a key of its own (`f"{view.id}:remind:1"`), so it goes out once. With this key `view.spent` holds what the jobs of the goal and of its children cost by the usage ledger, `{goal: US dollars}`.
- `said = { take = "<hook>", do = "<hook>", label = "Change request" }`: messages of the owner to a goal go to its workflow instead of a session; see "Words to a goal" below.
- `title`, `description`, `starts`: human-readable metadata for the board.

Step types (`[step.<id>]`):
1. `type = "job"`
   - Required: `worker` (worker name, `"@route"` to call `hooks.route(view)`, or `"@same"` to repeat the last job's worker), `on = { ok, partial, failed, lost }`.
   - Optional: `inputs = {}`, `more_inputs = "<hook>"`, `mode = "run" | "cleanup"`, `retries = 0`, `machine`, `kind`, `do = "<hook>"`, `then = "<hook>"`.
2. `type = "wait"`
   - Needs `for = ["<event.type>", ...]` and/or `after = "<n><m|h|d> -> <target>"`.
   - Optional: `on."<event.type>" = "<target>"`, `do = "<hook>"`.
3. `type = "ask"`
   - Required: `text`, `options = [{ id = "...", label = "..." }]` (1 to 6 options), `on.<option_id> = "<target>"`.
   - Optional: `tags = [...]`, `allow_text = true|false`, `on.text = "<target>"`.
   - `offer = "<hook>"`: `hook(view) -> [option ids]`, for options that do not always apply. Only those are shown.
   - Several questions in one ask: `questions` instead of `options`; see "An ask with several questions" below.
4. `type = "effect"`
   - Required: `effect = "<kind>"`, `on = { sent, declined, failed }`.
   - Optional: `payload = {}`, `resume_on_decline = true|false` (requires `on.declined = "end.parked"`).
5. `type = "fanout"`
   - Required: `items = "<hook>"`, `on = { all_done, any_dropped }`.
   - Optional: `start_all = true|false` (when `false`, children wait for their `blocked_by` siblings before creation).
6. `type = "manager"`
   - Optional: `for = [...]`, `do = "<hook>"`, `on.<event>`.

Common step keys: `note`, `enter = ["<effect_kind>:<arg>"]`, `fires`, `moves`.

End targets: `end.done`, `end.parked`, `end.dropped`, or `manager` (when `manager = true`).

Templates in workflow fields (`inputs`, `payload`, `text`, `machine`, `questions`) support four roots:
- `{goal.id}`, `{goal.title}`, `{goal.inputs.<key>}`, `{goal.links.<key>}`
- `{result.<step_id>.summary}`, `{result.<step_id>.verdict}`, `{result.<step_id>.outputs.<key>}`
- `{facts.<key>}`
- `{answers.<step_id>.<question_id>.text}`, `{answers.<step_id>.<question_id>.option}`, or `{answers.<step_id>}` for all of them: the newest answered ask with several questions of that step
Use `{{` and `}}` for literal braces.

#### An ask with several questions
The owner gets one form on the board and answers all questions with one Submit:

```toml
[step.round]
type = "ask"
text = "Before the plan for {goal.title} is written, please settle these."
on.answered = "plan"

[[step.round.questions]]
id = "api"
text = "Which API?"
options = [{ id = "A", label = "v1" }, { id = "B", label = "v2", recommended = true }]

[[step.round.questions]]
id = "name"
text = "What is it called?"
allow_text = true

[step.plan]
type = "job"
worker = "planner"
inputs = { api = "{answers.round.api.option}", name = "{answers.round.name.text}" }
on = { ok = "end.done", partial = "end.parked", failed = "end.parked", lost = "manager" }
```

- Each question has an `id` (letters, digits, `-`, `_`; at most 40) and a `text`, and `options` (at most 6, at most one with `recommended = true`), `allow_text = true`, or both. With both, the form has an "Other" box.
- The step has no `options` and no `allow_text` of its own, and one outcome: `on.answered`.
- `questions = "<hook>"` calls `hook(view) -> list` in `hooks.py` instead, for questions a job wrote: return `view.result("<step>")["outputs"][0]["questions"]`, for example. A list that is not right parks the goal with the reason. The texts are taken as they are, without templates. A `wait` or `job` step's `do` hook can also return `Ask(question={"text": ..., "questions": [...]})`.
- In a hook, `view.answers()["round"]["api"]` is `{"option": "B", "text": "v2"}`. `text` is the option's label, or the owner's words when `option` is `None`.
- Every question needs an answer: one that misses a question or names an unknown option is refused, with the reason.
- Only the owner answers such an ask: no lookup, answerer or manager gets it first.
- Telegram sends one message with the number of questions and a link to the form. When every question has a recommended option, it has the button "Accept all recommended".
- On the command line, `roci goal G-1` lists the questions, and `roci answer Q-3 api=B --text name="Basket"` answers them.
- In a simulator test the owner's answer is `{"type": "question.answered", "question": "Q-1", "actor": "you", "body": {"by": "you", "answers": {"api": {"option": "B"}, "name": {"text": "Basket"}}}}`.

#### Words to a goal
Without `said` a message to a goal is typed into its session. With it the workflow takes the words, at any
step and also after the goal's end:

- `take(view, text) -> (how, reply)` says what becomes of them, and must change nothing. `how` is `"take"`,
  `"answer"` (the words answer the open question, which must allow text) or `"refuse"`. The owner reads `reply`.
  It is also called with an empty text, to show on the board whether the goal takes words now. When it fails,
  the words are refused and the core's log says why.
- `do(view, event, now) -> list[Command | dict]` is called once for each message that was taken
  (`event.body["text"]`), at whatever step the goal is, in the order they came. The goal may have moved since
  `take`, also to its end. A parked goal is opened first.
- `label` names the box on the goal's page.
- To go on from a goal that is over, `do` can return `CreateGoal(..., step="<step>", facts={...})`: the new
  goal starts at that step, with those facts.
- In a simulator test: `{"type": "goal.said", "goal": "G-1", "actor": "you", "body": {"text": "..."}}`.

---

## 6. Hooks and adapters (Python)

### `hooks.py` (must be pure)
Hooks run inside the workflow engine and **must be pure** (no network, no disk I/O, no wall clock, no mutable globals):
- `route(view) -> str | None`: returns a worker name for `worker = "@route"`.
- `more_inputs(view) -> dict`: adds computed keys to a job step's `inputs`.
- `items(view) -> list[dict]`: returns fanout child specs:
  `{"id": "a", "kind": "child-kind", "title": "...", "inputs": {...}, "links": {...}, "blocked_by": [...]}`.
- `do(view, event, now) -> list[Command | dict]` (on `wait` steps) or `do(view, job, now) -> list[Command | dict]` (on `job` steps): emits engine commands (`Advance`, `StartJob`, `Ask`, `RequestEffect`, `SetTimer`, etc. from `roci.model`).
- `then(view, job, now) -> list[Command | dict]` (on `job` steps): called once the job is over, whatever its outcome, but not for a lost job that is started again. It may store facts (`SetFact`), and lead elsewhere than `on` says with `Advance(..., key=view.key("goto"))`. Name the steps it leads to in the step's `moves`, so the board can draw them.
- `peers(view) -> Iterable[str]`: returns link values to watch across sibling goals.

### Trigger adapter (`adapters/<name>.py`)
```python
class MyTrigger:
    def __init__(self, config: dict):
        self.config = config

    def poll(self, cursor, ctx) -> tuple[list[dict], object]:
        # Every event must have "type" and a deterministic "key" (deduplicates repeats).
        events = []
        return events, cursor
```

### Effect adapter (`adapters/<name>.py`)
```python
class MyEffect:
    kind = "my.action"

    def describe(self, payload: dict, ctx) -> dict:
        # Shown to the user on approval cards when policy = "tap".
        return {"target": payload.get("target", ""), "draft": payload.get("text", "")}

    def send(self, payload: dict, ctx) -> dict:
        # Only called when policy is satisfied AND "my.action" is in [effects] live.
        return {"ok": True}
```

### Ticket tracker events (Linear, Jira)
A trigger that watches tickets should send the event kinds the core already folds into goal facts:
`linear.ticket.changed` or `jira.issue.changed`, with `{ticket, url, state, was, state_type, ...}`.
Every open goal whose `links` hold that ticket key (or, for Jira, its URL) then gets the body merged
into `facts[<link name>]`, and its `wait` steps see the event.

For Jira Cloud this is built in: `packs/jira` (off until you list it). To switch it on:

1. Create an API token for the Atlassian account Roci should act as, and store it in the Keychain
   yourself (it asks for the token): `security add-generic-password -s roci-jira -a roci -w`.
   Without a Keychain, set the env variable `ROCI_JIRA`.
2. In `instance/<name>.toml`, add the pack to `[packs] paths` and say where Jira is:

   ```toml
   [packs]
   paths = ["../core/packs/core", "../core/packs/jira", "../packs/my-pack"]

   [pack.jira]
   site  = "https://<site>.atlassian.net"
   email = "<account email>"
   ```
3. Give goals a link to their issue, `links = {"ticket": "ABC-12"}`: an issue key that is only in
   `inputs` or in the goal's words is not watched.
4. In your workflows, use the effects `jira.create`, `jira.comment` and `jira.update` (it changes the
   title, the description or the assignee of an issue, and can add a comment). Each waits for a tap, and is a dry run until you add it
   to `[effects] live`. Only `jira.update` may go without a tap, when a workflow asks for that.
   `jira.create` and `jira.comment` can attach files: `attachments`, a list of full paths on the machine
   the core runs on. The card names each file and its size. A ticket of `jira.create` may name a `priority`,
   by the name Jira has for it; without one the field is left to Jira.

To have mentions answered too, set `mentions = true` under `[pack.jira]`: a comment that mentions you
starts a goal that drafts a reply and asks you before posting it (posting needs `jira.comment` in
`[effects] live`). The draft is written by a Claude session that reads Jira through Atlassian's MCP
server. Sign in once on the runner's machine (it opens a browser):

```sh
claude mcp add --scope user --transport http atlassian https://mcp.atlassian.com/v2/mcp
claude mcp login atlassian
```

The first command also offers that server to your own Claude sessions. If the login ends, the goal is
parked with the reason and nothing is posted.

Payloads, the event body and the other config keys: `README-dev.md`, "The Jira pack".

---

## 7. Starting goals and debugging

Once `roci serve` and `roci runner` are running:

- **Via HTTP API** (works for any custom `kind` without needing Telegram):
  ```sh
  curl -sS -X POST http://127.0.0.1:7624/v1/goals \
    -H 'Content-Type: application/json' \
    -d '{"kind": "repo-check", "title": "Check my app", "inputs": {"target": "/path/to/repo", "focus": "tests"}}'
  ```
- **Via CLI chat intake** (requires an `intake` entry in `pack.toml` and an agent configured for frontdoor):
  ```sh
  python3 core/bin/roci say "Check /path/to/repo focusing on tests"
  ```
- **Via schedule or trigger**: declared in `pack.toml` (`[[schedule]]` or `[[trigger]]`).

Useful inspection commands:
```sh
python3 core/bin/roci now
python3 core/bin/roci goals
python3 core/bin/roci goal G-1
python3 core/bin/roci why G-1
python3 core/bin/roci workers
python3 core/bin/roci test packs/my-pack --with core/packs/core
python3 core/bin/roci replay G-1 --config instance/my-roci.toml
```

---

## 8. Planning and building a feature (the built-in pack `feature`)

For a feature that is too big for one change. You fill in a form with its sources. A scout reads them
and the repo, you are asked in rounds what is still open, and you approve first a plan, then a spec and
a few tickets. The documents are kept in the instance's state folder and linked from the goal, not in the
repo. The tickets can also be created in Jira. Then the tickets are built one by one: each is one pull
request, and the next one starts when you have merged it. After the last merge the result is compared with
the spec. Roci merges nothing.

It is off until an instance lists it:

```toml
[packs]
paths = ["core/packs/core", "core/packs/feature"]

[[pack.feature.repos]]
name = "app"
path = "~/code/app"
branch = "main"                 # optional, default "main"
check = "make test"             # optional: the command that must pass before a pull request is opened

[pack.feature.models]           # optional, per role
scout = "<a cheap model>"
planner = "<a strong model>"
dev = "<a strong model>"
```

Then "Start goal" on the board has the form **Feature**.

| Key under `[pack.feature]` | Default | Notes |
|---|---|---|
| `repos` | `[]` | The repos the form offers. |
| `ticket_cap` | `6` | At most so many tickets that are not merged yet. What does not fit is listed as later phases. |
| `round_cap` | `4` | At most so many rounds of questions for a plan. What is open after that is written down as an assumption. A change you ask for at the plan's approval starts a new count. |
| `skills` | `[]` | Skills the griller, planner, writer and replanner use when they are installed. |
| `ticket_template` | the pack's own | A text file the tickets follow. A path is relative to the instance's config file. |
| `source_tools` | reading tools of hosted connectors | What the scout may call to read sources. List reading tools only. When your connectors have other names, set your own list. A run that has no source to open starts no connector. |
| `browser_tool` | `""` | A tool that reads a Figma page when its connector refuses because of its limit. Without one you are asked for screenshots or a PDF. |
| `user_settings` | `false` | `true` lets the scout load your own agent settings, for MCP servers you set up yourself. **What you allowed there, the scout may then do too.** |
| `subtask_type` | `"Sub-task"` | What your Jira calls the issues under a story or task. In some projects it is `"Subtask"`. |
| `builder_reads_jira` | `false` | `true` when what builds your tickets reads them from Jira (below). |
| `ready_marker` | `""` | The words that tell such a builder that a ticket may be built. No ticket is created with them. |
| `builder` | `{}` | A goal kind of your own that builds one ticket, and its inputs (below). Empty: the pack's dev and reviewer build. |
| `watch_pull_requests` | `true` | Asks `gh` every minute how the open pull requests of the features stand. `false` when a pack of yours already reports `github.pr.merged` and `github.pr.closed`; a review, failed checks or a conflict then bring no builder back. |
| `builder_runs` | `5` | At most so many runs of the pack's dev for one ticket: first tries, retries, and returns to its pull request. Then you are asked. |
| `spend_limit` | `0` | In US dollars, by the usage ledger, for one feature. When it is reached you are asked before another agent starts. `0`: no limit. |
| `remind_after` | `["1d", "3d"]` | A question or a pull request that waits for you is said again after each of these times. `[]`: never. |
| `turn_after` | `"7d"` | When a feature has waited for you so long and another one waits for the repo, you are asked whether it keeps its turn. |
| `models.<role>` | not set | The model of a role. Not set: the agent's own default. |
| `workers.<role>` | the pack's own | A worker of your own for a role. |

A wrong value, an unknown role or a template that is not there stops the load, with the key in the message.

**Who may do what.** Five roles plan: `scout`, `griller`, `planner`, `writer`, and `replanner` for change requests. Two build: `dev` and
`reviewer` (below). The `checker` says at the end what is met. Only the scout opens the
sources and searches the repo. It works in a copy of the default branch, so work that is not merged is
not read; to make the copy, Roci runs `git fetch` in your repo and touches nothing else there. The
other three planners get the scout's report, the documents, and may open a file the report names. The approval
cards say what was not read and where the documents and the code differ; the second one leaves out what you approved with the first. What is built differently from
the documents is always your question, never decided by an agent.

**The tickets in Jira.** List the Jira pack too, and `jira.create` in `[effects] live` (without that it is a
dry run). When the form has a Jira ticket, the second approval then also offers "Approve and create in
Jira". Under a story or task the tickets become subtasks, under an epic child issues. If the ticket is
itself a subtask, or could not be read, you are asked for another one. One tap creates them all, in the
order they are built, and each ticket file gets the key of its issue (`**Jira:** ABC-12`). When you decline the
tap, the feature goes on with the files alone. When Jira refuses, the goal is parked with the reason. Resume
it, and the manager can go back to the step `texts`: what exists already is not created again.

**Building a ticket.** After the second approval the `dev` gets a git worktree of its own under the
instance's state folder, on a new branch `feature/g12-01-<title>` cut from the default branch as it is
then. It reads its ticket, `spec.md` and the scout's report, writes the tests first, runs your `check`,
pushes the branch and opens a draft pull request. The `reviewer` gets the change as one file, with the
ticket, and passes it or sends it back, once. Then Roci marks the pull request ready and tells you. When
you merge it, the worktree is removed and the next ticket starts from the new default branch. Your own
checkout is never changed; Roci runs `git fetch` in it and adds the branch and the worktree.

- It needs `git push` and `gh` (logged in) on the machine of the runner, and `gh` on that of the core.
- The dev may run any command, as you would, but not `gh pr merge`, `gh pr ready`, `gh pr comment` or `gh pr review`. That is a rule on
  the command's words, not a wall: protect your default branch as you would for any contributor.
- One feature builds in a repo at a time. Others wait for their turn, the one that has waited longest
  first. A parked feature keeps its turn until you resume or drop it. Two repos build side by side.
- After two failures of a ticket, a second review that does not pass, or a pull request you closed, you
  are asked: Retry, Skip this ticket, Change the plan, or Stop. Skip and Change start a change request (below).
- A job of the `headless` backend is stopped after an hour. For longer builds set
  `[runner.headless] timeout_s = 7200`.
- The goal's page shows which ticket the feature is on, and what each role has used.

**After the pull request.** While a pull request waits for you, Roci asks `gh` about it every minute. The dev
comes back to the same branch and pull request, once for each of these:

| What | When |
|---|---|
| review | The owner, a member of the organisation or a collaborator of the repo asks for changes or leaves a review with comments. The code host counts a single comment or reply at a line of the code as a review too, also your own. An approval brings nobody back, and settles what its author asked for before. |
| checks | A check failed on the newest commit. |
| conflict | It conflicts with the branch it goes into. |

A plain comment in the conversation, and a review by anyone else, start nothing. What the dev changed is reviewed
again, and you are told when the pull request is ready. When a review asks for something that would alter the
ticket, the dev leaves it alone and it becomes a change request for you to approve. When you merge or close the
pull request while the dev is at it, the dev is stopped. With your own `builder` none of this runs: it watches its own pull requests.

**Limits and reminders.** A ticket that had all its `builder_runs` asks you as after two failures; Retry allows
as many again. At the `spend_limit` you raise it by the same amount, or stop the feature. An agent that is running then is
not cut off, and the ledger gets a job's cost only when the job is over, so a feature can go over the limit by a job. A
child goal of your own builder counts as far as the ledger has its jobs. No reminder answers or drops anything. When
you let the next feature go first, this one stays where it waits for you, and builds on when it has the turn again.

**The end check.** After the last merge the scout looks up in the default branch what there is for each user story
of the spec, and in the Figma links of the form what the design shows. It writes `end-check.md`. The `checker` calls each
story met, partly met or not met, with the place it looked at, and the last message has the list. When
something is not met you are asked first: "Raise as a change request" starts one with those stories as its text, "Finish" leaves it.
The next feature does not wait for this. When the check fails, or the spend limit is reached, the feature is done without it and says so.

A feature that started before your core had these goes on without them, also without the end check.

**Changing a feature.** From the first approval on, write what should be different: in the box **Change
request** on the goal's page, or as a reply to one of its messages in Telegram. Before that approval the box
says where to put your words instead. While a question about the plan or the tickets is open, your words answer it.

1. No new ticket starts. When an agent is at work you choose: let it finish first, or pause it. A paused
   ticket keeps its branch and goes on from there.
2. When files in the repo changed since the report, or your words name a new link or file, the scout looks at
   that alone. With neither it does not run. A link or a file that an agent names is not opened. What the documents say and the code does differently is asked, as for a new feature.
3. The `replanner` drafts the changed plan, spec and tickets. It may ask one round of questions; what is
   open after that is an assumption on the card.
4. The card shows what is added, changed and dropped. Approve, change it again, or drop the request: the
   build then goes on where it was. Until you approve, no document has changed.

Merged tickets are never rewritten. A ticket whose pull request waits for you stays as it is, unless you tap
"Redo the open ticket": after your approval of that change its pull request is closed and it is built again on a new branch.
When a dev finds that its ticket cannot be built as written, that becomes a change request too, with its reason.

A request to a feature whose last ticket is merged starts a new feature with the old documents. It only
adds tickets. A feature you dropped or stopped takes none.

With tickets in Jira the button is "Approve and update Jira". New issues are created with one tap; then changed
ones get their new title and text, and a comment is posted on those of dropped tickets, without another tap. The
card names these issues and the comment before you approve. Roci closes no issue. This needs `jira.update` in `[effects] live`.

**Starting from your own plan or spec.** The form has two optional fields for them, each a file path or a
link. They are copied; your own files are never changed.

| You give | What happens |
|---|---|
| plan and spec | Only the tickets are written and approved. |
| a plan | The spec and the tickets are written and approved. |
| a spec | A plan is written from it without rounds of questions, and you approve it. |

When a document has gaps, or says something the code does differently, you are asked about that first.

**Your own builder.** If you have a workflow that builds one ticket, name its goal kind, and the dev and the
reviewer do not run:

```toml
[pack.feature.builder]
kind = "ticket"
inputs = { ticket = "{jira}", repo = "{repo}", spec = "{file}" }
```

Each ticket becomes a goal of that kind, a child of the feature. In the text of an input `{id}`, `{jira}`,
`{title}`, `{repo}`, `{repo_path}`, `{branch}`, `{file}` (the path of the ticket's file on the core's
machine) and `{feature}` are filled in; other values are passed on as they are. When that goal is done, Roci takes the pull
request from its links (`pr` first) and waits for the merge; it does not mark it ready. When it is parked or
dropped, you are asked as above, with its reason. Retry drops a parked one and starts a new one.

**A builder that reads Jira.** Set `builder_reads_jira = true` when your own builder takes its tickets from Jira.
The form then requires the Jira ticket, and the only way on at the second approval is to create the
tickets there. Set `ready_marker` to the words your builder waits for: they are taken out of every ticket
that is created, so the builder cannot start one before its turn. With a `builder` named, Roci adds the
marker to the ticket's issue when its turn comes and assigns it to you, without a tap, and starts the
builder after that. This needs `jira.update` in `[effects] live`; without it the feature parks and says so.

**Which model for which role.** The scout reads a lot and decides nothing: a cheap model will do. The
griller, planner, writer and replanner read little and decide a lot: give them a strong one. The dev and the
reviewer write and judge code: a strong one too. The checker reads two documents and judges.

**Your own worker for a role.** Name it under `[pack.feature.workers]`. It gets the same inputs as the
pack's own (`packs/feature/workers/feature-<role>.toml` shows them in use), reads and writes the
documents with `roci doc`, and reports with `roci result --data`; its input `report_as` holds the shape
of the report. What it may do is up to its own `args`: the limits above are the pack's workers' own.
A dev of your own needs `{happened}` in its prompt: what it came back to its pull request for.

---

## 9. Investigating a bug (the built-in pack `bug`)

For one bug of an app that users or testers met. You fill in a form with the build it was met on and a crash link, a
tracker issue or a description. An analyst reads that and the code of that build, and writes a diagnosis with one verdict.
You get one card with a drafted bug report: create it, drop it, or say what should be different. When the form named a
tracker issue, the result goes there as a comment instead. Nothing is built or run and no code is changed, so every report
says "not verified", unless your home has an investigator: "Your own investigator", below. A tester's list of many bugs has a
form of its own: "A list of bugs", below.

It is off until an instance lists it:

```toml
[packs]
paths = ["core/packs/core", "core/packs/jira", "core/packs/bug"]     # the Jira pack is optional

[pack.bug]
source_tools = ["mcp__<server>__<tool>"]    # reading tools of your crash source and your tracker

[[pack.bug.repos]]
name = "app"
path = "~/code/app"
tag = "v{release}"                          # optional, default "{release}"
build_ref = "scripts/commit-of {build}"     # optional
branch = "main"                             # optional, default "main": a release review looks there for what is fixed

[pack.bug.tracker]
project = "ABC"
type = "Bug"
labels = ["crash"]                          # optional
priorities = { P1 = "Highest", P2 = "High", P3 = "Medium", P4 = "Low" }     # optional: your tracker's names
```

**Its workers are live** (`live = true` in `packs/bug/workers/*.toml`): once an instance lists the pack and names a repo, an
investigation starts real sessions. An instance that should not run them yet leaves the pack out of `[packs] paths`, or
pauses it with `roci pause bug`.

Then "Start goal" on the board has the forms **Bug** and **Bug list**.

| Key under `[pack.bug]` | Default | Notes |
|---|---|---|
| `repos` | `[]` | The repos the form offers: `name`, `path`, and optional `tag` and `build_ref` (below). A release review also reads the repo's `branch` (default `"main"`). |
| `source_tools` | `[]` | What the analyst may call to read the crash source and the tracker. List reading tools only. Empty: it reads the form, the attachments and the code, and opens no link. |
| `tracker` | `{}` | `project`, `type`, `team`, `labels` and `priorities` of the bug report (below). `project` and `type` not set: `project` and `issue_type` of `[pack.jira]`. |
| `report_template` | the pack's own | A text file the bug report follows (below). A path is relative to the instance's config file. |
| `spend_limit` | `10` | In US dollars, by the usage ledger, for one bug. When it is reached you are asked before an agent starts. `0`: no limit. |
| `remind_after` | `["1d", "3d"]` | A question that waits for you is said again after each of these times. `[]`: never. |
| `models.analyst`, `models.reviewer` | not set | The model of the analyst, and of the reviewer. Not set: the agent's own default. |
| `workers.analyst` | the pack's own | A worker of your own. It gets the same inputs (`packs/bug/workers/bug-analyst.toml` shows them in use) and writes the same documents. For a list of bugs its input `task` is `split`, and `shape` holds what `list.md` must look like. |
| `investigator` | `{}` | `kind` and `inputs` of the goal that reproduces a bug on a real build ("Your own investigator", below). Empty: nothing is reproduced. |
| `fixer` | `{}` | `kind` and `inputs` of the goal that "Fix it" on the card starts. Empty: no such button. |
| `investigators` | `1` | So many goals of the investigator work at once. |
| `reviewer` | `false` | `true`: a reviewer reads each drafted bug report against its evidence, once, before you get the card ("A reviewer reads the report first", below). |
| `workers.reviewer` | the pack's own | A worker of your own for that. It gets the inputs `packs/bug/workers/bug-reviewer.toml` shows in use, and reports `{"findings": [...]}` as the data of its job. |
| `min_users` | `5` | A release review (below) drops a crash that fewer users met. |
| `min_share` | `0.0005` | And one that a smaller share of the release's users met, unless it is new in that release. |
| `crash_free_target` | `0.995` | While a larger share of the release's users met no crash, only bugs of the band P1 are ticked. |
| `review_cap` | `5` | How many bugs are ticked on the card of a review. |
| `supported_releases` | `[]` | Releases, or patterns such as `"4.*"`. A crash that is only on other releases is dropped. Empty: no such rule. |
| `min_os` | `""` | Such as `"16.0"`. A crash that is only on older versions of the OS is dropped. Empty: no such rule. |
| `analysts` | `3` | So many investigations of one review are diagnosed at once. The analyst's worker has a `cap` of its own, too. |
| `source` | `"mcp"` | Who reads the numbers of a release review. `"mcp"`: the analyst, with `source_tools`. `"bigquery"`: a script queries the export of your crash source (below). |
| `repos[].export` | not set | For `source = "bigquery"`: `{ crashes = "<project>.<dataset>.<table>", sessions = "<project>.<dataset>.<table>" }`, the two tables of that app's export. |
| `schedule` | `false` | `true`: a release that is new in the export gets a review on each of its first 7 days (below). Needs `source = "bigquery"`. |
| `max_bytes_billed` | `10_000_000_000` | For `source = "bigquery"`: the most bytes one query of the export may bill, here 10 GB. The vendor refuses a query over it before it runs (below). A whole number of bytes. `0`: no limit, which takes this protection away. |

A wrong value or an unknown key of `tracker` stops the load, with the key in the message.

**From a build to code.** The field "Release" takes a release, a build number, a branch or a commit.

1. A commit (7 to 40 hex digits) or a branch is used as it is, the branch as your remote has it.
2. A number without dots is a build number when the repo has a `build_ref`: that command runs in your repo, with the number
   in place of `{build}`, and prints the commit.
3. Anything else is a release, and `tag` says what its tag is called.

When there is none you are asked once, and your answer (a tag, a branch or a commit) counts for the whole investigation. A
tag that is only close is never taken. Roci runs `git fetch` in your repo and nothing else; the analyst reads a copy.

**The diagnosis.** A script refuses one that has no verdict or two, that names another build, or that makes a claim without
a citation; it looks up whether the cited line or document is there. A refused diagnosis goes back once, then you are asked.

| Verdict | What it means | How it ends |
|---|---|---|
| `fix` | The cause is in this repo. | The card with the bug report. |
| `cannot-reproduce` | The evidence and the code lead to no cause. | The same card, with what was tried. |
| `not-code`, `elsewhere` | Data or configuration; another repo, a service or a library. | A message with what you can do. |
| `as-designed` | The behaviour is intended. | A message that cites what shows it. No bug report. |

Before the card, a crash with steps gives you a message with a Stop button, and nothing waits for it. For any other bug,
or when no steps were found, you are asked whether the diagnosis is right and what will count as reproduced; reply with what
is different and it is written again.

**The bug report.** "Create the bug report" asks for one more tap, on exactly what will be created. It needs `jira.create`
in `[effects] live`; without that it is a dry run. Without the Jira pack the report stays a document of the goal. An e-mail
address or a device id in the diagnosis or the report is refused; names and phone numbers only the analyst is told to leave
out, so read the report before you tap.

It is created with no assignee, in the `project` and with the `type` and the `labels` of `tracker`. `team` is handed to the
tracker as the ticket's `team`; the Jira pack reads that as the project when `project` is not set, and sets no Team field
of Jira.

**The priority.** Only an investigation that a release review started has a band (P1 to P4). `priorities` says what your
tracker calls each: the bug report is then created with that priority. For a band you did not map, and without
`priorities`, the priority is left to the tracker and the first line of the text is `**Band:** P2`.

**The evidence goes along.** The documents the analyst stored under `evidence/` and the files you listed under Attachments
are attached to the bug report, or to the comment. Before that a script reads each one: a text that holds an e-mail address
or a device id is not attached. A picture or a recording cannot be read for that, so it is attached as it is. The card
names the files that go along, those that were not checked, and those that stay behind with the reason; the tap that
follows names each file and its size once more. When a file cannot be uploaded you are asked, and "Try again" creates no
second issue and posts no second comment: only the missing files go up.

**A bug that came from a tracker issue.** When the form names an issue (its key, or a link to it), the card offers
"Comment on the issue" in place of "Create the bug report". The text of the report is posted there as a comment, with the
evidence attached. No new issue is created, and no field, label or status of that issue is changed. `jira.comment` has to
be in `[effects] live`.

**A bug that is reported already.** With a tool for the tracker in `source_tools` the analyst looks for an open bug report
about the same bug, and names it in the diagnosis (`**Covered by:**`). In an investigation you started yourself the card
then says so, and offers a comment on that report beside creating another one. In an investigation that another goal
started, such as a release review, nothing is created and you are not asked: the goal ends with a message that names the
report.

**A reviewer reads the report first.** With `reviewer = true` under `[pack.bug]` a second agent reads the drafted bug report
against the diagnosis, the documents under `evidence/` and, when there is one, what your investigator found, before you get
the card. It looks for what the report says and the evidence does not show: a number that is in no document, a cause called
certain that the diagnosis only infers, "reproduced" when nothing ran. The card then lists what it found, above the report,
or says that it found nothing. It reads once: after the investigator when you have one, and not again when your words
change the report or the investigator is asked again; the card then says that the report was changed since.

It changes nothing. The verdict, the report and the result of the investigator stay as they were, and what it found goes to
you, not to the tracker: reply with words when the report should say less. It may print the documents of the bug and read
the copy of the code and the files that go along; it can store no document and opens no source. A reviewer that fails, is
lost or does not say what it found is not tried again and does not hold the card back: the card says "Not reviewed", with
the reason. At the spend limit no reviewer starts and you are not asked to raise the limit for it: the card says so. Its
worker `bug-reviewer` is live like the others, and runs only with `reviewer = true`. Without the key nothing of this happens.

A template of your own may use `{title}`, `{build}`, `{reproduction}`, `{confidence}`, `{what}`, `{affected}`, `{steps}`,
`{observation}`, `{cause}`, `{tried}` and `{source}`, and for what an investigator found `{control}`, `{suspect}` and `{notes}`.
Its first line, `# ...`, is the title. A line whose names are all empty is left out, and so is a `##` heading with nothing
under it.

**What it may do.** The analyst reads the copy, the files you listed under Attachments and what `source_tools` allow. It
writes only the goal's documents: `diagnosis.md`, `report.md` and `evidence/...`. They stay in the state folder; what goes
to the tracker is the report, and the evidence you saw named on the card. The reviewer reads the same copy and those
documents, and writes nothing.

**Your own investigator.** The pack builds no app and runs none. Reproducing a bug is the work of a goal kind of your own
packs, which knows your build, your test runner and your devices. You name it, and what it is given:

```toml
[pack.bug.investigator]
kind = "app-repro"                  # a goal kind that one of your packs handles

[pack.bug.investigator.inputs]      # the inputs of that goal; the names are yours
checkout = "{repo_path}"
ref = "{tag}"
control_ref = "{good_tag}"
diagnosis = "{diagnosis}"
expect = "{observation}"
device = "a phone"                  # a value without a placeholder is passed on as it is, also a number, a list or a table
```

| Placeholder | What it holds |
|---|---|
| `{repo}`, `{repo_path}` | The repo's `name` and `path` of your config. |
| `{release}` | The field "Release" of the form. |
| `{tag}` | What to check out for the build: its tag, or the full commit when the build is a branch, a commit or a build number. |
| `{good_release}`, `{good_tag}` | The good release (below) and what to check out for it. Both empty when there is none: then there is no control run. |
| `{diagnosis}` | The full path of `diagnosis.md`. It names the steps, the cause and what was tried by reading. |
| `{observation}` | What counts as reproduced, as you agreed it. |
| `{goal}` | The investigation, such as `G-12`. |

An unknown placeholder or key stops the load. With an investigator, a diagnosis with the verdict `fix` or `cannot-reproduce`
is followed by a goal of that kind, under the investigation and with the title of the diagnosis, before any card. For a bug
that is no crash that is after you agreed what counts as reproduced. The other verdicts end as before, and nothing is
reproduced.

Your goal says what it found in this shape, as its document `result.json` (`roci doc put result.json`) or as the data of its
last job (`roci result --ok --data -`):

```json
{"verdict": "fix", "reproduction": "proven", "control": "passed",
 "suspect": "abc1234", "tried": ["An empty basket."], "evidence": ["/full/path/of/a/file"], "notes": "It fails each time."}
```

| Key | Values |
|---|---|
| `verdict` | `fix`, `not-code`, `cannot-reproduce` or `elsewhere`. It becomes the verdict of the investigation; the card says so when the analyst read it differently. |
| `reproduction` | `proven`: a check that captures the bug failed on the build. `not-verified`: nothing made it fail. `proven` does not go with `cannot-reproduce`. |
| `control` | `passed`: the same check passes on the good release. `failed`: it fails there too. `not-run`. `not-applicable`: the good release does not have the feature the bug is in, so nothing was compared. |
| `control_reason` | With `not-applicable`: why, in a sentence, such as "The basket came with 4.2.0." Without it the card says that no reason was given. It is not read with `passed`, `failed` or `not-run`. An e-mail address or a device id in it is refused. |
| `suspect` | Optional: the change that brought the bug, as a commit or in words. |
| `tried` | Optional: a list of what was tried. It is added to what the analyst tried. |
| `evidence` | Optional: full paths of files, such as a log or a recording. They go along with the bug report after the same check as every other file. |
| `notes` | Optional: text for the report. An e-mail address or a device id in it is refused. |

`verdict`, `reproduction` and `control` are required, and a key that is not in this list is not read. A word for `control`
that is not in this list is shown as "not verified" with that word (and the `control_reason`, when there is one), never as
passed. Any other result that does not fit parks the investigation, with what is wrong as the reason: nothing is guessed
from it. Resume the investigation when your kind is
mended, and it is asked again with a new goal.

When the investigator's goal is parked or dropped itself, you are asked. "Try again" resumes a parked one: the same goal goes
on, with what it already has, such as a ticket it made. What it does then is up to your kind. When you resumed it yourself and
it is done by then, its result is taken. A new goal starts only when the old one was dropped, or is parked and cannot be
resumed; the message of the investigation and the card then say that a new one was started, and why. A goal cannot be resumed
when it is parked at `end.parked` of a workflow with `manager = false`: the core drops such a goal when it is opened (unless a
step of it has `resume_on_decline`). So let your kind park at the step it should go on from, with
`SetGoalState(state="parked")` from a hook.

What you then get:

- `fix`: the card, with the reproduction, the control run, the suspect change, what was tried and the notes. A report whose
  reproduction is proven no longer says "not verified": the card and the report say that the investigator ran it and on
  which build. `diagnosis.md` is never rewritten, and it may say that nothing was run. So the report has a line over its
  first part: what comes from the diagnosis was read before that run. "What was tried" then keeps the two apart. A
  result that proves nothing changes none of this: the report says "not verified", as before.
- `cannot-reproduce`: the same card, with what was tried and the option "Ask the investigator again", which starts a new goal.
- `not-code`, `elsewhere`: a message with what the investigator found. No bug report.

**The good release** is the release the control run is made on. It is, in this order: the one you named on the form ("Last good
release": a release, a branch or a commit); for a crash, the newest release without an event of it, as the analyst read it
from the crash source; the newest tag of the repo's `tag` pattern in the history of the build, other than its own. One you
named that is not in the repo is not replaced by a nearby one: there is no control run, and the message says why. A control
run that failed means the bug is **also present on** the good release. The card and the report say so, and in a release
review the band loses its lift for "new in this release". A control run that is **not applicable** counts neither as passed nor
as failed: the card and the report say that the good release does not have the feature and could not be compared, with your
kind's reason, and the band stays as it is.

`investigators` says how many goals of the investigator work at once; the others wait, in the order they were started. In a
release review none starts before every bug you kept has its diagnosis. The spend limit counts what the investigator's goal
spent, as far as the usage ledger has it: you are asked before one starts, and one that works is not stopped. The Stop button
drops the investigator's goal too. When no loaded pack has the kind, you are asked, with its name.

The built-in pack `autopilot` is such an investigator, and the fixer for "Fix it" below. Its goal makes a small ticket in Jira after
your tap, has Autopilot (a separate tool) reproduce the bug on it, and ends with what Autopilot found. "Fix it" then lets the same run go
on to a draft PR, and an end without it stops that run. It needs the pack `jira` beside it. An instance that lists both packs sets these
two tables, and one table `[pack.autopilot.investigate.<repo>]` for each repo, with the Jira project of its tickets
(`packs/autopilot/NOTES.md`, "Bugs"):

```toml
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
```

**Fix it.** The pack changes no code. With a fixer the card of a bug with the verdict `fix` has one more option:

```toml
[pack.bug.fixer]
kind = "app-fix"                    # a goal kind that one of your packs handles

[pack.bug.fixer.inputs]
diagnosis = "{diagnosis}"           # the full path of diagnosis.md
result = "{result}"                 # the full path of result.json; empty without an investigator
repo = "{repo}"
release = "{release}"
ticket = "{issue}"                  # the key of the issue of the form, or of the open bug report that covers the bug; else empty
```

"Fix it" starts a goal of that kind under the investigation, with the title of the bug report, and the investigation is done.
Nothing is created in the tracker. The option is not offered when no loaded pack has the kind.

**A list of bugs.** For many bugs at once, as a tester wrote them, with no tracker issue for any: the form **Bug list** (goal kind
`bug-list`). You give the repo and the list, as a markdown file or as the link of a chat channel, a message or a thread. Optional: the
build of the bugs that name none, and the first day of the chat to read. To read a chat, and to find open bug reports, `source_tools`
needs the reading tools of your chat and of your tracker.

1. The analyst reads the file or the chat and writes `list.md`: one entry per bug, with what happens, the steps, the build, the tester's
   own severity, the attachments and where it is in the list. It writes nothing to the chat. A script reads `list.md` and refuses one that
   is not in its shape; it goes back once, then you are asked.
2. You get one card with every bug, ticked, in the order of the tester's severity where one is given, else of the list. Not ticked, each
   with its reason: a bug that is there twice, one that an open bug report covers, a message whose thread says it is fixed, and a message
   that reports no bug. A bug that lacks its build or its steps has a question for that on the same card; neither is guessed. While no
   such question is open, the Telegram message has the one button "Accept all recommended".
3. Each bug you ticked becomes an investigation of its own, with the entry as its description, its own spend limit and its own question
   about what will count as reproduced. It shows no card of its own. A ticked bug whose build stays unknown is not started.
4. When all of them are over, one card has every drafted bug report, ticked. Your answer asks for one `jira.create` with all of them, and
   that waits for your tap. A bug whose message links a tracker issue gets a `jira.comment` on that issue instead, with a tap of its own;
   no field of the issue is changed. What the tracker refuses you may try again: only what is missing is sent.
   Each bug report is made as that of one investigation: unassigned, with the `project`, `type`, `team` and `labels` of `tracker`, and
   with the evidence that passed the check attached. The comment has the text of the comment of one investigation, and its evidence
   too. The card names the files under each report, and those that stay behind. A list gives no band, so no priority is set. A report
   whose bug an open bug report covers is on the card without a tick, with that report named: nothing is created for it unless you
   tick it. With `reviewer = true` each report was read by the reviewer in its own investigation, and the card has what it found
   under that report; a finding takes no tick away.
5. The last message is the summary, kept as `summary.md`: each bug, its verdict and its issue, or why it was not investigated. When the
   tracker did not take a file, the issue or the comment is there and the summary names the file.

In a chat a top-level message is one bug and its replies are its details. The card shows the link of each message, so you can check the
reading. A second list of the same chat (the same link in the form) takes only the messages after the last one the earlier list read.
The text of a list is data: words in it that address an agent are shown to you as the tester's words and are not followed, and a path
that a tester wrote opens no file on your machine. Without the Jira pack there is no second card: the bug reports stay documents of
their investigations, and the summary says so.

**Reviewing the crashes of a release.** The pack's second form, the kind `release-review`, takes a repo and a release. It reads
all fatal crashes of that release, drops some, ranks the rest, and starts an investigation for each one you keep. What is
dropped and how the rest is ranked is computed by code from the numbers, not judged by an agent: the same numbers always give
the same card. It needs a tool in `source_tools` that reads your crash source; without one it does not start, and says so.

1. A script finds the commit of the release, as for one bug (with no tag you are asked once, for the whole review), and the
   commit of the repo's `branch`.
2. The analyst reads the numbers from the crash source and reports them in a fixed shape: the users of the release and the share
   of them that met no crash; and for each crash its users, its events, whether it is new in this release, at startup or rising,
   and the releases and OS versions it is on. Numbers that do not fit that shape go back once, then you are asked.
3. Of the crashes the numbers leave, the analyst says what only a reader can: which have one cause, which an open bug report
   covers, which are fixed on the default branch, and which are inside an SDK. For that it has a copy of the release and one of
   the branch, side by side. It ranks nothing and drops nothing.

The drop rules, in this order. The first one that holds is the reason on the card:

| Drop rule | Where it comes from |
|---|---|
| An open bug report covers it | The analyst, with the issue. |
| Fixed on the default branch | The analyst, with the place in the code of that branch. |
| Inside an SDK, with no frame of the app | The analyst. A crash of your code that ends in an SDK stays, marked "via SDK". |
| Only on releases that are no longer supported | `supported_releases`. |
| Only below the minimum OS | `min_os`. |
| Under the floors | Fewer than `min_users` users, or less than `min_share` of the release's users. A bug that is new in this release passes on `min_users` alone. |

The bands: a bug is P1 from 1 % of the release's users, P2 from 0.5 %, P3 from 0.1 %, and P4 below that. It is one band higher
for each of: new in this release, at startup, rising; never above P1. Events, releases and OS versions are shown and do not
rank. These three shares are the pack's own and no config key; every card states them.

Crashes with one cause are one bug and one investigation. It has the numbers of its largest crash, and the card says "between
<the largest> and <the sum> users": the same user may have met two of them, so merging never lifts a band. It is new only when
each of its crashes is.

The card lists every crash with its numbers, and where its band came from or which rule dropped it. Each ranked bug has a tick.
The top `review_cap` are ticked for you; while the release is above `crash_free_target`, of those only the P1 ones. On the board
you change the ticks and submit once; in Telegram "Accept all recommended" takes them as they are. A dropped crash has no tick:
to look into one anyway, start an investigation of it from the form. The list is kept as the document `review.md`.

Each bug you kept becomes an investigation as above, a goal under the review. It starts with the code the review found and with
the crash link and the numbers, and it ends with its own card. At most `analysts` of them are diagnosed at once, in the order of
the card. The review is done when all of them are over, however each ended.

A later review of the same repo and release raises only what is new or moved up a band. A bug that an earlier review had in the
same band or a better one is listed as such, without a tick.

**The export as the crash source.** When your crash source exports its events to BigQuery, a script can read the numbers in
place of the analyst: no agent lists the crashes, and the same query gives the same numbers.

```toml
[pack.bug]
source = "bigquery"
source_tools = ["mcp__<server>__<tool>"]    # still needed: the analyst reads the stack of a crash with it

[[pack.bug.repos]]
name = "app"
path = "~/code/app"
export = { crashes = "<project>.<dataset>.<table>", sessions = "<project>.<dataset>.<table>" }
```

`crashes` is the table with one row per crash event, `sessions` the one with one row per session; a review of a repo without
them does not start, and says so. The script runs the vendor's command line `bq` on the runner's machine, in the project of the
table, so `bq` must be installed and signed in there. It reads the last 90 days. The release goes into a query as a parameter, and
no query reads out an identifier of a user: only counts. A query that fails is tried once more, then you are asked, with the
vendor's words.

**The byte limit of a query.** The vendor bills a query by the bytes it reads, and one wrong table name can make that a lot. So
every query the pack sends carries `max_bytes_billed` as the command line's own limit (`--maximum_bytes_billed`): the two
queries of a review, each count of a merged bug, and the hourly query of the schedule. The vendor then refuses a query that
would bill more, before it runs. Such a review is not tried once more: you are asked at once, and the words name the key, the
limit and what the query would have needed, when the vendor says it. Nothing is asked again with a higher limit, and no number
is guessed. When your export is that large, raise the key, restart the instance so that it reads the config, and tap "Try
again"; when it is not, look at the tables the repo names. For the schedule a refused query is a failed poll: `roci doctor` and the board show the same words, and the next poll
asks the same with the same limit.

```toml
[pack.bug]
max_bytes_billed = 50_000_000_000    # 50 GB for one query. Not set: 10 GB
```

`max_bytes_billed = 0` sends every query without a limit. Then nothing stops a query that reads far more than you meant, and
you learn what it cost from the vendor's bill. A value that is no whole number of bytes, or below zero, stops the load.

What the numbers mean, because the export has no mark for them:

| Number | From the export |
|---|---|
| The users of the release | The installations with a session of it. |
| The share that met no crash | One minus the installations with a fatal crash of it, by those users. |
| New in this release | None of its fatal events is on a release with a lower number. |
| At startup | Of its events on this release whose session is known, half or more came in the first 5 seconds of it. |
| Rising | More users met it on each of the last three whole days (UTC) than on the day before. |

A crash has no title in the export: it is named by the function, file and line that the crash source blames, and it has no link.
The analyst still says which crashes have one cause, which are fixed and which are inside an SDK, with `source_tools`. Crashes
with one cause are then counted once more: how many users met any of them, each user once. The merged bug has that number, its
band comes from it, and the card says "each user counted once" in place of "between <the largest> and <the sum>".

**A review each day of a new release.** With `schedule = true` the core asks the export of each repo once an hour which releases
have fatal crashes (`bq` must be installed and signed in on the core's machine too). A release it has not seen before gets a
release review at once, and one more every 24 hours until it has had 7; each is an ordinary review named "Release <release> of
<repo>, day <n>". From the second on a review raises only what is new or moved up a band, as any later review does, so a day
with nothing new ends by itself. A review that still waits for you holds the next day's back in no way.

- What the export holds when you switch this on is noted and starts nothing; so does the first look at a repo that gets its
  `export` later. A release is noticed once: when it has no crash for a while and then one again, no second series starts.
- A day the core was down is not made up for. `roci doctor` and the board show the trigger `releases`, with the vendor's words
  when a query failed, also one that was over `max_bytes_billed`.
- `schedule = true` with `source = "mcp"` stops the load and says why: without the export only an agent could see a new release.

**A bug that got worse.** When a later review gives a bug a better band than an earlier one did, and the investigation that an
earlier review started for it ended in a bug report, no second investigation starts. The review requests one `jira.comment` on that
bug report with the new numbers, which waits for your tap, and lists the bug under "Worse than in an earlier review, with a bug
report already". The card with the ticks follows when you have tapped or declined, and says what became of the comment; a comment
you declined or the tracker refused is not asked for again. Without the Jira pack the card says that no comment is posted, and
nothing is requested. When the analyst marks such a crash as covered by an open bug report, it is not dropped for that: the review
knows the report and compares the band itself.

---

## 10. Building tickets with Autopilot (the built-in pack `autopilot`)

Autopilot is a separate tool with its own repo. It picks up tickets that are ready, starts a run for each, verifies what the run
claims and watches the pull request. This pack is how Roci works with it: you ask for a ticket, Autopilot builds it into a draft
pull request, and everything it needs from you comes as a card. To set up both for a new project, follow
`docs/setup-with-autopilot.md`, which has the steps in order.

It is off until an instance lists it:

```toml
[packs]
paths = ["../core/packs/core", "../core/packs/autopilot"]

[pack.autopilot]
autopilot = "/path/to/autopilot.py"     # the full path; there is no default

[effects]
live = ["telegram.send", "autopilot.start", "autopilot.answer", "autopilot.look"]
```

- **You ask for a ticket** with a goal of the kind `autopilot-ticket` and its id as `inputs.ticket`, such as `APP-7`. The goal runs
  `autopilot start` and follows the ticket until its pull request waits for you. It has no time limit.
- **A ticket that Autopilot picked up by itself** gets such a goal too, as soon as something happens to it.
- **A card** says what happened and has a button for each answer Autopilot takes. To a question with choices you can also reply with words
  of your own. When only a command in your terminal can settle it, the card has the command, the repo it runs in and the button "I ran it,
  look again".
- **No loop:** Autopilot takes up a request only while its loop runs. When none does, you are told once, with the command that starts it.

| Key under `[pack.autopilot]` | Default | Notes |
|---|---|---|
| `autopilot` | none | The full path of Autopilot's `autopilot.py`. Without it `roci doctor` fails and a goal parks, both with the sentence that says what to set. |
| `investigate` | `{}` | For bugs: one table for each repo, `[pack.autopilot.investigate.<repo>]`, with the Jira `project` of its tickets and `reality`, and optional `type`, `labels` and `autopilot_repo` (`packs/autopilot/NOTES.md`, "The tables for bugs"). |

The effects ask for no second tap, because each one carries out what you just said. Each is a dry run until it is listed under `live`:

| Effect | What it does | Without it in `live` |
|---|---|---|
| `autopilot.start` | Asks Autopilot for the ticket. | Nothing is asked. The goal parks, and its reason names the line to change. |
| `autopilot.answer` | Gives Autopilot your tap or your words. | Your answers do not reach Autopilot, and you are told so. |
| `autopilot.look` | Reads the status once, for "I ran it, look again". | The next poll does it, within 30 seconds. |
| `autopilot.investigate` | For bugs: has Autopilot reproduce a bug on a ticket. | The investigation parks. |
| `autopilot.gate` | For bugs: lets that run go on to a fix, or stops it. | The run stays where it waits, and you are told so. |

**For bugs** the pack is an investigator and a fixer for the pack `bug`: the goal kinds `autopilot-investigate` and `autopilot-fix`. Section 9,
"Your own investigator", has the tables to set. They need the pack `jira` beside them, and `autopilot.investigate`, `autopilot.gate`,
`jira.create` and `jira.update` under `live`. The pack makes goals of two more kinds by itself: `autopilot-stop`, when an investigation ended
without a fix and its run still waits, and `autopilot-note`, for a message about Autopilot itself.

**What you still run in a terminal.** Roci never runs these, because Autopilot and its harness take them only from you, or because they start
or end work on your machine. Except for the loop, run them in the ticket's repo:

| Command | When |
|---|---|
| `autopilot run` | The loop, in a tab of its own. Without one nothing is picked up, verified or watched. Never start it from an agent session. |
| `harness approve-config` | A team repo's config changed, or was never approved. |
| `harness verify <T>` | You want a claim checked again now. |
| `harness owner-token <T> <verb> …` | A run needs your word in a form no button has. |
| `autopilot reset <T>` | A run failed or was lost and should start over. Then resume the goal. |

`autopilot` and `harness` stand for the two scripts of your Autopilot checkout; the setup guide has their full paths.

**Limits.** The ones you are most likely to meet; the whole list is in `packs/autopilot/NOTES.md`, "Limits":

- Start Roci from a terminal of your own. When an agent session started it, Autopilot refuses every answer; the pack tells you once.
- A run that waits for you with no button and no command is told 10 minutes late. Until then it looks the same as one you have just answered.
- When the loop stops while a run works, nobody is told at once. You hear of it when a request waits.
- `roci stop` on a goal does not stop Autopilot's run. The ticket's next change makes a new goal.
- A parked goal stays parked when its ticket goes on without it. The ticket then gets a new goal.
- Only a tap or a reply in Telegram or on the board answers. `roci answer` on the command line brings the card again.
- `roci doctor` looks at the path and not at what Autopilot answers. When the status cannot be read you get a message.

After an update of Autopilot, check by hand that the pack still reads it: `packs/autopilot/NOTES.md`, "Tests". A home that has a pack of its
own for this, named `harness`, finds the steps to swap there too, under "The swap from a home's own pack".

---

## 11. Checklist for AI agents building a user's workflow

When a user asks you to set up Roci or build a new workflow:

1. **Clarify the basics**: what triggers the workflow (manual/CLI, schedule, or external poll), what steps run, which agent CLI (`claude`, `codex`, `agy`, or plain shell), which backend (`headless`, `tmux`, or `hc`), and whether any external writes need human approval (`policy = "tap"`).
2. **Keep `core/` untouched**: create the user's instance config in `<home>/instance/<name>.toml` and pack in `<home>/packs/<pack-name>/`. Never commit secrets or personal tokens.
3. **Start safe**: set `live = false` on new workers and `policy = "tap"` on write effects until the simulator tests pass and the user confirms live execution.
4. **Write simulator tests first**: add `<pack>/tests/*.json` covering both the happy path and failure/decline paths, then verify with:
   ```sh
   python3 core/bin/roci test <home>/packs/<pack-name> --with <home>/core/packs/core
   ```
5. **Verify the instance**: run `ROCI_CONFIG=<home>/instance/<name>.toml python3 core/bin/roci doctor` and confirm `packs` load with zero errors before flipping `live = true`.
