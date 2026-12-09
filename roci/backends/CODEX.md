# Codex session ids

**Status: proven live 2026-11-22 (Codex CLI 0.171.0, under hc).** Roci finds a Codex session's id
after the start and resumes it by id like Claude. Recovery falls back to a fresh Codex session with
the worker's `resume` text only when the id was not found.

## How Codex names a session

- Codex has no start flag that sets a session id (Claude has `--session-id <uuid>`).
- Every session is a row in `$CODEX_HOME/state_5.sqlite` (default `~/.codex`), table `threads`:
  `id` (a UUID), `source` (`cli` for an interactive top-level session; a subagent has a JSON source),
  `cwd`, `created_at_ms`, `first_user_message`, `archived`, `rollout_path`
  (`sessions/YYYY/MM/DD/rollout-<time>-<uuid>.jsonl`).
- `codex [opts] resume <uuid> [prompt]` continues that thread: same id, same history.

## How Roci reads the id (runner, after a start or a fresh resume)

Read-only (`mode=ro`), names and one row only, never the conversation.

**Started with a first message** (a run job's kickoff, a fresh recovery's resume text):
`source = 'cli' AND cwd = <session cwd> AND created_at_ms >= <start> - 5 s AND first_user_message =
<first message sent> AND archived = 0`. Exactly one match that no other Roci session holds → event
`session.agent_session{session, agent_session}`. Zero or several → tried again each tick for 5
minutes, then the session keeps no id. Two jobs started in the same folder at once still differ by
their first message (it names the ticket).

**Started with no first message** (a talk or keep job opened fresh, idle). Proven live 2026-11-22:
a fresh promptless Codex start reports hc `idle` at turn 1 before anyone types; Codex writes NO
`threads` row until the first user message, and the row's `created_at_ms` is that message's time.
So the first-message match cannot be used, the row may appear at any later time, and turn 1 alone
does not mean someone typed:
- the gate's base is the first at-rest turn hc shows after the start (and after a fresh resume, or
  the runner's restart reseed), never a constant;
- looked up at most once per 60 s, while the session is open and has no id, with no time limit;
- only once hc shows the session's turn moved past that base (someone typed into it);
- match `source = 'cli' AND cwd = <session cwd> AND created_at_ms >= <start> - 5 s AND archived = 0`,
  not held by any Roci session, and whose `first_user_message` is not the first message of any
  other lookup the runner has pending (that row is the other session's);
- taken only when exactly one row matches AND this is the only promptless lookup pending for that
  folder on this runner; otherwise this round is skipped. Two idle sessions in one folder cannot
  be told apart by their rows, so neither gets an id until only one is left looking.

After a runner restart, open talk sessions of Codex with no id are looked up again this way (their
start time from `session.started`). A session resumed by id keeps the id it resumed: no lookup.

## What was proven (hand-run, scratch folder, harmless prompts)

1. `codex --no-daemon -c model=… "Remember the word PELICAN-7731…"` in an hc terminal: the row
   appeared within 2 s with the exact first message.
2. Terminal killed and removed; `codex --no-daemon -c model=… resume <id> "Which word…?"` in a new
   terminal answered the word; the thread id did not change; hc reported `done`, turn 1.
3. `codex … resume <id>` with no prompt: hc reports `idle`, turn 1, within seconds, so typed input
   can follow at rest. (Claude: `claude … --resume <id>` with no prompt → `idle`, turn 0.)

Codex must still run with `--no-daemon` under hc, or its commands run outside hc.
