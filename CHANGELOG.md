# Changelog

Newest first. One dated line per change an instance would notice. **BREAKING** marks a change an
instance must act on, with the steps.

- 2026-12-27 — **BREAKING** (small): the core deletes the job-token records of `cancelled` and `cleaned` jobs and of older attempts, at start and then every 10 minutes (`api/tokens.py`, `daemon.py`); they used to stay for the life of the database. A late write with such a token is still refused, but once its record is gone as 401 `unauthorized` ("unknown job token") instead of 403 `forbidden`, and it can read another job's file, as a request with no token can. Nothing changes for active, `done`, `failed` and `lost` jobs, for the `roci` CLI, or for stored events. Steps for each home: search your packs and scripts for code that tells 403 from 401 on a job-token request, and let it take both; with no such code, nothing to do.

- 2026-12-22 — `packs/jira` can answer mentions: with `[pack.jira] mentions = true`, a Jira comment that mentions you starts a `jira-mention` goal whose reader (read-only Jira tools through Atlassian's MCP server) drafts a reply, and `jira.comment` waits for your tap. Off by default; needs `claude mcp login atlassian` on the runner's machine (`BUILD-WORKFLOWS.md`, "Ticket tracker events").

- 2026-12-22 — New opt-in pack `packs/jira` (Jira Cloud): a trigger that sends `jira.issue.changed` for the issues active goals link to, and the effects `jira.create` and `jira.comment` (both `tap`, dry runs until in `[effects] live`). Nothing changes for an instance that does not list it in `[packs] paths`. Setup: `BUILD-WORKFLOWS.md`, "Ticket tracker events". An instance whose own pack already declares one of these effect kinds must not load both.

- 2026-12-21 — Jira events: the fold now merges `jira.issue.changed {ticket, url, state, ...}` into the facts of goals linked by the issue key or URL, like `linear.ticket.changed` (`store/fold.py`). The board lists `jira.issue.changed` and `jira.mention` under Outside and names Jira links (`*.atlassian.net`, `/browse/KEY-1`) and Jira tickets and comments created by effects; Telegram labels `/browse/KEY-1` links as `KEY-1`. The core holds no Jira client: a pack's trigger and effects send these events (`README-dev.md`, "Ticket trackers"). Also fixed: the goal page now shows links that effects created (tickets, comments, Slack replies); it used to read them from the wrong level of the stored result.

- 2026-12-11 — `roci restart` now works without `hc` for an instance run straight in tmux: it respawns the panes started as `roci serve|runner --config <file>` (`bin/restart_tmux.py`). Before, it failed with `No such file or directory: 'hc'`. With `hc` nothing changes.

- 2026-12-11 — On macOS the runner now stops idle sleep while a job is in progress (`caffeinate -i`), and lets the Mac sleep when none is, or when jobs wait only on a question. Closing the lid still sleeps. Turn it off with `[runner] keep_awake = false`.

- 2026-12-06 — Added `BUILD-WORKFLOWS.md` and updated `README.md`, `AGENTS.md`, and `CLAUDE.md` so anyone cloning `roci` (and their coding agent) can set up a new instance (with or without Herdr), author custom packs/workflows/hooks/adapters, and run offline simulator tests.

- 2026-12-06 — `Core._close_after()` now cleans sessions when a goal reaches `end.done` from `manager` via a step listed in `close_after` (`model.py`, `engine/evaluate.py`, `engine/core.py`). Before, a retried job finishing `ok` while its goal sat at `manager` recorded `goal.step` with `from = "manager"` (e.g. G-627, G-645), which skipped `close_after` and left its terminal open.

- 2026-12-06 — `pause`, `resume`, `stop`, `retry` and `clean` join `OWNER_ONLY`: a job session (`ROCI_JOB` set) gets exit 2 and the usual "owner's call" message (`cli/main.py`). A build session had paused its own goal before reporting `failed`, which froze the goal so its failure step never ran and the owner was never told.

- 2026-12-05 — Telegram reliability and noise fixes: headless AI-agent workers that exit without calling `roci result` now record `verdict = "failed"` and clip from the start (`[:600]`) instead of sending a tail-sliced error as `ok` (`runner/runner.py`); `brief.toml` instructs standalone `roci` Bash calls and matches the 600-character `--summary` cap (`packs/core/workers/brief.toml`); `on_event` coalesces deferred events per `(pack, row, subject)` and drops events that expire while an open goal already covers that subject without sending a false hourly-limit/pause alert (`runtime/on_event.py`); Telegram `pr_ready` cards now deduplicate per goal (editing the existing card in place on follow-up jobs and skipping already-merged/finished goals, `telegram/service.py`); `notify` cards default to silent (with explicit `quiet` boolean override in `render_send`, `telegram/render.py`) and routine restarts carrying no goals log cleanly without pinging Telegram (`runtime/restart.py`).

- 2026-12-02 — Richer Goal detail page and Home tap cards: `GET /v1/goals/{id}` now includes optional `parent_goal` (origin metadata and excerpt), `files` (pack-store docs and job result files), `usage` (cost, tokens, model, and duration rollup via `Store.list_usage(goal=...)`), and `related` goals sharing links or input URLs via `Store.related_goals()` (`store/__init__.py`, `api/app.py`); the board renders a unified clickable links strip (merging `goal.links`, URL `inputs`, effect-created URLs, job output URLs, and excerpt links), quick links on Home waiting-tap and question cards, an expandable "Where this came from" origin card, an inline file reader modal for pack-store and job files, a Proposed work preview, header repo/namespace/cost chips, and a Related goals fold (`board/static/app.js`, `style.css`).

- 2026-12-01 — `Store.goal_view()` now computes `GoalView.active_talk` with the same `_has_active_talk()` check as `_peer_row()`, so hooks see `active_talk = True` while a `done` follow-up talk job still has unsent inbox items or an open `starting`/`working` session, while idle `keep` talk jobs and dead (`failed`/`lost`/`cancelled`/`cleaned`) talk jobs stay `False` (`store/__init__.py`).

- 2026-11-30 — Scoped agent allowlist (`[packs] agents_allow = { <agent> = ["<worker>"] }`) and bare slash commands (`allow_empty = true`, `default_title = "..."` on pack `intake` rows): an agent listed in `agents_off` stays disabled on every worker except those explicitly exempted in `agents_allow` (`packs.py`, `api/app.py`, `quota.py`, `cli/`), and Telegram goal commands with `allow_empty = true` can be triggered with no trailing arguments (`telegram/service.py`).

- 2026-11-30 — Broken-card self-fix visibility, Telegram button sync, and approval-reply clarity: `TelegramService.refresh()` now updates `tg_sent.buttons` whenever an edited message's active buttons change (fixing stale button index mapping after a broken `[Skip]` approval heals to `[Send, Skip]`, and auto-repairing already-drifted rows); `self_fix_status()` (`runtime/effects.py`) exposes running/queued/ended automatic fixes on broken `waiting_tap` effects (`api/app.py`, `board/static/app.js`, `telegram/render.py`); Telegram holds brand-new broken approval cards during a 90 s grace window and while an automatic fix is running or queued, then pages immediately if the fix ends without clearing the error (`telegram/service.py`); Board approval cards clarify that typing a reply messages the session without sending or skipping the card and show when a live session is working on a follow-up reply (`board/static/app.js`).

- 2026-11-30 — Question action clarity: `roci ask` accepts optional `--effect ID:WHAT_HAPPENS` pairs to attach `option.effect` text shown beside each option on Telegram and the Board (`cli/main.py`); open job-originated question cards on Telegram and the Board now display an explicit cue that choosing an option only replies to the paused session and external writes still ask separately (`telegram/render.py`, `board/static/app.js`); `NativeAdapter` and the core manager prompt instruct sessions to describe each option's concrete next action (`runner/native.py`, `agents/prompts/manager.md`).

- 2026-11-30 — Full audit Wave 1 & 2 upgrades: added 14 SQLite projection indexes (`store/schema.py`), consistent `Store.read()` snapshots, and ephemeral `Store.renew_lease()` so 30 s heartbeat renewals update `jobs.lease_until` without appending duplicate `job.leased` events or triggering `Core.step()`; fixed 10 s quota probe re-ingestion (`quota.py`), burn duration measurement, estimated-row leakage, and router unknown-quota/burn checks (`router.py`); preserved peer events across pause/park (`engine/core.py`), scoped `QuestionRouter.pending()` / `talk.keep()` / `effects.reconcile()` / `restart.py` writes, and forwarded parent inputs/links generically to answerer goals; fixed runner wake-from-sleep input ordering, context rotation/sleep checks, restart idle-question auto-withdrawal, errored talk-job cleanup, orphan/split-brain sweep, single `list_info()` snapshot per tick, background preflight/quota probes, and real Claude/Codex JSONL session usage parsing (`runner/hosts.py`, `runner/runner.py`); upgraded Frontdoor with `"option"` schema fix, 5-turn chat memory, 48 h closed-goal context, direct control actions (`message_goal`, `retry_job`, `stop_goal`, `pause_goal`, `resume_goal`, `reopen_goal`), dedicated fast thread, transient deferral, and optional read-only Codex fallback (`agents/turn.py`); added `/v1/chat/recent`, `/v1/goals/{id}/screen`, `/v1/jobs/{id}/screen`, `/v1/jobs/{id}/keys`, Telegram `/screen`/`/retry`/`/cancel`/`/quotas`/`/machines`, forwarded-text & direct-photo intake, quick-key buttons on `blocked` cards, inline Retry/Resume/Stop on problem cards, upgraded 5-section `brief.toml`, and Board PWA inline Ask Roci chat, Peek + quick-keys, 2-tap Cancel, Retry on waiting jobs, Safe restart, and oldest-first PR age radar (`board/static/app.js`, `style.css`).

- 2026-11-30 — Sleep/offline recovery hardening: `CoreLoop` (`runtime/loop.py`, `engine/core.py`) detects wall-clock jumps past monotonic time (host sleep/suspend) and defers lease expiry for 180 s (`WAKE_GRACE_S`) so live runners can heartbeat before leases are reaped; `Runner._close_superseded_terminals` (`runner/runner.py`) and `sweep.py` close lingering terminals of older attempts, `lost`/`failed` jobs on the same goal, and non-active holders of a resumed `agent_session` before starting a replacement session so resumed sessions never hit app locks or double-run; `AgentService` (`agents/service.py`) keeps zero-cost timeout/network agent turns `pending` with backoff (`agents:retry:<key>`) instead of permanently failing manager recovery while offline.

- 2026-11-30 — `talk.plan` step 3 now only routes messages to open sessions of `done` jobs (`talk.py`), skipping `failed`/`lost`/`cancelled`/`cleaned` jobs so new words never land on a dead talk job and get immediately dropped by rehome; the runner's `_watched` check also covers `failed`/`lost` talk jobs (`runner/runner.py`) so their vanished terminals are marked `gone` instead of staying open forever.

- 2026-11-30 — Live auto-merge controls for parent/coordinator goals across PWA and frontdoor: the board's Child goals view shows per-task PR status badges, inline Auto-merge checkboxes, and bulk Auto-merge all / Clear all buttons (`board/static/app.js`, `style.css`); frontdoor `set_inputs` accepts live `auto_merge` toggles on eligible goals (`can_auto_merge: true`, validated against workflow/worker `allow_auto_merge`) and exposes `parent` + up to 60 active goals so one prompt can toggle some or all children (`agents/frontdoor.py`, `agents/check.py`); `GoalView.active_talk` lets hooks avoid auto-merging while a follow-up talk job is running (`model.py`, `store/__init__.py`).

- 2026-11-30 — Retried job steps keep running their `do` hook while the goal is at `step: manager` (`engine/evaluate.py`), so live watches and `job.handoff` verbs are never silently dropped after `retry_job`; `rehome_items` (`talk.py`) also withdraws and reports non-owner/workflow unsent inbox items stranded on `failed`/`lost` talk jobs instead of leaving them stuck unsent forever.

- 2026-11-29 — Quota burn calculation (`quota.py`), HTTP socket timeouts (`api/server.py`), and stack-ordered active-work caps (`store/__init__.py`, `api/app.py`): pre-parsed timestamps + binary-search/interval pruning in `measure_job_burns()` plus a 5-minute single-flight lock on `QuotaTracker._learned()` drop `snapshot()` from ~33 s to ~15 ms and prevent the `/v1/health` thundering herd; `api/server.py` sets a 30 s socket timeout on non-SSE requests and `request_queue_size = 64`; optional `[runner.workers.<w>] max_active` caps combined `run` + active/working `talk` sessions, `_lease_ready()` sorts stacked jobs bottom-up and holds upper stack layers while any open ancestor is busy (preventing cap deadlocks), and `Store._peer_row()` exposes `active_talk` so hooks wait for active parent `talk` edits.

- 2026-11-29 — A goal's newest sleeping session takes precedence over older open terminals. The rehome pass moves unsent `MessageGoal` input stranded on a superseded session through the goal's current session plan once.

- 2026-11-29 — Input-keyed Herdr spaces (`space_by_input` in `pack.toml`, `model.py`, `packs.py`, `engine/core.py`, `talk.py`, `runner/runner.py`): a pack can set an optional `space_by_input = "<key>"` so every goal carrying a non-empty value for that input shares one project space (`<instance>-s-<slug>`, named `"<Display> · <slug>"`) instead of splitting across per-goal and work-type spaces. Goals without that input fall back to `parent_space` or `space` policy; existing open `per_goal` spaces (`<instance>-g<n>`) keep their children together. Also fixed a space-naming bug in `runner.py` where a child goal running in its parent's `<instance>-g<n>` space overwrote the Herdr space name with `"<instance> <pack>"` after a runner restart.

- 2026-11-29 — Question triage and concise Telegram cards: `"problem"` questions now skip the answerer and route to the manager first (`runtime/questions.py`); new `ReframeQuestion` / `question.reframed` lets the manager rewrite verbose escalated questions into a short plain-English brief while preserving the original text in `tried` (`model.py`, `engine/core.py`, `store/fold.py`, `agents/check.py`, `agents/manager.py`); `report_roci_bug` on a question turn automatically withdraws the open question so self-fix handles it without paging the owner; Telegram question cards now show the ticket title and parent goal/task context, always fold `Tried:`, and fold long bodies into a crisp lead plus expandable detail (`telegram/render.py`, `telegram/service.py`).

- 2026-11-29 — `job.retry` also takes a `waiting` job (`store/fold.py`; `roci retry` help). The runner closes the old session and starts a fresh attempt; an answer to a question asked before that session started is never typed into it (`runner.py` `_stale_question`). Before: retrying a job stuck on its question was rejected, and the answer resumed the old session instead.

- 2026-11-29 — New engine command `MessageGoal(goal, text, sender)` (`model.py`, `engine/core.py`): sends text to a goal through its talk plan (`engine.talk.message`), queuing on a live job or starting a talk job to wake/resume a goal with no running session. Packs can let a coordinator wake its own delivered child goal without lifting the CLI `OWNER_ONLY` guard on arbitrary goals.

- 2026-11-28 — Board: a find box on Now. A goal or job id (`G-607`, `J-607`, `j607`) or a terminal name (`g632-mc-j607`) opens that page; a ticket, PR number or words list matching goals of any state (from `GET /v1/goals`, fetched only while typing). A finished goal whose terminal is still open shows a "Close terminal" button that calls the goal's existing `clean` action. Before: finding a goal from a stale terminal meant scrolling or the CLI.

- 2026-11-28 — Sleeping sessions (`roci/sleep.py`, `runtime/sleep.py`). A worker may add an optional `[sleep]` table (`after_min`, `wake = "fresh" | "resume"`, `while_waiting = [...]`); without it nothing changes. A session of an `open` goal that sat at rest `after_min` with no open question and nothing queued (its job `done`, or `waiting` on a listed value; never `you` or `question`) gets `session.slept`; the runner closes its terminal (`session.closed`, reason `sleep`) or cancels with `session.woke` if the agent turned busy. The keep pass leaves an asleep goal closed. The next words wake it: a `done` job through a talk job that, with `wake = "fresh"`, starts a fresh agent typed the worker's `resume` command first (talk input `wake`), else resumes by id; workflow input queued on an asleep `done` job is rehomed too, minus a leading copy of the resume command; an active waiting job reopens its own session row (`session.woke{reopen}`) in a new terminal. New: event kinds `session.slept`, `session.woke`; `GoalView.asleep` (job ids); runner client `all_sessions(job)`. Before: every unfinished goal kept a live agent terminal open, so waiting goals held memory for days.

- 2026-11-28 — `roci build` takes `--repo NAME` (puts `repo` in each goal's inputs), and runs an optional pack hook `[build] ticket_inputs = "adapters.mod.fn"` per ticket: `fn(ticket, extra, cfg)` returns inputs to add; a flag the owner typed always wins and a failing hook is reported and skipped. Before: a hand-over could not say which repo a ticket belongs to, so a ticket whose team and prefix name no harness stopped at the manager.

- 2026-11-28 — The front door's `answer_question` takes an optional `option` (one of the question's option ids), so a typed reply to a question with buttons only (`allow_text: false`) now answers it. A reply to an open question that the turn did not answer gets a Telegram reply saying it is still open. Before: the reply could start new goals while the question and its goal stayed waiting on the owner.

- 2026-11-28 — Manager steps can optionally listen for events with `for` and `do`. A hook that advances the goal takes precedence over the manager turn.

- 2026-11-27 — An agent at rest without a result is handed to the manager ("idle without a result") only after it sat at rest on that turn for 20 minutes (`IDLE_GRACE_S`; Runner arg `idle_grace_s`). When the agent works again, the runner withdraws that open stuck question and resumes the job. Before: an agent waiting on its own background build was called stuck after its second quiet turn, and the question reached the owner although the run went on by itself.

- 2026-11-27 — A job the watcher marked waiting on the owner with no question linked (`{"on": "you", "ref": null}`) goes back to running when an answer for that job is typed into its session. Before: it stayed "waiting" on the board until the run ended, while the agent kept working.

- 2026-11-27 — The runner no longer wakes for terminal title changes, and runs at most one terminal-change tick per `[runner] wake_min_s` (optional, default 2 s). Before: an agent's title spinner (~10 changes a second) made the runner tick ~10 times a second and the core answer ~50 requests a second at 60–90% CPU while one job worked.

- 2026-11-27 — `smoke-agent` in the built-in `core` pack now includes `agy` (Antigravity) alongside `claude` and `codex`, so instances without `agents_off = ["agy"]` probe Antigravity login and quotas automatically and show it on Machines and Usage.

- 2026-11-27 — Route unreported Codex folder trust prompts to the owner as blocked-session approvals, including on already-running jobs.

- 2026-11-27 — Effect steps can opt into `resume_on_decline = true` to reopen skipped approvals from the saved payload. The board explains that a skipped approval parked the goal.

- 2026-11-26 — A goal that ends `dropped` now closes the sessions of its finished jobs in every workflow, not only in workflows that list `close_after` (a dropped goal never resumes; dropped review goals kept their terminals open).

- 2026-11-26 — Optional worker key `continue_session = true`: a later job of a goal resumes the earlier job's agent session (closing its terminal first, waiting while it still works) instead of opening a new one; adapters may name more goals to search with `continue_goals(job, worker, ctx)`.

- 2026-11-26 — Event intake rows can count their own starts for both rate caps and recheck a signal before starting its goal.

- 2026-11-26 — Effect adapters can provide an optional Telegram solution brief for approvals and direct questions about the proposed fix.

- 2026-11-26 — Confirm queued board messages and show the pending count from the saved session inbox.

- 2026-11-26 — Optional read-only effect reconciliation confirms past sends and refreshes their Telegram approval and result.

- 2026-11-26 — Reply in plain text to waiting approval cards on the board, including saved cards.

- 2026-11-26 — Goal detail and the board Session pane show generated Herdr tab names from saved session data.

- 2026-11-26 — Apply `[packs] agents_off` to saved machine, quota and usage data and the board’s routing view.

- 2026-11-26 — Optional `[quotas] warn_alerts = false` silences warn-level notices, including saved Telegram effects due for retry.

- 2026-11-26 — Effect descriptions accept optional preview lines above the full approval draft on the board and in Telegram.

- 2026-11-26 — Preselect Auto for the agent in Start goal and show its routing preview on open.

- 2026-11-26 — Show the asking job's agent on board and Telegram question cards, including saved questions.

- 2026-11-26 — Workflow hooks can withdraw an open question with `WithdrawQuestion`.

- 2026-11-26 — The core becomes its own repo, split out of its first home with its history.
  `start.sh`, `stop.sh`, `restart.sh`, `roci_env.py` and `name_space.py` move into `bin/`; a home
  keeps thin wrappers in its own `bin/`. The restart service runs `core/bin/restart.sh` and
  reports the home sha plus the core sha when the core is its own checkout.
