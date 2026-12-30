-- A database stored before an ask could carry several questions (tests/store/test_several_questions.py).
BEGIN TRANSACTION;
CREATE TABLE commands(key TEXT PRIMARY KEY, type TEXT, goal TEXT, body TEXT, state TEXT, created TEXT, done TEXT);
CREATE TABLE counters(name TEXT PRIMARY KEY, value INTEGER NOT NULL);
INSERT INTO "counters" VALUES('G',1);
INSERT INTO "counters" VALUES('J',1);
INSERT INTO "counters" VALUES('S',1);
INSERT INTO "counters" VALUES('Q',8);
CREATE TABLE cursors(name TEXT PRIMARY KEY, value TEXT, last_poll TEXT, fails INTEGER, last_error TEXT);
CREATE TABLE effects(id TEXT PRIMARY KEY, key TEXT UNIQUE, goal TEXT, job TEXT, kind TEXT, payload TEXT,
  describe TEXT, policy TEXT, state TEXT, attempts INTEGER, result TEXT, created TEXT, updated TEXT);
CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, type TEXT NOT NULL,
  source TEXT NOT NULL, goal TEXT, job TEXT, question TEXT, actor TEXT, key TEXT UNIQUE, body TEXT NOT NULL);
INSERT INTO "events" VALUES(1,'2026-01-01T00:01:00Z','goal.created','test','G-1',NULL,NULL,NULL,NULL,'{"inputs":{},"kind":"sample","links":{},"pack":"p","space":"roci-p","step":"build","title":"Old goal","workflow":"wf"}');
INSERT INTO "events" VALUES(2,'2026-01-01T00:02:00Z','job.created','test','G-1','J-1',NULL,NULL,NULL,'{"attempt":1,"inputs":{},"mode":"run","step":"build","worker":"w"}');
INSERT INTO "events" VALUES(3,'2026-01-01T00:03:00Z','job.leased','test','G-1','J-1',NULL,NULL,NULL,'{"runner":"r1","until":"2026-01-01T02:00:00Z"}');
INSERT INTO "events" VALUES(4,'2026-01-01T00:04:00Z','session.started','test','G-1','J-1',NULL,NULL,NULL,'{"attempt":1,"backend":"fake","job":"J-1","machine":"m1","session":"S-1","status":"working","terminal_name":"t1"}');
INSERT INTO "events" VALUES(5,'2026-01-01T00:05:00Z','job.started','test','G-1','J-1',NULL,NULL,NULL,'{"session":"S-1"}');
INSERT INTO "events" VALUES(6,'2026-01-01T00:06:00Z','question.asked','test','G-1',NULL,'Q-1',NULL,'G-1:build:ask:5','{"allow_text":true,"blocking":true,"options":[{"id":"A","label":"v1"},{"effect":"drops v1","id":"B","label":"v2","recommended":true}],"tags":["product"],"text":"Tapped?"}');
INSERT INTO "events" VALUES(7,'2026-01-01T00:07:00Z','question.routed','test','G-1',NULL,'Q-1',NULL,NULL,'{"to":"you"}');
INSERT INTO "events" VALUES(8,'2026-01-01T00:08:00Z','you.tapped','test','G-1',NULL,'Q-1','tester',NULL,'{"option":"B","ref":"Q-1","via":"telegram"}');
INSERT INTO "events" VALUES(9,'2026-01-01T00:09:00Z','question.asked','test','G-1',NULL,'Q-2',NULL,'G-1:build:ask:8','{"allow_text":true,"blocking":true,"options":[],"tags":["product"],"text":"In words?"}');
INSERT INTO "events" VALUES(10,'2026-01-01T00:10:00Z','question.routed','test','G-1',NULL,'Q-2',NULL,NULL,'{"to":"you"}');
INSERT INTO "events" VALUES(11,'2026-01-01T00:11:00Z','question.answered','test','G-1',NULL,'Q-2','tester',NULL,'{"answer":"use v3","by":"you","source":"board"}');
INSERT INTO "events" VALUES(12,'2026-01-01T00:12:00Z','question.asked','test','G-1','J-1','Q-3',NULL,'G-1:build:ask:11','{"allow_text":true,"blocking":true,"options":[{"id":"A","label":"v1"},{"effect":"drops v1","id":"B","label":"v2","recommended":true}],"tags":[],"text":"By the manager?","tried":"read the notes"}');
INSERT INTO "events" VALUES(13,'2026-01-01T00:13:00Z','question.routed','test','G-1','J-1','Q-3',NULL,NULL,'{"to":"manager"}');
INSERT INTO "events" VALUES(14,'2026-01-01T00:14:00Z','question.answered','test','G-1','J-1','Q-3','agent:manager',NULL,'{"answer":"v1","by":"agent:manager","option":"A","source":"the notes"}');
INSERT INTO "events" VALUES(15,'2026-01-01T00:15:00Z','question.asked','test','G-1',NULL,'Q-4',NULL,'G-1:build:ask:14','{"allow_text":false,"blocking":true,"options":[{"id":"A","label":"v1"},{"effect":"drops v1","id":"B","label":"v2","recommended":true}],"tags":[],"text":"Reframed?"}');
INSERT INTO "events" VALUES(16,'2026-01-01T00:16:00Z','question.routed','test','G-1',NULL,'Q-4',NULL,NULL,'{"to":"you"}');
INSERT INTO "events" VALUES(17,'2026-01-01T00:17:00Z','question.reframed','test','G-1',NULL,'Q-4',NULL,NULL,'{"options":[{"id":"1","label":"First","maps_to":"A"}],"text":"Which one?"}');
INSERT INTO "events" VALUES(18,'2026-01-01T00:18:00Z','you.tapped','test','G-1',NULL,'Q-4','tester',NULL,'{"option":"1","ref":"Q-4","via":"board"}');
INSERT INTO "events" VALUES(19,'2026-01-01T00:19:00Z','question.asked','test','G-1',NULL,'Q-5',NULL,'G-1:build:ask:18','{"allow_text":true,"blocking":true,"options":[{"id":"A","label":"v1"},{"effect":"drops v1","id":"B","label":"v2","recommended":true}],"tags":["product"],"text":"Withdrawn?"}');
INSERT INTO "events" VALUES(20,'2026-01-01T00:20:00Z','question.routed','test','G-1',NULL,'Q-5',NULL,NULL,'{"to":"you"}');
INSERT INTO "events" VALUES(21,'2026-01-01T00:21:00Z','question.withdrawn','test','G-1',NULL,'Q-5',NULL,NULL,'{"reason":"over"}');
INSERT INTO "events" VALUES(22,'2026-01-01T00:22:00Z','question.asked','test','G-1',NULL,'Q-6',NULL,'G-1:build:ask:21','{"allow_text":true,"blocking":true,"holds_goal":false,"options":[{"id":"A","label":"v1"},{"effect":"drops v1","id":"B","label":"v2","recommended":true}],"tags":["product"],"text":"Free?"}');
INSERT INTO "events" VALUES(23,'2026-01-01T00:23:00Z','question.routed','test','G-1',NULL,'Q-6',NULL,NULL,'{"to":"you"}');
INSERT INTO "events" VALUES(24,'2026-01-01T00:24:00Z','question.asked','test','G-1',NULL,'Q-7',NULL,'G-1:build:ask:23','{"allow_text":true,"blocking":true,"options":[{"id":"A","label":"v1"},{"effect":"drops v1","id":"B","label":"v2","recommended":true}],"tags":["product"],"text":"Still open?"}');
INSERT INTO "events" VALUES(25,'2026-01-01T00:25:00Z','question.routed','test','G-1',NULL,'Q-7',NULL,NULL,'{"to":"you"}');
INSERT INTO "events" VALUES(26,'2026-01-01T00:26:00Z','you.tapped','test','G-1',NULL,'Q-7','tester',NULL,'{"_rejected":"question Q-7 has no option ''Z''","option":"Z","ref":"Q-7","via":"board"}');
INSERT INTO "events" VALUES(27,'2026-01-01T00:27:00Z','question.answered','test','G-1',NULL,'Q-7','tester',NULL,'{"_rejected":"question.answered needs answer or option","by":"you"}');
INSERT INTO "events" VALUES(28,'2026-01-01T00:28:00Z','question.asked','test','G-1',NULL,'Q-8',NULL,NULL,'{"_rejected":"text is required","options":[],"text":""}');
CREATE TABLE goals(id TEXT PRIMARY KEY, kind TEXT, pack TEXT, workflow TEXT, title TEXT, words TEXT,
  state TEXT, step TEXT, parent TEXT, inputs TEXT, links TEXT, facts TEXT, space TEXT, created TEXT, updated TEXT);
