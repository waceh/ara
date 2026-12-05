-- P5: channels (P0 appendix E.7)
ALTER TABLE sessions ADD COLUMN channel TEXT NOT NULL DEFAULT 'cli';
ALTER TABLE sessions ADD COLUMN client TEXT;
ALTER TABLE messages ADD COLUMN context_ids TEXT NOT NULL DEFAULT '[]';
CREATE TABLE client_profiles (
  name TEXT PRIMARY KEY, tool_version TEXT, checked_at TEXT, egress_result TEXT, config_path TEXT NOT NULL
);
CREATE TABLE llm_calls (
  call_id INTEGER PRIMARY KEY,
  at TEXT NOT NULL, purpose TEXT NOT NULL, model TEXT NOT NULL,
  ok INTEGER NOT NULL, tool_calls INTEGER NOT NULL DEFAULT 0, invalid_tool_calls INTEGER NOT NULL DEFAULT 0,
  prompt_tokens INTEGER, completion_tokens INTEGER, ms INTEGER, error TEXT
);
