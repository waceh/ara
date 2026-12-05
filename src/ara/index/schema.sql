-- P0 §6.1 index snapshot database (immutable once activated)
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE repos (
  repo_key TEXT PRIMARY KEY,
  source_id TEXT NOT NULL,
  default_branch TEXT NOT NULL,
  commit_sha TEXT NOT NULL,
  layer TEXT,
  acl TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE files (
  file_id INTEGER PRIMARY KEY,
  repo_key TEXT NOT NULL REFERENCES repos(repo_key),
  path TEXT NOT NULL,
  language TEXT,
  kind TEXT NOT NULL CHECK (kind IN ('source','test','config','doc','generated')),
  blob_sha TEXT NOT NULL,
  bytes INTEGER NOT NULL,
  parsed INTEGER NOT NULL DEFAULT 0,
  UNIQUE (repo_key, path)
);

CREATE TABLE documents (
  document_id INTEGER PRIMARY KEY,
  source_id TEXT NOT NULL, external_id TEXT NOT NULL,
  uri TEXT NOT NULL, title TEXT NOT NULL, path TEXT NOT NULL DEFAULT '[]',
  labels TEXT NOT NULL DEFAULT '[]', updated_at TEXT NOT NULL,
  acl TEXT NOT NULL DEFAULT '[]',
  UNIQUE (source_id, external_id)
);

CREATE TABLE tickets (
  ticket_id INTEGER PRIMARY KEY,
  source_id TEXT NOT NULL, key TEXT NOT NULL,
  uri TEXT NOT NULL, type TEXT, status TEXT, status_category TEXT,
  resolved_at TEXT, summary TEXT NOT NULL,
  acl TEXT NOT NULL DEFAULT '[]',
  UNIQUE (source_id, key)
);
CREATE INDEX idx_tickets_key ON tickets(key);

CREATE TABLE symbols (
  symbol_id INTEGER PRIMARY KEY,
  chunk_id INTEGER,                                 -- first chunk of the symbol
  file_id INTEGER NOT NULL REFERENCES files(file_id),
  kind TEXT NOT NULL,
  name TEXT NOT NULL,
  qualified_name TEXT NOT NULL,
  parent_symbol_id INTEGER REFERENCES symbols(symbol_id),
  start_line INTEGER NOT NULL, end_line INTEGER NOT NULL,
  ccn INTEGER, nloc INTEGER, params INTEGER,
  is_core INTEGER NOT NULL DEFAULT 0,
  is_boilerplate INTEGER NOT NULL DEFAULT 0,
  throws TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX idx_symbols_qname ON symbols(qualified_name);
CREATE INDEX idx_symbols_name ON symbols(name);
CREATE INDEX idx_symbols_file ON symbols(file_id);

CREATE TABLE chunks (
  chunk_id INTEGER PRIMARY KEY,
  origin TEXT NOT NULL CHECK (origin IN ('code','document','ticket','vault')),
  file_id INTEGER REFERENCES files(file_id),
  symbol_id INTEGER REFERENCES symbols(symbol_id),
  document_id INTEGER REFERENCES documents(document_id),
  ticket_id INTEGER REFERENCES tickets(ticket_id),
  vault_path TEXT,
  start_line INTEGER, end_line INTEGER,
  heading TEXT,
  body TEXT NOT NULL,
  normalized_body_hash TEXT NOT NULL,
  token_count INTEGER NOT NULL
);
CREATE INDEX idx_chunks_file ON chunks(file_id);
CREATE INDEX idx_chunks_document ON chunks(document_id);
CREATE INDEX idx_chunks_origin ON chunks(origin);

CREATE TABLE calls (
  caller_symbol_id INTEGER NOT NULL REFERENCES symbols(symbol_id),
  callee_symbol_id INTEGER REFERENCES symbols(symbol_id),
  callee_text TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('direct','http','sql','event')),
  confidence REAL NOT NULL
);
CREATE INDEX idx_calls_caller ON calls(caller_symbol_id);
CREATE INDEX idx_calls_callee ON calls(callee_symbol_id);

CREATE TABLE endpoints (
  symbol_id INTEGER NOT NULL REFERENCES symbols(symbol_id),
  kind TEXT NOT NULL CHECK (kind IN ('http_route','http_client','db_table','screen_id','topic')),
  value TEXT NOT NULL
);
CREATE INDEX idx_endpoints_value ON endpoints(kind, value);
CREATE INDEX idx_endpoints_symbol ON endpoints(symbol_id);

CREATE TABLE commits (
  repo_key TEXT NOT NULL, sha TEXT NOT NULL,
  author_time TEXT NOT NULL, author TEXT, message TEXT NOT NULL,
  is_merge_to_default INTEGER NOT NULL, merge_parent_sha TEXT,
  n_files INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (repo_key, sha)
);
CREATE INDEX idx_commits_time ON commits(repo_key, author_time);

CREATE TABLE commit_files (
  repo_key TEXT NOT NULL, sha TEXT NOT NULL,
  path TEXT NOT NULL, status TEXT NOT NULL, old_path TEXT,
  additions INTEGER, deletions INTEGER,
  PRIMARY KEY (repo_key, sha, path)
);

CREATE TABLE ticket_commits (
  ticket_id INTEGER NOT NULL REFERENCES tickets(ticket_id),
  repo_key TEXT NOT NULL, sha TEXT NOT NULL,
  evidence TEXT NOT NULL, confidence REAL NOT NULL,
  PRIMARY KEY (ticket_id, repo_key, sha)
);

-- references found in commit messages (P2), joined to tickets by key
CREATE TABLE commit_refs (
  repo_key TEXT NOT NULL, sha TEXT NOT NULL,
  ref_key TEXT NOT NULL, evidence TEXT NOT NULL, confidence REAL NOT NULL,
  PRIMARY KEY (repo_key, sha, ref_key)
);
CREATE INDEX idx_commit_refs_key ON commit_refs(ref_key);

-- links reported by ticket connectors (PR -> merge commit, issue -> PR merge commit)
CREATE TABLE ticket_links_raw (
  source_id TEXT NOT NULL, ticket_key TEXT NOT NULL,
  repo_key TEXT NOT NULL, sha TEXT NOT NULL,
  evidence TEXT NOT NULL, confidence REAL NOT NULL,
  PRIMARY KEY (source_id, ticket_key, repo_key, sha)
);

-- P2 change-history signals (appendix C.2)
CREATE TABLE file_history (
  repo_key TEXT NOT NULL, path TEXT NOT NULL,
  first_seen_at TEXT, last_changed_at TEXT,
  change_count INTEGER NOT NULL, change_count_90d INTEGER NOT NULL,
  PRIMARY KEY (repo_key, path)
);

CREATE TABLE file_owners (
  repo_key TEXT NOT NULL, path TEXT NOT NULL,
  owner TEXT NOT NULL,
  source TEXT NOT NULL CHECK (source IN ('codeowners','commits')),
  commits INTEGER NOT NULL DEFAULT 0, share REAL NOT NULL, last_at TEXT,
  PRIMARY KEY (repo_key, path, owner, source)
);

CREATE TABLE cochange (
  repo_a TEXT NOT NULL, path_a TEXT NOT NULL,
  repo_b TEXT NOT NULL, path_b TEXT NOT NULL,
  support INTEGER NOT NULL,
  confidence_ab REAL NOT NULL,
  confidence_ba REAL NOT NULL,
  unit TEXT NOT NULL CHECK (unit IN ('commit','pr','ticket')),
  PRIMARY KEY (repo_a, path_a, repo_b, path_b, unit)
);
CREATE INDEX idx_cochange_a ON cochange(repo_a, path_a);
CREATE INDEX idx_cochange_b ON cochange(repo_b, path_b);

CREATE VIRTUAL TABLE search_fts USING fts5(
  symbol_tokens, path_tokens, body_tokens,
  content='', contentless_delete=1,
  tokenize='unicode61 remove_diacritics 2'
);