INSERT INTO "goals" VALUES('G-1','sample','p','wf','Old goal','','waiting_you','build',NULL,'{}','{}','{}','roci-p','2026-01-01T00:01:00Z','2026-01-01T00:25:00Z');
CREATE TABLE inbox(seq INTEGER PRIMARY KEY, job TEXT, text TEXT, sender TEXT, sent INTEGER);
CREATE TABLE jobs(id TEXT PRIMARY KEY, goal TEXT, step TEXT, kind TEXT, worker TEXT, mode TEXT, state TEXT,
  attempt INTEGER, inputs TEXT, result TEXT, machine TEXT, auto_merge INTEGER, waiting_on TEXT,
  lease_owner TEXT, lease_until TEXT, session TEXT, progress TEXT, created TEXT, updated TEXT, agent TEXT, parent_job TEXT);
INSERT INTO "jobs" VALUES('J-1','G-1','build','build','w','run','waiting',1,'{}',NULL,NULL,NULL,'{"on":"question","ref":"Q-3"}','r1','2026-01-01T02:00:00Z','S-1',NULL,'2026-01-01T00:02:00Z','2026-01-01T00:12:00Z',NULL,NULL);
CREATE TABLE kv(key TEXT PRIMARY KEY, value TEXT);
INSERT INTO "kv" VALUES('fold:free:Q-6','1');
CREATE TABLE questions(id TEXT PRIMARY KEY, goal TEXT, job TEXT, text TEXT, tried TEXT, options TEXT, tags TEXT,
  blocking INTEGER, allow_text INTEGER, state TEXT, asked_of TEXT, answer TEXT, answered_by TEXT, source TEXT,
  created TEXT, updated TEXT);
