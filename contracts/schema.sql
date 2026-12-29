-- molt P1 agent storage contract (M0 approved, initial M1 schema)
-- Timestamps are ISO-8601 UTC strings. Secrets must be redacted before storage.
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_migrations (
  version INTEGER PRIMARY KEY,
  applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workspaces (
  id TEXT PRIMARY KEY,
  state_root TEXT NOT NULL UNIQUE,
  kernel_state_id TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY,
  workspace_id TEXT REFERENCES workspaces(id),
  generation INTEGER NOT NULL DEFAULT 0 CHECK (generation >= 0),
  title TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS nodes (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  parent_id TEXT REFERENCES nodes(id),
  kind TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE (session_id, id),
  CHECK (parent_id IS NULL OR parent_id <> id)
);

CREATE TABLE IF NOT EXISTS messages (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  node_id TEXT REFERENCES nodes(id),
  seq INTEGER NOT NULL CHECK (seq > 0),
  role TEXT NOT NULL,
  content_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE (session_id, seq)
);

CREATE TABLE IF NOT EXISTS configs (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  parent_id TEXT REFERENCES configs(id),
  config_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  CHECK (parent_id IS NULL OR parent_id <> id)
);

CREATE TABLE IF NOT EXISTS config_edges (
  from_config TEXT NOT NULL REFERENCES configs(id) ON DELETE CASCADE,
  to_config TEXT NOT NULL REFERENCES configs(id) ON DELETE CASCADE,
  PRIMARY KEY (from_config, to_config),
  CHECK (from_config <> to_config)
);

CREATE TABLE IF NOT EXISTS events (
  id TEXT PRIMARY KEY,
  session_id TEXT REFERENCES sessions(id) ON DELETE CASCADE,
  seq INTEGER NOT NULL UNIQUE CHECK (seq > 0),
  type TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TRIGGER IF NOT EXISTS events_seq_monotonic_insert BEFORE INSERT ON events
WHEN NEW.seq <= COALESCE((SELECT MAX(seq) FROM events), 0)
BEGIN
  SELECT RAISE(ABORT, 'event seq must be globally monotonic');
END;

CREATE TRIGGER IF NOT EXISTS events_seq_monotonic_update BEFORE UPDATE OF seq ON events
WHEN NEW.seq <> OLD.seq AND EXISTS (SELECT 1 FROM events WHERE id <> OLD.id AND seq >= NEW.seq)
BEGIN
  SELECT RAISE(ABORT, 'event seq must be globally monotonic');
END;

CREATE TABLE IF NOT EXISTS approvals (
  id TEXT PRIMARY KEY,
  request_id TEXT NOT NULL UNIQUE,
  tool_call_id TEXT NOT NULL,
  action TEXT NOT NULL,
  resource TEXT NOT NULL,
  session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  status TEXT NOT NULL CHECK (status IN ('pending', 'once', 'always', 'reject', 'timeout', 'cancelled')),
  decision TEXT CHECK (decision IS NULL OR decision IN ('once', 'always', 'reject', 'timeout', 'cancelled')),
  payload_fingerprint TEXT NOT NULL CHECK (length(payload_fingerprint) = 64),
  payload_preview_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  decided_at TEXT,
  saved_rule_id TEXT,
  allowed_tool_call_id TEXT,
  CHECK (
    CASE
      WHEN status = 'pending' THEN
        decision IS NULL AND decided_at IS NULL AND saved_rule_id IS NULL AND allowed_tool_call_id IS NULL
      WHEN status = 'once' THEN
        decision IS NOT NULL AND decision = 'once' AND decided_at IS NOT NULL
        AND saved_rule_id IS NULL AND allowed_tool_call_id IS NOT NULL
        AND allowed_tool_call_id = tool_call_id
      WHEN status = 'always' THEN
        decision IS NOT NULL AND decision = 'always' AND decided_at IS NOT NULL
        AND saved_rule_id IS NOT NULL AND allowed_tool_call_id IS NULL
      WHEN status IN ('reject', 'timeout', 'cancelled') THEN
        decision IS NOT NULL AND decision = status AND decided_at IS NOT NULL
        AND saved_rule_id IS NULL AND allowed_tool_call_id IS NULL
      ELSE 0
    END
  )
);

CREATE TABLE IF NOT EXISTS saved_rules (
  id TEXT PRIMARY KEY,
  approval_id TEXT REFERENCES approvals(id),
  session_id TEXT REFERENCES sessions(id) ON DELETE CASCADE,
  action TEXT NOT NULL,
  resource TEXT NOT NULL,
  effect TEXT NOT NULL CHECK (effect IN ('allow', 'deny', 'ask')),
  scope TEXT NOT NULL CHECK (scope IN ('global', 'project', 'session')),
  expires_at TEXT,
  rule_order REAL NOT NULL DEFAULT 0 CHECK (rule_order >= 0),
  network_allowlisted INTEGER NOT NULL DEFAULT 0 CHECK (network_allowlisted IN (0, 1)),
  created_at TEXT NOT NULL,
  CHECK (scope <> 'session' OR (session_id IS NOT NULL AND expires_at IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS tool_calls (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  tool_name TEXT NOT NULL,
  args_json TEXT NOT NULL,
  status TEXT NOT NULL,
  result_json TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT REFERENCES sessions(id) ON DELETE SET NULL,
  model TEXT,
  input_tokens INTEGER CHECK (input_tokens IS NULL OR input_tokens >= 0),
  output_tokens INTEGER CHECK (output_tokens IS NULL OR output_tokens >= 0),
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memories (
  id TEXT PRIMARY KEY,
  session_id TEXT REFERENCES sessions(id) ON DELETE SET NULL,
  content TEXT NOT NULL,
  verified TEXT NOT NULL DEFAULT 'unverified' CHECK (verified IN ('unverified', 'user_confirmed', 'repo_checked', 'tool_verified')),
  created_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
  content,
  content='memories',
  content_rowid='rowid',
  tokenize='trigram'
);

CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
  INSERT INTO memories_fts(rowid, content) VALUES (new.rowid, new.content);
END;

CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, content) VALUES ('delete', old.rowid, old.content);
  INSERT INTO memories_fts(rowid, content) VALUES (new.rowid, new.content);
END;

CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, content) VALUES ('delete', old.rowid, old.content);
END;

CREATE TABLE IF NOT EXISTS mcp_servers (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  config_json TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS requests (
  request_id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  payload_hash TEXT NOT NULL,
  status_code INTEGER,
  response_json TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_candidates (
  id TEXT PRIMARY KEY,
  content TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'accepted', 'rejected')),
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS saved_rules_lifecycle (
  rule_id TEXT PRIMARY KEY REFERENCES saved_rules(id) ON DELETE CASCADE,
  created_at TEXT NOT NULL,
  expires_at TEXT,
  revoked_at TEXT
);
