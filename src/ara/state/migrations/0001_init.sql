-- P0 §6.3 state database
CREATE TABLE sources (
  source_id TEXT PRIMARY KEY, type TEXT NOT NULL,
  config_hash TEXT NOT NULL, added_at TEXT NOT NULL, last_check TEXT, last_error TEXT
);

CREATE TABLE sync_cursors (
  source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
  unit_id TEXT NOT NULL,
  value TEXT, updated_at TEXT NOT NULL,
  PRIMARY KEY (source_id, unit_id)
);

CREATE TABLE snapshots (
  snapshot_id TEXT PRIMARY KEY,
  status TEXT NOT NULL CHECK (status IN ('building','validated','active','retired','failed')),
  parent_snapshot_id TEXT,
  started_at TEXT NOT NULL, finished_at TEXT,
  stats TEXT NOT NULL DEFAULT '{}', error TEXT
);

CREATE TABLE runs (
  run_id TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('ask','triage','propose')),
  snapshot_id TEXT NOT NULL,
  adapter_id TEXT,
  input TEXT NOT NULL,
  output TEXT NOT NULL,
  evidence_bundle TEXT NOT NULL,
  config_hash TEXT NOT NULL,
  user_id TEXT,
  created_at TEXT NOT NULL,
  parent_run_id TEXT
);

CREATE TABLE proposals (
  proposal_id TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('memory','skill','fact','repo_profile','training_example','triage_decision')),
  status TEXT NOT NULL,
  payload TEXT NOT NULL,
  target TEXT NOT NULL CHECK (target IN ('vault','dataset','both')),
  evidence TEXT NOT NULL,
  check_results TEXT NOT NULL DEFAULT '{}',
  created_by TEXT NOT NULL,
  created_at TEXT NOT NULL,
  decided_by TEXT, decided_at TEXT, decision_note TEXT,
  published_ref TEXT
);

CREATE TABLE sessions (
  session_id TEXT PRIMARY KEY, user_id TEXT, started_at TEXT NOT NULL, title TEXT
);
CREATE TABLE messages (
  message_id INTEGER PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES sessions(session_id),
  role TEXT NOT NULL, content TEXT NOT NULL, run_id TEXT, created_at TEXT NOT NULL
);
CREATE VIRTUAL TABLE messages_fts USING fts5(content, content='messages', content_rowid='message_id');

CREATE TABLE datasets (
  dataset_id TEXT PRIMARY KEY, snapshot_id TEXT NOT NULL,
  built_at TEXT NOT NULL, counts TEXT NOT NULL, manifest_path TEXT NOT NULL
);
CREATE TABLE adapters (
  adapter_id TEXT PRIMARY KEY, dataset_id TEXT NOT NULL, base_model TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('training','evaluated','promoted','rejected','retired')),
  created_at TEXT NOT NULL, metrics TEXT
);
CREATE TABLE eval_runs (
  eval_id TEXT PRIMARY KEY, target TEXT NOT NULL,
  snapshot_id TEXT NOT NULL, holdout_ref TEXT NOT NULL,
  metrics TEXT NOT NULL, created_at TEXT NOT NULL
);

CREATE TABLE egress_log (
  id INTEGER PRIMARY KEY, at TEXT NOT NULL, host TEXT NOT NULL,
  method TEXT, purpose TEXT NOT NULL, allowed INTEGER NOT NULL, source_id TEXT
);
