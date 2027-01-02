# roci/core — developer notes

The generic, publishable core: package `roci` (Python 3.11+, standard library only) and its
tests. The first build's frozen contracts stay with the first instance home (`plan/CONTRACTS.md` there); this file says how the code is laid out and how
the other tickets use it.

## Layout and imports

Paths here start at the repo root, and commands run from it. `CLAUDE.md` says where this repo sits
inside an instance home.

```
roci/                 the package; the repo root must be on sys.path to import it
  roci/agents/        agent turns (front door, manager, triage, brief), their action checker, routing of the owner's words
  roci/api/           the HTTP API: routes, the server, the lease rules, job tokens, result files, the pack document store
  roci/asks.py        an ask with several questions: checks its answers, their text form, the recommended ones (pure)
  roci/backends/      session backends that start, read, type into and stop terminals: hc, tmux, headless, fake
  roci/board/         the web board: serves the static page, script, icons and service worker
  roci/cli/           the `roci` command line: commands, the API client, text views, `roci doctor`
  roci/engine/        evaluate (pure), apply, Core.step, templates, talk plans carried out, the simulator
  roci/runner/        the per-machine runner: leases jobs, starts, watches, recovers and closes their sessions
  roci/runtime/       the core process's loops: triggers, schedules, effects, timers, question routing, backup, restart
  roci/store/         Store: events, fold, projections and read queries, rebuild, backup
  roci/telegram/      the Telegram channel: the bot, message templates, the service, the `telegram.send` effect
  roci/config.py      instance config file -> Config (parse_config is pure, load_config reads the file)
  roci/daemon.py      the core process behind `roci serve`: wires the store, engine, API and services together
  roci/ids.py         G/J/Q/S/E/T ids from `counters`; time helpers (utc_now)
  roci/instance.py    which instance this process is; the terminal, label and space names that follow from it
  roci/model.py       Event, the Command classes, GoalView, Workflow, Step, AgentDef, WorkerDef, Pack, shape checks
  roci/once.py        what was already logged, by key, for a line that would come back on every pass
  roci/packs.py       load_pack / load_packs -> Registry; LoadError names file and field
  roci/quota.py       quota state per account and agent, the usage ledger, cost estimates, low-quota alerts
  roci/router.py      picks the machine and agent for a job from capabilities, quota and policy
  roci/scrub.py       the one secret scrubber (pure)
  roci/secrets.py     secret(name, env_var=None): Keychain, then env; never logged
  roci/signals.py     stopping on SIGTERM and SIGINT, for the core and the runner
  roci/sleep.py       when an idle session may sleep (pure)
  roci/talk.py        the plan for where the owner's words to a goal go (pure)
  roci/keypress.py    a key press of the owner for a job's terminal: direct, or queued for its runner
bin/                  the `roci` command and the start, stop and restart scripts
packs/                the built-in packs: packs/bug/, packs/core/, packs/feature/, packs/jira/, packs/news-digest/
tests/                unittest packages, one folder per area: tests/store/, tests/engine/, tests/packs/, …
  tests/fixtures/pack_sample/   the sample pack the tests load
```

There is no install step. Run the tests with:

```
python3 -m unittest discover -s tests -t .
```

That is the short form. CI (`.github/workflows/tests.yml`) runs two checks on every push and pull
request, and by hand from the Actions page. Run both before a commit:

```
python3 -W error::ResourceWarning -m tests.leakcheck --no-skips discover -s tests -t .
uvx --with-requirements requirements-lint.txt ruff check .
```

- The first is the same suite, where a resource left open or a skipped test fails the run. It needs
  tmux and Chrome; without them some tests skip, so leave out `--no-skips` there.
- The second looks for unused and undefined names and syntax errors (`ruff.toml`). The ruff version is
  pinned in `requirements-lint.txt`, and only there. `uvx` comes with uv: it downloads that version
  into its cache and installs nothing for good. ruff is a tool for the checkout, not a dependency.
- The rehearsal (`tests/rehearsal/`) is part of the suite: it starts a whole instance as real
  processes, from a throwaway home with a stub in place of the agent, so nothing leaves the machine
  and no quota is spent. It needs tmux and skips without it. To run it alone:
  `python3 -m unittest discover -s tests/rehearsal -t .`
- `tests/__init__.py` puts the repo root on `sys.path`. A new area folder needs its own
  `__init__.py`, or discovery skips it; copy `tests/store/__init__.py`.
- Inside a test package, share helpers with a relative import (`from ._util import …`). To use
  another area's helpers, import them by full name (`from tests.api._util import …`).
- The runner's tests share their cases through `tests/runner/_util.py`, `_words.py` (words typed into
  a session) and `_sleep.py` (sessions that sleep and wake), never through another test module. A test
  that loops over cases uses `with self.case(how=how):` there, not `subTest` and `setUp()` by hand: each
  case gets a store and a runner of its own, closed when the case ends.
- Programs (`bin/roci`, `roci/daemon.py`) put the repo root on `sys.path` themselves before they
  import `roci`.

## Broad excepts

One bad pass must not end the core or a runner, so many places catch `Exception` and carry on. Keep
that, but **a broad except must log**: the exception's type and message, whatever it does next
(`pass`, `continue`, `return`, a fallback value). `tests/test_broad_excepts.py` reads the whole
package and fails on one that does not.

- In the core process: `log.exception("what failed")`, or a warning with `type(e).__name__` and `e`.
  In the runner: `self.log(f"what failed: {type(e).__name__}: {e}")`.
- An error that would come back on every poll or tick is logged once per distinct text. Keep what was
  said in a `Once` (`roci/once.py`), by what it is about, and forget the key when the error ends or
  its job is gone, so nothing grows for the life of the process. In the runner: `Runner._log_once(key,
  line)`, or a `Once` by job that is listed in `Runner._forget_gone`.
- A pack's `route` hook may raise while it cannot decide for a goal yet, so that is a debug line:
  start the core with `-v` to see it.
- The CLI has no log. It says on stderr what it carries on without; stdout and the exit code stay.
- A handler that raises again needs no log line. One whose error is logged or shown elsewhere is
  named in `ELSEWHERE` in that test, with the reason.

## The store (`roci.store.Store`)

`Store.open(path)` (or `":memory:"`) opens SQLite in WAL mode and creates the § 5 tables. One
object per process; it is safe to share between threads.

Writes — state changes only through events:

- `store.append(event) -> seq` / `store.record(event) -> Event` (the stored event). An event is
  a `roci.model.Event` or a dict of the § 3 envelope.
  - A `key` that exists stores nothing and returns the existing event.
  - `ts` defaults to now. `tick` gets the key `tick:<YYYY-MM-DDTHH:MM>` (once per minute).
  - New ids are assigned here: `goal.created` → `goal`, `job.created` → `job`,
    `question.asked` → `question`, and `body.session` / `body.effect` / `body.timer` for
    `session.started` / `effect.requested` / `timer.set`. `body.space = "@own"` on
    `goal.created` becomes `roci-g<n>`.
  - Refs are filled: `goal`/`job` from `job`, `question`, `body.session`, `body.effect`,
    `body.timer`, `you.tapped.ref` and a `you.said.reply_to` that is a G/J/Q id. So
    `store.events(goal=…)` finds every event of a goal except outside link events.
  - The fold runs in the same transaction. A rejected event is stored with
    `body._rejected = "<reason>"` and changes nothing. `body._goals` lists the other goals an
    event touched (link facts, the parent of a child goal).
- `store.tx()` groups several appends into one transaction.
- Operational tables: `kv_get/kv_set` (keys `fold:*` belong to the fold), `cursor_get/
  cursor_set/list_cursors`, `insert_command/mark_command/commands/has_command` (the outbox),
  `store.conn` for `tg_sent` (T5 owns those rows).

Reads (plain dicts, JSON decoded, 0/1 as bool): `get_goal`, `list_goals(state, parent, pack,
kind)`, `active_goals`, `get_job`, `list_jobs(state, goal, worker, machine, step)`,
`get_question`, `list_questions(state, goal, job, asked_of)` (rows have `answer` text and
`option` id), `get_effect`, `effect_by_key`, `list_effects(state, goal, kind)`,
`list_timers(goal, fired)`, `get_session`, `list_sessions(job, open_only, machine)`,
`session_for_job`, `inbox(job, unsent_only)`, `events(after, goal, type, job, limit)`,
`get_event`, `event_by_key`, `last_seq`, `goal_events(goal)`, `touched_goals(event)`,
`goal_view(goal, events)`, `paused(*scopes)`, `kv_keys(prefix)`, `dump_projections`. `rebuild()` and
`backup(path)` do what `roci rebuild` / `roci backup` need.

What the fold does beyond the § 4 table:

- `you.tapped` acts directly: `Q-…` answers with the option's label (`answered_by = "you"`,
  `source` = `via`); `E-…` with option `send|approve|yes` approves, `skip|decline|no`
  declines, and only via `telegram` or `board`; `G-…` with option `stop` drops the goal.
  `effect.approved` is also refused unless `via` is `telegram` or `board`.
- `waiting_you` is derived: an open/waiting_you goal becomes `waiting_you` while it has an
  open question with `asked_of = you` or an effect in `waiting_tap`, and `open` when not. A
  parked goal is never re-derived (`waiting_you → parked` is allowed); `parked → open`
  re-derives it.
- `job.cleaned` is accepted from `done | failed | lost | cancelled` (there is no `cleaning`
  state). `goal_view` gives a cleaned job `cleaned_from` (the state before cleanup) so the
  engine still takes the right outcome.
