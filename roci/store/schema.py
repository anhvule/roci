"""The DDL of CONTRACTS § 5."""

DDL = """
CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, type TEXT NOT NULL,
  source TEXT NOT NULL, goal TEXT, job TEXT, question TEXT, actor TEXT, key TEXT UNIQUE, body TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS events_goal ON events(goal, seq);
CREATE INDEX IF NOT EXISTS events_type ON events(type, seq);
CREATE INDEX IF NOT EXISTS events_job ON events(job, seq);
CREATE TABLE IF NOT EXISTS counters(name TEXT PRIMARY KEY, value INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS goals(id TEXT PRIMARY KEY, kind TEXT, pack TEXT, workflow TEXT, title TEXT, words TEXT,
  state TEXT, step TEXT, parent TEXT, inputs TEXT, links TEXT, facts TEXT, space TEXT, created TEXT, updated TEXT);
CREATE INDEX IF NOT EXISTS goals_state ON goals(state);
CREATE INDEX IF NOT EXISTS goals_parent ON goals(parent);
CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, goal TEXT, step TEXT, kind TEXT, worker TEXT, mode TEXT, state TEXT,
  attempt INTEGER, inputs TEXT, result TEXT, machine TEXT, auto_merge INTEGER, waiting_on TEXT,
  lease_owner TEXT, lease_until TEXT, session TEXT, progress TEXT, created TEXT, updated TEXT, agent TEXT, parent_job TEXT);
CREATE INDEX IF NOT EXISTS jobs_goal_state ON jobs(goal, state);
CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state);
CREATE TABLE IF NOT EXISTS questions(id TEXT PRIMARY KEY, goal TEXT, job TEXT, text TEXT, tried TEXT, options TEXT, tags TEXT,
  blocking INTEGER, allow_text INTEGER, state TEXT, asked_of TEXT, answer TEXT, answered_by TEXT, source TEXT,
  created TEXT, updated TEXT);
CREATE INDEX IF NOT EXISTS questions_goal_state ON questions(goal, state);
CREATE INDEX IF NOT EXISTS questions_state ON questions(state);
CREATE TABLE IF NOT EXISTS effects(id TEXT PRIMARY KEY, key TEXT UNIQUE, goal TEXT, job TEXT, kind TEXT, payload TEXT,
  describe TEXT, policy TEXT, state TEXT, attempts INTEGER, result TEXT, created TEXT, updated TEXT);
CREATE INDEX IF NOT EXISTS effects_goal_state ON effects(goal, state);
CREATE INDEX IF NOT EXISTS effects_state ON effects(state);
CREATE TABLE IF NOT EXISTS timers(id TEXT PRIMARY KEY, goal TEXT, kind TEXT, ref TEXT, due TEXT, fired INTEGER);
CREATE INDEX IF NOT EXISTS timers_goal_fired ON timers(goal, fired);
CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, job TEXT, attempt INTEGER, machine TEXT, backend TEXT,
  terminal_name TEXT, terminal_address TEXT, labels TEXT, space TEXT, agent_host TEXT, agent_session TEXT,
  title TEXT, cwd TEXT, run_dir TEXT, status TEXT, turn INTEGER, last_seen TEXT, closed TEXT);
CREATE INDEX IF NOT EXISTS sessions_job_closed ON sessions(job, closed);
CREATE TABLE IF NOT EXISTS inbox(seq INTEGER PRIMARY KEY, job TEXT, text TEXT, sender TEXT, sent INTEGER);
CREATE INDEX IF NOT EXISTS inbox_job_sent ON inbox(job, sent);
CREATE INDEX IF NOT EXISTS inbox_unsent ON inbox(seq) WHERE sent = 0;
CREATE TABLE IF NOT EXISTS commands(key TEXT PRIMARY KEY, type TEXT, goal TEXT, body TEXT, state TEXT, created TEXT, done TEXT);
CREATE TABLE IF NOT EXISTS cursors(name TEXT PRIMARY KEY, value TEXT, last_poll TEXT, fails INTEGER, last_error TEXT);
CREATE TABLE IF NOT EXISTS tg_sent(id INTEGER PRIMARY KEY, ts TEXT, msg_id INTEGER, ref TEXT, kind TEXT, buttons TEXT, tapped TEXT);
CREATE INDEX IF NOT EXISTS tg_sent_ref_kind ON tg_sent(ref, kind);
CREATE INDEX IF NOT EXISTS tg_sent_msg_id ON tg_sent(msg_id);
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS quota_state(account TEXT NOT NULL, agent TEXT NOT NULL, machine TEXT,
  remaining_pct REAL, used_pct REAL, window_minutes INTEGER, resets_at TEXT, cooldown_until TEXT,
  cooldown_reason TEXT, plan TEXT, source TEXT, status TEXT, warn_alerted_at TEXT,
  cooldown_alerted_until TEXT, updated TEXT, extra TEXT, PRIMARY KEY(account, agent));
CREATE TABLE IF NOT EXISTS usage_ledger(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,
  account TEXT NOT NULL, agent TEXT NOT NULL, machine TEXT, worker TEXT, role TEXT, job TEXT,
  goal TEXT, model TEXT, turns INTEGER DEFAULT 0, input_tokens INTEGER DEFAULT 0,
  output_tokens INTEGER DEFAULT 0, tokens INTEGER DEFAULT 0, duration_s REAL DEFAULT 0,
  cost_usd REAL DEFAULT 0, outcome TEXT, source TEXT, extra TEXT, UNIQUE(job, source));
CREATE TABLE IF NOT EXISTS quota_readings(account TEXT NOT NULL, agent TEXT NOT NULL, bucket TEXT NOT NULL,
  ts TEXT NOT NULL, used_pct REAL NOT NULL, resets_at TEXT, window_minutes INTEGER,
  PRIMARY KEY(account, agent, bucket, ts));
CREATE INDEX IF NOT EXISTS usage_ledger_acct ON usage_ledger(account, agent, ts);
CREATE INDEX IF NOT EXISTS usage_ledger_hist ON usage_ledger(worker, role, agent, ts);
CREATE TABLE IF NOT EXISTS routing_audit(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,
  job TEXT, goal TEXT, parent_job TEXT, worker TEXT NOT NULL, role TEXT NOT NULL,
  requested_agent TEXT, requested_machine TEXT, selected_agent TEXT, selected_machine TEXT,
  selected_account TEXT, reason TEXT, est_cost_usd REAL, est_pct REAL, candidates TEXT NOT NULL,
  outcome TEXT, actual_duration_s REAL, actual_tokens INTEGER, actual_turns INTEGER,
  actual_cost_usd REAL, completed_at TEXT);
CREATE INDEX IF NOT EXISTS routing_audit_job ON routing_audit(job);
CREATE INDEX IF NOT EXISTS routing_audit_ts ON routing_audit(ts);
"""

