# The runtime and the daemon (T4: `roci.runtime`, `roci.daemon`, `packs/`)

Developer notes for T4's parts; the store, engine, API and runner are in `core/README-dev.md`.

`roci/daemon.py` is `rocid` (`roci serve` calls `main(argv)`; `python3 -m roci.daemon
--config … [--state-dir …] [--pack …] [--port …] [--no-services]`, config default `ROCI_CONFIG`,
else `roci/instance/roci.toml`). `Daemon(config)` loads the packs (adapters imported), opens the
store, and on `start()` appends `core.started`, then runs the parts below and every service until
SIGTERM / SIGINT (exit 0). Services are objects with `start()` / `stop()`:

- `daemon.register(svc)`, or module level `roci.daemon.register(factory)` before `main()`;
- each module of `SERVICE_MODULES` (`roci.api`, `roci.telegram.service`, `roci.agents`) that
  defines `create_service(daemon) -> service | None`; a missing module is skipped. `roci.api`
  without `create_service` is wrapped around `roci.api.serve(store, registry, config,
  on_append=daemon.loop.wake, clock=…)` and is `required` (no API, no core).
  `[services] disabled = [...]` switches modules off.
- A service sees `daemon.config, store, registry, core, loop, effects, questions, scheduler,
  triggers, ctx, log, stopping`. A failing service is logged and skipped unless `required = True`.

`roci.runtime`:

- `loop.CoreLoop` — the only thread that calls `Core.step`. Wakes on `wake()`, on a new event
  (a `last_seq` check every 0.5 s), at the next timer, or every 30 s; one `tick` a minute. After
  each step it runs `after_step` callbacks (the daemon passes the question router, the scheduler
  and the effect worker's `wake`) and folds what they appended in the same round.
  `run_once(now)` is the whole round, for tests.
- `triggers.TriggerRunner` — one thread per `[[trigger]]`. `poll(cursor, ctx)` returns
  `(events, cursor)`; every event needs a `key`. Cursor rows are `trigger:<pack>:<name>` in
  `cursors` (`value`, `last_poll`, `fails`, `last_error`); a failure keeps the cursor and backs
  off `interval * 2^fails` (≤ 1 h). A trigger class takes `config=` in `__init__` or nothing.
- `schedule.Scheduler` — cron (`m h dom mon dow`, local to `[schedule] tz`, else the machine's
  zone read per minute, so DST changes are followed; a repeated wall-clock minute fires once, a skipped one fires at the first minute after the gap). `schedule.fired` key `schedule:<pack>:<name>:<UTC minute>`, then `goal.created` key
  `…:goal` with inputs = pack `[config]` + `[pack.<name>]` of roci.toml + row `inputs` +
  `fired_at`. A row with `enabled = false` never fires. kv `schedule:checked` plus the keys stop a
  repeat after a restart; after downtime only the latest missed firing within 60 min fires.
  A firing due while its pack (or `all`) is paused is skipped and never caught up on resume.
- `effects.EffectWorker` + `EffectError(message, retryable)` — import `EffectError` from here.
  Sends `pending` effects; a kind not in `[effects] live` gets `effect.sent{dry_run: true,
  result: {would: describe}}` and `send()` is never called. A tap effect is sent only after an
  accepted approval via telegram/board (checked again here). Failures: `effect.failed{attempt,
  retryable, result?}` (keys `<E>:failed:<n>`), retries after 15 s, 60 s, 240 s. `register_effect(kind,
  impl)` for built-in kinds (T5 registers `telegram.send`); otherwise the pack's `[[effect]]
  class`. `describe(effect_or_id)` returns `{target, draft}`, cached in kv `effect:describe:<E>`.
  An optional `solution` gives Telegram a short answer about the proposed fix. When the card
  links to the board, Telegram shows the brief and the board keeps the full draft.
  `ctx.effect` (the row; its `key` is stable across retries) is set for `send` / `describe`.
  `/pause all`, or a pause of the effect's pack or goal, holds a pending effect (outcome `paused`).
- `questions.QuestionRouter` — § 9 as commands (`plan()` is pure). Keys `<Q>:route:<hop>`; the
  answerer hop creates a child goal of kind `answer` under the asking goal (the core pack's
  `answer` workflow runs one job on the pack's `answerer` worker, inputs = the question plus
  `asked_in`); a result with verdict `ok` answers, with its `answer` / `source` when present,
  else its summary and source `job J-n`. The hop is skipped without the core pack loaded or
  when the answerer worker is not `live`. When routing leaves the hop unanswered, or the
  question is answered elsewhere, an unfinished answer job is cancelled (`<Q>:route:answerer:cancel`)
  and its goal dropped (`…:drop`). A pack `lookup` hook is not asked about `product` questions; the manager hop is an `AgentTurn` keyed `<Q>:route:manager:agent`
  that the agent runner marks done. Timeouts: `[questions] answerer_timeout_s` (1800),
  `manager_timeout_s` (600). `product` skips the answerer and the manager. `may_answer(q, by,
  source)` is the check for the API and the manager; the fold enforces the two § 9 rules below
  the router (a `product` answer only from actor `you` / the store's `owner_actor`, or a lookup
  whose source is a question the owner answered; a manager answer must carry a `source`). The
  daemon opens the store with `config.owner_actor`. `session_text(q, owner_name(config))` is the
  text the runner types; `[owner] name` in roci.toml names the owner (default `Owner`).
- `timers` — `fire_due(store, now)` (same keys as `Core.sweep`), `seconds_until_next`.
- `ctx.Ctx` — § 8: `config, pack_config, secret(), http(), run(argv), log, now, state`
  (read-only store queries) and `child(name, pack)`. Secrets fetched through it, and
  credential-shaped strings, are scrubbed from its logs (`ctx.scrub(text)` for anything else). The daemon
  puts the scrub on every handler of the `roci` logger (so child loggers such as
  `roci.effects` are scrubbed too) and stops `roci` propagating to the root logger; a service
  that adds its own handler calls `daemon.scrub_handlers()`.

Packs in `core/packs/`: `core` (the `daily-brief` workflow, scheduled `30 8 * * *`: a headless
`brief` job reports with `roci result`; its kickoff is the whole prompt and its `args`
allow only `roci now/goals/goal/why/result`, never stop/pause/clean; `ok` sends its summary with `telegram.send`, `partial`
means nothing to say and sends nothing; an `ok` with an empty or blank summary also sends nothing:
the `check` wait step's `brief_gate` hook ends the goal instead) and `news-digest` (sources in `[config]`, worker
`live = false`, `args` allow only `roci result` and WebFetch, schedule `enabled = false`). The core pack also holds the `answer` workflow and its `route`
hook for the question router. Tests: `roci test packs/core`, `roci test
packs/news-digest`, and `tests/runtime/`.

Round 2 parts (see `core/README-dev.md` § Triage, standing rules, idle sessions): `on_event.OnEvent`
(pack `[[on_event]]` rows: events → goals, or end the subject's goals) and `idle.IdleAsk` (pack
`[[idle_ask]]` rows: "End <session>?"), both `after_step` callbacks added by the `pack_rows` service.