- `goal_events(goal)` returns the goal's own events plus every event whose `body._goals` lists
  it (a child's events touching its parent, link events).
- `job.leased` on a job the same runner already holds renews `lease_until` (state kept).
- `job.result` outputs with a `name` and `url` add `links[<name lower case>]` if not set.
- `linear.ticket.changed` / `github.pr.*` merge their body into `facts[<link name>]` of every
  active goal whose links hold the ticket id, the PR url or `repo#number`.
- `jira.issue.changed` does the same for every active goal whose links hold the issue key
  (`body.ticket`, e.g. `ABC-12`) or its browse URL (`body.url`). See "Ticket trackers" below for
  the body a Jira trigger should send.
- `core.paused` / `core.resumed {scope}` set `fold:paused:<scope>` (`all` when no scope).

## The engine (`roci.engine`)

- `evaluate(view, wf, hooks, now) -> list[Command]` — pure. Keys are
  `<goal>:<step>:<what>:<visit>` (`visit` = entries into the step, from 1); the table of
  `what` values is in `engine/evaluate.py`. Hooks can build keys with `view.key("<what>")`.
- `apply(store, commands, now, registry) -> applied` — one transaction per new key. `Ask`
  appends `question.asked` and `question.routed{to: you}`; `AgentTurn` appends nothing and
  stays `pending` in `commands` until the agent runner marks it; `RequestEffect` takes the
  policy from the registry (`tap` for an unknown kind). `policy="tap"` always tightens;
  `policy="auto"` lifts a tap kind only for `github.pr.merge` on a job with `auto_merge` when
  the goal's pack hook `merge_guard(view, {kind, payload, job}) -> bool` returns `True`
  (missing, raising or non-`True` = tap).
- `Core(store, registry).step(now)` — each round: lost leases (> 5 min past due →
  `job.lost{reason: lease}`), due timers (→ `timer.fired`), then fold batch → evaluate touched
  goals → apply, until no new events (a timer set already due fires in the same step). A goal
  whose evaluation raises (open or waiting_you) is parked with the reason `engine error: …` (kv
  `core:error:<goal>`) and is not evaluated again until reopened; `strict=True`
  raises instead (the simulator does). Events a goal misses while paused, parked or erroring
  are held (kv `core:held:<goal>` = last delivered seq) and handed back on its next
  evaluation; `core.resumed` re-evaluates every goal with held events.
  The two passes that tell the owner about single events of a batch (`engine.talk.tell_unsure`,
  `engine.presses.tell`) take one event at a time (`Core._tell`). One that raises is logged once and
  kept in kv `core:untold:<unsure|keys>:<seq>`; `Core.tell_again` tries it on each later step until it
  works, and its `…:told` key keeps it from being told twice. When it cannot be kept either (a locked
  database), the step raises before the cursor moves, and the next step reads the batch again.
  The passes beside the rounds (`Core.PASSES`: `mark_answers`, key presses, closed dialogs, `rehome`,
  `undelivered`, `keep`) run in `Core._guarded(name, fn)`. One that raises costs only itself: the
  traceback is logged once while it goes on failing, and one line when it works again. Its error is in
  kv `core:error:<name>` until then; `unsure` and `keys` also stay while a notice is untold.
- `goal_created_event(registry, kind, title, inputs=…, links=…, parent=…, source=…,
  actor=…)` — how the API, CLI and agents start a goal (workflow, start step, space).

Step behavior worth knowing: a wait step only reacts to events after it was entered; the
`after` timer is due `after` from the time the step was entered; a fanout item's `id` (default
its index) names it in `blocked_by`; a goal that is done or dropped cancels its active jobs;
a job cancelled while its goal still sits at the step takes the `failed` outcome;
a parked goal does nothing until it is `open` again. A wait step decides by event order: a
listed event stored before `timer.fired` wins over the timeout, even when both reach the engine
in one batch. At a `manager` step, a job of the goal that reaches `ok|partial|failed|lost` after
the step was entered (the manager's `retry_job`) takes the `on.<outcome>` of that job's own
step (a lost job within its `retries` is retried first); a reopen, or an outcome whose
transition is missing or is `manager`, emits another `AgentTurn` keyed
`<goal>:manager:agent:<visit>:<event seq>`. An explicit manager step can also use `for` and
`do` like a wait step. If its hook advances the goal, the manager turn is skipped.

## Core fix round (2026-11-22 contract changes, § 4, 5, 6, 10, 14, 15)

- `question.withdrawn{reason}`: `open → withdrawn`; not an answer (later taps/answers are
  rejected); the goal's `waiting_you` is re-derived. `QUESTION_STATES` gains `withdrawn`.
- `question.asked` with `questions: [{id, text, options?, allow_text?}]` is one ask with several questions
  (`roci/asks.py`), answered by one `question.answered` with `answers: {<id>: {option} | {text}}`. The fold
  checks the answers and stores them in the row's `answer` JSON (read as `answers`: `{<id>: {option, text}}`);
  the list is in the column `questions` (added by `MIGRATIONS`, null for every other ask). `answer`, the same as one
  text, is for readers that know no `answers`. `you.tapped`, a plain `answer`, `question.reframed` and words sent
  as a reply are refused for such an ask, and it is routed straight to the owner.
- `question.asked` with `holds_goal: false` does not count toward `waiting_you`. There is no
  column for it: the fold writes kv `fold:free:<Q>` (rebuilt with the projections).
- `github.pr.ready` follows the `github.pr.merge` auto rule (`AUTO_MERGE_KINDS` in `engine/core.py`).
- `goal.created` may carry `by` (`goal_created_event(..., by="you")`, `CreateGoal.by`); it stays in
  the event body only, no column and no state effect.
- Store: `list_goals(since=)`, `list_questions(since=)` (`updated >= since`);
  `events(..., before=, desc=)`. API: `/v1/health` `cursors[]` (no `value`), `/v1/events`
  `order=desc|asc` and `before=`, `/v1/goals` and `/v1/questions` `since=`.
- `roci/scrub.py` is the one scrubber: `scrub(text, extra_values=())`. `runner/scrub.py`
  (`scrub`, `MASK`), `runtime/ctx.Scrubber` and `telegram/render._scrubbed` are thin wrappers.
  Base58 80+ runs are masked only when they mix digits and both cases; hex 32+ runs when they
  hold 4 or more distinct characters (all-digit and all-letter hex are masked), so filler like
  `"q" * 9000` stays. A pure base58 run of 32 to 44 characters (a public address) stays. In
  `NAME=value` the secret word must be its own part of the name (`API_KEY`, `db_password`,
  `apiKey`; not `monkey`), and a bare `key=` stays (dedupe keys). SEED/MNEMONIC names mask a
  quoted value whole, or an unquoted value with spaces to the end of the line. `_scrubbed` runs
  the caller's scrub (known values) before the shared patterns.
- `cli/text.format_goal` shows "(asked of …)" only for open questions; withdrawn ones show their
  state alone.

## Peers, `more_inputs`, `start_all` (2026-11-22 go-live round)

A goal can wait on other goals and react to their events at once, with nothing about what those
goals are in the core:

- Workflow key `peers = "<hook>"`: `hook(view) -> [link values]` this goal waits on. `Core._goal`
  runs it, puts `store.peer_goals(values)` on `view.peers` (goals of any state whose `links` hold
  one of the values, each row with `jobs`), and runs the hook again with those peers until the
  values stop growing (`PEER_ROUNDS = 11`, a chain of 10 levels), so a hook can follow a chain one level per round. The
  values are kept in kv `core:watch:<goal>` (cleared when empty or the goal is final; the next
  evaluate writes them again, so a lost key heals on the minute tick).
- `view.watchers`: goals whose watch values hold one of this goal's link values (the reverse).
- Peer events: in `Core.step`, every event that touches goal X is also handed to each goal that
  watches a value of X's links, as `view.peer_events` (`view.is_peer(ev)` tells them apart). A
  wait step calls its `do` hook for peer events whose type is in `for`, but never takes an `on`
  transition for one. Once a hook returns an `Advance` keyed `goto`, the rest of the batch is not
  looked at.
- Workflow hooks may return `WithdrawQuestion` with a question id and a reason. It emits the
  existing `question.withdrawn` event. The store accepts withdrawal only while the question is open.
- `view.sessions` (open sessions of the goal's jobs) and `view.workers` (`{name: worker file
  table}`, so a hook can read a worker flag such as a pack's own `stack = true`).
- Job step `more_inputs = "<hook>"`: `hook(view) -> dict` merged over the rendered inputs when the
  job is created (a restart of the step computes it again).
- Fanout step `start_all = true`: every child is created at once; `blocked_by` is still checked
  (unknown ids, cycles) and the children's own workflow decides when each really starts.
- Simulator: an event `{"type": "@goal", "workflow", "title", "inputs", "links"}` starts another goal.
- Runner: input queued for a `done` run job (a workflow asking a delivered run to act again) is
  typed into that job's session when it is still open, alive and at rest on this machine
  (`Runner._tend_finished_inputs`, fed by `session.input.queued` events after a cursor; the
  clients' `events()` take `after=`). A gone session keeps the input unsent. Typing that fails: see
  "Done run and talk jobs" below. Each finished job is handled on its own, when it is watched and
  when its input is typed: one that raises is left for a later pass and its line logged once while
  it lasts; only a core that does not answer (or answers 5xx) ends the pass, and words to active
  jobs are followed up even then. A job whose status was not read is not judged by
  `InputDelivery.settle` in that pass, nor read again to type.
  The jobs that finished before the runner started are listed in its first pass (`_list_finished`).
  When the core does not answer that, those found so far are watched, the rest of the pass goes on,
  and each pass lists again until all were read, without the jobs it has looked at. The error is
  logged again every 10 minutes while it lasts (`SAY_AGAIN_S`).
- CLI: `roci build <T…> [--stacked] [--mc <slug>]` puts `stacked: true` / `mc` in every goal's inputs.
- Command `SetFact{goal, name, value}` → event `goal.fact{name, value}`: a hook records its own
  goal's decision in `facts[name]` (None removes it); peers read it from the row. The fact `progress`, when
  it is text, is one line that says how far the goal is: the board shows it on the goal's row and page, and
  the goal's last Telegram message shows it in place of the last job's summary.
- Command `SetLink{goal, name, value}` → event `goal.link{name, value}`: sets one link of a goal (None
  removes it). From then on events about what it names reach the goal, and a goal that waits on the value
  has it as a peer.
- Workflow key `said = {take, do, label}`: the owner's words to a goal go to its workflow. `talk_apply.message`
  asks the hook `take`, then records `goal.said{text, via?}` (or answers the open question) and opens a parked
  goal. `do` runs before the goal's step is looked at, for a goal that is done too. `Plan.how` is `flow` then: no job,
  no session. A `take` that fails, or answers when no question is open, refuses the words. When several messages
  came in one batch, `Core._goal` evaluates the goal once for each (`_to_second_message`), because the first may move it. A Telegram reply about such a goal gets there in any state (`Facts.goal_hears`), unless a
  question takes it. `GET /v1/goals/<id>` has `said {label, refused}`, a row of `/v1/workflows` has `said`.
- Workflow key `always = "<hook>"`: `hook(view, now)` runs in `_Eval.run` before the step of an open goal, on every pass
  (a tick is one). Not in a pass where the owner's words did something: the goal is looked at again at once. Commands
  without a key get `<goal>:<step>:always:<i>:<visit>`. `view.spent` (`Store.spent`, from the usage ledger) is filled only for such a workflow.
- `CreateGoal` and `goal.created` take `step` (not set: the workflow's start) and `facts`.
- Ask step `offer = "<hook>"`: `hook(view) -> option ids`; the question gets only those.
- `usage` of `GET /v1/goals/<id>` has `roles`: `[{role, cost_usd, input_tokens, output_tokens, turns}]`, the
  most expensive first. The goal's page shows them when there are at least two.
- Peer rows also carry `sessions` (open sessions of their jobs: id, job, status, turn).
- `SendInput.only_at = "<step>"` (in the `session.input.queued` body): the runner types it only
  while the job's goal is at that step, else appends `session.input.withdrawn{job, input_seq,
  reason}` (the inbox row is closed, never typed). When the core does not take that, the item is only left
  out (`Runner._withdraw`, as for an old key press and the line of a closed dialog) and tried again on the
  next pass, also on a done job.
- The runner keeps watching the open session of a `done` run job while its goal is active: it
  still appends `session.status` (a workflow may wait for the run to be at rest) and types queued
  input. It never types when the session was used after the result: hc's `turn` counts finished
  agent turns and the first one may count 0 (after a trust dialog) or 1 (a trusted folder), so the
  base is the turn of the first `idle`/`done` status at or after the result, and "used" = the turn
  moved past it by more than the inputs Roci typed since (hc says nothing about an attached
  owner). The input stays queued; the runner logs it once. A re-queued item keeps `only_at`.
- `view.inbox`: queued input of the goal's jobs, `sent` 0/1 (withdrawn rows count as sent).
- A failed effect whose payload has `handled_by: "workflow"` calls no manager turn: the
  workflow's own hook reads the failure.

## Goal inputs, worker aliases, shared caps (round 2, 2026-11-22)

- Event `goal.inputs{set: {name: value | null}}` (owner): merged into a live goal's inputs, null
  removes a key. Only `model.SETTABLE_INPUTS` may change: `ai` (claude | codex), `mc` (a slug),
  `stacked` (bool) — `validate_inputs_set`; anything else (allowed paths, auto-merge, ticket, worker,
  repo, machine) is fixed at creation, so a change cannot widen what a job may do. The fold rejects
  other keys and values for every caller, and refuses while a job of the goal is `leased`, `running`
  or `waiting` (reason names the job). API `POST /v1/goals/{id}/inputs {set, via}` (400 naming a
  refused key or value, 409 while a job runs; the reply carries the new `inputs`), CLI `roci set G-n
  ai=codex stacked=true mc=slug [name=]` (owner only, refused in a job session; `roci build --ai` takes
  only claude | codex), front door action `set_inputs{goal, set}` (only `ai` and `stacked`, an open
  goal, no running job).
- The engine then re-runs `route` for the newest job of each `@route` step that is `ready`, `failed` or
  `lost` (a retry reuses the job): command `SetJobWorker{job, worker}` → event `job.worker{worker, was}`
  (fold: only on those three states), key `<goal>:<job step>:reroute:<job>:<goal.inputs seq>`. A
  running job keeps its worker; `@same` steps (cleanup) keep the build's worker. When the new
  inputs route to no worker the job is not moved (not cancelled: that would send the step to the
  manager) and one `telegram.send` with the same key says so.
- Worker keys `cap_group` (workers of one group share one cap; the loader refuses a group whose
  workers declare different caps) and `aliases` (older names that resolve to this worker; unique
  across workers and aliases). `Registry.worker(name)` resolves an alias, `canonical(name)` returns
  the real name, `cap_key(name)` the group (else the name). The lease route counts held and taken jobs
  per cap key and matches a ready job's alias worker to the runner's worker list; `StartJob` records
  the canonical name. The runner still offers per-worker capacity; the API enforces the group.
- `roci build … --ai NAME` puts `ai` (lower-cased) in every goal's inputs; the pack decides what it means.

## The simulator (`roci.engine.sim`)

`run_pack_tests(pack_dir, extra_packs=())` runs a pack's `tests/*.json` (format in the
module docstring); `format_results` prints them. `Simulator(registry)` is the same machine
for unit tests: `start_goal`, `feed(event)`, `advance(seconds)`, `commands`. `replay(events,
registry, workflow=None)` re-runs a goal's outside events. No I/O: SQLite in memory, time only
from events.

## Packs (`roci.packs`)

`load_packs(paths, import_adapters=False) -> Registry`: `workflow(name)`,
`workflow_for_kind(kind)`, `hooks_for(workflow)`, `worker(name)`, `effect_def(kind)`,
`effect_policy(kind)`, `intake()`, `load_class(ref, pack)`. Adapter class refs
`adapters.<file>.<Class>` load from the pack folder; others are importable module paths.
`telegram.send` and `herdr.space` are built-in effect kinds (auto). `space` in `pack.toml` may
also be a table `{<kind> = "per_goal", default = "shared"}`, and an optional
`space_by_input = "<key>"` groups every goal carrying that input into `<instance>-s-<slug>`
(named `"<Display> · <slug>"`).

`load_packs(..., cfg=<Config>)` (what `load_registry(cfg)` does) also applies the instance's `[pack.<name>]`:
`Pack.config` is the merged config, and with a `[settings]` table the config is checked, `Pack.files` holds the
texts it points to and `Pack.roles` the worker per role, with the instance's model in that worker's arguments
(`apply_settings`). Without `cfg` a pack has its own defaults.
A pack that was renamed lists its `old_names`: the instance's tables of those names are read below its own
(`instance_tables`, used by `apply_settings` and by `ctx.pack_config`). Nothing else follows from an old name: stored goals,
a pause and a trigger's cursor keep it, and the pack looks at them itself (`packs/autopilot/adapters/autopilot.py`).
`[doctor] check` names a function of the pack, `check(config) -> [sentence]`, for `roci doctor` only (`cli/doctor.py`). One that
takes a second argument, `check(config, packs)`, gets the names of the loaded packs.

## The API and the CLI (`roci.api`, `roci.cli`, `bin/roci`) — T2

- `ApiServer(store, registry, results_dir=…, port=7624, machine=…, clock=…, on_append=…,
  board=…).start()` serves § 15 in a background thread; `serve(store, registry, config, **kw)`
  does the same from a `Config`. It binds `127.0.0.1` only (any other host raises). `stop()`
  ends it and every open SSE stream. `on_append()` is called after each event the API appends
  (the daemon wakes its core loop with it); call `srv.api.notify()` after other writes to wake
  SSE streams at once (they also poll every 0.5 s).
- Routes live in `roci/api/app.py` (`Api.handle(Request) -> Response`, no sockets), so a test
  can call them directly. Errors are `{"error": {"kind", "message"}}`; a refused fold is 409.
- The lease rules live in `roci/api/leasing.py`: `JobLeaser(store, registry, quotas, router, …)`, built
  once by `Api` as `api.leasing`. The lease route checks the request, stamps the runner and saves its
  capabilities, then `leasing.lease(…)` returns the response body. A test can build a `JobLeaser` with
  no server and no `Api` (`tests/api/test_leasing.py`). It reads the config through a function, so a
  config set on the `Api` later counts from the next lease on.
  The pass over the ready jobs (`_lease_ready`) is a list of named steps, each with its own tests in
  `tests/api/test_lease_steps.py`; `_Pass` holds what they count. Their order decides which skip reason
  a job that breaks several rules gets.
- `POST /v1/runner/lease` returns `{jobs, reclaimed, refused, skipped, lease_s}`; each item of
  `jobs` is the job row plus `token`, `until`, `reclaimed`, `goal_info`, `worker_def` and
  `env = {ROCI_JOB, ROCI_TOKEN, ROCI_URL}` (reclaimed jobs come first, with a fresh token).
- Job tokens (`api/tokens.py`): minted by the lease route, stored as a SHA-256 in
  kv `api:token:*`, valid for one job attempt. `tokens.Sweep` (the core loop's `after_step`: at
  start, then every 10 min) deletes the records of a `cancelled` or `cleaned` job and of an older
  attempt; a late request then gets 401 `unknown job token`, before the sweep 403. A `done`,
  `failed` or `lost` job keeps its records, for its session may still write. Job-scoped routes need `Authorization: Bearer
  <token>`; `actor = worker:<worker>`, `source = runner:<machine>` come from the token. A
  request carrying a token may not use the owner's routes (answer, say, goals, effects, admin…).
  `POST /v1/events` with a token may append only `job.progress|handoff|waiting|resumed`, for its
  own job; a result or a question goes through `POST /v1/jobs/{id}/result|ask`, which validate it
  (anything else is 403).
- The lease route skips a `live = false` worker (and appends `job.progress "worker not live"`
  once per attempt), a parked or final goal, a paused scope (`all`, machine, pack, goal,
  worker name) and a worker at its `cap` or at the runner's `capacity{worker: n}`. The route checks all
  of `capacity` first: one value that is not a number is a 400, and nothing is leased or renewed.
- Results: `PUT|GET /v1/jobs/{id}/files/{name}` under `<state>/results/<job>/`; `name` may hold
  `/` but never `..`, `.`, empty parts, a leading `/` or `~`; 20 MB at most.
- Owner actions append: goal `stop|park` → `goal.state`; `pause|resume` → `core.paused|resumed
  {scope: G-n}` (resume also reopens a parked goal); `clean` cancels the goal's own active jobs
  (not its child goals' jobs; § 15 is silent, the lead decides); job `message` →
  `session.input.queued` with the text already prefixed `<owner_name> (via Roci): ` (`[owner]
  name`, default `Owner`; the runner types it as is); question `option` → `you.tapped`, `text` → `question.answered`,
  `answers` (an ask with several questions; 400 with every fault) → `question.answered`.
- The board: `GET` of any non-`/v1/` path goes to `roci.board.handle(api, request)` when that
  exists (it returns a `Response`, or None for 404); until then `/` is a placeholder page.
- CLI: `roci.cli.main(argv, env=…, out=…, err=…) -> exit code` (0 done, 1 failed, 2 refused or
  bad usage). `serve` / `runner` pass all later arguments to `roci.daemon.main(argv)` /
  `roci.runner.main(argv)` (a `main()` without parameters is called bare). `test`, `replay`,
  `backup`, `rebuild` need no server (`--db`, `--config`, or `ROCI_CONFIG`; default config
  `roci/instance/roci.toml`); `rebuild` refuses while the API answers.

## The runner and the backends (T3: `roci.runner`, `roci.backends`)

- Backends (`roci.backends`, `make_backend(name, machine, …)`): `hc`, `tmux`, `headless`, `fake`,
  all on `SessionBackend` (§ 11) plus `info(ref) -> SessionInfo` (status, turn, `alive`, `agent`
  — false for a kept shell —, labels, address), `list_info(labels)`, `send_line(ref, argv, env)`
  (run a program in a kept shell), `preflight() -> [problems]` and `watch(labels, cb)`.
  `send(ref, text, only_if="idle")` checks and sends in one step (`hc send --if idle`); another
  status raises `BackendError` kind `status_mismatch`. `group()` returns False when the space is
  not there yet (the runner names it again every 60 s, ten tries).
  `FakeBackend` is scriptable for tests: `set_status`, `lose`, `kill_agent`, `finish`, `move`,
  `fail_next_start`, `resume_fails`, `late_agent` + `report()`, `problems`; it records `calls`.
- `TmuxBackend` uses exact targets only (`=name`, `=name:`): a plain `-t name` prefix-matches.
- `HcBackend` follows the ten hc rules: exact `hc run --json --bg --no-parent --no-notify --keep
  --name … --cwd … --label … -- <argv> <first message>`; first message not sent → read, clear a
  trust dialog, send once; status only from `hc get --json`; changes from `hc events --label
  roci=1`; never `--force`; `stop` = `kill` + `rm` and refuses a terminal without `roci.job` or
  `roci.role`; `group()` names the window's space over ssh (`[app_host] ssh`, `bin`, optional
  `machine`, `remote_bin`) once the window has made it, and only logs a failure. `hc run` has no env option, so `SessionSpec.env`
  goes through a 0600 file under `<state>/run/` that a `/bin/sh` wrapper sources and deletes
  (values never on a command line).
- Runner (`roci.runner.main(argv)`, `build(config)`, `runner.Runner`): one `tick(now)` = preflight
  (a fresh one right before every start and every resume, hc rule 9, plus a periodic check every
  30 s, `PREFLIGHT_S`, so a fixed problem ends a pause quickly; a problem appends
  `core.paused{scope: runner:<machine>}` and stops leasing, starts and resumes), lease
  (`client.lease`), heartbeat (every 30 s), tend every held job (status → `session.status` and
  the adapter's `observe()`, answers → inbox, inbox → one item per `idle`, recovery), the
  "worker not live" note, sweep. Session names, labels and spaces come from `runner.naming`.
  The env every session gets: `ROCI_JOB`, `ROCI_URL`, `ROCI_TOKEN` (from the lease).
- Sleeping sessions live in `roci/runner/sleeping.py`: `SessionSleeper`, built once by `Runner` as
  `runner.sleeping`. The pass calls `tend_sleep()` after the session id lookups. There a session that goes
  wrong (its terminal cannot be read, say) is left as it is and tried again on a later pass, and the others
  go on; only a core that does not answer (`ClientError` with no `code`, or a 5xx) ends the pass. Words cancel a
  sleep only when they would be typed into the session: `would_type(job)` is `Runner._pending(job,
  withdraw=False)`, which leaves out the same words as the pass that types and stores nothing. `tend()` calls
  `asleep(…)` and `tend_asleep(…)` for a closed session, and `maybe_rotate_context(…)` before it types
  queued input. The event is always stored before the terminal changes (`session.slept` before the stop,
  `session.woke` before the start), so one the core does not take costs no terminal. What a stop or an error in
  between leaves is read from the events: a session marked asleep whose terminal is gone is closed by
  `tend_sleep()`, not recovered as a crash (unless the agent was at work when it went: `crashed(…)`); one that was opened again with nothing stored about its terminal
  (`waking(…)`) is started again by `tend_asleep(…)`, or, when its terminal runs, kept (`found_started(…)`). A
  start that fails (`start_failed(…)`) is tried again after 30 s, then after twice as long each time, at most
  10 minutes. Once the wake and `max_resumes` (3) more starts failed (`gave_up(…)`, counted in memory),
  `tend()` hands the job to `recovery.decide`, which asks the manager. When such a job is cancelled, failed or
  lost and not retried within `resume_wait_s`, the runner withdraws the owner's own words and stores
  `session.input.unconfirmed` for them, so the core tells him (`InputDelivery.not_woken`). A
  context rotation that cannot go ahead (the preflight fails, or the old terminal does not stop) keeps the
  mark of its context check, so it is tried again with the next check (`CONTEXT_CHECK_S`, or after a new turn)
  and logged once; `tend()` goes on with the job, and waiting words are typed into the old terminal. The
  new terminal is still started by the runner's `_resume`. Queued words are never its first
  message: `_type_input` types them at rest and stores `session.input.sent` first. The first message is the
  resume command, or nothing when the words begin with it (then `session.woke` carries `typed: false`). Every
  terminal a wake starts has the label `roci.wake`. A wake with neither came from an older runner, which gave
  such words to the terminal at its start: they are not typed again (`tend_asleep`, `typed_before`). Each argument is a
  function that asks the runner at the call, so what is set on a running runner counts at once. A test
  can build one with no `Runner` and no store (`tests/runner/test_sleeping.py`).
- A terminal that `_resume` starts outside a wake (a context rotation, a crash recovery) has the labels
  `roci.resumed` (the key of its `session.resumed`, new for each terminal) and `roci.agent_session` (the
  agent's id, when known). When that event is not stored (no answer, a start that timed out, a runner that
  stopped), `tend()` finds it by the label, stores it and keeps the terminal (`_store_resumed`). While the
  core does not take it, the pass reads the new agent's id from the label, never the row's. `_locate` gives
  a `ref` with the address the terminal has now, so a stop reaches it although the row has an old one.
- The delivery of queued input lives in `roci/runner/delivery.py`: `InputDelivery`, built once by `Runner` as
  `runner.delivery`. It types one input (`type_input(…)`) and follows it until its outcome is stored, over five
  stores by input seq: `open`, `unsure`, `untyped` and `outbox` with one small record each, and `no_sign`; `untold`
  has the words of a job that will not be typed. Per pass the runner calls `store_outcomes()` before it tends any
  job, `held_back(…)` before it types, and `settle(skip=…)` in its step `_settle_inputs`, for the jobs that are over
  and the active ones. That step is part of `_tend_finished_inputs`; when the core ends that pass while it watches
  the finished jobs, the step still runs, for every job but the watched finished ones. While the jobs that
  finished before the start are not all listed, it leaves out each job of `followed()` that is not held, watched
  or looked at by the listing. Around a nudge it calls `last_look(…)` and `mark_no_sign(…)`; for a wake `not_woken(…)` and
  `woken(…)`; `give_up(…)` for words that
  cannot be typed. `TalkJobs` asks it `unsure_of(…)`
  and `held_back(…)`. What is next in the inbox and whether it may be typed now stay on the runner (`_pending`,
  `_next_input`, `_may_type`), and so does `Runner._type_input`, which first asks the sleeper whether an older
  runner typed it. The class gets the runner itself but uses only what `delivery.Host` names. The rules without
  state (`open_inputs`, `unsure_inputs`, the event names) are in the same module; `talking.py` still has the names.
  A test can build one with no `Runner` and no store (`tests/runner/test_delivery.py`).
- Talk jobs live in `roci/runner/talking.py`: `TalkJobs`, built once by `Runner` as `runner.talking`.
  `start()` calls `new_pass()` (always a new count of talk starts), `tick()` calls `begin_tick()` (a new
  count only when the clock moved on). `start_job()` calls `start_talk(…)` and `tend()` calls
  `tend_talk(…)` for a job of mode `talk`; `_start_session` asks `talk_tab(…)`, and `_resume` calls
  `resumed(…)` or `resume_failed(…)`, and `fresh_note(…)`. Starting, resuming and typing into the terminal
  stay on the runner, and `memory()` still rebuilds a talk job's memory after a restart. Each argument
  is a function that asks the runner at the call, as for `SessionSleeper`. A test can build one with no
  `Runner` and no store (`tests/runner/test_talking.py`).
- Inbox order: items go in by `seq`. When `hc send --if idle` refuses an item
  (`status_mismatch`, nothing typed) it is queued again with `order` = the original item's place,
  and the runner delivers by `(order, seq)`, so it still goes before items queued after it.
- tmux delivery rule (a backend with `rest_status = False`): queued input is typed while the
  pane's program runs, when it is the answer to the job's question (`from: answer:<Q>`), or once
  the worker reported through the CLI (`job.progress | question.asked | job.handoff`, actor
  `worker:…`) after the item was queued and after the last typed input. In an active run job an answer
  goes before items that still wait for such a report (`Runner._next_input`): an agent that waits for
  the answer reports nothing. They follow it in their order, each after a new report. In a done job the agent's
  own `job.result` counts as a report too, also for input queued after it, so the first input goes in at once;
  each later one needs a new report (one the fold refuses, `roci progress` of a done job, counts), because what
  was typed may have led the agent into a dialog that typed words and their Enter would answer. The owner's own
  words that get none for the start grace (`resume_wait_s`, 60 s from the words and from the last input) are
  withdrawn (`Runner._give_up_words`), `session.input.unconfirmed` follows, and `tell_unsure` tells him once that
  they were not delivered and why, with the reason of the withdrawal. Workflow input goes on waiting. The reply to
  a message says so (`talk.plan`, `backends.NO_REST_STATUS`). Events from the adapter's
  `observe()` carry source `runner:<machine>:observe` and never count (a CLI report through the
  API has source `runner:<machine>`, so the runner's plain source cannot tell them apart).
- `runner/scrub.py` — `scrub(text, known)` masks known secrets (the held job tokens) and
  token-like strings. Everything the runner copies from outside into an event goes through it:
  a blocked agent's screen, a one-shot job's output tail, `job.lost` reasons (they may hold
  `BackendError` text), and every string in an adapter `observe()` event body.
- `runner.client`: `ApiClient` (the HTTP API, production) and `StoreClient` (direct on a
  `Store`; tests, or a runner inside the core process; it mints tokens with `roci.api.tokens`).
  A manager turn is asked with `client.request_manager(...)`; `StoreClient` applies an
  `AgentTurn` command (key `<goal>:runner:agent:<job>:<attempt>:<reason>`), `ApiClient` posts
  to `/v1/runner/manager` (proposed, not in § 15 yet). While the API answers 404/405 there, the
  runner asks a blocking question tagged `recovery` instead, which § 9 routing takes to the
  manager; any other failure is tried again on the next tick. One job's failure never ends a tick.
- After a resume the runner waits up to 60 s (`resume_wait_s`) for the agent to show itself before
  it calls the resume failed. After a runner restart the current turn counts as new (§ 11), so
  an agent at rest gets its nudge; resumes, block episodes and "continue" tries are recounted
  from the stored events (`session.resumed`, `blocked` questions, the continue `job.progress` keys),
  so a restart never hands out more than § 11 allows.
- `runner.recovery.decide(job, session, Observation, Memory, now, …)` is the pure recovery table;
  the runner carries out its actions. `runner.native.NativeAdapter` is the `native` worker
  adapter (template + the `roci result / ask / handoff` paragraph). A worker's adapter class is
  built with `cls(worker)` (or `cls()`).
- Answers: an answered question of a held job is queued into the job's inbox as typed text
  (`<owner> chose <id>: <label>`, `<owner> (via Roci): …`, `Answer (<by>, source <s>): …`; the
  owner's name is `[owner] name` in the instance config, `Config.owner_name`, default `Owner`) and the waiting
  job gets `job.resumed`. A question the runner asked for a `blocked` agent (tags `approval`,
  `blocked`) is never typed: the owner handles the dialog in the terminal. An answer the owner gave that
  can never be typed is told to him by the core (`engine.talk.undelivered`, see "Undelivered answers").
- Cleanup jobs (`mode = "cleanup"`): with a cleanup text the runner starts a session for it and,
  when it reports `ok`, closes the target jobs' sessions and appends `job.cleaned` for them and
  for itself; with no text it does that at once. Targets: `inputs.jobs`, else every finished
  run job of the goal.
- Hand-run live checks (not in the suite): `tests/live/hc_smoke.py`, `tests/live/claude_resume.py`.
  Codex session ids: `roci/backends/CODEX.md` (not proven; a lost Codex session restarts fresh).
- Hand-run check of the pack `autopilot` against a real Autopilot, after an update of it:
  `AUTOPILOT_PY=/path/to/autopilot/autopilot.py python3 tests/live/autopilot_contract.py`, with the path into a
  checkout of its repo. It runs `status --json` on a made-up home and the start checks on the ticket the pack makes, and
  says when the fixtures in `tests/fixtures/autopilot_status/` are to be copied again.
- Smoke check of a running instance, e.g. after an update, from a home's `core/`:
  `python3 tests/live/instance_smoke.py --config <instance toml> [--paused <pack>]...
  [--doctor-may-fail <check>]... [--tell]`.
  Read-only: both processes run and were started from the commit now in `core/`, `roci doctor`, the
  API, the paused packs, no `core:error:*` key, no traceback in the logs since the start. Exit 1 when
  a check fails. The error key of a goal that is done or dropped is only a note, and so is a failed
  doctor check named with `--doctor-may-fail` (`"tailnet route"` on a machine with no tailscale).
  `--tell` sends the owner one Telegram message with the outcome.
- `core.started`, and the `runner.online` a runner stores when it starts, have an optional `commit`
  (`roci/commit.py`, 12 digits; empty when `core/` is not a git checkout of its own).

## Agent hosts, the watch both ways, a second machine (go-live round 2)

- `HcBackend.preflight()` checks only that the hc core answers (`hc exec -- env`) and that its env
  has no `CLAUDE_*` / `HERDR_*`; a problem still pauses the whole runner (`runner:<machine>`).
- `runner.hosts`: per agent host a live worker uses, `HostProbe.login(host)` (`hc exec -- claude auth
  status --json`, `hc exec -- codex login status`; `None` = unclear, carry on) and
  `missing_model("codex", m)` (the `model=` / `-m` / `--model` in the args against
  `~/.codex/models_cache.json`, only when its `client_version` matches `codex --version`; `[runner]
  codex_models` moves the file). No Claude model check (no local model list; only a paid turn proves
  it). `probe_for(config)` runs inside the hc core when `hc` is a backend, None for `fake`.
- `Runner.check_hosts()` runs with every preflight (at most once per tick): a worker is `blocked`
  while its host is logged out, its pinned model is missing, or its plain `cwd` is not on this
  machine. A blocked worker is not offered to the lease, its leased job is not started, its lost
  session is not resumed, and its ready / leased jobs get the progress line `waiting: …`. Each host
  problem is one episode: `core.paused{scope: runner:<m>:<host>}` (login) or `…:<host>:model`, then
  `core.resumed` once fixed; an unclear answer (timeout, 15 s) keeps an open episode open and its
  workers blocked. The Telegram service makes them one problem message, edited to
  "Resumed.". At `start()` the runner reads the core's open `runner:<m>…` scopes
  (`client.paused_scopes()`, from `/v1/health`), so a restart in an episode tells nothing new and a
  stale scope is closed. When that read fails, each pass tries again until it was read
  (`Runner._read_once`, also for the session id lookups of a restart); a problem that is still there
  is then told once more. These scopes pause nothing in the core (no lease reads them).
- The runner heartbeats every 30 s even with no job held. The API stamps `api:machine:<m>` (and
  `api:runner:<id>`) in `kv` on every lease and heartbeat.
- `runner.watch.RunnerWatch` (daemon service `roci.runner.watch`): every 60 s, a machine with a job
  that needs its runner (held, or ready for a live worker and not paused) whose runner is silent for
  `[runner] silent_s` (600) gets one `core.paused{scope: runner:<m>:silent}`; heard again, or no job
  needing it → `core.resumed`. Silence counts from the later of the last call and the watch's start;
  an open episode closes only when the runner is heard after it began (a core restart never closes it).
- Space names: the runner names a session's space after its start, in a background thread
  (`HcBackend.group`: True named, False not there yet — not listed, or a rename answering "no
  space" —, None any other error, logged): every 2 s up to 20 s, then one log line. A space this
  runner named is not renamed when a later job joins it.
- Start grace: a fresh session's memory has `start_since`; for `resume_wait_s` (60 s) "alive, no
  agent" is a starting agent, not a kept shell, so nothing is resumed into it. A `host = none`
  worker never reports an agent: its alive terminal is the program running and is never resumed
  in place (only a gone terminal is).
- The runner reports `session.status` (changes only) for every open session of a `done` run job,
  whatever its goal's state, from one `list_info({"roci": "1"})` per backend per pass.
- Keep awake (macOS): while a held job is `leased` (runner not paused), `running`, or `waiting` on
  anything but a question, the runner holds `caffeinate -i -w <its pid>` (`runner/awake.py`) and
  ends it when none is. Idle sleep only: a closed lid or a chosen Sleep still sleeps. Off with
  `[runner] keep_awake = false`.
- Restart without `hc`: `bin/restart.sh` (and the restart service, which then starts it in its own
  process session) respawns the tmux panes whose start command is `... roci serve|runner --config
  <this file>` (`bin/restart_tmux.py`), core first. A pane that is a shell with the command typed
  into it, or a start without `--config`, is not found: nothing restarts and the owner is told.
- Core down: `ApiClient.fail_since` is set on the first call in a row with no answer (connection
  error, or 5xx from the core or the tailnet proxy) and cleared by any answer below 500.
  `Runner.watch_core()` (each loop pass) sends one Telegram message itself after `[runner]
  core_down_s` (600) and one when the core answers again, through `runner.alert.make_tell(config)`:
  the token from the `[telegram] keychain` item per send, only to `[telegram] user_id`, scrubbed
  with the token as a known value, silent in `[telegram] quiet` hours. A failed send is tried again
  after 60 s; a missing token (`NoToken`) and the message itself are logged once per episode.
- Machines: a job's `machine` comes from its step, else from the goal's `inputs.machine` (set at
  hand-over: `roci build --machine <m>`; it cannot change later), else none. A goal created with an
  unknown machine is refused (400): known = the core's `machine` and each `[machines.<m>]`
  (`config.machine_names`, `Api(machines=…)`); `roci build` checks it before posting and
  `roci runner --machine` refuses an unknown name or a missing core url (exit 2). A
  job with no machine belongs to the core's machine (`Api.machine`; `StoreClient(default_machine=…)`;
  `Runner(default_machine=…)`): a second runner never takes it. `roci runner --machine <m>` uses
  `for_machine(config, m)`: `[machines.<m>]` gives `url`, `app_host`, `backends`, `state_dir`.

## Telegram (T5: `roci.telegram`)

- `bot.py` — transport only. `Bot(BotAPI(token), user_id)`: `get_me`, `get_updates(offset,
  timeout)`, `send(text, rows, quiet=, reply_to=) -> msg_id`, `edit`, `answer_callback`.
  `send`/`edit` take `html=True` (parse_mode HTML; a "can't parse entities" refusal resends once as
  plain text) and `thread=` (a topic); `set_commands`, `set_menu_board`, `create_topic`,
  `enable_topics` (never called by the service).
  `TelegramError(retryable, retry_after, account)` never carries the token; `account` (401, 403,
  chat not found, bot blocked) means the bot or chat is the problem, not the message. `ConsoleBot` has the same
  surface (`sent`, `edits`, `answers`, `feed(update)`). `whitelist(update, user_id)`: `from.id`
  and the private chat id must both be `[telegram] user_id`; `normalize()` runs it first.
- `html.py` — pure. Telegram HTML: `esc`/`attr` (the one escaping helper), `link` (http/https
  only), `rich` (plain text: urls → links, ids and `ticks` → `<code>`), `scrub_html` (the scrub per
  text node, so it cannot cut a tag or entity), `visible`/`to_plain`, `split` (visible UTF-16
  budget, cut at a newline, tags closed and reopened so each part is valid), `check`.
- `render.py` — pure. One HTML template per kind returns a `View` (bold title line with one status
  emoji, ids in `<code>`, a PR · ticket · Board link line, long detail in `<blockquote
  expandable>`); `Fmt` scrubs then escapes every value and carries `[telegram] board_url`,
  `ticket_url`, `custom_emoji`. `finish(view, row_id, scrub)` scrubs again per text node, splits at
  3800 visible units into "Full text i/n" parts, puts the footer on the first part. The buttons
  (`t:<tg_sent id>:<index>`, `style`, copy_text) go on the last part, where the reading ends; the
  service keeps its message id as `keys` beside the row, and falls back to the first part when the
  last cannot be sent. `render_send` lays out a
  `telegram.send` payload (`title`, `status`, `body`, `items`, `detail`, `links`).
- `samples.py` — one sample `View` per template (titles say "SAMPLE — not a real goal");
  `python3 -m roci.telegram.samples --config instance/roci.toml [--send]` from `core/`.
- `service.py` — `create_service(daemon)` builds `TelegramService`, registers `telegram.send` on
  the effect worker and adds `wake` to `loop.after_step`. Without `[telegram] user_id` the token
  is never read; without a token it runs on `ConsoleBot`. Two threads: the long poll (offset in
  cursor `telegram:updates`) and the sync (events after kv `telegram:cursor`, plus every open
  question asked of `you` and every `waiting_tap` effect). `tg_sent` rows: `ref`, `kind`
  (`question|approval|started|result|pr_ready|problem|brief…`, `part:<kind>` for the extra
  parts), `buttons` (`[{label, option}]`), `tapped` (the label once tapped). kv
  `telegram:row:<id>` keeps the last digest (edits only on change) and a problem's reason.
- In: a tap appends `you.tapped{ref, option, via: telegram}` keyed `tg:tap:<row>` (one per
  message; a second tap only answers "Already chosen"); text appends `you.said` keyed
  `tg:msg:<message_id>`, with `reply_to` = the replied row's ref. `/now /goals /pause /resume
  /stop /help` are handled here and append no `you.said`. Events carry `source = telegram`,
  `actor = [owner] actor`.
- Out: `started` for a top-level goal created by the owner, via telegram/cli/board, or with
  non-empty `words` (a front door `CreateGoal` comes back as actor `core`; schedule and child goals
  have no words), or with `by: "you"` in the body (a triage proposal; the older key check
  `<Q-n>:start` on an answered owner question stays as a fallback) (Stop button); `result` when such a goal is done; `pr_ready` for a job result
  with a PR output; `problem` for a goal parked by anyone but the owner and for `core.paused` of a
  `runner:` scope. Quiet hours `[telegram] quiet` (local to `[schedule] tz`) send silently;
  outside them only `started` is silent. A sync step that fails is logged once and skipped (the
  cursor moves on; the open-item sweep still runs), except a retryable or `account` TelegramError:
  the pass backs off (`retry_after`, 300 s for account errors, else 30 s) and retries. Only an
  error from the message itself gives a ref up (kv `telegram:gaveup:<kind>:<ref>`).
- Console rows (kv `telegram:console:<id>`) hold fake msg_ids: the first live sync clears their
  `msg_id` and sends again what is still current (open questions and approvals via the sweep,
  `started` for an unfinished goal, `pr_ready` for an unfinished goal's job). A ConsoleBot run
  never edits a row a live bot sent and keeps its digest; it marks it kv `telegram:stale:<id>`
  and the next live sync re-renders it. `ConsoleBot.sent/edits/answers` keep the last 200.
- Limits count UTF-16 units (`render.units`, `render.clip`; a cut never splits a surrogate pair).
  Parts 2..n queue in kv `telegram:parts:<row>` and go out in order; a failed part waits for the
  next sync with the ones after it; a part the message itself rejects 3 times is let go.
- Poll: an update whose handling raises keeps the offset (retried on the next poll; event keys make
  the replay safe); after 3 failures it is let go with "Not received, please try again".
  `/pause` and `/resume` upper-case an id scope (`g-3` -> `G-3`).
- `telegram.send` payload `{text, kind?, goal?, reply_to?}`: `reply_to` is a `you.said` seq; when
  its key is `tg:msg:<id>` the message is threaded under that Telegram message. An owner's
  `edited_message` passes the whitelist, normalizes to `{type: edit}` and is ignored (not counted
  as a drop).
- Hand-run live check: `tests/telegram/live_getme.py` (getMe only).

## Dev pack outside adapters (T8: `packs/dev/adapters/{linear,github,slack}.py`)

Private pack code, outside `core/`. The table T10 wires into `pack.toml` (class, config keys,
Keychain item, default policy, payload shapes) is `packs/dev/adapters/REGISTRY.md`.

- Each file loads on its own through the pack loader (no package, no relative import) and imports
  only `roci` (`EffectError` from `roci.runtime.effects`).
- Triggers read the goals to watch from `ctx.state.active_goals()` links (ticket ids, PR URLs or
  `owner/repo#n`) and `list_jobs(goal=)` (`auto_merge` adds PR file names). A failed call raises
  from `poll`, so `TriggerRunner` records it in `cursors`. After a lost cursor, Slack keys
  (message timestamps) and GitHub merged/closed keys still hold; Linear ticket keys and GitHub
  changed keys carry a change count that restarts at 0, so one repeat event can go out for an
  item that changed since it was first seen (the fold applies it as the same facts), and Linear
  mentions restart from "now". A goal that newly links a known ticket or PR gets one event keyed
  with its goal id. `linear.create`, `linear.comment`, `github.pr.comment` and `slack.reply`
  retry only errors known to come before the request reached the service.
- Linear: `transport(query, variables) -> data`, default `http_transport(ctx, keychain, env)` over
  `ctx.http` with the key only in the Authorization header. `fetch_ticket(id, ctx)` for hand-overs
  (None for an unknown ticket). An unknown id makes Linear answer `data: null` for the whole
  query, so the transport raises `LinearError.not_found = [aliases]` and the trigger re-asks
  without them.
- GitHub: every call is `ctx.run(["gh", …])`; comment bodies go on stdin.
- Slack: the trigger runs one synchronous `claude -p` (Slack search tool only) and checks the
  reply field by field; `enabled = false` by default (on in the dev pack since round 2). `slack.reply`
  posts through one `claude -p` allowed only the connector's send tool and checks its stream-json
  tool call and the returned permalink (no Slack token; see `adapters/REGISTRY.md`).
- Effects take an optional `transport` in `__init__` for tests; the loader builds them with `cls()`.
- Tests: `python3 -m unittest discover -s packs/dev/adapters/tests` (from `roci/`); they patch out
  `urlopen` and `subprocess`, so nothing reaches the network. Hand-run, read-only live check:
  `packs/dev/adapters/tests/live_smoke.py <ticket> <owner/repo> <merged PR>`.

## Ticket trackers: Linear and Jira (events the core knows)

A tracker lives in a pack's adapters; the core only folds its events and names them. Both trackers
use the same body, so hooks that read `facts.<link name>` work with either:

| Field | Meaning |
| --- | --- |
| `ticket` | the id or key, `ABC-12` (required to match a goal by key) |
| `url` | the issue page (Jira: `https://<site>.atlassian.net/browse/ABC-12` or `<base>/browse/ABC-12`) |
| `state`, `was` | the status name now and before |
| `state_type` | `unstarted`, `started`, `completed` or `canceled` (Jira: map the status category) |
| `title`, `team`, `assignee`, `blocked_by` | optional; `team` is the Jira project key, `blocked_by` a list of keys |

- Kinds: `linear.ticket.changed`, `linear.mention`, `jira.issue.changed`, `jira.mention`
  (`{ticket, url?, text_excerpt}`). Mentions fold to nothing; packs route them with `[[on_event]]`.
- Effects that create tickets return `{created: [{ref, ticket, url}]}` and a comment
  `{comment: <url>}`, whatever the tracker; the board names each link by its host (Jira for
  `*.atlassian.net` or a `/browse/KEY-1` path, else Linear). Telegram labels both
  `/issue/KEY-1` and `/browse/KEY-1` URLs as `KEY-1`.
- The `roci` package has no tracker client and no tracker config key: the site URL, the account and
  the API token (Keychain or env) belong to the pack that holds the adapter.

## The Jira pack (`packs/jira`)

Jira Cloud over REST v3, one file: `adapters/jira.py`. An instance opts in by listing the folder in
`[packs] paths`; its `[pack.jira]` overrides the pack's `[config]` (every key is explained there).
Jira Data Center is not supported: it has no `issue/bulkfetch` and takes no Atlassian Documents.

- `JiraTrigger` (60 s): one `issue/bulkfetch` per 100 issues linked by active goals, none when no goal
  links one. It sends `jira.issue.changed` when the body changed (a comment alone does not) and when
  a goal newly links an issue. The event key holds the issue, `updated`, a hash of the body, a change
  count and the goal ids, so a lost cursor repeats nothing for an issue seen once.
- Besides the shared fields the body has `blockers: [{ticket, state, state_type}]`, so a gate sees a
  blocker finish without a goal of its own. Every field is always sent: facts merge key by key. A
  done issue whose status or resolution is in `canceled` is `canceled`, not `completed`.
- An issue the account cannot see is left out by Jira without an error, so it gives no event. An
  issue moved to another project is asked for alone and keeps the key the goal links.
- `jira.create {tickets: [{ref, project | team, title, description?, type?, labels?, parent?, format?, attachments?, priority?}]}` (or
  one ticket's fields at the top) -> `{created: [{ref, ticket, url}]}`; `jira.comment {ticket, text, attachments?}`
  -> `{comment: url}`; `jira.update {ticket, title?, description?, assignee?, comment?, format?}` -> `{updated: url}`, where
  `assignee` is an account id or `me` (the token's account). Text is sent as plain paragraphs, markdown
  unconverted; `format = "markdown"` turns headings, lists, code, bold and links into Jira's own
  (`adf_markdown`), so a tool that reads the issue back finds the same headings. A `blocked_by` in a
  ticket is not turned into a Jira link. A bad payload shows on the card as broken.
- A write is retried only on 429 or when no connection was made. After a timeout or a 5xx it fails with
  "check Jira"; when some tickets of one effect were created, the error names them, the effect's result
  has them (`result.result.created`), and nothing is sent again. A second request for the rest should carry
  `find_existing: true`: an issue of the same title under the same `parent` is then taken instead of
  created. The fields of `jira.update` can be written twice without harm, so they are retried on
  every passing error; its `comment` comes last and is retried like `jira.comment`.
- `attachments` is a list of full file paths, per ticket or for the comment. The card names each file and its
  size. A path with no file, a relative one or a symbolic link is refused before anything is sent. The files are
  uploaded to the issue when all issues of the effect, or the comment, are there (`attach`); a comment does not
  show them in its text. A file that fails undoes nothing and holds no other file back: the effect fails with
  `result.result` = `{created | comment, not_attached: [{ticket, file}]}`. After a 429, a 5xx or a network error
  the effect tries again by itself, creates nothing twice, and first looks which files the issue has (same name
  and size). After any other refusal, put that result into the payload of a new request
  (`{**payload, **result["result"]}`): only the missing files go up. `created` and `comment` in a payload are
  read only when it has attachments.
- `priority` in a ticket of `jira.create` is the name of one of Jira's priorities: the issue is created with it
  (`fields.priority = {name}`) and the card shows it. Without it the field is not sent, so Jira's default counts. A value
  that is no one-line text is refused before anything is sent. `team` in a ticket is still read as the project when
  `project` is not there; no Team field of Jira is set.
- `jira.update` has `may_skip_tap`: a workflow's hook may request it with `policy = "auto"`, its comment included. The other
  two always wait for a tap. No effect moves a status or deletes an issue.
- `JiraMentions` (120 s, does nothing until `[pack.jira] mentions = true`): Jira documents no way to
  search for a mention, so it lists the issues updated since its last good poll (JQL `updated >= -Nm`,
  within `projects` when set, 10 minutes of overlap for the search index), reads the newest 100
  comments of each one that changed, and sends `jira.mention {ticket, url, comment, title, author,
  text_excerpt}` for a comment whose mention nodes hold the account id. That is the token's account
  (`myself`), or `mention_of`. It starts from the moment it is switched on; your own comments never
  count. On a busy site set `projects`: over 2000 changed issues in one poll is an error.
- `jira.mention` → `[[on_event]]` row `mention` → goal kind `jira-mention`: the worker `jira-reader`
  drafts a reply, `jira.comment` waits for a tap. The goal links the issue, so it gets its facts too.
- `jira-reader` is one headless Claude turn with only `roci result` and three read tools of the
  Atlassian MCP server (`https://mcp.atlassian.com/v2/mcp`), given inline with `--strict-mcp-config`.
  It uses the MCP login of the machine the runner is on, not the API token. Another worker reads
  Jira the same way: copy its `--mcp-config=…` argument and add the read tools to `--allowedTools`.
  Keep writes in the effects, where they wait for a tap. Claude only: codex and agy take other flags.
- Tests: `tests/jira/` (a fake Jira behind `Ctx`'s opener; no network) and `roci test packs/jira
  --with packs/core`.

## The feature pack (`packs/feature`)

Plans a feature: sources → report → rounds of questions → plan → spec and tickets. Then builds it: per
ticket a branch → a review → a pull request → its merge, and at the end a comparison with the spec. Switching it on and its config: `BUILD-WORKFLOWS.md`, section 8.

- `workflows/feature.toml` has the steps; where a finished job leads is decided by its `then` hook in
  `hooks.py`, from what the job reported (`roci result --data`; `REPORTS` has each shape, and is put in
  the prompt as `{report_as}`). The facts it keeps are listed at the top of `hooks.py`.
- One worker per role. `ROLE` maps the steps to roles, and `route` asks `[settings.roles]` for the worker.
- The scout is the only role that explores. `adapters/jobs.py` makes it a copy of the default branch
  (`git archive`) under `<state>/packs/feature/repo/`, and gives each role its `--tools`,
  `--allowedTools` and `--setting-sources`. The others start outside the copy on purpose: in the working
  folder an agent may read and search without a rule. Copies of goals that are over go when the next scout starts.
- Differences between documents and code get their ids (`D1`) from the hook. "Built differently" is made a
  question by the hook, so no prompt can settle it. `ticket_problem` is the ticket rule.
- A report that is not right goes back to its job with the reason, twice; then the manager gets it.
- Documents are in the pack store's namespace `goal_docs_namespace(goal)` (`feature-g12`). A job token may
  write only there; the owner's routes are as before. `roci doc list|get --goal` reads those of the parent of the job's goal and refuses every other.
- Tickets in Jira: the Jira pack is optional, so the workflow names `jira.create` only in `hooks.py`. The
  second approval is one of three steps (`APPROVALS`), chosen by `_approval` from the issue type the scout
  reported. `texts` is a script job (`feature-files`, `adapters/files.py`, no agent) that reports the text
  of the ticket files; its `then` hook requests one `jira.create`; the wait step `jira` follows that effect;
  the script job `keys` writes the keys into the files. A ticket that is in Jira has its key in the fact
  `tickets[].jira`, and a later request leaves it out.
- Building: `turn` → `build` → `review` → `ready` → `merge` → the next ticket. `turn` holds one feature per
  repo: it links the goal to the repo's name, so the others of that repo are its peers, and the fact `turn`
  says since when it waits and whether it has its turn. The fact `build` has the ticket at hand and the step
  a retry goes to; `_next` is the one place that picks what comes next, after a merge and after a retry.
  `_failed` retries a step once, then `stuck` asks. The wait steps have a timer to themselves
  (`after = "60d -> <same step>"`): its `timer.set` calls their hook right after they are entered, so what
  happened before is not missed, and `tick` repeats that every minute.
- Change requests: `take_words` says what becomes of the owner's words, `on_words` keeps them in the fact
  `said` and leaves the step when no job runs. Every building step looks at `said` before it goes on and leads to
  `since` (`git diff` from the report's commit) → `rescan` (only when there is something new) → `replan` →
  `change-round`, once → `approve-change` → `adopt`. The fact `request` is the request at hand, `change` what the
  replanner wants. It writes drafts (`change-…`); `adopt` makes them the documents after the approval, so a
  dropped request leaves nothing to undo. `request.own` are the owner's words among `request.texts`: only they
  name links and files the scout may open. `busy` is the key of the question that waits for "finish" or "pause". `adopt` reads the state of the pull requests before it writes.
- After the last merge `on_words` creates a goal at `take-over` with the older one's facts; the script copies the documents.
- The owner's own plan and spec: the scout copies them, `given` says what they lack, `_from` picks the first step.
- A commit a scout reports is kept only when it is a hex id, and `--end-of-options` stands before what a git call
  gets from a fact or an input.
- Jira after a change: `jira_work` has the effects the step waits for. An issue belongs to the ticket's id,
  whatever its title; one that Jira was not told about yet is `behind`, and goes along with the next change.
- With a `builder` the steps are `turn` → `hand` (the script reads the ticket's file) → `mark` (only with
  `builder_reads_jira`: one `jira.update`) → `outside` (a child goal, followed by `follow`) → `merge`.
- `DevJob` (`adapters/jobs.py`) makes the worktree under `<state>/packs/feature/work/`, `ReviewJob` the diff
  (`<state>/results/<job>/change.diff`). `sweep` removes worktrees that are not needed any more; the trigger
  `worktrees` calls it every minute on the core's machine, and each dev job does before it starts. A branch
  goes with its worktree only when the remote has its commits. Never `git worktree prune` there.
- The trigger `pull-requests` (`adapters/pulls.py`) reports merged and closed pull requests from `gh`, and for the pack's own
  builder what is found there (`github.pr.changed`, folded into the fact `pr.found`). It compares with the fact, not with
  what it said before: `_deliver` writes a new fact `pr`, and the next poll says again what still holds.
- What needs the dev again: `after_pr` looks at `pr.found` on every pass and takes the ids that are not in `build.seen`. So it
  does not matter which event the pass is for, or how many came at once. `_run_builder` is the one place a dev job starts from, and holds the round limit.
- `look_after` (`always`) has what may happen at any step: a merge while the dev is back (`_over_meanwhile`), the spend limit
  (`_over_limit`, before an agent's job starts), the reminders and the question about the turn. A question of its own has a key
  with the step in the third place, so `_asked` does not take it for one of that step.
- All of it needs the fact `watched`, which `look_after` sets before a feature's first job. A feature from before has none and
  goes on as it did. Put what changes a running feature behind it, or behind a fact like it.
- The end: `end-read` (scout, `end-check.md`) → `end-check` (checker) → `end.done`, or the ask `gaps`. The feature gives its
  turn back before that. A request from there has `by = "check"`: its texts are not the owner's words.
- Tests: `tests/feature/` (hooks, prompts, allowed tools, the copy, the worktrees, the triggers),
  `tests/rehearsal/test_feature.py` (a running instance with the fake agent and a fake `gh`), and `roci test packs/feature --with packs/core`.

## The bug pack (`packs/bug`)

One investigation: the build → a diagnosis → the owner's card → a bug report. A bug list: a tester's list → one card → one
investigation per bug → one card with every bug report. Switching it on and its config:
`BUILD-WORKFLOWS.md`, section 9. Spec and what comes later: `.scratch/bug/`. It builds and runs nothing (`docs/adr/0002-*`).

- `workflows/bug-investigation.toml` has the steps, `hooks.py` decides (its facts are listed at the top). `manager = false`: a
  step that fails runs once more, then the ask `stuck` is the owner's. `_failed` is the one place that counts, per step,
  and a refused document counts for the step that wrote it.
- A hook reads no document, so the script worker `bug-files` (`adapters/files.py`, no agent) does: `locate` finds the
  commit, `check` accepts or refuses `diagnosis.md` and makes `report.md` from the template, `report` checks a changed one.
  `check()` and `fill()` are plain functions with unit tests on fixed texts.
- The shape of a diagnosis is in two places that belong together: `SHAPE` in `hooks.py` (what the analyst is told) and
  `check()` (what is accepted). The checker looks each citation up: the document in the store, the line in the commit.
- "Not verified" is added by the script, also after the owner's words changed the report, so no prompt can lose it.
- The commit is looked up once and kept in the fact `code`. `adapters/jobs.py` gives the analyst a copy of it under
  `<state>/packs/bug/repo/`, made by `roci/runner/repo_copy.py`, which the feature pack uses too.
- The Stop button under the message about a crash is an `Ask` with `holds_goal: false`; `look_after` (`always`) sees its
  answer. `look_after` also refuses a start without a source, and has the spend limit and the reminders.
- `jira.create` and `jira.comment` are named only in `hooks.py`. The wait step `publish` requests one of them and follows
  it; without the Jira pack the card offers "Keep it as a document" instead. `_request` makes the payload from the tap on
  the card (`_choice`): a comment when the form named an issue (`_target`: its key, read from a key or a link by `_key`), or
  when the owner chose one on a report that covers the bug; else a new bug report with `project`, `type`, `team` and
  `labels` of `tracker` and no assignee.
- The band is the goal input `band` (`P1` to `P4`), which a release review hands down; the form has no field for it.
  `tracker.priorities` maps it to the ticket's `priority`. A band that is not sent as a priority is the first line of the
  text (`_words`), and the card shows the text as it will be sent.
- The evidence: `evidence()` in `adapters/files.py` runs in the tasks `check` and `report`, so always right before the
  card. It takes the documents under `evidence/` (their files in the pack's store, whose folder the adapter passes to the
  script as an argument, as the feature pack does) and the files of the form, and reports `{files, unchecked, held}`. A
  file the Jira effect would refuse (no full path, a link, a folder, a quote in its name) is held back with the reason
  there, so one bad path does not break the whole request. A text is checked with `user_ids`, as the report is; a file
  with a zero byte in its first 8000 bytes counts as no text and is `unchecked`. The hook keeps it as the fact `evidence`,
  names all three on the card (`_along`) and sends `files` as `attachments`.
- A request that failed: `_not_published` keeps `result.result` of the failed effect in the fact `made`, with its kind, and
  sets the link when an issue or a comment is there already. The next request of that kind carries it
  (`{**payload, **made.result}`), which is what the Jira effects read to make nothing twice.
- A bug that is reported already: the optional line `**Covered by:**` of the diagnosis (`covered` in what `check()`
  returns). `after_check` ends an investigation that has a parent goal, with nothing created; one without a parent gets the
  card, with a note and the option to comment there. What a later release review does with a bug that got worse (a comment
  with the new numbers) is the review's own step `comment`, below.
- A bug list (`workflows/bug-list.toml`, kind `bug-list`; its hooks and facts are the last part of `hooks.py`): `split` (the
  analyst writes `list.md`) → `check-list` (the script's `parse_list`, a plain function with unit tests) → `card` → `fanout` →
  `reports` → `publish` → `summary` (the script stores `summary.md`).
- Its two cards are asks with several questions: one question per bug, whose recommended option is its tick (`list_card`,
  `reports_card`), and `_kept` reads the answers. The order is `_rank`, a table of severity words.
- `fanout` is a wait step, not a fanout step, which would leave at the first dropped child: `follow_list` creates the goals
  (`CreateGoal`, key `<goal>:list:child:<entry>`) and waits until each is done or dropped. A child has the input `list`, and
  `look_after` ends it where its card would be (`_to_its_list`). The list reads its report and diagnosis from `view.children`.
- `publish_list` requests one `jira.create` for all reports and one `jira.comment` per bug whose message links an issue. The
  facts `made`, `unmade` and `refused` keep what became of each, so a new try sends only what is missing.
- Its requests are made as those of one investigation, by the hooks `_between_*` at the end of `hooks.py`: `_between_ticket`
  (`project`, `type`, `team`, `labels`, and the child's fact `evidence.files` as `attachments`; no priority, because a list
  gives no band) and `_between_note` (the comment, with the same files). `tests/bug/test_between.py` compares the comment with
  the one `_request` makes for the same bug. `reports_card` names the files with `_along`, and does not tick a report whose
  diagnosis names an open bug report that covers the bug (`_between_covers`). A failed upload leaves the issue or the comment
  there: `_between_left` keeps the files of `not_attached` as `made[n].left`, and the summary names them. There is no new try
  for them.
- The same chat twice: a list sets its chat as a link, `list_peers` names it while the list is split, and `_read_before` takes
  the fact `read` of the newest earlier list that has one.
- For `split` there is no code to read: without a `commit`, `AnalystJob` gives the analyst an empty folder and the prompt of the
  worker's key `kickoff_split` (`kickoff_<task>`). The file of the form is the one path it may read. A path in a tester's text
  never becomes the input `attachments` of an investigation.
- Tests: `tests/bug/`, `tests/rehearsal/test_bug.py` (a running instance with a stand-in agent, once for one bug and once for a
  list), and `roci test packs/bug --with packs/core`.

The investigator and the fixer of a home (the part of `hooks.py` with that name; every name in it starts with `inv_`, and its
facts are listed at its top). Without `[pack.bug.investigator]` and `[pack.bug.fixer]` none of it runs.

- `look_after` has the one way in: `inv_first` moves an investigation from `card` to `reproduce` when there is an investigator,
  the verdict is `fix` or `cannot-reproduce` and no fact `result` is there yet. So the steps before it need no second path.
- `reproduce` is a wait step (`inv_follow`): it creates the goal of the home's kind with `CreateGoal` (key
  `<goal>:investigator:<n>`) and follows it by its state. `inv_state` says where that stands, from the fact `repro` and the child.
- "Try again" after the child was parked opens it again (`SetGoalState`, `n` stays) when `inv_resumes` says that it can go on;
  else it is dropped and a new one is created, as after a dropped one. Then `repro.new` says why, and `inv_new` puts that in the
  progress and on the card. A child at `end.parked` of a workflow with `manager = false` cannot go on: the core would drop it.
- A hook reads no document and no job of another goal, so the step `result` is a job of `bug-files` (task `result`): it asks the
  API for the child (`GET /v1/goals/<id>`), takes its document `result.json` or the data of its last job, checks it
  (`result_shape`), stores it as the investigation's own `result.json` and makes `report.md` again (`result_words`).
  `result_shape` and `good_release` are plain functions with unit tests.
- A result that does not fit: `inv_after_result` goes back to `reproduce` and parks the goal there (`SetGoalState`). `end.parked`
  would not do: with `manager = false` a resumed goal leaves it for `end.dropped`.
- The good release is chosen by the script in the task `check`, which has the repo: the input `good` (what the owner named, the
  tag pattern) is there only with an investigator, and so is the line `**Good release:**` in what the analyst is told.
- At most `investigators` at once: an investigation at `reproduce` holds the link `investigator`, `peers = "inv_peers"` makes
  them peers, and `inv_waits` counts those whose goal is at work and those with a lower number that wait. It also reads the fact
  `diagnosed` of the release review.
- The band without "new": a release review hands down `band_not_new` beside `band`, and `_band` takes it once the control run
  failed.
- "Fix it" is the wait step `hand-on` (`inv_hand_on`): one `CreateGoal` of the fixer's kind, then `end.done`.
- A stand-in kind for tests is the pack `tests/fixtures/pack_investigator`: a script worker that reports what its goal's input
  `says` holds. Scenario tests load it with `"packs": ["../tests/fixtures/pack_investigator"]`.

The reviewer of a bug report (the part of `hooks.py` with that name; every name in it starts with `reviewer_`, and its fact
`reviewed` is described at its top). Without `reviewer = true` in `[pack.bug]` none of it runs.

- `look_after` has the one way in, as for the investigator: `reviewer_first` moves an investigation from `card` to the job
  step `review` when the key is set, there is no fact `reviewed` and no card of this goal was ever asked (a question whose
  key starts `<goal>:card:ask:`). It comes after `inv_first`, so the review follows the investigator's result, and before
  `_to_its_list`, so an investigation of a bug list is reviewed before it ends. The card's visit number goes up by one for
  each of the two that ran: with both, the first card is `<goal>:card:ask:3`.
- The step's worker is `@route`: `route` returns the role `reviewer` at the step `review` (`reviewer_route`), else the
  analyst. `reviewer_inputs` gives it the names the analyst's adapter reads (`docs`, `repo_path`, `commit`, `attachments`,
  `source_tools = []`), so `ReviewerJob` in `adapters/jobs.py` is `AnalystJob` with one difference: `Bash(roci doc:*)` becomes
  `roci doc list` and `roci doc get`, so it can store no document.
- `reviewer_after` (`then`) reads `findings` from the data of the job, a list of texts, and always goes to `card`
  (`reviewer_card`): a job that did not report, or data that is not such a list, becomes `reviewed = {why}`. Nothing is
  tried again, and `_failed` is not used. `reviewer_card` sets only the facts `reviewed` and `card`.
- `reviewer_lines(found, report)` makes the card's part, called from `_card` and, for a bug list, from `reports_card` with
  the child's fact. `reviewed.of` is a short hash of the report that was read (`reviewer_mark`); a card whose report has
  another one says "before the report was changed". At most `REVIEWER_MOST` findings are kept, and `more` counts the rest.
- The spend limit: `reviewer_limit` uses the arithmetic of `_over_limit` and leads to the card with a reason, not to the
  ask `spend`. `review` is not in `AGENT`.

A release review (`workflows/release-review.toml`, the hooks `review_*` in `hooks.py`): `locate` → `fetch` → `judge` →
`write` → `comment` (only for a bug that got worse) → `card` → `fanout`. Its facts are listed at the top of that part of `hooks.py`.

- The spec's step `rank` is no job: `review_rank(numbers, marks, config, earlier)` is plain code, called from the `then` hook of
  `judge` (or of `fetch`, when the numbers leave nothing to judge). It returns `{ranked, dropped, before}`, and the order of its
  input does not matter. `DROP_RULES`, `BAND_FROM` and `LIFTS` are the criteria; `_dropped_by` applies the rules in their order.
- The numbers come as data of the job `fetch` (`roci result --data`), whoever reports them: `review_numbers` checks the fixed
  shape and refuses with the place (`bugs[2].users: ...`). A script that queries a crash source can take the analyst's place at
  that step and report the same shape. `review_marks` does the same for what `judge` reports. A refusal counts as a failed step.
- The analyst is asked only about the crashes the numbers leave (`_review_left`), and may name no other.
- A merged bug has the numbers of its part with the most users (`_one_bug`), and is new only when every part is, so merging can
  lower a band and never lift one. Its parts are named largest first.
- The card is an ask with several questions, one per ranked bug (`review_questions`, ids `b1`, `b2`, ... in the order of the rank).
  The tick is the recommended option, so "Accept all recommended" is the one tap. Bugs that were dropped, or that an earlier
  review had, are in the text only.
- `fanout` is a wait step, not the engine's fanout: that one leaves as soon as one child is dropped, and a dropped investigation
  is an ordinary end here. `review_fanout` creates the children with `CreateGoal` (key `<goal>:investigate:b<n>`), at most
  `analysts` whose diagnosis is not there yet, and ends when all are done or dropped. A child wakes its parent only when its
  state changes, so a new diagnosis is seen at the next tick, within a minute.
- A child is a goal of the kind `bug-investigation` that starts at `diagnose` with the fact `code`, so no child looks the build
  up or asks for it. Besides the inputs of the form it has `band` ("P2"), `review` (the review's goal) and `crashes` (the crash
  source's ids of its bug), and it carries the link `review` of its release, so a later review has it among its peers.
- The fact `diagnosed` of the review is true once every kept bug has its diagnosis or is over. The step that starts an
  investigator reads it (`inv_waits`): none runs before.
- The analyst's worker is the same one. Its prompt is about one bug, so the two tasks of a review bring their own as the input
  `kickoff` (`REVIEW_KICKOFF`), which `adapters/jobs.py` renders in its place. With `branch_commit` in its inputs a job gets two
  copies, `<state>/packs/bug/repo/<namespace>/release` (where it starts) and `.../branch`.
- A later review: `review_look_after` sets the link `review` (`bug-review:<repo>:<release>`), and `peers = "review_peers"` makes
  the reviews of one release peers. `_review_earlier` reads the fact `seen` (`{crash id: {band, users}}`) of the others, which
  have it once they are ranked; a bug with a band that is not better than before goes to `before`.
- A bug that got worse: `_between_rank` wraps `review_rank`. `_between_reports` reads, from the peers that are investigations,
  the fact `bug` of each crash in their input `crashes` (the newest goal wins). A ranked bug that had a band before (`was`) and
  has such a report moves from `ranked` to `worse`, with `report` `{key, url, goal}`, and the ticks are counted again without it
  (`_between_tick`). The analyst's mark `covered` on a crash that has such a report is set aside before the rank. `review_text`
  lists `worse` (`_between_text`), and `seen` has those bugs too. After `write`, `_between_waits` sends the review to the wait
  step `comment` when there is one and `jira.comment` is loaded: `between_comment` requests one effect per bug (key
  `<goal>:comment:worse:<n>:<visit>`), waits until each is sent, declined or failed, adds what became of each to the fact `card`,
  keeps the posted ones as the fact `commented`, and goes on to `card` or to the end. An investigation that an older core started
  has no `crashes` and no link, so its bug is asked about as before. A review ranked by an older core has no `worse`: read it
  with `.get`.
- `review.md` is written by the script (`bug-files`, task `review`), from the text the hook made: a hook writes no document.

The export as the crash source, and daily reviews (`source = "bigquery"`, `schedule = true`; the hooks `export_*` at the end of
`hooks.py`, and `adapters/export.py`):

- `adapters/export.py` queries the export through the vendor's command line (`command` makes the argv, `query` reads the rows).
  It imports nothing of roci and runs on Python 3.9, because the script `files.py` loads it by its path for the tasks `numbers`
  and `count`: there is no new worker. Its SQL is in four constants; the release, the days and the ids are parameters
  (`--parameter`), and a table's name is checked at load (`EXPORT_NAME`) because it goes between backticks. Its docstring says
  what `users`, `crash_free`, `new`, `startup` and `rising` mean there. `numbers(inputs, ask)` and `count(inputs, ask)` take the
  function that asks, so a test gives rows and no command line runs.
- `route` gives the step `fetch` to `bug-files` when the export is the source (`export_worker`), and `export_fetch_inputs` gives
  it the tables. What it reports goes through `review_numbers` like the analyst's. `judge` is the analyst's as before.
- The step `count` (only with the export, and only when `judge` merged crashes): the fact `marks` keeps the judgement,
  `export_count_inputs` names the groups, and `export_after_count` refuses a number below the largest part or above the sum
  (`_export_counted`), which counts as a failed step. `review_rank` takes the optional `users` of a merged entry: `_one_bug` then
  has `exact`, and `_met` and `_review_line` say so. A review from before, or one without a count, has no `exact` and reads as it did.
- Daily reviews are a trigger and a row, no hook. `Releases` (`[[trigger]] releases`, once an hour, on the core's machine) keeps
  `{repo: {release: first seen}}` as its cursor and takes nothing out of it; what is there at the first look of a repo has no time
  and starts nothing. It says `bug.release.day` with the key `bug:release:<repo>:<release>:<day>` on the days 1 to 7, a day being
  24 hours from the first sight. `[[on_event]] release-day` starts a `release-review` for it, with a subject per day, so an open
  review blocks none. `_export_check` (from `check_config`) stops a load with `schedule = true` and no export.
- The byte limit of a query (`max_bytes_billed`, a whole number of bytes, 0 for none; `_export_check` refuses anything else).
  `command` and `query` take it as their last argument and send it as `--maximum_bytes_billed`, a flag of `bq query`; left out,
  it is `MAX_BYTES`, the default of the key, so no caller sends a query without one by forgetting it. It reaches the three
  places that query in two ways: `export_fetch_inputs` and `export_count_inputs` give it to the job as the input
  `max_bytes_billed` (a job that an older core made has none and gets `MAX_BYTES`), and `Releases` reads it from
  `ctx.pack_config`. A query the vendor refuses for it raises `OverLimit` (`OVER` finds the vendor's words, `NEEDS` what the
  query would have needed, when it is said). Nothing in the script catches it, so no later query of the job runs. `files.py`
  reports its `data`, `{"over_limit": {key, limit, needs}}`, with `roci result --failed --data -`, and `export_over_limit`
  reads that: `_review_failed(..., final=True)` sends the review to `stuck` at the first failure, because once more would be
  refused again. For the trigger it is a failed poll like any other; the next poll sends the same query with the same limit.
- Tests: `tests/bug/test_export.py` (the script with the command line faked, the flow, the config, the trigger with
  `TriggerRunner` and `OnEvent`), and `tests/rehearsal/test_bug_export.py` (a running instance with `fake_bq.py` as `bq`,
  which refuses a query under the `needs` of its answers file).

## The board (T6: `roci.board`)

- `roci.board.handle(api, request)` is the hook the API calls for every `GET` outside `/v1/`. It
  serves `/` (= `/index.html`), `/app.js` and `/style.css` from `roci/board/static/` and returns
  None for anything else (404). `index.html` gets the `[owner] actor` in `<meta name="roci-owner">`
  so the Decisions view can leave out the owner's own answers.
- Plain JavaScript, no library, no request to another host, every URL relative (works behind a
  `tailscale serve` path prefix; a path without a trailing slash is redirected to one). Data only
  from § 15 routes; writes post with `via: "board"`.
- Views are hash routes: `#now`, `#goal-<id>`, `#history` (finished goals: 7 days, 30 days or all
  time, done or dropped, search; reads `v1/goals?state=done,dropped[&since=]`), `#workflows`, `#workflow-<name>`, `#decisions`,
  `#events`, `#workers`. `document.body.dataset.view` names the rendered view (`now`, `goal:<id>`,
  `workflow:<name>`, …; `loading` is empty when done); cards carry `data-*` ids (`data-job`,
  `data-question`, `data-effect`, `data-goal-card`, `data-workflow`, `data-flow`, `data-step`,
  `data-edge` + `data-labels`, `data-fx` + `data-fx-when`, `data-move`, `data-harness`,
  `data-worker` + `data-agent`, …).
- Layout (2026-11-22 redesign): one navy frame (`--chrome`, also the `theme-color` and the
  manifest colors, so an installed window's title bar matches). Under 900 px: top bar, bottom
  tabs, the page scrolls. From 900 px: side bar, `#view` scrolls. From 1180 px: `.split` shows the
  list (`.pane-list`) beside the detail (`.pane-detail`), each scrolling. Status is a pill with a
  color and a word (`.st.st-<needs|run|ok|bad|warn|mgr|wait|off>`); orange only means "needs you".
- The Workflows page reads `/v1/workflows` (`workflows`, `packs`, `effects`) and nothing else: the
  main path is the shortest way to `end.done` (the API sorts `on` keys, so file order is gone),
  a step's effects are its `enter` list, its own `effect`, and `fires`; `moves` adds the exits
  only a hook takes. Workers are grouped by `harness`, else `cap_group`, else the name without
  its agent suffix; no worker, agent or workflow name is in the page's code.
- The start form: an intake row of `/v1/workflows` carries `fields` only when the pack's entry has
  some (`Api._intake_row`; `required` and `watch` are filled in, `options_from` is resolved to
  `options` with `packs.option_names`, names only, so nothing else of a pack's config leaves the
  core). `fieldsForm` in `app.js` draws it (`data-quick-form="fields"`, `data-form-field`,
  `data-field-error`, `data-field-hint`), checks it and posts to `v1/goals`: every field in `inputs`,
  the filled `watch` ones in `links` too. The route itself does not know the fields. A kind whose
  entry has fields gets this form also when the kind is `ticket`. The keys: `BUILD-WORKFLOWS.md`.
- The Workers page is the crew: one card per harness (`data-harness`, state in `data-crew`:
  `work`, `queue`, `out`, `free`, `off`), in sections by the worker file's `team` (else the pack's
  title). A card reads `title`, `role` and `icon` from the first worker of the harness that has
  them and falls back to the harness name and its initials. The `icon` letters sit in a tile
  (`.face`); `data-tint` is `1` to `3` by the named team's place in the alphabet and `0` (gray) for
  a worker with no `team`, so color means the team and nothing else. Jobs count for a worker by its name
  or one of its `aliases`, and for one of its agents by the job's `agent` (else the agent an older
  worker name ends with, else the worker's first agent). An agent counts as logged out only when `health.paused` names it on
  every runner machine. The model in a card's Details comes from `--model x` or `model=x` in
  that agent's `args`. Triggers and machines are rows under "Behind the scenes".
- Dark is the owner's main mode: check dark first. Its tokens keep a card off the page (`--surface`
  on `--bg`), small labels at 5.5:1 or more (`--ink-3`), and filled buttons on `--btn` (links stay
  `--accent`); a picked filter tab sits on `--raise`.
- The goal page's Session block (H26: the owner types to a session in Herdr, not through Roci)
  says where the session is: Herdr space, terminal name, machine, agent, and `live` (active job,
  open session), `open` (job finished, terminal still there) or `gone` (`session.closed`), in
  `data-session-state`. A finished job whose terminal is gone, or that ran headless, is `gone` too. A
  tmux or headless session is described as such, not as a place in Herdr. The board never posts
  `v1/jobs/<id>/message`.
- "Open session" follows `terminal` of the goal detail (`roci/terminal.py`; `{how, text, command, job,
  session, machine, opens, why_not}`): `attach` (a tmux session), `resume` (an ended conversation, by
  its id, in its folder; also on a done goal), `place` (Herdr: `POST /v1/goals/{id}/open` as before)
  or `none` (the reason stands in place of the button). `opens`: `POST /v1/goals/{id}/terminal` opens a
  Terminal window. That needs `[board] open_terminal = true`, macOS, a session on the core's machine
  and a caller on that machine (loopback address, no proxy, no other site's page). Else the board shows
  the command to copy, with `why_not`. Opening stores no event. The runner does not know of a resumed
  window: words sent to an unfinished goal meanwhile still start a session of Roci's own.
- Live: the page reads `v1/stream` with `fetch` (SSE parsed by hand, resumes with `?after=<seq>`)
  and re-renders the current view, throttled to 500 ms after the last render finished, with a
  trailing render; a live re-render never cancels one in flight, it queues one more (an owner
  action or a reconnect renders at once; `body[data-renders]` counts renders that replaced the
  view); a re-render keeps typed text (`data-keep`). Event lists page newest first
  (`order=desc&before=<seq>`): goal timeline 2000, decisions and lost jobs 500, Events view 300.
  Now's "Done today" asks `v1/goals?…&since=<local midnight>`; Decisions covers the last 30 days
  (`since=` on finished goals and answered questions). Workers reads trigger health from
  `v1/health` `cursors[]` (an older core without it, which also predates `order`, falls back to
  `trigger:*` events among the last 1000, read with `after=last_seq-1000`). `v1/health` every
  4 s (3.5 s timeout) catches a dead path; `#conn[data-state]` is `live` or `offline`, and it
  reconnects by itself every 2 s.
- Tests: `tests/board/`. `test_browser.py` drives a headless Chrome over the DevTools pipe
  (`tests/board/_cdp.py`, no websocket, no package); it skips when no Chrome is installed or
  `ROCI_SKIP_BROWSER` is set, and `test_views_data.py` then still checks the data each view reads.

## Agents and message routing (T7: `roci.agents`)

- `create_service(daemon)` (in `roci.agents`) gives the daemon an `AgentService` with two threads:
  the router (each new `you.said` by § 12, answered target checks and proposals, and every 60 s
  the manager calls nothing else makes) and the turn thread (front door turns first, then every
  `pending` `AgentTurn` command: `manager`, `triage`, `brief`). `run_once(now)` does all of it in
  one thread, for tests. kv: `agents:said` (cursor; a first start begins at the newest event),
  `agents:fd:<seq>` (a queued front door turn, picked up again after a restart; written in the
  same transaction that moves `agents:said` past its message, so a restart never runs a
  second turn for one message; removed when the turn is done, and a turn taken from the router's
  queue runs only while it is still there, so the queue and kv together give one turn),
  `agents:confirm:<Q>` (what a target check or proposal does on its tap), `agents:turns` (the
  times of the last hour's turns).
- `turn.TurnRunner.run(agent, system, prompt, schema, ref=…)` — one `claude -p` call through
  `HeadlessBackend.run` (prompt on stdin, `--model`, `--effort`, `--max-turns`, `--max-budget-usd`,
  `--json-schema`, `--permission-mode dontAsk`, `--tools Read,Grep,Glob`, reads allowed under
  `<state>/results/` only, a deny list). One retry on failure, none after a timeout or a budget or
  max-turns stop. Every attempt appends `agent.turn
  {agent, model, ref, cost_usd, latency_ms, attempt, error?}` (key `<ref>:turn:<n>`; a rerun of
  the same ref continues `n`). The hourly limit counts turns, not attempts (a turn counts once,
  at its first attempt) and is checked before each attempt; a refused turn, or a retry it stops,
  returns `TurnResult.limited` with the reason in `error` and appends
  `agent.turn{skipped: true, error: "rate limit: …"}` once per ref (key `<ref>:limited`). The
  front door then replies "Limited (<reason>) …" (key `said:<n>:limited:reply`). `[agents]` keys: `model`, `effort`, `max_usd_per_turn`,
  `turns_per_hour`, plus optional `timeout_s` (300), `max_turns` (30), `claude_bin`, `tools`, `allowed_tools`,
  `deny_extra`, `cwd` (default the state dir), `setting_sources`, `stall_hours` (24; 0 = off).
- `turn.build_prompt(context, owner_words)`: the owner's words in `<owner>`, the rest as JSON in
  `<context>` with `<` escaped; `turn.data(label, text)` marks each outside value
  `{"untrusted_data": label, "text": …}`. The system prompt is `prompts/<agent>.md` with `{owner}`
  filled (`[owner] name`), then each loaded pack's own `prompts/<agent>.md` (file names
  `frontdoor`, `manager`, `triage`, `brief`), then the shared data rules.
- `check.check(agent, out, State)` (pure) — § 13: the allowed list per agent, at most 10 front
  door actions, every id checked against state, text scrubbed and cut. Anything else becomes
  `{"type": "note", "text": <why>}`.
- `intake.decide(body, Facts)` (pure) / `intake.gather(store, registry, said)` — § 12. `reply_to`
  may be an id or a `tg_sent` row (`tg:<id>` or the bare row id; its `ref` column is used). A
  reply to a live job's message queues `SendInput` (text `<owner name> (via Roci): <his words>`,
  sender `[owner] actor`) with no agent; a reply to a `failed`/`lost` job of an active goal is
  not retried (only the workflow or the manager starts a new attempt) and goes to the front door
  with `replied_to{job, job_state, result}`; so does a reply to a `ready` job of a worker with
  `live = false` (not a target, `replied_to.not_a_target` = why; when the agent sends no reply,
  "Nothing was sent: <why>." goes back anyway); a finished job gets a reply "Nothing was sent: …".
  `check.live_job(job, goals, live_workers)` is the one target test (`check_one`, front door
  context, confirm and withdraw all use it).
  A reply to a goal whose step waits for `you.said` is left to the workflow. `/commands` from
  Telegram are T5's (never stored as `you.said`); from the CLI or the board,
  `intake.run_command` gives `CommandResult{events, reply, show}`: `/pause`, `/resume`, `/stop
  G-n` append their events, `/now` and `/goals` render with `cli.text`, `/help` and an unknown
  command (on any channel) reply with the help text. Replies go out as `telegram.send`.
- Front door (`frontdoor.py`): `new_goal` → `CreateGoal` (words = his message; T5 shows the
  "Started" message); `send_to_job` → a question "Send to <terminal title>?" (tags `approval`,
  `route`, options `send` / `skip`, no job, so the job is not held, and `holds_goal: false`, so
  the goal is not `waiting_you`) and `SendInput` only after `send`, to a job still a target; a
  check still open when its job stops being a target is closed with `question.withdrawn{reason}`
  (key `<Q>:withdrawn`; not an answer); `answer_question` → `question.answered` as the owner; `reply` and
  refusals → `telegram.send` with payload `{kind: "reply", text, reply_to: <you.said seq>}`.
- Manager (`manager.py`): context = goal (title, inputs, links and facts each wrapped by
  `data()`), workflow (steps, `manager_may`), jobs, open questions
  and the last 5 answered `manager` questions (with his answer), failed effects, recent events, `turn.why`. Actions → `RetryJob`, `SendInput` of the worker's
  resume text (sender `agent:manager`), `AnswerQuestion{by: agent:manager, source}`, `Ask`
  (tag `manager`), `Advance`, `SetGoalState parked`. Each turn appends `manager.decided{reason,
  actions, turn}` (key `<turn key>:decided`) before its commands. A goal no longer active →
  command `skipped`; a paused goal or the hourly limit → stays `pending`. `manager.triggers`
  adds `AgentTurn`s for an effect that failed for good (not one an `effect` step asked for, whose
  `on.failed` decides; key `<E>:manager:agent`) and for an `open` goal with no goal or job update
  for `stall_hours` (not when its live jobs all wait on a worker that is not live; key
  `<G>:stall:agent:<last update>`), and for his answer to a `manager` question on an active goal
  (key `<Q>:answered:agent`), so the manager acts on it.
- Triage (`triage.py`): `AgentTurn{agent: triage, goal}`; subjects from the goal's inputs
  (`subjects[]`, or `permalink|url|ticket` + `text_excerpt|text`). `silence` → goal `done`;
  `draft_reply` → `slack.reply` effect, policy `tap`; `propose_goal` → question Start / Skip, and
  the goal only after `start` (`CreateGoal` key `<Q>:start`, `by: "you"` in `goal.created`). Brief (`brief.py`): `run()` returns `(text, TurnResult)`; an
  `AgentTurn{agent: brief}` sends the text with `telegram.send`, stays `pending` at the hourly
  limit and is marked `failed` when the turn failed.
- Tests: `tests/agents/` with `FakeClaude` (`_util.py`) in place of the headless backend; a test
  that starts the daemon's own service sets `[agents] claude_bin` to a missing program.

## Dev pack workers, workflows and hooks (T9: `packs/dev/` except T8's adapter files)

Private pack (the owner's own repo and team names live there, never in core). Every worker has `live = false` (D12).

- `pack.toml`: intake `ticket`, `bug`, `feature` (`ticket-auto` is reached only through a
  feature break-down, whose ticket contracts carry the `## Touches` allowed paths); `answerer = "mc-clarify"`;
  `space = {feature = "per_goal", default = "shared"}`. Its `[[effect]]` rows point at
  `adapters.pending.Pending` (describes, never sends) until T10 wires T8's classes from
  `adapters/REGISTRY.md`.
- Workflows: `build-ticket` (build → review wait on the PR with `try_auto_merge` → cleanup →
  done; a closed PR → `cleanup_dropped` → dropped), `build-ticket-auto` (the same with
  `auto_merge = true` on the build job: templates have no optional value, so the flag cannot
  come from the goal's inputs), `bug` (mc investigate → `check` gate → `linear.create` tap →
  fanout), `feature` (discover → spec → ask Approve / Change → breakdown → `check` → one
  `linear.create` tap → fanout in dependency order), `watch-outside` (kind `outside`, not in
  intake: triage job → silence | `slack.reply` tap | ask Start / Skip → `CreateGoal`).
- The build job's inputs are `{ticket, given = <the goal's inputs>}`; adapters read `mc`,
  `base`, `repo` from `given`.
- Hooks (`hooks.py`, pure): `route` (explicit `worker` / `repo` input, then team from inputs or
  `facts.ticket.team`, then the ticket prefix table, then the owner's answer to the manager's
  goal-level "which repo?" ask; None otherwise, so the engine calls the manager), `ticket_items` (fanout from the newest result `next`, Linear ids from a live
  `linear.create` result `{created: [{ref, ticket}]}`), `tickets_gate`, `triage_route`,
  `start_proposed`, `try_auto_merge` and `merge_guard` (one `merge_check`: auto_merge, not a
  publishing worker, checks green, mergeable, changed paths in `allowed_paths`, no needs-you
  point except `device` ones: deny by default, so an unknown, misspelled or missing tag refuses,
  and north's `parse_handoff` also turns a tag outside risk / product / approval / device into an
  approval point; unknowns wait, and so does a `files_complete: false` in the facts
  unless this event carries a fresh `files` list (the fold merges PR facts key by key, so an older
  list can sit beside it); a draft PR that passes every guard gets one
  `github.pr.ready` first, policy auto (§ 10 runs it on the same rule as the merge); one
  refusal sends a `telegram.send` problem once and stops the auto-merge for that visit).
  `start_proposed` passes only `ticket`, `mc`, `repo` from the triage proposal, never its free text.
- Adapters: `adapters.north.NorthAdapter` (run folder → progress, questions from the ask JSON of
  the current wait, keyed by that wait's `since` so a rewritten ask stays one question, and from
  OPEN clarify blocks, `job.waiting` / `job.resumed`, delivery or abort
  result from `state.yaml` + `reports/handoff.md`; worker keys `run_dir`, `archive_dir`,
  `done_key`, `done_values`, `abort_values`, `cleaned_values`, `ask_files`, `github_repo`) and
  `adapters.mc.McAdapter` (kickoff per `<lane>.<phase>` from the worker's `[kickoffs]` plus its
  `roci_mode` text; task folder `tasks/<goal mc or slug-g<n>>` → progress, asks, the result card
  or a finished state as the result, ticket contracts written since the job was created as `next` items that are also
  `linear.create` tickets; `observe = false` for mc-clarify). Results use the key
  `<job>:result:<attempt>`, the same key as `roci result`, so whichever comes first wins. In the
  ticket lanes (`bug`, `feature.breakdown`) the kickoff tells the session not to run `roci result`:
  that result has no `next` and would close the job, so the fold would reject the observer's
  result that lists the tickets.
  An ask of kind `problem` (a blocker) is tagged `problem` + `approval`, so it goes straight to
  the owner. Adapter files are imported by path, so they load `_common.py` by path (no relative import).
- Merged unlocks and stacks (go-live round): `build-ticket(-auto)` start at `gate` (wait, `do =
  blockers_gate`, `peers = blocker_links`): blockers = Linear `facts.ticket.blocked_by` + the
  hand-over's `inputs.blocked_by`; a blocker some ticket goal links counts as merged only when that
  goal's PR facts say merged (the newest non-dropped goal for that ticket decides), one off the
  board by Linear (`merged`, else state type completed); canceled waits with one message; a real
  ticket id never starts without Linear facts (after `LINEAR_WAIT_S`, 10 min, one message). The
  gate records its stack decision as `facts.stack_parent = {goal, n}` (its own route and worker
  flag; `n` counts changes, one `SetFact` per evaluation). `build.more_inputs = stack_inputs` gives a stacked start `base`,
  `parent_ticket`, `parent_pr`, `tip`, `parent_goal`, `stack_note`. `review.do = review_watch`:
  auto-merge (own events only), `follow_stack` (effect `github.stack.restack`, keyed per parent
  head sha, `main` after the parent merged, only while the parent's and the child's sessions are
  at rest (`idle`/`done` or no live session; `working`, `starting`, `blocked`, `error` are busy);
  conflict or retries spent (4 attempts) → `SendInput` with `only_at`; a non-retryable failure, a
  failed script, a closed parent, or a session that closed before it got the ask → one stop message) and
  `stack_ready` (one message from the stack's top; it waits only for a watcher whose
  `stack_parent` is this goal; a cut walk says "stack truncated"). `merge_check` waits while `base_branch` is
  unknown and refuses one that is not `main`/`master`; `ticket-auto` children never get `stacked`. Kind `tickets` (workflow `handover`) is one
  hand-over of several ids; feature / bug fanouts use `start_all`.
- Claude or Codex (round 2): workers `<harness>-<ai>` (`hooks.HARNESS_AIS`, first AI = the repo
  default; the default worker aliases the bare harness name; both share `cap_group = <harness>`).
  `route_parts(view) -> (harness, ai, worker)`: harness from `worker` / `repo` / team / prefix / the
  manager's answer, AI from `inputs.ai` (`ai_word`: claude/codex and synonyms), else an exact worker
  name, else the default; an AI the harness lacks → worker None and `gate` says so once
  (`ai_unsupported`). Hand-overs and break-downs pass `ai` to their children. `gate.do` runs
  `start_checks` before it advances to `build`: that unsupported AI, then a worker `local_skill`
  (data-north: `facts.needs_skill = {path, worker, n}`; the pack trigger `adapters.skills.LocalSkillTrigger`
  answers `goal.fact local_skill {path, ok}` every 60 s; missing → one message with
  `local_skill_fix`; a goal placed on another machine is not checked). An `ai` that is not a known
  AI word holds the gate with one message too. The gate also reacts to `goal.fact` and `goal.inputs`.
- Auto-merge chain report: `ticket_items` gives every `ticket-auto` child `inputs.chain` (the batch's
  auto tickets), which `blocker_links` adds to the peers. `review_watch` → `chain_report`: when every
  chain ticket's PR merged, one `telegram.send` keyed `<parent>:chain-report:finished` (per ticket:
  state, PR, merged or not; then `[device]` needs-you points and `try_it` lines). A refused merge in a
  chain sends the chain stop report as its refusal message and records `facts.merge_refused`; a
  dropped chain child (or one whose PR closed unmerged) sends it too, from any sibling at `gate` or
  `review`. Chain reports are keyed on the parent goal (`<parent>:chain-report:stopped:<ticket>` /
  `:finished`). `merge_check` refuses `allowed_paths` that are not a list of strings.
  `NorthAdapter` adds `try_it` (the handoff's "How to try it" lines) to a delivery result.
- Restack idle stop: `restack_idle` (in `follow_stack`) watches the newest restack ask Roci typed
  (`facts.restack_idle = {input, head, rest_since, n}`); the run at rest `REBASE_IDLE_S` (15 min) with
  no new PR head and no open question of its own → one "Stack stopped … did not push the restack".
  With no head known when the ask was typed there is no baseline: a head seen later counts as the
  push, and it never stops.
- Tests: `python3 core/bin/roci test packs/dev` (simulator JSON) and
  `python3 -m unittest discover -s packs/dev/tests` (hooks, adapters on sanitized sample folders
  in `tests/fixtures/`, pack checks).

## Integration and ops (T10)

- `roci doctor` lives in `cli/doctor.py`: `run_doctor(cfg, live=, client=, run=, secret=, getme=)`
  returns a `Report` (one line per check); every outside call is injectable (`run(argv)` for the
  read-only `hc exec` / `tailscale serve status` calls). `board_route(text, port)` parses
  `tailscale serve status`. Triggers are checked from `/v1/health` `cursors[]`.
- Backups: `runtime/backup.py` (`BackupService`, in `daemon.SERVICE_MODULES`): once per local day
  `Store.vacuum_into(<state>/backups/roci-<date>.db)`, newest 14 kept. `roci backup` writes the
  day's file now (or `--to <path>`).
- `notify`: core pack intake kind (workflow `notify`: one `telegram.send` of `inputs.text`, then
  `end.done`); `roci notify "<text>" [--file path]`. A workflow (or an intake row) with
  `announce = false` gets no Telegram Started/Result message (`TelegramService._announced`).
  A notify that cannot go out ends by itself: `on.failed = "end.dropped"` (the reason carries the
  effect's error), `manager = false`, and payload `max_age = "1h"` (`telegram.send` fails an
  out-of-date send without retries).

## Announce, `manager = false`, smoke (2026-11-22 round 2)

- Workflow key `announce` (`Workflow.announce`; `roci.engine.announce`, pure): missing = the
  default "Started G-n: <title>"; `false` = no Started/Result; a text with `{goal.*}` / `{facts.*}`
  templates (others are a load error) rendered from the goal row, a missing value reading
  "(unknown)". Telegram's `started` message becomes "G-n: <title>" + the text (Stop kept;
  "Stopped/Done G-n" once final). The API adds `announce` (rendered) to goal rows of `/v1/now`,
  `/v1/goals`, `/v1/goals/<id>`; `/v1/workflows` rows carry `announce` and `manager`. The board
  shows it on the waiting goal card (in place of "waits on …") and on the goal page.
- Workflow key `manager = false` (`Workflow.manager`): the loader rejects transitions to
  `manager`, a `manager` step and `manager_may`; `evaluate.goto("manager")` (a reopen at
  `end.parked`, no worker, an answer with no transition) becomes `end.dropped` with
  "…; this workflow has no manager". So no manager turn, and no question to the owner, ever.
- An effect step with `on.declined = "end.parked"` can opt into `resume_on_decline = true`.
  Resuming a goal parked by that step's declined tap requests a fresh tap with the saved payload,
  provided the step has never attempted a send. The earlier decline stays in the event history.
- Effect steps: a `failed` effect's Advance reason is `effect E-n failed: <error>` (the scrubbed
  error, 200 chars).
- `telegram.send` payload `max_age` (`"90s"|"5m"|"1h"|"1d"`): a send tried later than that after
  the effect's `created` raises `EffectError(retryable=False)` ("out of date …").
- Core pack `smoke` workflow (kinds `smoke` = per_goal space, `smoke-shared` = `roci-core`; not
  intake) + worker `smoke` (hc, host none, `adapters.smoke.Smoke` so no first message): one shell
  that sleeps 15 s and runs `roci result --ok`, then a cleanup job that closes its terminal.
- `bin/start.sh` labels both system terminals `herdr.space=roci herdr.tab=<name>` and runs
  `bin/name_space.py <config> roci Roci` in the background (`HcBackend.group`; retries for 20 s
  while the space is missing, stops at once when the window is unreachable).
- `tests/test_generic.py` fails on install-specific words anywhere under `core/` (word list built
  from parts). `tests/e2e/` runs the daemon, API, runner (fake backend over HTTP), the dev pack
  (a temp copy with its triggers removed and two workers live on `fake`) and the ConsoleBot. With no
  `packs/dev` beside the core it runs `tests/rehearsal/pack` the same way: its workflow
  `rehearsal-ticket` with the workers `builder` and `answerer`, which are `live = false` in the pack.
- `tests/leakcheck.py` lists every skipped test. CI passes `--no-skips`, so there a skip fails the
  run; without the flag a machine with no tmux or Chrome still passes.
- `tests/rehearsal/` starts a rehearsal instance (`CONTEXT.md`): the real `bin/start.sh` and
  `bin/stop.sh`, with `roci serve` and `roci runner` as two processes, from a throwaway home in a
  temp folder. `_home.py` builds the home and has the helpers (`start`, `stop`, `start_goal`,
  `wait_event`, `events`, `roci`, `record`, `whole_record`, `runner_pass`, `explained`, `leftovers`);
  `HC` points to `hc_tmux.py`, which plays the `hc` calls of the scripts, of the hc backend and of a
  key press on a private tmux server. The pack's workers (`stub` on the tmux backend, `stub-hc` on the
  hc backend) run `stub_agent.py`: it follows the steps given to `start_goal` (ask, wait for words,
  show a dialog, report a result) with the real `roci` CLI and keeps a record of all it saw typed.
  `test_start_stop.py` starts and stops the instance; `test_job.py` plays jobs on it. It skips without
  tmux. `test_instance_smoke.py` runs the smoke check of `tests/live/` against it.
- Ops scripts outside core: `../bin/start.sh`, `../bin/stop.sh` (tested with a fake `hc` in
  `packs/dev/tests/test_bin.py`); the instance config `../instance/roci.toml`.

## Triage, standing rules, idle sessions (round 2, piece C)

- `runtime/on_event.py` — a pack's `[[on_event]]` rows (format in the module docstring): an event type
  → `CreateGoal` keyed `on_event:<pack>:<row>:<event seq>` with `links.subject`, or `do = "end"` (for
  the subject goals the mechanism itself started, never their children or other goals linking the
  subject: decline waiting effects, withdraw open questions, set them `done`). No goal while an
  active goal (or an active child of one) links the subject, within `rest_minutes` of the last one
  ending, or while muted (`mute_hours` after a tap whose option is in `mute_on`, or after an `end`;
  `bypass_mute` lets a matching body through). One rolling-hour cap counts goals of every row (kv
  `on_event:rate`; a row starts one only below its `per_hour`); over it, or while its pack is paused,
  the event waits in kv `on_event:defer` (oldest first, let go after `defer_hours`, told once with a
  `telegram.send` problem). With `rate_scope = "row"`, both hourly and daily caps count starts
  by that row. An optional `guard` names a pack hook called with the event, store and effect
  describer before a goal starts, including a deferred start. `with_rules` puts the standing rules
  in `inputs.rules`. Templates read `body.*` /
  `event.*`; a missing value renders "". `decide()` is pure; `OnEvent.run(now)` runs every core round.
- `runtime/idle.py` — `[[idle_ask]] worker, days, end_kind`: a `done` run job of that worker whose
  session is open, at rest (`idle`/`done`) and has had no activity for `days` (`idle.last_activity`:
  result, typed input, a `session.status` whose turn moved or that is not at rest) gets one Ask "End <session>?"
  (End / Keep, no job, `holds_goal: false`); End starts a goal of `end_kind` with `inputs.jobs = [job]`
  (its workflow runs a cleanup job), Keep waits another `days`; an End after activity newer than the
  question closes nothing and the ask comes again `days` later. Checked every 10 min. kv `idle:<job>`.
  Activity the runner no longer watches (a session of a finished goal used by hand) is not seen: his
  Keep covers it.
- `runtime/pack_rows.py` — the daemon service (in `SERVICE_MODULES`) that adds both `run`s to the core
  loop's `after_step`. A bad row is logged and switches that part off.
- `agents/rules.py` — standing rules as events: `rule.added{text}` (key `<Q>:rule`, or
  `rule:seed:<pack>:<hash>` from a pack's `rules_seed` file, its `- ` lines, seeded at agent start),
  `rule.deleted{rule: <seq>}`; a `rule.added` counts only when seeded or tied to an answered rule
  question (`rules.confirmed`). Front door action `propose_rule{text}` → Ask "Add this standing rule?"
  (Add rule / No, no goal) → his Add → `rule.added`. `/rules` (any channel; Telegram's handler calls the
  same code) lists, `/rules delete <n>` deletes. Front door, manager and triage contexts carry
  `owner_rules`; `<state_dir>/rules.md` is a readable copy rewritten after each change.
- Dev pack: `[[on_event]]` rows `slack-new`, `slack-answered`, `linear-mention` → kind `outside`
  (watch-outside); the triage worker is live with `adapters.triage.TriageAdapter` (seen text inside data
  tags, his rules outside); `[[idle_ask]] worker = "mc"` with workflow `end-mc-session`.

## Prompt any goal: talk jobs (round 3, part B, core side)

- `roci/talk.py` (pure): `plan(goal, jobs, sessions, registry, worker_of_goal, reason, live_workers) ->
  Plan{how, text, job, session, agent, agent_title, agent_session, worker, resume, command, cwd,
  terminal, space, machine}`. Order: final goal → `refuse`; newest active run or talk job → `live` (at
  rest) / `busy` (working, or not started) / `recover` (gone), a ready job of a non-live worker →
  `refuse`; newest non-cleanup job whose newest session is open and not gone → `live`; a known agent
  session id (newest session with one on an agent that resumes by id, else the goal's
  `inputs.agent_session` with the goal's agent) → `resume`; a worker → `fresh` (its `resume` template
  filled from the goal's inputs); else `refuse`. `text` is the plain line every caller shows.
  `pick_agent` is the ONE place that names a session's or goal's agent (session `agent_host`; goal
  `inputs.agent`, `inputs.ai`, a worker alias suffix `-claude`/`-codex`, the worker's host); swap it for
  the agent registry. Step 5 refuses when the rendered command still holds an unknown `{name}`; a new
  talk job's machine is `inputs.machine`, else the newest job's. `rehome_items` (pure) returns
  `[(item, None | why)]`: unsent owner input queued after the cutover on a run or talk job that ended
  `done` whose newest session is closed or gone → move; a second hop (`rehomed_from` in its body), a
  final goal, or a talk job that ended failed/lost → a reason. Cancelled, cleaned, failed and lost run
  jobs, and jobs that never had a session, are left alone.
- `engine/talk.py` (store side): `goal_worker` (newest job's, `inputs.worker`, the pack `route` hook),
  `plan_for`, `message(store, registry, gid, text|None, sender, key, now, reason)` — one transaction:
  plan, then a `job.created{step = kind = mode = "talk", worker, inputs: goal inputs + {resume, reason},
  agent?, machine?}` (key `<key>:job`) for `resume` / `fresh`, then `session.input.queued` (key
  `<key>:queued`) on the planned or new job; a refusal writes nothing; the same key again returns the
  first call's job and queued event. `rehome` runs at the start of every `Core.step`. Its first run
  only stores kv `core:rehome:cutover` (the newest seq then; older input is never replayed). Per item:
  `session.input.withdrawn` (key `inbox:<seq>:rehome`) and `message(…, key rehome:<seq>, extra
  {rehomed_from: <seq>})`, so it applies once; after a reboot (sessions marked gone) his words still
  arrive. An item that would move but is for a step the goal is not at (`only_at`) is only withdrawn, under the
  same key and with the runner's reason: no job starts for it and nobody is told. An item with a reason, or
  whose plan refuses, is withdrawn under the same key and one
  `telegram.send` problem (key `inbox:<seq>:rehome:told`) tells him, quoting his words. `tell_unsure`
  does the same for words that may not have arrived (runner side, "Delivery" and "Done run and talk jobs").
  A dropped answer (`from = "answer:<Q>"`) gets the text and key of the next point, and only when it is his.
- Undelivered answers: `engine.talk.undelivered` runs in `Core.step` after the workflow rounds and before the
  keep pass. It looks at each `answer:<Q>` item in the inbox and at each answered question of a job with no
  `<Q>:typed` event. Of those it reads only the ones answered since its last pass (`Store.answered_after`) and the
  ones that still waited then: kv `core:settled:answers` keeps both (`_unqueued`), so a settled answer costs a step
  nothing. `presses.give_up` does the same for key presses with kv `core:settled:keys`. `Store.rebuild` drops both
  keys, and the next step looks at everything once. `_never_typed` says why one can never be typed: its job failed, was
  lost, cancelled or cleaned; it is done and the answer was not queued, or its session is closed or gone and
  not asleep; or a retry started a new session after the question, whether the answer was queued before it
  or not (`_of_earlier_attempt`; the runner types neither: `_stale_question`, `_without_stale_answers`). A queued
  one that is not his is then withdrawn with no message. A failed or lost
  job counts only once the rounds have seen it end, because the workflow may retry it at once; the answer then
  stays queued. The item is withdrawn (key `inbox:<seq>:rehome`); an answer never queued is first queued under the
  runner's own key `<Q>:typed` in the same transaction, so a late runner cannot type it. Then one `telegram.send`
  problem (key `answer:<Q>:undelivered:told`) quotes the question and his answer. An item with a
  `session.input.sent` cannot be withdrawn: `tell_unsure` has it. Not told: an answer he did not give himself, a
  `blocked` question, a pick in the session's own dialog, a question the core asked (a workflow reads the
  answer), and a question asked at or before kv `core:undelivered:cutover` (`mark_answers`). An active job
  whose session is asleep gets no `_queue_answers` pass, so an answer given just before is queued here
  (`talk.format_answer`), which wakes it. All of this is off unless
  `Core(…, tell_undelivered=True)`, which only the daemon sets: the simulator and a pack's tests have no runner, so
  every answer would look undelivered there.
- The line of a closed dialog: when a choice or result card is answered in Roci while its dialog is open, the
  runner queues one line for that agent before it presses esc (`Runner._dialog_close`: `from = "roci"`, key
  `dialog:<job>:<ask>:closed`). The line is for the session that had the dialog, which is the job's newest session
  started before the line (`talk.session_before`); nothing in the line names it, so lines stored by any version
  are read the same way. A copy (`inbox:<seq>:again`, or one that `rehome` moved) is the same line
  (`talk.closed_dialog_line`). The runner types it only into that session and withdraws it once the job has a
  newer one (`_without_other_sessions_lines`, in `_pending`, so the words behind it go on).
  `engine.talk.closed_dialogs` runs in `Core.step` before the rehome pass and again after the workflow rounds, and
  withdraws it as soon as that session can never take it (`_line_over`): the job was started again, failed, was
  lost, cancelled or cleaned, or is done with that session closed or gone. Both use the key
  `inbox:<seq>:withdrawn`. While the job is active in that session, or done with it open, the line waits and is
  typed once. Nobody is told: the line is a note to one agent, and the answer on a choice card is the
  workflow's. The core pass needs `tell_undelivered=True` like the one above.
- Closing such a dialog when the first try was cut short (the runner stopped, the reply to the marker was lost, the
  key press failed): the marker says that the dialog was to be closed, not whether esc was pressed. So before it
  stores the marker, the runner keeps what the dialog looked like in `<state_dir>/dialogs.json`
  (`roci/runner/closing.py`, `runner.closing`): per `dialog:<job>:<ask>` the session, its turn, a hash of the screen,
  the tries and the time of the last one. `Runner._dialog_again` presses esc again only while the session has been
  blocked ever since the card, in the same session and turn and with the same screen; otherwise it cannot tell that
  dialog from a later one and presses nothing. A try that may have arrived gets the start grace first. After 5 tries
  (`TRIES`, also across restarts) it gives up; the log gets a line at the first failure and one at the end. The entry
  goes when esc was pressed, was refused (`status_mismatch`), or the session was seen not blocked. The file is no
  part of the event log. A marker with no entry (an older runner's, a lost file) is never followed by esc. A screen
  that cannot be read before the first press, or is empty, leaves no entry: esc is pressed once and not again.
- The manager agent never sees talk jobs (no retry/resume; they do not count as a goal's progress).
  `StoreClient.lease` follows the API's lease rules (`talk=`, parked/final goals, caps); `ApiClient.lease`
  passes `talk=True` through.
- Talk jobs are outside the workflow: `Store.goal_view` drops them, their sessions, inbox and events
  (and `_peer_row` drops them for peers); `Core` drops their peer events and cancels active talk jobs
  of a goal that is done or dropped (key `<goal>:cancel:<job>`). The fold: `job.created` with mode talk
  is refused on a done/dropped goal (allowed on parked); talk jobs never block `goal.inputs`.
  `SETTABLE_INPUTS` gains `agent` (claude | codex) and `agent_session` (8–64 letters, digits, dashes;
  owner actor only, `OWNER_ONLY_INPUTS`; not settable by the front door).
- Lease: a talk job is not counted against a cap, not held back by one, and leases on a parked goal;
  it leases only when the request says `"talk": true` (an older runner would run the worker's kickoff).
- API: `POST /v1/goals/{id}/message {text, via}` → `{plan, job, sent, seq}` (200 also for a refusal, with
  `plan.how = refuse`); `POST /v1/goals/{id}/open {via}` → `+ {terminal, space}` (a talk job only when no
  live session); `GET /v1/goals/{id}/session` → `{plan, session, terminal, space, agent, agent_title,
  worker}` (no writes); `POST /v1/jobs/{id}/message` on a non-active job goes through the goal's plan.
  The message response's `sent` marks queue acceptance. Goal detail's `pending_messages` counts
  owner inputs still queued for active or done jobs, including talk jobs, until the goal is done or dropped.
  CLI `roci msg <G-n|J-n> "<text>"` prints the plan text (exit 2 on refusal; an active job: `queued for
  J-n`), `roci open G-n`.
- Bot (`agents/intake.py`, `service.py`): a reply to a goal (`G-`) or job (`J-`) message of a goal that
  is not over, that no active job takes → `goal_message` (failed/lost jobs still go to the front door;
  `Q-`/`E-` replies and replies to a done/dropped goal keep the old routes; a wait step for `you.said`
  still takes it, and then a talk job is left out of the `G-` live-job lookup); with no reply, `tell G-9 to …`, `ask G-9 …`, `G-9: …` → `goal_message`, `open G-9` → `goal_open`.
  The reply is the plan text (key `said:<seq>:talk`).

## Prompt any goal: the runner side (round 3, part C)

- Lease with `talk=True`; a held talk job never counts in `_capacity`.
- `start_job` for `mode = "talk"` (`TalkJobs.start_talk`): never the kickoff, never a harness command typed.
  `inputs.resume.id` on an agent that resumes by id (`session` assign/lookup) → that agent resumed by
  id in `inputs.resume.cwd` (else the worker cwd), no first message. Else a fresh agent in the worker
  cwd (a new id when the agent assigns one), no first message, and `job.progress` "Fresh <Agent>
  session (no session id found). To reload the run, type: <resume command>". Always the goal's own
  space `roci-g<n>` (named by the naming loop), tab `<goal> <ticket or short title> <agent>`; the
  terminal name stays the § 11 form.
- Delivery (`TalkJobs.tend_talk`): the owner's queued words are typed only at rest, into a terminal carrying
  this job's `roci.job` label (`_may_type` checks the label for every job now). End: `job.result
  {verdict: ok, summary: "talk turn delivered"}` once nothing is pending and the agent is at rest on a
  turn after the last typed input (or was busy since); with nothing typed (keep/open), at rest after
  the start grace. Input whose typing failed with anything but `status_mismatch` is unsure and never
  typed again: the job then waits the start grace again, from the first tick after the failure, and ends
  `ok` only when the agent was seen busy or on a later turn with no other input to explain it. Else it
  ends `{verdict: partial, summary, unsure_inputs: [<input seq>, …]}`, also when other input was answered.
  `delivery.unsure_inputs` (pure) reads all of this from the stored events (the `inbox:<seq>:unsure` note),
  so a restart loses nothing. Input with no stored outcome (below) is unsure too. For each seq `engine.talk.tell_unsure` (in `Core.step`) sends one
  `telegram.send` problem, key `inbox:<seq>:unsure:told`, quoting the words (an answer to a question: see the last
  part of "Done run and talk jobs" below). Never nudged (`recovery.decide(talk=True)`), no manager (a manager action ends it
  `lost`), no adapter observe; blocked asks as ever. A lost terminal is resumed like a run job's, by
  id with no first message; a resume that fails (or fails to come back) ends it `lost`.
- The outcome of typing (`roci/runner/delivery.py`, `InputDelivery.type_input`; the names in this point and the next
  two are its own): `session.input.sent` is stored before the text is typed and
  carries `tracked: true`, which promises an outcome: `session.input.typed {job, input_seq}` (key
  `inbox:<seq>:typed`) once the typing worked, the input queued again (`inbox:<seq>:again`) after a
  `status_mismatch` or a lost answer to `session.input.sent` (next point), else the note or event of an unsure
  input. A tracked one with none is open (`open_inputs`, pure): the runner stopped in between, or the
  core did not take the outcome. A success or a second queueing the
  core did not take is stored on a later pass (`store_outcomes`); after a restart the runner reads its own
  open inputs back from the events (`seed_open`). `_settle_open` gives each an outcome and types nothing:
  `session.input.typed {seen: true}` when `unsure_inputs` finds a sign that it arrived; on a job that
  is over `session.input.unsure`, followed up as below; on an active run job what a known failure gets (next
  point) once the start grace has passed, or just before a nudge. An active talk job counts it when it ends. A
  `session.input.sent` without `tracked` (an older runner, or words one typed when it woke the session) is
  never open.
- When storing `session.input.sent` fails, nothing is typed, but the core may have stored it and only its answer
  was lost. The runner keeps such input in memory (`untyped`) and looks at once and before each pass
  (`_queue_untyped`): still in the inbox → it is typed as usual; `sent` stored by this runner → it is queued
  again as it was (`_again`: every field, `order` = its old place, key `inbox:<seq>:again`) and typed once. Until
  the core took that, nothing else is typed into the job, and it is neither nudged nor ended (`held_back`, also
  after a `status_mismatch`). When the job is cancelled, failed or lost by then, the owner's own words wait the
  start grace for a retry and are then followed up as unsure, with no sign counted (`_told_when_over`); what
  else waits in the inbox of such a job is handled as ever. A runner that stops before the second queueing does
  not know that nothing was typed: the input is open (previous point). For `rehome` the core reads who first
  queued such input from its `order` (`engine.talk._first_queued`), so a workflow's message to the goal still
  moves on when the session closes.
- An active run job (any active job but a talk job) whose input may not have arrived gets the
  `inbox:<seq>:unsure` progress note at once and, beside it, the same `session.input.unsure`, wait and
  `session.input.unconfirmed` as a done job (next point), so the owner is told once, also when the job ends, is
  lost or is cancelled during the wait. Just before Roci nudges the agent the wait ends (`last_look`), because
  the agent's next turn is then no sign; what the core did not take at that moment has no sign from then on
  (`no_sign`, in memory). `session.input.sent` of such input carries `nudged`: true when a nudge typed on this
  turn is not answered yet, so nothing is a sign, else false. Without the field (an older runner)
  there is only the note. The job's state, result and nudges do not change.
- Key presses (y, enter, esc, ctrl-c; `roci/keypress.py`) are no input. `keypress.press` serves
  `POST /v1/jobs/{id}/keys {keys, question?}` and Telegram's buttons. `question` is the card he used; one that is
  not the job's newest open `blocked` card is refused (409, or a toast). On the core's machine the key goes straight
  to `hc keys`, for a card only when its screen is still the terminal's. A call that may have worked is not queued
  (`unsure: true` in the reply). Everything else is stored as `session.keys.queued {job, keys, from, session, status,
  turn, question?}`: what he pressed and what he saw.
  `runner/presses.py` (`KeyPresses`, `runner.presses`) presses it, before any words are typed (`Runner.tend`), when
  `_why_not` finds nothing: same session and turn, the agent running, and either blocked ever since the card was
  asked with the card's screen still shown, or `working` as he saw it (esc and ctrl-c only, not from a card). It first
  stores `session.keys.sent` (key `keys:<seq>:claim`, `by` = this process) and presses only when the core confirms its
  own claim. One outcome follows (key `keys:<seq>:outcome`): `session.keys.pressed`, or `session.keys.missed {reason,
  unsure?}`. A press that is not made gets `session.keys.missed` under the claim's key, so it excludes a claim. A
  claim the core refused presses nothing: it is `missed` at once, as the outcome, because the refused event may keep
  the claim's key. A press with no known outcome waits the start grace for the session to move on
  (`pressed {seen: true}`), else it is `missed {unsure: true}`; after a restart the runner reads its own back. A dialog that follows another one with no
  other status seen in between gets a card of its own when a press runs into it (`new_dialog`), or when it comes after
  a press (`_watch`, which ends one look after that press was missed).
  `engine/presses.py`: `give_up` ends a press nobody claimed when its job is over, its session closed or 60 s have
  passed (`WAIT_S`; only with `tell_undelivered=True`), and `tell` sends one `telegram.send` problem per `missed` (key
  `keys:<seq>:told`). An older runner ignores these events. Presses that an older core stored as
  `session.input.queued` with `keys` are withdrawn, by the core (`withdraw_old`) and by the runner
  (`_without_old_presses`), and cause no message. The fold has no handler for these kinds.
- Done run and talk jobs (`WATCHED_MODES`) keep their session watched (`_watch_finished`,
  `_tend_finished_inputs`). The owner's input (sender = the owner actor or `you`) is never held by
  `_used_since_result`. A kept shell (alive, no agent, our labels) with his words waiting is stopped
  and `session.closed {reason: "agent exited"}` so the core rehomes them; workflow input is left. An
  answer he gave himself (`Runner._his_answer`) closes it too; the core then tells him instead of moving it.
  Input whose typing failed with anything but `status_mismatch` is never typed again. A done job takes no
  progress note and sends no new result, so the runner stores `session.input.unsure {job, input_seq, session,
  turn, error}` (key `inbox:<seq>:unsure:done`), also when the job ended (or was lost or cancelled) during the typing. Once the start
  grace has passed it stores `session.input.unconfirmed {job, input_seq}` (key `inbox:<seq>:unconfirmed`),
  unless `delivery.unsure_inputs` finds a sign that the input arrived (`InputDelivery._settle_unsure`). One whose
  answer to `session.input.unsure` was lost is followed up too, on every kind of job (`_settle_open`). After a
  restart the runner reads its own unsure inputs with no outcome back from the events (`_seed_unsure`), and
  the wait starts again. On `session.input.unconfirmed` `engine.talk.tell_unsure` tells the owner, with the
  text and the key of a talk job's unsure words, so once per message; workflow input is stored the same way
  but not told. An answer to a question (`from = "answer:<Q>"`) is told, on every kind of job, only when the
  owner gave it himself (`answered_by` of the question is the owner actor or `you`), with the same key and
  a text of its own that quotes the question and his answer. An answer of the manager, a worker or a lookup is
  not told. The first core step with this code stores kv `core:answers:cutover` (the newest seq then,
  `talk.mark_answers`); an answer whose `session.input.sent` is not newer never causes a message. The fold
  has no handler for either kind: the job keeps its state and result.
- `runner/session_ids.py`: after a start or a fresh resume of an agent with `session = "lookup"`
  (Codex), the threads file (`$CODEX_HOME` or `~/.codex/state_5.sqlite`, read-only, `SessionIds(codex_db=…)`
  in tests) is matched each tick for 5 minutes; exactly one id no other Roci session holds →
  `session.agent_session{session, agent_session}` (fold sets `sessions.agent_session`). Run jobs on
  Codex get it too, so a lost Codex build terminal resumes by id. Pending lookups live in memory: a
  runner restart within those 5 minutes drops them (the session keeps no id).
- Restart: talk jobs are reclaimed; nothing is typed until at rest, and a talk job at rest with
  nothing pending ends `done` only once the start grace passed again.
- Review round (same day): a talk agent in `error` is left alone (no "continue"); a talk agent that
  reports no status for 10 minutes ends `lost` with a progress note; a talk start or resume that
  fails in the backend is tried on the next two ticks first; at most 2 talk starts per runner tick
  with a heartbeat between; a kept shell is closed only after two readings 15 s apart; the newest
  session of failed and lost run jobs of goals not over is watched too (so a reboot marks it gone);
  the space is `talk.own_space`: the goal's work-type space (a goal made before work types gets the
  pack's current policy), its own `roci-g<n>` only for a `per_goal` kind. Codex lookup for promptless sessions: `backends/CODEX.md`.
- Core side of that round: the keep pass runs after the workflow rounds of `Core.step`; a goal that
  becomes final cleans every talk job (`job.cleaned`, active ones cancelled first) so the sweep
  removes their terminals; a session opened fresh and never used (turn 0, nothing typed:
  `talk.unused_fresh`, fed `typed` / `fresh_resume` by `engine.talk.gather`) holds no id to resume;
  a keep refusal tells the owner once (`<keep key>:refused:told`), and `roci open` still retries.
- Second review: a `gone` reading keeps the session's last turn and `sessions.used` (migration) is
  sticky once a turn past 0 is seen, so `unused_fresh` never drops a session the owner used; typed
  input counts per session (`session.input.sent` carries `session`; `engine.talk.typed_sessions`);
  the promptless lookup's base is the first at-rest turn after the start; the silent check counts any
  status hc reported (`working` too); a keep plan of live/busy/recover is nothing to do (only a real
  refusal is recorded and told).