# Columns added after a table first shipped: `Store.open` adds each one a database lacks
# (`ALTER TABLE … ADD COLUMN`); `rebuild` fills them from the events.
MIGRATIONS = (("jobs", "agent", "TEXT"),
              ("jobs", "parent_job", "TEXT"),
              # sticky: 1 once the session showed a turn past 0 (a gone reading never clears it)
              ("sessions", "used", "INTEGER"),
              ("questions", "questions", "TEXT"))

# Rebuilt from events by `Store.rebuild()`. kv keys starting with `fold:` are rebuilt too.
PROJECTIONS = ("goals", "jobs", "questions", "effects", "timers", "sessions", "inbox")

# JSON columns per table, decoded by the store's read queries.
JSON_COLUMNS = {
    "goals": ("inputs", "links", "facts"),
    "jobs": ("inputs", "result", "waiting_on"),
    "questions": ("options", "tags", "answer", "questions"),
    "effects": ("payload", "describe", "result"),
    "sessions": ("labels",),
    "commands": ("body",),
    "tg_sent": ("buttons",),
    "quota_state": ("extra",),
    "usage_ledger": ("extra",),
    "routing_audit": ("candidates",),
}
BOOL_COLUMNS = {
    "jobs": ("auto_merge",),
    "questions": ("blocking", "allow_text"),
    "timers": ("fired",),
    "inbox": ("sent",),
}