INSERT INTO "questions" VALUES('Q-1','G-1',NULL,'Tapped?',NULL,'[{"id":"A","label":"v1"},{"effect":"drops v1","id":"B","label":"v2","recommended":true}]','["product"]',1,1,'answered','you','{"option":"B","text":"v2"}','you','telegram','2026-01-01T00:06:00Z','2026-01-01T00:08:00Z');
INSERT INTO "questions" VALUES('Q-2','G-1',NULL,'In words?',NULL,'[]','["product"]',1,1,'answered','you','{"option":null,"text":"use v3"}','you','board','2026-01-01T00:09:00Z','2026-01-01T00:11:00Z');
INSERT INTO "questions" VALUES('Q-3','G-1','J-1','By the manager?','read the notes','[{"id":"A","label":"v1"},{"effect":"drops v1","id":"B","label":"v2","recommended":true}]','[]',1,1,'answered','manager','{"option":"A","text":"v1"}','agent:manager','the notes','2026-01-01T00:12:00Z','2026-01-01T00:14:00Z');
INSERT INTO "questions" VALUES('Q-4','G-1',NULL,'Which one?','Original question:
Reframed?','[{"id":"1","label":"First","maps_to":"A","maps_to_label":"v1"}]','[]',1,1,'answered','you','{"option":"1","text":"First"}','you','board','2026-01-01T00:15:00Z','2026-01-01T00:18:00Z');
INSERT INTO "questions" VALUES('Q-5','G-1',NULL,'Withdrawn?',NULL,'[{"id":"A","label":"v1"},{"effect":"drops v1","id":"B","label":"v2","recommended":true}]','["product"]',1,1,'withdrawn','you',NULL,NULL,NULL,'2026-01-01T00:19:00Z','2026-01-01T00:21:00Z');
INSERT INTO "questions" VALUES('Q-6','G-1',NULL,'Free?',NULL,'[{"id":"A","label":"v1"},{"effect":"drops v1","id":"B","label":"v2","recommended":true}]','["product"]',1,1,'open','you',NULL,NULL,NULL,'2026-01-01T00:22:00Z','2026-01-01T00:23:00Z');
INSERT INTO "questions" VALUES('Q-7','G-1',NULL,'Still open?',NULL,'[{"id":"A","label":"v1"},{"effect":"drops v1","id":"B","label":"v2","recommended":true}]','["product"]',1,1,'open','you',NULL,NULL,NULL,'2026-01-01T00:24:00Z','2026-01-01T00:25:00Z');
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
INSERT INTO "sessions" VALUES('S-1','J-1',1,'m1','fake','t1',NULL,'{}',NULL,NULL,NULL,NULL,NULL,NULL,'working',0,'2026-01-01T00:04:00Z',NULL,NULL);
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
INSERT INTO "sqlite_sequence" VALUES('events',28);
COMMIT;
