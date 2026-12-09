# Antigravity CLI (`agy`) sessions

**Status: proven live 2026-11-23 (Antigravity CLI 1.5.14, under hc).** Roci finds an `agy`
session's conversation id after the start and resumes it by id like Codex. Recovery falls back
to a fresh `agy` session with the worker's `resume` text only when the id was not found.

## How `agy` starts and reports status

- `hc` natively recognizes `agy` and receives OSC 7501 status (`blocked`, `working`, `done`,
  `idle`, and `turn`).
- Interactive initial prompts require `-i` (`--prompt-interactive`): passing a bare positional
  prompt exits with code 2 (`prompt_flag = "-i"` in `agents/agy.toml`). An idle start omits `-i`.
- On an untrusted folder, `agy` reports `status.state = "blocked"` with `> Yes, I trust this
  folder` pre-selected (ASCII `>`). `HcBackend._clear_trust` matches both `❯` and `>`.
- `agy [opts] --conversation <uuid> [-i <prompt>]` continues that conversation with its history.
- Login status: `agy models` exits 0 when signed in and exits non-zero with `"Please sign in"`
  when logged out.

## How Roci reads the conversation id

Read-only (`mode=ro`), metadata only:

- Every CLI conversation is a row in `$GEMINI_HOME/antigravity-cli/conversation_summaries.db`
  (default `~/.gemini`), table `conversation_summaries` (`conversation_id`, `workspace_uris`,
  `last_modified_time`, `status`), joined with `conversations_fts` (`user_body`).
- `workspace_uris` is a JSON array of `file://` URIs for tracked workspaces and may be empty
  (`""`) for untracked directories; when non-empty it must match the session's `cwd` (or its
  realpath).
- Started with a first message: `last_modified_time >= <start> - 5 s` and trimmed `user_body`
  equals the first message.
- Started idle (promptless talk session): matched by `last_modified_time >= <start> - 5 s`
  (and `workspace_uris` when present), excluding `first_message` values of other pending lookups,
  only after the session's turn moves past its resting base and only when it is the sole
  promptless lookup pending for that folder.
