-- A store of the pack `harness` from before it read `waits_for_loop` (tests/autopilot/test_older_packs.py).
BEGIN TRANSACTION;
CREATE TABLE commands(key TEXT PRIMARY KEY, type TEXT, goal TEXT, body TEXT, state TEXT, created TEXT, done TEXT);
INSERT INTO "commands" VALUES('on_event:harness:unfollowed:1','CreateGoal',NULL,'{"by":null,"facts":{},"inputs":{"ticket":"APP-7"},"kind":"autopilot-ticket","links":{"subject":"autopilot:APP-7","ticket":"APP-7"},"parent":null,"step":null,"title":"APP-7 at Autopilot","words":""}','applied','2026-01-01T12:01:30Z','2026-01-01T12:01:30Z');
INSERT INTO "commands" VALUES('G-1:following:do:3:0:1','SetFact','G-1','{"goal":"G-1","name":"mark","value":null}','applied','2026-01-01T12:02:00Z','2026-01-01T12:02:00Z');
INSERT INTO "commands" VALUES('G-1:following:do:3:1:1','SetFact','G-1','{"goal":"G-1","name":"waits","value":""}','applied','2026-01-01T12:02:00Z','2026-01-01T12:02:00Z');
CREATE TABLE counters(name TEXT PRIMARY KEY, value INTEGER NOT NULL);
INSERT INTO "counters" VALUES('G',1);
CREATE TABLE cursors(name TEXT PRIMARY KEY, value TEXT, last_poll TEXT, fails INTEGER, last_error TEXT);
INSERT INTO "cursors" VALUES('trigger:harness:autopilot','{"tickets": {"APP-7": {"raw": "a727ef46a1ac", "print": "a727ef46a1ac", "n": 2, "goal": "G-1.0", "since": "2026-01-01T12:02:00Z"}}, "env": false, "bad": 0, "good": 4, "at": "2026-01-01T12:03:00Z"}','2026-01-01T12:03:00Z',0,'');
CREATE TABLE effects(id TEXT PRIMARY KEY, key TEXT UNIQUE, goal TEXT, job TEXT, kind TEXT, payload TEXT,
  describe TEXT, policy TEXT, state TEXT, attempts INTEGER, result TEXT, created TEXT, updated TEXT);
CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, type TEXT NOT NULL,
  source TEXT NOT NULL, goal TEXT, job TEXT, question TEXT, actor TEXT, key TEXT UNIQUE, body TEXT NOT NULL);
INSERT INTO "events" VALUES(1,'2026-01-01T12:01:30Z','autopilot.unfollowed','trigger:autopilot',NULL,NULL,NULL,NULL,'autopilot:APP-7:1:276fa79aee70','{"ticket":"APP-7","title":"APP-7 at Autopilot"}');
INSERT INTO "events" VALUES(2,'2026-01-01T12:01:30Z','goal.created','core','G-1',NULL,NULL,'core','on_event:harness:unfollowed:1','{"inputs":{"ticket":"APP-7"},"kind":"autopilot-ticket","links":{"subject":"autopilot:APP-7","ticket":"APP-7"},"pack":"harness","parent":null,"space":"roci-harness","step":"following","title":"APP-7 at Autopilot","words":"","workflow":"autopilot-ticket"}');
INSERT INTO "events" VALUES(3,'2026-01-01T12:02:00Z','autopilot.ticket','trigger:autopilot','G-1',NULL,NULL,NULL,'autopilot:APP-7:2:a727ef46a1ac','{"state":"requested","ticket":"APP-7","to":"G-1.0"}');
INSERT INTO "events" VALUES(4,'2026-01-01T12:02:00Z','goal.fact','core','G-1',NULL,NULL,'core','G-1:following:do:3:0:1','{"name":"mark","value":null}');
INSERT INTO "events" VALUES(5,'2026-01-01T12:02:00Z','goal.fact','core','G-1',NULL,NULL,'core','G-1:following:do:3:1:1','{"name":"waits","value":""}');
CREATE TABLE goals(id TEXT PRIMARY KEY, kind TEXT, pack TEXT, workflow TEXT, title TEXT, words TEXT,
  state TEXT, step TEXT, parent TEXT, inputs TEXT, links TEXT, facts TEXT, space TEXT, created TEXT, updated TEXT);
INSERT INTO "goals" VALUES('G-1','autopilot-ticket','harness','autopilot-ticket','APP-7 at Autopilot','','open','following',NULL,'{"ticket":"APP-7"}','{"subject":"autopilot:APP-7","ticket":"APP-7"}','{"waits":""}','roci-harness','2026-01-01T12:01:30Z','2026-01-01T12:02:00Z');
CREATE TABLE inbox(seq INTEGER PRIMARY KEY, job TEXT, text TEXT, sender TEXT, sent INTEGER);
CREATE TABLE jobs(id TEXT PRIMARY KEY, goal TEXT, step TEXT, kind TEXT, worker TEXT, mode TEXT, state TEXT,
  attempt INTEGER, inputs TEXT, result TEXT, machine TEXT, auto_merge INTEGER, waiting_on TEXT,
  lease_owner TEXT, lease_until TEXT, session TEXT, progress TEXT, created TEXT, updated TEXT, agent TEXT, parent_job TEXT);
CREATE TABLE kv(key TEXT PRIMARY KEY, value TEXT);
INSERT INTO "kv" VALUES('core:answers:cutover','0');
INSERT INTO "kv" VALUES('core:undelivered:cutover','0');
INSERT INTO "kv" VALUES('core:rehome:cutover','0');
INSERT INTO "kv" VALUES('on_event:cursor','1');
INSERT INTO "kv" VALUES('core:seq','5');
INSERT INTO "kv" VALUES('on_event:goal:G-1','{"pack": "harness", "row": "unfollowed", "subject": "autopilot:APP-7"}');
INSERT INTO "kv" VALUES('on_event:rate','["2026-01-01T12:01:30Z"]');
CREATE TABLE questions(id TEXT PRIMARY KEY, goal TEXT, job TEXT, text TEXT, tried TEXT, options TEXT, tags TEXT,
  blocking INTEGER, allow_text INTEGER, state TEXT, asked_of TEXT, answer TEXT, answered_by TEXT, source TEXT,
  created TEXT, updated TEXT, questions TEXT);
CREATE TABLE quota_readings(account TEXT NOT NULL, agent TEXT NOT NULL, bucket TEXT NOT NULL,
  ts TEXT NOT NULL, used_pct REAL NOT NULL, resets_at TEXT, window_minutes INTEGER,
  PRIMARY KEY(account, agent, bucket, ts));
CREATE TABLE quota_state(account TEXT NOT NULL, agent TEXT NOT NULL, machine TEXT,
  remaining_pct REAL, used_pct REAL, window_minutes INTEGER, resets_at TEXT, cooldown_until TEXT,
  cooldown_reason TEXT, plan TEXT, source TEXT, status TEXT, warn_alerted_at TEXT,
  cooldown_alerted_until TEXT, updated TEXT, extra TEXT, PRIMARY KEY(account, agent));
CREATE TABLE routing_audit(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,
  job TEXT, goal TEXT, parent_job TEXT, worker TEXT NOT NULL, role TEXT NOT NULL,
  requested_agent TEXT, requested_machine TEXT, selected_agent TEXT, selected_machine TEXT,
  selected_account TEXT, reason TEXT, est_cost_usd REAL, est_pct REAL, candidates TEXT NOT NULL,
  outcome TEXT, actual_duration_s REAL, actual_tokens INTEGER, actual_turns INTEGER,
  actual_cost_usd REAL, completed_at TEXT);
CREATE TABLE sessions(id TEXT PRIMARY KEY, job TEXT, attempt INTEGER, machine TEXT, backend TEXT,
  terminal_name TEXT, terminal_address TEXT, labels TEXT, space TEXT, agent_host TEXT, agent_session TEXT,
  title TEXT, cwd TEXT, run_dir TEXT, status TEXT, turn INTEGER, last_seen TEXT, closed TEXT, used INTEGER);
CREATE TABLE tg_sent(id INTEGER PRIMARY KEY, ts TEXT, msg_id INTEGER, ref TEXT, kind TEXT, buttons TEXT, tapped TEXT);
CREATE TABLE timers(id TEXT PRIMARY KEY, goal TEXT, kind TEXT, ref TEXT, due TEXT, fired INTEGER);
CREATE TABLE usage_ledger(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,
  account TEXT NOT NULL, agent TEXT NOT NULL, machine TEXT, worker TEXT, role TEXT, job TEXT,
  goal TEXT, model TEXT, turns INTEGER DEFAULT 0, input_tokens INTEGER DEFAULT 0,
  output_tokens INTEGER DEFAULT 0, tokens INTEGER DEFAULT 0, duration_s REAL DEFAULT 0,
  cost_usd REAL DEFAULT 0, outcome TEXT, source TEXT, extra TEXT, UNIQUE(job, source));
CREATE INDEX events_goal ON events(goal, seq);
CREATE INDEX events_type ON events(type, seq);
CREATE INDEX events_job ON events(job, seq);
CREATE INDEX goals_state ON goals(state);
CREATE INDEX goals_parent ON goals(parent);
CREATE INDEX jobs_goal_state ON jobs(goal, state);
CREATE INDEX jobs_state ON jobs(state);
CREATE INDEX questions_goal_state ON questions(goal, state);
CREATE INDEX questions_state ON questions(state);
CREATE INDEX effects_goal_state ON effects(goal, state);
CREATE INDEX effects_state ON effects(state);
CREATE INDEX timers_goal_fired ON timers(goal, fired);
CREATE INDEX sessions_job_closed ON sessions(job, closed);
CREATE INDEX inbox_job_sent ON inbox(job, sent);
CREATE INDEX inbox_unsent ON inbox(seq) WHERE sent = 0;
CREATE INDEX tg_sent_ref_kind ON tg_sent(ref, kind);
CREATE INDEX tg_sent_msg_id ON tg_sent(msg_id);
CREATE INDEX usage_ledger_acct ON usage_ledger(account, agent, ts);
CREATE INDEX usage_ledger_hist ON usage_ledger(worker, role, agent, ts);
CREATE INDEX routing_audit_job ON routing_audit(job);
CREATE INDEX routing_audit_ts ON routing_audit(ts);
DELETE FROM "sqlite_sequence";
INSERT INTO "sqlite_sequence" VALUES('events',5);
COMMIT;
